"""Synthetic rows in the retired unified DDL. No old service is imported."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3

import pytest

from astrbot_plugin_sovereign.scripts import learn17_archive as audit


# SCHEMA_STATEMENTS from phase3/joint/.../learning/store/schema.py and audit4/retired
# SHA256 ae16018f977ba4e26bd8ea5ab6364184234a48eba632842c1b13e5cb95d36043
# Keep this fixture portable when only the plugin is packaged.
DDL = """
CREATE TABLE IF NOT EXISTS evidence (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        umo TEXT NOT NULL,
        group_id TEXT NOT NULL DEFAULT '',
        persona_id TEXT NOT NULL DEFAULT '',
        sender_id TEXT NOT NULL,
        sender_name TEXT NOT NULL DEFAULT '',
        role TEXT NOT NULL DEFAULT 'user',
        text TEXT NOT NULL,
        message_id TEXT NOT NULL DEFAULT '',
        timestamp REAL NOT NULL,
        extracted INTEGER NOT NULL DEFAULT 0,
        hidden INTEGER NOT NULL DEFAULT 0,
        metadata_json TEXT NOT NULL DEFAULT '{}'
    );
CREATE INDEX IF NOT EXISTS idx_evidence_umo_ts ON evidence(umo, timestamp DESC, id DESC);
CREATE INDEX IF NOT EXISTS idx_evidence_umo_pending ON evidence(umo, extracted, hidden, id);
CREATE INDEX IF NOT EXISTS idx_evidence_umo_sender ON evidence(umo, sender_id, hidden);
CREATE VIRTUAL TABLE IF NOT EXISTS evidence_fts
    USING fts5(content, evidence_id UNINDEXED, tokenize='unicode61');
CREATE TABLE IF NOT EXISTS memories (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        umo TEXT NOT NULL,
        persona_id TEXT NOT NULL DEFAULT '',
        atom_type TEXT NOT NULL DEFAULT 'factual',
        content TEXT NOT NULL,
        entities_json TEXT NOT NULL DEFAULT '[]',
        evidence_ids_json TEXT NOT NULL DEFAULT '[]',
        importance REAL NOT NULL DEFAULT 0.5,
        confidence REAL NOT NULL DEFAULT 0.7,
        decay_type TEXT NOT NULL DEFAULT 'exponential',
        ttl_days REAL NOT NULL DEFAULT 60.0,
        reinforcement_count INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'active',
        superseded_by INTEGER,
        embedding BLOB,
        created_at REAL NOT NULL,
        last_accessed_at REAL NOT NULL,
        metadata_json TEXT NOT NULL DEFAULT '{}'
    );
CREATE INDEX IF NOT EXISTS idx_memories_umo_status ON memories(umo, status, last_accessed_at DESC);
CREATE INDEX IF NOT EXISTS idx_memories_umo_persona ON memories(umo, persona_id, status);
CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts
    USING fts5(content, memory_id UNINDEXED, tokenize='unicode61');
CREATE TABLE IF NOT EXISTS review_queue (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        umo TEXT NOT NULL,
        persona_id TEXT NOT NULL DEFAULT '',
        domain TEXT NOT NULL,
        kind TEXT NOT NULL,
        target_id TEXT NOT NULL DEFAULT '',
        title TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        before_json TEXT NOT NULL DEFAULT '{}',
        evidence_ids_json TEXT NOT NULL DEFAULT '[]',
        reason TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        actor TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL
    );
