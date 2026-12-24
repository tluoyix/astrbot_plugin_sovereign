"""Quiescent synthetic databases, never the installed users' stores."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3
from unittest.mock import Mock

import pytest

from astrbot_plugin_sovereign.scripts import learn18_inventory as inv
from .test_learning17_archive import _run, _sample


def sample(tmp_path, change=""):
    path = tmp_path / "learning.db"
    image, _ = _sample(change)
    path.write_bytes(image)
    return path


def test_no_content_or_identifiers_or_writes(tmp_path, monkeypatch):
    path = sample(tmp_path, "UPDATE evidence SET persona_id='' WHERE id IN (1,2,3)")
    pin = sha256(path.read_bytes()).hexdigest()
    stamp = path.stat().st_mtime_ns
    original = sqlite3.connect
    calls = []

    def observe(filename, **opts):
        assert filename == path.as_uri() + "?mode=ro&immutable=1" and opts["uri"]
        db = original(filename, **opts)
        db.set_trace_callback(calls.append)
        return db

    monkeypatch.setattr(inv.sqlite3, "connect", observe)
    result = inv.inventory(path)
    assert result["blank_identifiers"]["persona_id"] == result["incomplete_identity"] == 3
    assert result["evidence_rows"] == result["ordinary_tables"]["evidence"] == 12
    assert result["full_text_indexes"] == 2 and not result["missing_auxiliary"]
    assert not result["permission_inferred"] and not result["import_allowed"] and not result["seal_allowed"]
    report = json.dumps(result)
    for token in ("private-msg-", "private-text-", "GroupMessage:", str(tmp_path), pin):
        assert token not in report
    assert not any("SELECT *" in sql.upper() for sql in calls)
    assert sha256(path.read_bytes()).hexdigest() == pin and stamp == path.stat().st_mtime_ns
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("ending", inv.SIDECARS)
def test_sidecar_even_if_empty_aborts_before_open(tmp_path, monkeypatch, ending):
    path = sample(tmp_path)
    path.with_name(path.name + ending).touch()
    monkeypatch.setattr(inv.sqlite3, "connect", Mock(side_effect=AssertionError("unexpected open")))
    with pytest.raises(ValueError, match="journal"):
        inv.inventory(path)


@pytest.mark.parametrize("name", sorted(inv.ACTIVE_NAMES))
def test_reject_current_stores_before_open(tmp_path, monkeypatch, name):
    path = tmp_path / name.upper()
    path.write_bytes(b"synthetic")
    monkeypatch.setattr(inv.sqlite3, "connect", Mock(side_effect=AssertionError("unexpected open")))
    with pytest.raises(ValueError):
        inv.inventory(path)


@pytest.mark.parametrize("change", ["DROP TABLE memories",
                                    "ALTER TABLE evidence ADD COLUMN extra TEXT",
                                    "DROP TABLE privacy_meta; CREATE VIEW privacy_meta AS SELECT 1"])
def test_other_or_ambiguous_schema_is_not_empty(tmp_path, change):
    with pytest.raises(ValueError):
        inv.inventory(sample(tmp_path, change))


def test_late_sidecar_and_replaced_file_are_not_success(tmp_path, monkeypatch):
    path = sample(tmp_path)
    original = inv._summary

    def changed(db):
        result = original(db)
        path.with_name(path.name + "-wal").touch()
        return result

    monkeypatch.setattr(inv, "_summary", changed)
    with pytest.raises(ValueError, match="journal"):
        inv.inventory(path)


def test_changed_stamp_and_unreadable_are_not_success(tmp_path, monkeypatch):
    path = sample(tmp_path)
    before = inv._stamp(path)
    monkeypatch.setattr(inv, "_stamp", Mock(side_effect=[before, before[:-1] + (0,)]))
    with pytest.raises(ValueError, match="changed"):
        inv.inventory(path)


def test_metadata_only_discovery_scopes_backups_and_ignores_unrelated_owners(tmp_path, monkeypatch):
    monkeypatch.setattr(inv.sqlite3, "connect", Mock(side_effect=AssertionError("unexpected open")))
    for name in ("astrbot_plugin_sovereign/learning.db",
                 "astrbot_plugin_sovereign/learning.sqlite3",
                 "astrbot_plugin_sovereign/archive/renamed.db.bak",
                 "astrbot_plugin_chat_dynamics.v1-bak-123/dynamics_memory.db",
                 "astrbot_plugin_livingmemory/learning.db", "unrelated/dynamics_memory.db",
                 "astrbot_plugin_sovereign/attachments/learning.db"):
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_bytes(b"fixture")
    plan = inv.discover(tmp_path)
    assert plan["owner_directories"] == 2
    assert plan["by_kind"] == {"learning.db": 1, "dynamics_memory.db": 1,
                                "other_known_store": 1, "renamed_or_backup": 1}
    assert not plan["absence_proven"] and not plan["skipped"] and not plan["seal_allowed"]
    assert "renamed.db" not in json.dumps(plan)
    monkeypatch.setattr(inv, "MAX_ENTRIES", 1)
    assert "entry_limit" in inv.discover(tmp_path)["skipped"]


def test_empty_candidate_not_treated_as_proof_of_absence(tmp_path):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE other(x)")
        path = tmp_path / "renamed.sqlite"
        path.write_bytes(db.serialize())
    with pytest.raises(ValueError):
        inv.inventory(path)
    assert not inv.discover(tmp_path)["absence_proven"]


def test_missing_persona_cannot_be_repaired_by_assuming_an_identity(tmp_path):
    # Reproduce the three incomplete bindings with unrelated synthetic inputs.
    data, doc = _sample("UPDATE evidence SET persona_id='' WHERE id IN (1,2,3)")
    path = tmp_path / "learning.db"
    path.write_bytes(data)
    inventory = inv.inventory(path)
    assert inventory["blank_identifiers"] == {"umo": 0, "persona_id": 3, "sender_id": 0, "message_id": 0}
    plan = _run(data, doc)
    assert plan["decisions"]["evidence"]["incomplete_identity"] == 3
    assert plan["planned"]["history"] < 4
    assert not plan["import_allowed"] and not plan["seal_allowed"]


def test_old_three_unbound_rows_are_quarantined_without_deriving_persona(tmp_path):
    data, doc = _sample("""
        DELETE FROM evidence WHERE id > 3;
        UPDATE evidence SET persona_id='', extracted=0;
        DELETE FROM learning_trait_revisions;
        DELETE FROM learning_traits;
        DELETE FROM memories;
        DELETE FROM review_queue;
        DELETE FROM privacy_hides;
        DELETE FROM privacy_meta;
    """)
    doc["decisions"] = [d for d in doc["decisions"] if d["evidence_id"] <= 3]
    for supplied in (None, doc):
        plan = _run(data, supplied)
        assert plan["decisions"]["evidence"] == {"incomplete_identity": 3}
        assert plan["planned"] == {"history": 0, "preference": 0}
        with pytest.raises(ValueError, match="empty"):
            _run(data, supplied, confirm_plan=plan["plan_sha256"])
