"""Only artificial data created in the offline QA temp directory."""
from contextlib import closing
import json
import sqlite3

import pytest

from astrbot_plugin_sovereign.scripts.learn13_archive import rehearse


def sample(tmp_path):
    path = tmp_path / "learn13-sample.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE evidence(id,umo,persona_id,sender_id,message_id,hidden);
            INSERT INTO evidence VALUES(1,'p:GroupMessage:42','A','11','1',0),
                (2,'p:GroupMessage:42','A','11','2',1),(3,'q:GroupMessage:42','A','11','1',0);
            CREATE TABLE memories(id,umo,persona_id,status,evidence_ids_json,superseded_by,embedding);
            INSERT INTO memories VALUES(7,'p:GroupMessage:42','A','expired','[2]',8,X'00FF');
            CREATE TABLE learning_traits(id,umo,persona_id,member_id,revision,status,evidence_ids_json);
            INSERT INTO learning_traits VALUES(5,'p:GroupMessage:42','A','11',2,'revoked','[3]');
            CREATE TABLE learning_trait_revisions(id,trait_id,revision,evidence_ids_json,value_json);
            INSERT INTO learning_trait_revisions VALUES(6,5,1,'[1]','{}'),(7,5,2,'invalid','{}');
            CREATE TABLE review_queue(id,umo,persona_id,status,evidence_ids_json,before_json);
            INSERT INTO review_queue VALUES(1,'p:GroupMessage:42','','rolled_back','[999]','{"old":1}');
            CREATE TABLE privacy_hides(umo,target_type,target_id);
            INSERT INTO privacy_hides VALUES('p:GroupMessage:42','member','11');
            CREATE TABLE withdrawn_review_sources(scope,member,message_id);
            INSERT INTO withdrawn_review_sources VALUES('p:GroupMessage:42','11','2');
            CREATE TABLE member_privacy_mutes(scope,member,muted);
            INSERT INTO member_privacy_mutes VALUES('p:GroupMessage:42','11',1);
            CREATE TABLE memory_settings(key,value_json);
            INSERT INTO memory_settings VALUES('ignore','excluded');
        """)
    return path


def test_readonly_export_reconcile_undo_and_replay(tmp_path):
    path = sample(tmp_path)
    original = path.read_bytes()
    out = rehearse(path, tmp_path)
    snapshot = out.read_bytes()
    assert rehearse(path, tmp_path) == out and out.read_bytes() == snapshot
    data = json.loads(snapshot)
    assert data["quarantined"] and not data["import_allowed"]
    tables = data["tables"]
    assert "memory_settings" not in tables and b"excluded" not in snapshot
    assert sum(row["count"] for row in data["inventory"]) == sum(map(len, tables.values())) == 11
    assert tables["memories"][0]["embedding"] == {"base64": "AP8="}
    assert tables["memories"][0]["superseded_by"] == 8
    assert tables["memories"][0]["status"] == "expired"
    assert tables["review_queue"][0]["status"] == "rolled_back"
    assert tables["learning_traits"][0]["status"] == "revoked"
    assert tables["member_privacy_mutes"][0]["muted"] == 1
    assert tables["withdrawn_review_sources"][0]["message_id"] == "2"
    assert tables["privacy_hides"][0]["target_id"] == "11"
    assert any(row["table"] == "learning_traits" and row["reason"] == "source_unverified"
               for row in data["inventory"])
    assert all(row["member"] == "11" and row["persona"] == "A"
               for row in data["inventory"] if row["table"] == "learning_trait_revisions")
    rehearse(path, tmp_path, undo=True)
    rehearse(path, tmp_path, undo=True)
    assert not out.exists() and path.read_bytes() == original
    assert rehearse(path, tmp_path).read_bytes() == snapshot and path.read_bytes() == original


def test_refuse_tamper_and_live_sidecars(tmp_path):
    path = sample(tmp_path)
    out = rehearse(path, tmp_path)
    out.write_bytes(b"modified")
    for undo in (True, False):
        with pytest.raises(ValueError, match="archive differs"):
            rehearse(path, tmp_path, undo=undo)
    assert out.read_bytes() == b"modified"
    path.with_name(path.name + "-wal").touch()
    with pytest.raises(ValueError, match="standalone"):
        rehearse(path, tmp_path)
