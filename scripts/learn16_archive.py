"""Full SQLite backup and restore drill, exclusively on built-in synthetic data.

There is no input path, live database, consent writer, seal or import operation.
The consent ledger is a test fixture, not an assumption about old installations.
All outcomes, including explicit sample grants, stay quarantined.
"""
from __future__ import annotations

from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
import sqlite3

if __package__:
    from . import learn13_archive as legacy
else:
    import learn13_archive as legacy


def _build(db):
    db.executescript("""
        PRAGMA foreign_keys=ON;
        PRAGMA application_id=1278293570;
        PRAGMA user_version=16;
        CREATE TABLE evidence(id INTEGER PRIMARY KEY, umo TEXT NOT NULL, persona_id TEXT,
            sender_id TEXT, message_id TEXT, hidden INTEGER, body TEXT);
        CREATE UNIQUE INDEX source_identity ON evidence(umo,persona_id,sender_id,message_id);
        CREATE TABLE memories(id INTEGER PRIMARY KEY, umo TEXT, persona_id TEXT, status TEXT,
            evidence_ids_json TEXT, superseded_by INTEGER REFERENCES memories(id), embedding BLOB);
        CREATE TABLE learning_traits(id INTEGER PRIMARY KEY, umo TEXT, persona_id TEXT,
            member_id TEXT, revision INTEGER, status TEXT, evidence_ids_json TEXT);
        CREATE TABLE learning_trait_revisions(id INTEGER PRIMARY KEY,
            trait_id INTEGER REFERENCES learning_traits(id), revision INTEGER, evidence_ids_json TEXT,
            value_json TEXT, UNIQUE(trait_id,revision));
        CREATE TABLE review_queue(id INTEGER PRIMARY KEY, umo TEXT, persona_id TEXT,
            status TEXT, evidence_ids_json TEXT, before_json TEXT);
        CREATE TABLE privacy_hides(umo TEXT,target_type TEXT,target_id TEXT);
        CREATE TABLE privacy_meta(umo TEXT PRIMARY KEY,revision INTEGER) WITHOUT ROWID;
        CREATE TABLE member_privacy_mutes(scope TEXT,member TEXT,muted INTEGER);
        CREATE TABLE withdrawn_review_sources(scope TEXT,member TEXT,message_id TEXT);
        CREATE TABLE memory_settings(key TEXT PRIMARY KEY,value_json TEXT);
        CREATE TABLE sample_consent(evidence_id INTEGER REFERENCES evidence(id), umo TEXT,
            persona_id TEXT,sender_id TEXT,message_id TEXT,revision INTEGER,decision TEXT);
        CREATE TABLE review_log(seq INTEGER PRIMARY KEY AUTOINCREMENT, review_id INTEGER, state TEXT);
        CREATE TRIGGER review_history AFTER INSERT ON review_queue BEGIN
            INSERT INTO review_log(review_id,state) VALUES(new.id,new.status);
        END;
        CREATE VIEW restricted AS SELECT id FROM evidence WHERE hidden=1;
        INSERT INTO privacy_meta VALUES('p:GroupMessage:42',4);
        INSERT INTO privacy_hides VALUES('p:GroupMessage:42','member','15');
        INSERT INTO member_privacy_mutes VALUES('p:GroupMessage:42','13',1);
        INSERT INTO withdrawn_review_sources VALUES('p:GroupMessage:42','11','901');
        INSERT INTO memory_settings VALUES('fixture','{"isolated":true}');
        INSERT INTO memories VALUES(2,'p:GroupMessage:42','A','expired','[2]',NULL,X'00FF10'),
            (1,'p:GroupMessage:42','A','superseded','[1]',2,NULL);
        INSERT INTO learning_traits VALUES(5,'p:GroupMessage:42','A','11',2,'revoked','[1]');
        INSERT INTO learning_trait_revisions VALUES(6,5,1,'[1]','{}'),(7,5,2,'[2]','{}');
        INSERT INTO review_queue VALUES(1,'p:GroupMessage:42','A','rolled_back','[1]','{"old":1}');
    """)
    data = [
        ("p", "A", "11", "901", 0), ("q", "A", "11", "901", 0),
        ("p", "A", "12", "902", 1), ("p", "A", "13", "903", 0),
        ("p", "A", "14", "904", 0), ("p", "A", "15", "905", 0),
        ("p", "A", "16", "906", 0), ("p", "A", "17", "907", 0),
        ("p", "B", "11", "908", 0), ("p", "", "19", "909", 0),
    ]
    with db:
        db.executemany("INSERT INTO evidence VALUES(?,?,?,?,?,?,?)", [
            (i, platform + ":GroupMessage:42", role, uid, mid, hidden, f"synthetic token{i}")
            for i, (platform, role, uid, mid, hidden) in enumerate(data, 1)])
        db.execute("""INSERT INTO sample_consent SELECT id,umo,persona_id,sender_id,message_id,1,'grant'
                      FROM evidence WHERE id!=5""")
        db.execute("""INSERT INTO sample_consent SELECT id,umo,persona_id,sender_id,message_id,2,'revoke'
                      FROM evidence WHERE id=7""")
        db.execute("INSERT INTO sample_consent SELECT * FROM sample_consent WHERE evidence_id=8")
        db.execute("UPDATE sample_consent SET persona_id='A' WHERE evidence_id=9")
        if db.execute("SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone()[0]:
            db.execute("CREATE VIRTUAL TABLE memory_fts USING fts5(body)")
            db.execute("INSERT INTO memory_fts(rowid,body) SELECT id,body FROM evidence")


def _decisions(db):
    """Reject incomplete, ambiguous or mismatched grants. Restrictions always win."""
    decisions = {}
    for key, scope, role, member, mid, hidden in db.execute(
            "SELECT id,umo,persona_id,sender_id,message_id,hidden FROM evidence ORDER BY id"):
        identity = (scope, role, member, mid)
        grants = list(db.execute("""SELECT umo,persona_id,sender_id,message_id,revision,decision
                                    FROM sample_consent WHERE evidence_id=? ORDER BY revision""", (key,)))
        if not all(isinstance(v, str) and v and v.strip() == v and v not in
                   ("unknown", "0", "all", "__none__", "[%None]") for v in identity):
            reason = "incomplete_identity"
        elif db.execute("SELECT 1 FROM withdrawn_review_sources WHERE scope=? AND member=? AND message_id=?",
                        (scope, member, mid)).fetchone():
            reason = "withdrawn"
        elif hidden != 0 or db.execute("""SELECT 1 FROM privacy_hides WHERE umo=? AND
                ((target_type='member' AND target_id=?) OR (target_type='message' AND target_id=?))""",
                                        (scope, member, mid)).fetchone():
            reason = "hidden"
        elif db.execute("SELECT 1 FROM member_privacy_mutes WHERE scope=? AND member=? AND muted IS NOT 0",
                        (scope, member)).fetchone():
            reason = "muted"
        elif not grants:
            reason = "no_grant"
        elif any(g[:4] != identity for g in grants):
            reason = "identity_mismatch"
        elif any(type(g[4]) is not int or g[4] != i or g[5] not in {"grant", "revoke"}
                 for i, g in enumerate(grants, 1)):
            reason = "ambiguous_consent"
        elif any(g[5] == "revoke" for g in grants):
            reason = "revoked"
        else:
            reason = "sample_grant_only"
        decisions[str(key)] = reason
    return decisions


def _inspect(db):
    if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)] or db.execute(
            "PRAGMA foreign_key_check").fetchone():
        raise ValueError("database integrity mismatch")
    schema = db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name").fetchall()
    tables = {}
    for kind, name, _, _ in schema:
        if kind != "table":
            continue
        quoted = name.replace('"', '""')
        cursor = db.execute(f'SELECT * FROM "{quoted}"')
        keys = [col[0] for col in cursor.description]
        rows = sorted(legacy.encode([legacy.cell(cell) for cell in row]) for row in cursor)
        tables[name] = (len(rows), sha256(legacy.encode(keys) + b"\n" + b"\n".join(rows)).hexdigest())
    if "memory_fts" in tables:
        if db.execute("SELECT rowid FROM memory_fts WHERE memory_fts MATCH 'token2'").fetchall() != [(2,)]:
            raise ValueError("FTS query mismatch")
    if db.execute("SELECT id FROM restricted").fetchall() != [(3,)]:
        raise ValueError("view mismatch")
    return dict(schema=sha256(legacy.encode(schema)).hexdigest(), tables=tables,
                application_id=db.execute("PRAGMA application_id").fetchone()[0],
                user_version=db.execute("PRAGMA user_version").fetchone()[0], decisions=_decisions(db))