CREATE INDEX IF NOT EXISTS idx_review_queue_umo_status ON review_queue(umo, status, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_review_queue_domain ON review_queue(domain, status);
CREATE TABLE IF NOT EXISTS learning_traits (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        umo TEXT NOT NULL,
        persona_id TEXT NOT NULL DEFAULT '',
        member_id TEXT NOT NULL DEFAULT '',
        category TEXT NOT NULL,
        trait_key TEXT NOT NULL,
        value_json TEXT NOT NULL,
        evidence_ids_json TEXT NOT NULL DEFAULT '[]',
        revision INTEGER NOT NULL DEFAULT 1,
        status TEXT NOT NULL DEFAULT 'active',
        updated_at REAL NOT NULL,
        UNIQUE(umo, persona_id, member_id, category, trait_key)
    );
CREATE INDEX IF NOT EXISTS idx_traits_umo_status ON learning_traits(umo, persona_id, status);
CREATE TABLE IF NOT EXISTS learning_trait_revisions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        trait_id INTEGER NOT NULL,
        revision INTEGER NOT NULL,
        value_json TEXT NOT NULL,
        evidence_ids_json TEXT NOT NULL DEFAULT '[]',
        reason TEXT NOT NULL DEFAULT '',
        actor TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        FOREIGN KEY(trait_id) REFERENCES learning_traits(id) ON DELETE CASCADE
    );
CREATE INDEX IF NOT EXISTS idx_trait_rev_trait ON learning_trait_revisions(trait_id, revision DESC);
CREATE TABLE IF NOT EXISTS chronicle_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        umo TEXT NOT NULL,
        kind TEXT NOT NULL,
        title TEXT NOT NULL,
        detail TEXT NOT NULL,
        importance INTEGER NOT NULL DEFAULT 1,
        positive INTEGER NOT NULL DEFAULT 1,
        risk INTEGER NOT NULL DEFAULT 0,
        corroborated INTEGER NOT NULL DEFAULT 0,
        participants_json TEXT NOT NULL DEFAULT '[]',
        evidence_ids_json TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'admitted',
        event_at REAL NOT NULL,
        created_at REAL NOT NULL
    );
CREATE INDEX IF NOT EXISTS idx_chronicle_events_umo ON chronicle_events(umo, status, event_at DESC);
CREATE TABLE IF NOT EXISTS chronicle_culture (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        umo TEXT NOT NULL,
        name TEXT NOT NULL,
        kind TEXT NOT NULL,
        meaning TEXT NOT NULL,
        usage TEXT NOT NULL DEFAULT '',
        aliases_json TEXT NOT NULL DEFAULT '[]',
        origin_json TEXT,
        timeline_json TEXT NOT NULL DEFAULT '[]',
        subjects_json TEXT NOT NULL DEFAULT '[]',
        evidence_ids_json TEXT NOT NULL DEFAULT '[]',
        independent_count INTEGER NOT NULL DEFAULT 0,
        risk INTEGER NOT NULL DEFAULT 0,
        status TEXT NOT NULL DEFAULT 'pending',
        updated_at REAL NOT NULL,
        UNIQUE(umo, name)
    );
CREATE INDEX IF NOT EXISTS idx_chronicle_culture_umo ON chronicle_culture(umo, status);
CREATE TABLE IF NOT EXISTS chronicle_volumes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        umo TEXT NOT NULL,
        volume_no INTEGER NOT NULL,
        title TEXT NOT NULL,
        period_start REAL NOT NULL,
        period_end REAL NOT NULL,
        style TEXT NOT NULL DEFAULT 'official',
        content TEXT NOT NULL,
        event_ids_json TEXT NOT NULL DEFAULT '[]',
        privacy_revision INTEGER NOT NULL DEFAULT 0,
        created_at REAL NOT NULL
    );
CREATE INDEX IF NOT EXISTS idx_chronicle_volumes_umo ON chronicle_volumes(umo, volume_no DESC);
CREATE TABLE IF NOT EXISTS chronicle_biographies (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        umo TEXT NOT NULL,
        member_id TEXT NOT NULL,
        member_name TEXT NOT NULL DEFAULT '',
        tier TEXT NOT NULL DEFAULT '小记',
        points INTEGER NOT NULL DEFAULT 0,
        event_count INTEGER NOT NULL DEFAULT 0,
        span_days REAL NOT NULL DEFAULT 0.0,
        style TEXT NOT NULL DEFAULT 'official',
        content TEXT NOT NULL,
        privacy_revision INTEGER NOT NULL DEFAULT 0,
        updated_at REAL NOT NULL,
        UNIQUE(umo, member_id, style)
    );
