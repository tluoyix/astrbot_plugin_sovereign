"""Only the portable retired DDL and generated records, in isolated pytest tmp."""
from contextlib import closing
import json
import sqlite3

import pytest

from astrbot_plugin_sovereign.scripts import learn19_backup as check
from .test_learning17_archive import DDL, _sample


def fixture(tmp_path, sql="", *, wal=False, empty=False, name="learning.db", page_size=4096):
    path = tmp_path / name
    if not empty:
        path.write_bytes(_sample(sql)[0])
    if wal or empty:
        with closing(sqlite3.connect(path)) as db:
            if empty:
                db.execute(f"PRAGMA page_size={page_size}")
            if wal:
                assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
            if empty:
                db.executescript(DDL)
            db.commit()
    if wal:
        assert path.read_bytes()[18:20] == b"\x02\x02"
    return path


def public(result):
    assert all(type(v) in (int, bool) for v in result.values())
    assert all(result[k] is False for k in (
        "seal_allowed", "import_allowed", "binding_allowed", "disk_write_allowed",
        "permission_inferred", "absence_proven"))
    assert not any(token in json.dumps(result) for token in (
        "private", "sample", "GroupMessage", "reviewer", "CREATE", "learning.db", "sha256"))


def test_full(tmp_path):
    path = fixture(tmp_path, wal=True)
    other = fixture(tmp_path, name="copy.bak")
    result = check.verify(path, backup=other)
    public(result)
    assert result["verified"] and result["restores_verified"] == 3
    assert result["tables_verified"] == 27 and result["indexes"] == 22
    assert result["evidence_rows"] == 12 and result["fts_rows"] == 24
    assert result["total_rows"] == 57
    assert result["ordinary_tables"] == result["explicit_indexes"] == 14
    assert result["fts_tables_verified"] == 2
    assert result["external_backup_verified"] and result["fts_integrity_verified"]


@pytest.mark.parametrize("page_size", [1024, 4096, 8192, 65536])
def test_empty(tmp_path, page_size):
    result = check.verify(fixture(tmp_path, empty=True, page_size=page_size, wal=True))
    public(result)
    assert result["total_rows"] == result["fts_rows"] == 0
    assert result["empty_business_tables"] and result["restores_verified"] == 2
    assert not result["external_backup_verified"]


def test_sqlite_boundary_and_closed_files(tmp_path, monkeypatch):
    source = fixture(tmp_path, wal=True)
    other = tmp_path / "cold # % 核对.sqlite3"
    with closing(sqlite3.connect(source)) as src, closing(sqlite3.connect(other)) as dest:
        src.backup(dest)
    files = (source, other)
    before = [(p.stat().st_mtime_ns, p.read_bytes()) for p in files]
    connect = sqlite3.connect
    inputs, memory, restores = [], [], []
    allowed = [p.as_uri() + "?mode=ro&immutable=1" for p in files]

    def numbers_only(cursor, row):
        assert all(type(v) is int for v in row)
        return row

    class Observed(sqlite3.Connection):
        def backup(self, target, **kwargs):
            assert target in memory and target is not self
            restores.append((self, target))
            return super().backup(target, **kwargs)

        def serialize(self, *args, **kwargs):
            pytest.fail("no database images")

        deserialize = serialize
        iterdump = serialize
        create_function = serialize

        def execute(self, sql, *args):
            assert "ATTACH " not in sql.upper()
            if self in inputs:
                assert sql.lstrip().split()[0] in ("SELECT", "PRAGMA")
            return super().execute(sql, *args)

    def observe(filename, **kwargs):
        if filename != ":memory:":
            assert kwargs["uri"] and filename == allowed[len(inputs)]
        db = connect(filename, **kwargs, factory=Observed)
        db.row_factory = numbers_only
        (memory if filename == ":memory:" else inputs).append(db)
        return db

    monkeypatch.setattr(sqlite3, "connect", observe)
    result = check.verify(source, backup=other)
    public(result)
    assert len(inputs) == 2
    scratch, first, second, third = memory
    assert restores == [(inputs[0], scratch), (inputs[0], first), (first, scratch),
                        (first, second), (second, scratch), (inputs[1], third), (third, scratch)]
    for db in inputs + memory:
        with pytest.raises(sqlite3.ProgrammingError):
            db.execute("SELECT 1")
    assert set(tmp_path.iterdir()) == set(files)
    assert before == [(p.stat().st_mtime_ns, p.read_bytes()) for p in files]


