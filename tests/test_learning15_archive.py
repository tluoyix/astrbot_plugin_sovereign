"""Static checkout scan and private, artificial SQLite round trips."""
from hashlib import sha256
import json
import sqlite3
from contextlib import closing

import pytest

from astrbot_plugin_sovereign.scripts import learn15_archive as audit
from .test_learning13_archive import sample


def test_static_review_detects_imports_storage_and_unresolved_calls():
    hits = audit.scan_python("""
from .learning.service import LearningService as Service
from core.sovereign import learning as old
import core.sovereign.learning.store
from .learning_derive.host_main import LearningSubsystem
importlib.import_module('.learning.store')
__import__(module_name)
db.execute('SELECT * FROM learning_trait_revisions')
db.execute('SELECT * FROM memories')
MoodMemoryStore()
MemoryStore()
raise RuntimeError('never execute scanned code')
""")
    assert set(hits) == {
        ("legacy_import", 2), ("legacy_import", 3), ("legacy_import", 4),
        ("active_import", 5), ("legacy_dynamic", 6), ("dynamic_unknown", 7),
        ("legacy_storage", 8), ("legacy_storage", 9), ("legacy_constructor", 11),
    }


def test_real_checkout_and_synthetic_replay_are_never_authorization(tmp_path):
    path = sample(tmp_path)
    data = path.read_bytes()
    before = list(tmp_path.iterdir())
    result = audit.preflight(data, expected_sha256=sha256(data).hexdigest(), anonymized=True)
    print("LEARN15_AUDIT", json.dumps(result, sort_keys=True))
    assert path.read_bytes() == data and list(tmp_path.iterdir()) == before
    assert result["archive_verified"] and result["rollback_verified"] and result["replay_verified"]
    assert not result["archive_retained"] and result["quarantined"]
    assert not result["seal_allowed"] and not result["import_allowed"]
    assert sum(result["counts"].values()) == result["restored_rows"] == 11
    assert result["warnings"] == {"broken_successor": 1, "restricted_evidence": 2}
    assert result["missing_tables"] == ["privacy_meta"] and result["omitted_tables"] == 1
    assert set(audit.PENDING).issubset(result["unresolved"])
    assert {"sample_warnings", "sample_missing_tables", "sample_omitted_tables",
            "quarantined_rows_require_individual_review"}.issubset(result["unresolved"])
    report = result["dependencies"]
    assert report["scanned"]["runtime"] and not report["seal_allowed"]
    assert any(hit["file"] == "core/sovereign/runtime.py" and hit["kind"] == "active_import"
               for hit in report["findings"])
    assert any(hit["file"] == "scripts/learn13_archive.py" and hit["kind"] == "legacy_storage"
               for hit in report["findings"])
    assert all(x not in str(result) for x in ("p:GroupMessage:42", "excluded", "AP8=", "invalid", str(tmp_path)))


def test_empty_clean_sample_still_blocked(tmp_path, monkeypatch):
    path = sample(tmp_path)
    with closing(sqlite3.connect(path)) as db, db:
        for table in audit.legacy.COLUMNS:
            if table != "privacy_meta":
                db.execute(f"DELETE FROM {table}")
        db.execute("CREATE TABLE privacy_meta(umo,revision)")
        db.execute("DROP TABLE memory_settings")
    data = path.read_bytes()
    monkeypatch.setattr(audit, "dependencies", lambda: dict(unresolved=list(audit.PENDING)))
    report = audit.preflight(data, expected_sha256=sha256(data).hexdigest(), anonymized=True)
    assert not report["missing_tables"] and not report["warnings"] and not report["omitted_tables"]
    assert not report["seal_allowed"] and not report["import_allowed"]
    assert "no_sample_evidence" in report["unresolved"] and "sealing_not_authorized" in report["unresolved"]


def test_requires_bytes_attestation_and_pin(tmp_path):
    path = sample(tmp_path)
    data = path.read_bytes()
    pin = sha256(data).hexdigest()
    for value, accepted, checksum in [(path, True, pin), (data, 1, pin), (data, False, pin),
                                       (data, True, "bad"), (data[:18] + b"\x02\x02" + data[20:], True, pin)]:
        with pytest.raises(ValueError):
            audit.preflight(value, expected_sha256=checksum, anonymized=accepted)


def test_reject_changed_archive_on_second_export(tmp_path, monkeypatch):
    data = sample(tmp_path).read_bytes()
    original = audit.legacy.rehearse
    calls = []

    def corrupt(*args, **kwargs):
        out = original(*args, **kwargs)
        calls.append(out)
        if len(calls) == 2:
            out.write_bytes(b"injected damage")
        return out

    monkeypatch.setattr(audit.legacy, "rehearse", corrupt)
    with pytest.raises(ValueError, match="non-idempotent"):
        audit.preflight(data, expected_sha256=sha256(data).hexdigest(), anonymized=True)
    assert len(calls) == 2 and not calls[0].parent.exists()



@pytest.mark.parametrize("field,value", [("embedding", {"base64": "AA=="}), ("status", "active")])
def test_restore_rejects_changed_value_or_blob(tmp_path, field, value):
    path = sample(tmp_path)
    before = path.read_bytes()
    rows = audit.legacy.read_sample(path)
    rows["memories"][0][field] = value
    with pytest.raises(ValueError, match="restored values differ"):
        audit._restore_rows(path, rows)
    assert path.read_bytes() == before