CREATE TABLE IF NOT EXISTS privacy_hides (
        umo TEXT NOT NULL,
        target_type TEXT NOT NULL,
        target_id TEXT NOT NULL,
        actor TEXT NOT NULL DEFAULT '',
        note TEXT NOT NULL DEFAULT '',
        created_at REAL NOT NULL,
        PRIMARY KEY(umo, target_type, target_id)
    );
CREATE TABLE IF NOT EXISTS privacy_meta (
        umo TEXT PRIMARY KEY,
        revision INTEGER NOT NULL DEFAULT 0,
        updated_at REAL NOT NULL
    );
CREATE TABLE IF NOT EXISTS memory_settings (
        key TEXT PRIMARY KEY,
        value_json TEXT NOT NULL,
        updated_at REAL NOT NULL
    );
CREATE TABLE IF NOT EXISTS social_relations (
        umo TEXT NOT NULL,
        member_a TEXT NOT NULL,
        member_b TEXT NOT NULL,
        score REAL NOT NULL DEFAULT 0.0,
        hits INTEGER NOT NULL DEFAULT 0,
        friendly_score REAL NOT NULL DEFAULT 0.0,
        hostile_score REAL NOT NULL DEFAULT 0.0,
        directed_hits INTEGER NOT NULL DEFAULT 0,
        reply_hits INTEGER NOT NULL DEFAULT 0,
        at_hits INTEGER NOT NULL DEFAULT 0,
        active_days INTEGER NOT NULL DEFAULT 0,
        reasons TEXT NOT NULL DEFAULT '',
        last_ts REAL NOT NULL DEFAULT 0.0,
        PRIMARY KEY(umo, member_a, member_b)
    );
CREATE INDEX IF NOT EXISTS idx_social_relations_umo_score ON social_relations(umo, score DESC);
CREATE TABLE IF NOT EXISTS social_members (
        umo TEXT NOT NULL,
        member_id TEXT NOT NULL,
        member_name TEXT NOT NULL DEFAULT '',
        message_count INTEGER NOT NULL DEFAULT 0,
        last_seen REAL NOT NULL DEFAULT 0.0,
        PRIMARY KEY(umo, member_id)
    );