@pytest.mark.parametrize("sql", [
    "UPDATE evidence SET text=text||char(0)||'tail' WHERE id=1",
    "UPDATE evidence SET sender_id='other' WHERE id=1",
    "UPDATE memories SET embedding=X'0123FE' WHERE id=2",
    "UPDATE memories SET embedding=CAST(embedding AS TEXT) WHERE id=2",
    "UPDATE memories SET embedding=1 WHERE id=2",
    "UPDATE memories SET embedding=zeroblob(0) WHERE id=15",
    "UPDATE memories SET importance=0.5000000000000001",
    "UPDATE privacy_hides SET rowid=rowid+12",
    "UPDATE privacy_meta SET revision=revision+1",
    "UPDATE learning_trait_revisions SET reason='other'",
    "UPDATE review_queue SET title='other'",
    "UPDATE memory_settings SET value_json='[]'",
    "UPDATE sqlite_sequence SET seq=seq+1",
    "UPDATE evidence_fts SET content='other' WHERE rowid=1",
    "UPDATE memories_fts SET memory_id=CAST(memory_id AS REAL)",
    "DELETE FROM evidence WHERE id=1",
    "PRAGMA user_version=5",
    "PRAGMA application_id=28",
])
def test_external_difference(tmp_path, sql):
    source = fixture(tmp_path)
    other = fixture(tmp_path, sql, name="external.db")
    with pytest.raises(ValueError):
        check.verify(source, backup=other)


@pytest.mark.parametrize("sql", [
    "DROP TABLE chronicle_culture",
    "ALTER TABLE social_members ADD COLUMN extra TEXT",
    "ALTER TABLE evidence RENAME COLUMN message_id TO other",
    "CREATE TABLE other(private)",
    "CREATE VIEW private AS SELECT * FROM evidence",
    "CREATE TRIGGER private AFTER DELETE ON evidence BEGIN DELETE FROM memories; END",
    "DROP INDEX idx_evidence_umo_ts",
    "DROP INDEX idx_evidence_umo_ts; CREATE INDEX idx_evidence_umo_ts ON evidence(umo,timestamp,id DESC)",
    "DROP INDEX idx_review_queue_domain; CREATE INDEX idx_review_queue_domain "
    "ON review_queue(domain,status) WHERE status='approved'",
    "UPDATE learning_trait_revisions SET trait_id=999",
    "DROP TABLE evidence_fts",
    "DROP TABLE memories_fts; CREATE TABLE memories_fts(content,memory_id)",
    "DROP TABLE memories_fts; CREATE VIRTUAL TABLE memories_fts USING fts5(content,memory_id)",
    "UPDATE evidence_fts_content SET c0='unindexed change' WHERE id=1",
    "DELETE FROM memories_fts_idx",
    "UPDATE memories_fts_idx SET pgno=32",
    "DELETE FROM memories_fts_docsize",
    "DROP TABLE memory_settings; CREATE TABLE memory_settings("
    "key TEXT PRIMARY KEY,value_json BLOB NOT NULL,updated_at REAL NOT NULL)",
])
def test_bad_legacy_input(tmp_path, sql):
    with pytest.raises(ValueError):
        check.verify(fixture(tmp_path, sql))


@pytest.mark.parametrize("ending", ["-wal", "-shm", "-journal", "-wal2"])
@pytest.mark.parametrize("external", [False, True])
def test_even_empty_journal_before_any_open(tmp_path, monkeypatch, ending, external):
    source = fixture(tmp_path)
    other = fixture(tmp_path, name="copy.db")
    path = other if external else source
    path.with_name(path.name + ending).touch()
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("opened input"))
    with pytest.raises(ValueError):
        check.verify(source, backup=other)


def test_explicit_source_and_independence(tmp_path, monkeypatch):
    path = fixture(tmp_path)
    alias = tmp_path / "renamed.db"
    alias.write_bytes(path.read_bytes())
    active = tmp_path / "learning.sqlite3"
    active.write_bytes(path.read_bytes())
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: pytest.fail("opened input"))
    for source, other in [(path, path), (alias, None), (active, None), (path, active),
                          (tmp_path / "missing" / "learning.db", None)]:
        with pytest.raises(ValueError):
            check.verify(source, backup=other)
    link = tmp_path / "linked.db"
    link.hardlink_to(path)
    with pytest.raises(ValueError):
        check.verify(path, backup=link)


@pytest.mark.parametrize("change", ["late_wal", "stamp", "second_copy"])
def test_late_change_is_failure(tmp_path, monkeypatch, change):
    path = fixture(tmp_path)
    other = fixture(tmp_path, name="other.db")
    original = check._fts_check
    copies = []

    def inject(db):
        original(db)
        copies.append(db)
        if change == "second_copy" and len(copies) == 2:
            db.execute("UPDATE privacy_hides SET note='different'")
        if len(copies) == 3:
            if change == "late_wal":
                other.with_name(other.name + "-wal").touch()
            if change == "stamp":
                with path.open("ab") as stream:
                    stream.write(b"x")

    monkeypatch.setattr(check, "_fts_check", inject)
    with pytest.raises(ValueError):
        check.verify(path, backup=other)
    assert len(set(copies)) == (2 if change == "second_copy" else 3)


