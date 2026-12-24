"""Offline identity joins using only artificial scopes, subjects and documents."""
from contextlib import closing
import json
import sqlite3
from unittest.mock import Mock

import pytest

from astrbot_plugin_sovereign.scripts import learn19_lineage as lineage
from .test_learning17_archive import DDL


SCOPE = "agent:GroupMessage:123"
MID = "sensitive-message"
MEMBER = "sensitive-member"
RID = "sensitive-role"


def files(tmp_path, *, meta=None, hidden=0, duplicate=False):
    source = tmp_path / "learning.db"
    other = tmp_path / "historical.db"
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(DDL)
        for i in range(1 + duplicate):
            db.execute("INSERT INTO evidence(umo,persona_id,sender_id,message_id,text,timestamp,hidden,"
                       "metadata_json) VALUES(?,?,?,?,?,?,?,?)",
                       (SCOPE, "", MEMBER, MID, "never show this body", 15, hidden,
                        meta if meta is not None else json.dumps({"context": {"message_ids": [MID]}})))
        db.commit()
        source.write_bytes(db.serialize())
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
        CREATE TABLE profile_messages(scope TEXT,source_id TEXT,member TEXT,persona TEXT,body TEXT);
        CREATE TABLE profile_targets(scope TEXT,source_id TEXT,body TEXT);
        CREATE TABLE events(id TEXT,scope TEXT,persona TEXT,body TEXT);
        CREATE TABLE withdrawn_review_sources(scope TEXT,member TEXT,message_id TEXT);
        CREATE TABLE member_privacy_mutes(scope TEXT,member TEXT,muted INTEGER);
        """)
        other.write_bytes(db.serialize())
    return source, other


def row(db, kind="profile", *, scope=SCOPE, author=MEMBER, mid=MID, fp="secret-fp",
        role=RID, platform="agent", instance="secret-instance", raw=None, verified=True):
    body = raw if raw is not None else json.dumps(dict(
        scope=scope, message_id=mid, member=author, persona=fp, text="sensitive body",
        context=dict(source_verified=verified, character_scope=dict(
            platform=platform, umo=scope, persona_id=role, instance_id=instance))))
    if kind == "profile":
        db.execute("INSERT INTO profile_messages VALUES (?,?,?,?,?)", (scope, mid, author, fp, body))
    elif kind == "target":
        db.execute("INSERT INTO profile_targets VALUES (?,?,?)", (scope, mid, body))
    else:
        db.execute("INSERT INTO events VALUES ('key',?,?,?)", (scope, fp, body))


def change(file, action):
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(file.read_bytes())
        action(db)
        db.commit()
        file.write_bytes(db.serialize())


def inspect(source, other):
    before = [f.read_bytes() for f in (source, other)]
    result = lineage.reconcile(source, other)
    assert before == [f.read_bytes() for f in (source, other)]
    assert not result["consent_verified"] and not result["identity_repaired"]
    assert not result["import_allowed"] and not result["seal_allowed"]
    assert result["held_for_review"] == result["source"]["total"]
    assert result["metadata_unchanged"]
    for key in ("sensitive", RID, SCOPE, "secret-", "never show", str(source.parent)):
        assert key not in json.dumps(result)
    return result


def test_missing_witness_is_distinct_from_no_match(tmp_path):
    source, other = files(tmp_path)
    assert lineage.reconcile(source)["witness"] is None
    result = inspect(source, other)
    assert result["witness"]["no_message_match"] == 1
    assert result["source"]["single_message_consistent"] == 1
    assert result["blank_identifiers"]["persona_id"] == 1


@pytest.mark.parametrize("kind", ["profile", "target", "event", "all"])
def test_corroboration_cannot_repair_or_authorize(tmp_path, kind):
    source, other = files(tmp_path)
    for table in (("profile", "target", "event") if kind == "all" else (kind,)):
        change(other, lambda db: row(db, table))
    proof = inspect(source, other)["witness"]
    assert proof["checked"] == proof["exact_identity_keys"] == proof["review_hints"] == 1


@pytest.mark.parametrize("kwargs", [
    {"scope": "another:GroupMessage:123"}, {"scope": "agent:GroupMessage:124"},
    {"scope": "agent:FriendMessage:123"}, {"author": "other"}, {"mid": MID.upper()},
    {"platform": "wrong"}, {"instance": ""}, {"role": "unknown"}, {"role": "*"},
    {"verified": False}, {"raw": "invalid JSON"}, {"raw": "{}"}, {"fp": " "},
])
def test_no_partial_match_or_unverified_binding(tmp_path, kwargs):
    source, other = files(tmp_path)
    change(other, lambda db: row(db, **kwargs))
    assert not inspect(source, other)["witness"]["review_hints"]


@pytest.mark.parametrize("case", ["other_role", "instance", "another_sender", "mute", "withdraw", "hidden",
                                  "hides", "duplicate", "malformed", "invalid_source", "duplicate_keys"])
def test_conflicts_and_restrictions_take_precedence(tmp_path, case):
    source, other = files(tmp_path, hidden=int(case == "hidden"), duplicate=case == "duplicate",
                          meta="bad" if case == "invalid_source" else None)
    if case == "hides":
        change(source, lambda db: db.execute(
            "INSERT INTO privacy_hides(umo,target_type,target_id,created_at) VALUES(?,?,?,0)",
            (SCOPE, "message", MID)))

    def fill(db):
        row(db)
        if case == "other_role":
            row(db, "event", role="other")
        elif case == "instance":
            row(db, "target", instance="different")
        elif case == "another_sender":
            row(db, author="different")
        elif case == "mute":
            db.execute("INSERT INTO member_privacy_mutes VALUES(?,?,1)", (SCOPE, MEMBER))
        elif case == "withdraw":
            db.execute("INSERT INTO withdrawn_review_sources VALUES(?,?,?)", (SCOPE, MEMBER, MID))
        elif case == "malformed":
            row(db, "target", raw="bad")
        elif case == "duplicate_keys":
            doc = db.execute("SELECT body FROM profile_messages").fetchone()[0]
            db.execute("UPDATE profile_messages SET body=?", (doc[:-1] + ',"member":"other"}',))

    change(other, fill)
    result = inspect(source, other)
    assert not result["witness"]["review_hints"]


@pytest.mark.parametrize("ext", ["-wal", "-shm", "-journal", "-wal2"])
def test_ignore_no_sidecar_even_if_empty(tmp_path, monkeypatch, ext):
    source, other = files(tmp_path)
    other.with_name(other.name + ext).touch()
    monkeypatch.setattr(sqlite3, "connect", Mock(side_effect=AssertionError("unexpected connection")))
    with pytest.raises(ValueError):
        lineage.reconcile(source, other)


def test_exclude_active_store_and_require_all_controls(tmp_path):
    source, other = files(tmp_path)
    active = tmp_path / "learning.sqlite3"
    active.write_bytes(other.read_bytes())
    with pytest.raises(ValueError):
        lineage.reconcile(source, active)
    with pytest.raises(ValueError):
        lineage.reconcile(source, source)
    change(other, lambda db: db.execute("DROP TABLE withdrawn_review_sources"))
    with pytest.raises(ValueError):
        lineage.reconcile(source, other)


def test_historical_name_and_late_change(tmp_path, monkeypatch):
    source, other = files(tmp_path)
    old = tmp_path / "astrbot_plugin_dynamics_learning" / "learning.sqlite3"
    old.parent.mkdir()
    old.write_bytes(other.read_bytes())
    assert inspect(source, old)["witness"]["no_message_match"] == 1
    stamp = lineage._witness_stamp(old)
    monkeypatch.setattr(lineage, "_witness_stamp", Mock(side_effect=[stamp, (*stamp[:-1], 0)]))
    with pytest.raises(ValueError, match="changed"):
        lineage.reconcile(source, old)


@pytest.mark.parametrize("context", [
    {"message_ids": ["different"]}, {"message_ids": [MID, "other"]},
    {"character_scope": {"persona_id": "conflict"}}, {"character_scope": None},
])
def test_observed_metadata_cannot_be_overridden(tmp_path, context):
    source, other = files(tmp_path, meta=json.dumps({"context": context}))
    change(other, row)
    assert inspect(source, other)["witness"]["review_hints"] == 0