CREATE INDEX IF NOT EXISTS idx_social_members_umo_msgs ON social_members(umo, message_count DESC);
"""

NOW = 200000
SCOPE = "sample-platform:GroupMessage:42"
ROLE = "sample-persona"
MEMBER = "sample-member"


def _sha(data):
    return sha256(data).hexdigest()


def _trait(db, key, source, versions=1):
    scope, persona, member = db.execute(
        "SELECT umo,persona_id,sender_id FROM evidence WHERE id=?", (source,)).fetchone()
    before = {}
    for rev in range(1, versions + 1):
        stamp = 180000.0 + rev * 10
        payload = dict(category="preference", member_id=member, trait_key=f"private-key-{key}",
                       value={"choice": f"private-value-{rev}"}, evidence_ids=[source])
        value = json.dumps(payload["value"])
        refs = json.dumps([source])
        db.execute("""INSERT INTO learning_trait_revisions(trait_id,revision,value_json,evidence_ids_json,
                      actor,created_at) VALUES(?,?,?,?,'reviewer',?)""", (key, rev, value, refs, stamp))
        db.execute("""INSERT INTO review_queue(umo,persona_id,domain,kind,target_id,title,payload_json,
                      before_json,evidence_ids_json,status,actor,created_at,updated_at)
                      VALUES(?,?,'learning','learning_trait',?,'private-title',?,?,?,'approved','reviewer',?,?)""",
                   (scope, persona, str(key), json.dumps(payload), json.dumps(before), refs, stamp-3, stamp+1))
        before = dict(payload, id=key, umo=scope, persona_id=persona, revision=rev, status="active", updated_at=stamp)
    db.execute("""INSERT INTO learning_traits(id,umo,persona_id,member_id,category,trait_key,value_json,
                  evidence_ids_json,revision,updated_at) VALUES(?,?,?,?,'preference',?,?,?,?,?)""",
               (key, scope, persona, member, payload["trait_key"], value, refs, rev, stamp))


def _sample(change=""):
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(DDL)
        db.execute("PRAGMA user_version=3")
        events = []
        for i in range(1, 13):
            scope = "other-platform:GroupMessage:42" if i == 2 else SCOPE
            persona = "other-persona" if i == 3 else ROLE
            member = {4: "other-member", 8: "muted-member"}.get(i, MEMBER)
            mid = f"private-msg-{1 if i == 2 else i}"
            db.execute("""INSERT INTO evidence(id,umo,persona_id,sender_id,message_id,text,timestamp,hidden)
                          VALUES(?,?,?,?,?,?,100000,?)""", (i, scope, persona, member, mid, f"private-text-{i}", i == 6))
            db.execute("""INSERT INTO memories(id,umo,persona_id,content,evidence_ids_json,created_at,
                          last_accessed_at,embedding) VALUES(?,?,?,?,?,150000,190000,X'0123FF')""",
                       (i, scope, persona, f"private-body-{i}", json.dumps([i])))
            if i != 10:
                events.append(dict(evidence_id=i, umo=scope, persona_id=persona, sender_id=member,
                                   message_id=mid, revision=1, decision="grant", expires=NOW if i == 7 else NOW+1,
                                   purposes=["history", "preference"]))
            if i == 11:
                events.append(dict(events[-1], revision=2, decision="revoke"))
                events.append(dict(events[-1], revision=3, decision="grant"))
        for k in range(1, 9):
            _trait(db, k, k, 2 if k == 1 else 1)
        db.execute("INSERT INTO privacy_hides(umo,target_type,target_id,created_at) VALUES(?, 'message',?,1)",
                   (SCOPE, "private-msg-9"))
        db.execute("INSERT INTO privacy_meta VALUES(?,1,2)", (SCOPE,))
        db.executescript("""
            INSERT INTO evidence_fts(content,evidence_id) SELECT text,id FROM evidence;
            INSERT INTO memories_fts(content,memory_id) SELECT content,id FROM memories;
            INSERT INTO memory_settings VALUES('private-setting','{}',1);
            UPDATE memories SET superseded_by=12 WHERE id=12;
            INSERT INTO memories(umo,persona_id,content,evidence_ids_json,status,superseded_by,
                                 created_at,last_accessed_at,ttl_days)
              SELECT umo,persona_id,'expired','[1]','expired',NULL,150000,190000,60 FROM memories WHERE id=1
              UNION ALL SELECT umo,persona_id,'old','[1]','superseded',1,140000,190000,60 FROM memories WHERE id=1
              UNION ALL SELECT umo,persona_id,'mixed','[1,4]','active',NULL,150000,190000,60 FROM memories WHERE id=1
              UNION ALL SELECT umo,persona_id,'ttl','[1]','active',NULL,113600,190000,1 FROM memories WHERE id=1;
            UPDATE review_queue SET status='rolled_back' WHERE target_id='2';
            INSERT INTO learning_trait_revisions(trait_id,revision,value_json,evidence_ids_json,actor,created_at)
              SELECT trait_id,revision,value_json,evidence_ids_json,actor,created_at
              FROM learning_trait_revisions WHERE trait_id=3;
            DELETE FROM review_queue WHERE target_id='4';
        """)
        db.executescript(change)
        db.commit()
        image = db.serialize()
    doc = dict(sample_sha256=_sha(image), as_of=NOW, complete=True, decisions=events,
               withdrawn=[[SCOPE, MEMBER, "private-msg-5"]], muted=[[SCOPE, "muted-member"]])
    return image, doc


def _run(image, doc=None, **kwargs):
    raw = json.dumps(doc).encode() if doc is not None else None
    params = dict(expected_sha256=_sha(image), as_of=NOW, anonymized=True,
                  controls=raw, controls_sha256=_sha(raw) if raw else None)
    return audit.rehearse(image, **(params | kwargs))


def test_full_ddl_rehearsal(monkeypatch):
    image, doc = _sample()
    original = sqlite3.connect

    def memory_only(path, *args, **kwargs):
        assert path == ":memory:"
        return original(path, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", memory_only)
    preview = _run(image, doc)
    assert not preview["accepted"] and not preview["rollback_verified"]
    assert preview["planned"] == {"history": 4, "preference": 1}
    report = _run(image, doc, confirm_plan=preview["plan_sha256"])
    assert report == _run(image, doc, confirm_plan=preview["plan_sha256"])
    assert report["accepted"] and report["reconciled"] and report["source_unchanged"]
    assert report["quarantined"] and not report["seal_allowed"] and not report["import_allowed"]
    assert report["rollback_verified"] and report["replay_verified"] and not report["stage_retained"]
    assert report["inserted"] == report["removed"] == 5
    assert report["repeat_inserted"] == report["repeat_removed"] == 0
    assert report["counts"] == dict(evidence=12, memories=16, learning_traits=8,
                                    learning_trait_revisions=10, review_queue=8, privacy_hides=1, privacy_meta=1)
    for name, count in report["counts"].items():
        assert sum(group["counts"].get(name, 0) for group in report["groups"]) == count
        assert sum(report["decisions"][name].values()) == count
    assert report["decisions"]["memories"] == dict(history=4, withdrawn=1, muted=1, hidden=2, grant_expired=1,
                                                    no_grant=1, revoked=1, version_conflict=1, expired=2,
                                                    superseded=1, ambiguous_sources=1)
    assert all(secret not in str(report) for secret in (SCOPE, MEMBER, ROLE, "private-", "reviewer"))
    eligible = [g for g in report["groups"] if g["decisions"].get("memories", {}).get("history")]
    assert len(eligible) == 4 and len({g["scope"] for g in eligible}) == 2
    assert len({g["persona"] for g in eligible}) == 3 and len({g["member"] for g in eligible}) == 4
    print("LEARN17_ARCHIVE", json.dumps({k: v for k, v in report.items() if k not in (
        "groups", "sample_sha256", "plan_sha256", "controls_sha256", "manifest_sha256")},
        sort_keys=True), "GROUPS", len(report["groups"]))


def test_no_grant_no_write(monkeypatch):
    image, doc = _sample()
    monkeypatch.setattr(audit, "_Stage", lambda: pytest.fail("preview created a stage"))
    result = _run(image)
    assert not any(result["planned"].values())
    with pytest.raises(ValueError, match="empty"):
        _run(image, confirm_plan=result["plan_sha256"])
    original = _run(image, doc)
    doc["withdrawn"].append([SCOPE, MEMBER, "private-msg-1"])
    with pytest.raises(ValueError, match="unconfirmed"):
        _run(image, doc, confirm_plan=original["plan_sha256"])
    assert _run(image, doc)["planned"] == {"history": 3, "preference": 0}


@pytest.mark.parametrize("change", [
    "UPDATE review_queue SET status='pending' WHERE target_id='1'",
    "UPDATE review_queue SET status='rolled_back' WHERE target_id='1' AND id=1",
    "UPDATE review_queue SET before_json='{}' WHERE id=2",
    "UPDATE review_queue SET payload_json='{}' WHERE id=2",
    "UPDATE review_queue SET actor='system' WHERE id=2",
    "UPDATE review_queue SET persona_id='elsewhere' WHERE id=2",
    "UPDATE review_queue SET evidence_ids_json='[true]' WHERE id=2",
    "UPDATE review_queue SET target_id='11' WHERE id=2",
    "UPDATE learning_traits SET revision=1 WHERE id=1",
    "UPDATE learning_traits SET value_json='{}' WHERE id=1",
    "UPDATE learning_traits SET member_id='someone' WHERE id=1",
    "UPDATE learning_traits SET status='revoked' WHERE id=1",
    "UPDATE learning_traits SET category='relationship' WHERE id=1",
    "UPDATE learning_trait_revisions SET reason='rollback to r1' WHERE id=2",
    "UPDATE learning_trait_revisions SET revision=2 WHERE id=1",
    "UPDATE learning_trait_revisions SET evidence_ids_json='[5]' WHERE id=1",
    "UPDATE learning_trait_revisions SET value_json='{\"k\":1,\"k\":2}' WHERE id=1",
    "DELETE FROM learning_trait_revisions WHERE id=1",
    "DELETE FROM review_queue WHERE target_id='1'",
])
def test_unreviewed_or_conflicting_preference_never_moves(change):
    assert _run(*_sample(change))["planned"] == {"history": 4, "preference": 0}


@pytest.mark.parametrize("change", [
    "UPDATE evidence SET role='assistant' WHERE id=1",
    "UPDATE evidence SET hidden=1 WHERE id=1",
    "UPDATE evidence SET persona_id='' WHERE id=1",
    "UPDATE evidence SET metadata_json='invalid' WHERE id=1",
    "UPDATE evidence SET message_id='private-msg-1' WHERE id=12",
    "UPDATE evidence SET timestamp=200001 WHERE id=1",
    "INSERT INTO privacy_hides(umo,target_type,target_id,created_at) SELECT umo,'evidence','1',1 FROM evidence WHERE id=1",
    """CREATE TABLE withdrawn_review_sources(scope,member,message_id);
       INSERT INTO withdrawn_review_sources SELECT umo,sender_id,message_id FROM evidence WHERE id=1""",
])
def test_source_veto_precedes_approval_on_both_routes(change):
    assert _run(*_sample(change))["planned"] == {"history": 3, "preference": 0}


def test_scoped_mute_does_not_cross_platform_or_member():
    image, doc = _sample("""CREATE TABLE member_privacy_mutes(scope,member,muted);
        INSERT INTO member_privacy_mutes SELECT umo,sender_id,1 FROM evidence WHERE id=1""")
    assert _run(image, doc)["planned"] == {"history": 2, "preference": 0}


@pytest.mark.parametrize("edit", [
    {"decision": "revoke"}, {"revision": 2}, {"sender_id": "other"}, {"persona_id": "other"},
    {"message_id": "other"}, {"umo": "other"}, {"expires": NOW}, {"purposes": []},
])
def test_consent_restrictions(edit):
    image, doc = _sample()
    doc["decisions"][0].update(edit)
    assert _run(image, doc)["planned"] == {"history": 3, "preference": 0}


def test_grants_are_purpose_specific_and_duplicates_fail_closed():
    image, doc = _sample()
    grant = doc["decisions"][0]
    grant["purposes"] = ["preference"]
    assert _run(image, doc)["planned"] == {"history": 3, "preference": 1}
    grant["purposes"] = ["history"]
    assert _run(image, doc)["planned"] == {"history": 4, "preference": 0}
    doc["decisions"].append(grant)
    assert _run(image, doc)["planned"] == {"history": 3, "preference": 0}


@pytest.mark.parametrize("change", [
    "UPDATE memories SET evidence_ids_json='[1,5]' WHERE id=1",
    "UPDATE memories SET evidence_ids_json='[1,2]' WHERE id=1",
    "UPDATE memories SET evidence_ids_json='[1,3]' WHERE id=1",
    "UPDATE memories SET evidence_ids_json='[1,1]' WHERE id=1",
    "UPDATE memories SET evidence_ids_json='[1,999]' WHERE id=1",
    "UPDATE memories SET evidence_ids_json='[true]' WHERE id=1",
    "UPDATE memories SET evidence_ids_json='broken' WHERE id=1",
    "UPDATE memories SET ttl_days=0 WHERE id=1",
    "UPDATE memories SET status='hidden' WHERE id=1",
    "UPDATE memories SET superseded_by=14 WHERE id=1",
    "UPDATE memories SET last_accessed_at=200001 WHERE id=1",
    "UPDATE memories SET metadata_json='[]' WHERE id=1",
    "UPDATE memories SET status='active' WHERE id=14",
])
def test_history_rejects_mixed_broken_or_superseded_rows(change):
    assert _run(*_sample(change))["planned"] == {"history": 3, "preference": 1}


@pytest.mark.parametrize("edit", [
    {"as_of": NOW+1}, {"as_of": True}, {"complete": False}, {"sample_sha256": "stale"},
    {"muted": [["scope"]]}, {"withdrawn": [["*", "a", "b"]]}, {"decisions": [{}]},
])
def test_invalid_or_stale_controls_rejected(edit):
    image, doc = _sample()
    with pytest.raises(ValueError):
        _run(image, doc | edit)


@pytest.mark.parametrize("edit", [
    {"expected_sha256": "incorrect"}, {"controls_sha256": "incorrect"}, {"anonymized": False},
    {"as_of": 0}, {"as_of": True}, {"confirm_plan": "incorrect"},
])
def test_bad_pins_or_unconfirmed_plan_rejected(edit):
    with pytest.raises(ValueError):
        _run(*_sample(), **edit)


@pytest.mark.parametrize("edit", [
    "DROP TABLE privacy_hides",
    "DROP TABLE evidence; CREATE VIEW evidence AS SELECT * FROM memories",
    "ALTER TABLE memories ADD COLUMN withdrawn INTEGER",
    "UPDATE privacy_hides SET target_type='unrecognized'",
    "CREATE TABLE member_privacy_mutes(scope,member)",
])
def test_unknown_legacy_layout_fails_closed(edit):
    with pytest.raises(ValueError):
        _run(*_sample(edit))


def test_real_file_cli_preview_replay_and_sidecar_guard(tmp_path, monkeypatch, capsys):
    from io import BytesIO
    from types import SimpleNamespace

    image, doc = _sample()
    raw = json.dumps(doc).encode()
    path = tmp_path / "anonymized.db"
    path.write_bytes(image)
    stamp = path.stat().st_mtime_ns
    args = ["learn17_archive.py", "--anonymized-sample", str(path), "--expected-sha256", _sha(image),
            "--controls-sha256", _sha(raw), "--as-of", str(NOW)]

    def call(*extra):
        monkeypatch.setattr(audit.sys, "argv", [*args, *extra])
        monkeypatch.setattr(audit.sys, "stdin", SimpleNamespace(buffer=BytesIO(raw)))
        audit.main()
        return json.loads(capsys.readouterr().out)

    preview = call()
    assert preview == _run(image, doc)
    assert call("--confirm-plan", preview["plan_sha256"])["rollback_verified"]
    assert list(tmp_path.iterdir()) == [path]
    for suffix in ("-wal", "-journal", "-shm"):
        side = tmp_path / (path.name + suffix)
        side.touch()
        with pytest.raises(SystemExit):
            call()
        assert str(path) not in capsys.readouterr().err
        side.unlink()
    assert path.read_bytes() == image and path.stat().st_mtime_ns == stamp


def test_projected_content_and_exact_rollback_keep_prior_batch():
    image, doc = _sample()
    tables, _ = audit._read(image, _sha(image))
    raw = json.dumps(doc).encode()
    sources = audit._sources(tables, audit._controls(raw, _sha(raw), _sha(image), NOW), NOW)
    rows, _ = audit._plan(tables, sources, _sha(image), NOW)
    assert set(rows) == {("history", 1), ("history", 2), ("history", 3), ("history", 4), ("preference", 1)}
    history = json.loads(rows["history", 1])
    pref = json.loads(rows["preference", 1])
    assert history["content"] == "private-body-1" and history["evidence"][0]["text"] == "private-text-1"
    assert pref["value"] == {"choice": "private-value-2"} and pref["reviews"] == [1, 2]
    assert "text" not in pref["evidence"][0] and "content" not in pref and "value" not in history
    assert all(b"private-setting" not in body and b"private-value-1" not in body for body in rows.values())
    with closing(audit._Stage()) as stage:
        stage.change("prior", rows)
        before = stage.snapshot()
        assert stage.change("target", rows) == len(rows)
        assert stage.change("target", rows) == 0
        assert stage.change("target", rows, undo=True) == len(rows)
        assert stage.change("target", rows, undo=True) == 0
        assert stage.snapshot() == before


@pytest.mark.parametrize("edit", [
    "UPDATE history SET body=X'00'",
    "DELETE FROM preference",
    "INSERT INTO history VALUES('batch',99,X'00')",
    "DELETE FROM batches",
    "UPDATE batches SET manifest='different'",
])
def test_replay_and_undo_refuse_modified_stage(edit):
    rows = {("history", 1): b"one", ("preference", 2): b"two"}
    with closing(audit._Stage()) as stage:
        stage.change("batch", rows)
        with stage.db:
            stage.db.execute(edit)
        altered = stage.snapshot()
        for undo in (True, False):
            with pytest.raises(ValueError, match="drift"):
                stage.change("batch", rows, undo=undo)
            assert stage.snapshot() == altered


@pytest.mark.parametrize("undo", [False, True])
def test_second_destination_failure_rolls_back_first(undo):
    rows = {("history", 1): b"one", ("preference", 2): b"two"}
    with closing(audit._Stage()) as stage:
        if undo:
            stage.change("batch", rows)
        before = stage.snapshot()
        operation = "DELETE" if undo else "INSERT"
        stage.db.execute(f"""CREATE TRIGGER fail BEFORE {operation} ON preference
                             BEGIN SELECT RAISE(ABORT,'injected'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="injected"):
            stage.change("batch", rows, undo=undo)
        assert stage.snapshot() == before