@pytest.mark.parametrize("damage", ["zero", "invalid", "truncated", "trailing", "unrelated"])
def test_corruption_is_not_an_empty_success(tmp_path, damage):
    path = tmp_path / "learning.db"
    if damage == "unrelated":
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE other(x)")
    else:
        path.write_bytes({"zero": b"", "invalid": b"private",
                          "truncated": _sample()[0][:-4096], "trailing": _sample()[0] + b"x"}[damage])
    with pytest.raises(ValueError, match="^unverified input$"):
        check.verify(path)


def test_cli_redacts_errors_and_success(tmp_path, capsys):
    path = fixture(tmp_path)
    args = ["--candidate", str(path)]
    for argv in [args, [], args + args, ["--private", str(path)], args + ["--backup", str(path)],
                 args + ["--backup", str(tmp_path / "private-copy.db")]]:
        status = check.main(argv)
        captured = capsys.readouterr()
        assert not captured.err and str(tmp_path) not in captured.out
        report = json.loads(captured.out)
        public(report)
        assert report["verified"] is (argv == args)
        assert status == (0 if argv == args else 2)


def test_sqlite_type_even_when_numeric_values_compare_equal(tmp_path):
    source = fixture(tmp_path, "UPDATE memories SET embedding=1 WHERE id=1")
    other = fixture(tmp_path, "UPDATE memories SET embedding=1.0 WHERE id=1", name="other.db")
    with pytest.raises(ValueError):
        check.verify(source, backup=other)


def test_empty_and_many_fts_terms(tmp_path):
    source = fixture(tmp_path, """
        INSERT INTO evidence_fts(content,evidence_id) VALUES('',100);
        WITH RECURSIVE seq(i) AS (VALUES(101) UNION ALL SELECT i+1 FROM seq WHERE i<1600)
        INSERT INTO evidence_fts(content,evidence_id) SELECT 'term '||i,i FROM seq;
    """)
    assert check.verify(source)["fts_rows"] == 1525


def test_backup_schema_default_differs_without_row_change(tmp_path):
    source = fixture(tmp_path, empty=True)
    other = tmp_path / "copy.backup"
    with closing(sqlite3.connect(other)) as db:
        db.executescript(DDL.replace("DEFAULT 'user'", "DEFAULT 'other'"))
    with pytest.raises(ValueError):
        check.verify(source, backup=other)


def test_external_corruption_is_redacted(tmp_path, capsys):
    source = fixture(tmp_path)
    other = tmp_path / "private.backup"
    other.write_bytes(b"private" * 80)
    assert check.main(["--candidate", str(source), "--backup", str(other)]) == 2
    captured = capsys.readouterr()
    assert captured.err == ""
    assert json.loads(captured.out) == dict(verified=False, **check.DENIED)


SDK_SQL = """
    CREATE TABLE IF NOT EXISTS _sdk_schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    INSERT INTO _sdk_schema_meta VALUES ('schema_version','3'),('updated_at','1712345678.25');
"""


def test_internal_sdk_store_and_independent_copy(tmp_path):
    source = fixture(tmp_path, SDK_SQL, wal=True)
    backup = fixture(tmp_path, SDK_SQL, name="standalone.backup")
    result = check.verify(source, backup=backup)
    public(result)
    assert result["sdk_metadata_verified"] and result["tables_verified"] == 28
    assert result["indexes"] == 23 and result["restores_verified"] == 3
    assert result["ordinary_tables"] == 14 and result["total_rows"] == 57


@pytest.mark.parametrize("extra", [
    "UPDATE _sdk_schema_meta SET value='2' WHERE key='schema_version';",
    "DELETE FROM _sdk_schema_meta WHERE key='updated_at';",
    "INSERT INTO _sdk_schema_meta VALUES('unrelated','never');",
    "UPDATE _sdk_schema_meta SET value='bad' WHERE key='updated_at';",
    "ALTER TABLE _sdk_schema_meta ADD COLUMN extra TEXT;",
    "CREATE TABLE unrelated(n INTEGER);",
])
def test_reject_bad_sdk_metadata(tmp_path, extra):
    with pytest.raises(ValueError):
        check.verify(fixture(tmp_path, SDK_SQL + extra))


@pytest.mark.parametrize("change", ["", SDK_SQL.replace("1712345678.25", "1712345678.5")])
def test_matching_business_data_is_not_enough(tmp_path, change):
    source = fixture(tmp_path, SDK_SQL)
    backup = fixture(tmp_path, change, name="external.bak")
    with pytest.raises(ValueError):
        check.verify(source, backup=backup)