def _restore(image, checksum, expected):
    if type(image) is not bytes or sha256(image).hexdigest() != checksum:
        raise ValueError("backup digest mismatch")
    with closing(sqlite3.connect(":memory:")) as restored:
        restored.deserialize(image)
        restored.execute("PRAGMA foreign_keys=ON")
        if _inspect(restored) != expected:
            raise ValueError("restore mismatch")
        # Check actual constraints and trigger behavior without keeping changes.
        restored.execute("BEGIN")
        try:
            restored.execute("INSERT INTO review_queue(id,status) VALUES(2,'synthetic')")
            if restored.execute("SELECT state FROM review_log WHERE review_id=2").fetchall() != [("synthetic",)]:
                raise ValueError("trigger mismatch")
            try:
                restored.execute("INSERT INTO learning_trait_revisions(id,trait_id) VALUES(8,999)")
            except sqlite3.IntegrityError:
                pass
            else:
                raise ValueError("foreign key not enforced")
        finally:
            restored.rollback()
        if _inspect(restored) != expected:
            raise ValueError("restore rollback mismatch")


def rehearse():
    with closing(sqlite3.connect(":memory:")) as source:
        _build(source)
        source.execute("PRAGMA query_only=ON")
        original = source.serialize()
        expected = _inspect(source)
        with closing(sqlite3.connect(":memory:")) as backup:
            source.backup(backup)
            image = backup.serialize()
        checksum = sha256(image).hexdigest()
        for _ in range(2):
            _restore(image, checksum, expected)
        if original != source.serialize() or _inspect(source) != expected:
            raise ValueError("source changed")
    pending = ["production_inventory_and_restore", "real_consent_and_revocations",
               "external_jobs_and_dynamic_dependencies", "sealing_not_authorized"]
    fts = "memory_fts" in expected["tables"]
    if not fts:
        pending.append("fts5_unavailable")
    return dict(synthetic_only=True, seal_allowed=False, import_allowed=False, quarantined=True,
                source_unchanged=True, backup_sha256=checksum, schema_sha256=expected["schema"],
                restores_verified=2, rollback_verified=True, fts5_verified=fts,
                table_counts={k: v[0] for k, v in expected["tables"].items()},
                evidence_decisions=expected["decisions"], totals=dict(Counter(expected["decisions"].values())),
                unresolved=pending)


if __name__ == "__main__":
    print(json.dumps(rehearse(), sort_keys=True))