def test_per_group_commit_receipts_include_mixed_and_unassigned():
    image, doc = _sample()
    preview = _run(image, doc)
    assert all("staged" not in g for g in preview["groups"])
    report = _run(image, doc, confirm_plan=preview["plan_sha256"])
    assert all(g["planned"] == g["staged"] == g["removed"] for g in report["groups"])
    assert any(g["member"] is None and "memories" in g["counts"] for g in report["groups"])
    assert sum(sum(g["staged"].values()) for g in report["groups"]) == report["inserted"]


def test_orphaned_rollback_receipt_vetoes_same_preference():
    image, doc = _sample("""INSERT INTO review_queue(umo,persona_id,domain,kind,target_id,title,payload_json,
        before_json,evidence_ids_json,status,actor,created_at,updated_at)
        SELECT umo,persona_id,domain,kind,'',title,payload_json,before_json,evidence_ids_json,
               'rolled_back',actor,created_at,updated_at FROM review_queue WHERE id=2""")
    assert _run(image, doc)["planned"] == {"history": 4, "preference": 0}


def test_cycle_disclosed_even_with_two_retired_rows():
    image, doc = _sample("""UPDATE memories SET status='superseded',superseded_by=14 WHERE id=13;
                            UPDATE memories SET superseded_by=13 WHERE id=14""")
    report = _run(image, doc)
    assert report["conflicting_memory_ids"] == 3
    assert report["planned"] == {"history": 4, "preference": 1}


@pytest.mark.parametrize("change", [
    "CREATE VIEW member_privacy_mutes AS SELECT umo AS scope,sender_id AS member,1 AS muted FROM evidence",
    "CREATE TABLE Withdrawn_Review_Sources(scope,member,message_id)",
    "UPDATE privacy_hides SET target_type='trait',target_id='01'",
])
def test_ambiguous_privacy_data_never_ignored(change):
    with pytest.raises(ValueError):
        _run(*_sample(change))


def test_empty_schema_can_be_inventoried_but_not_confirmed():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(DDL)
        image = db.serialize()
    preview = _run(image)
    assert preview["groups"] == [] and sum(preview["counts"].values()) == 0
    with pytest.raises(ValueError, match="empty"):
        _run(image, confirm_plan=preview["plan_sha256"])
