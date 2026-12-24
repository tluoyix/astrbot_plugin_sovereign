"""Check a single independently confirmed inactive, standalone legacy learning.db.

An optional standalone .db, .sqlite, .sqlite3, .bak or .backup file may be
compared. Both files must be closed, with no journals, at most 512 MiB each. The
operator must establish provenance, quiescence and checkpoint completeness.
Absence of sidecars cannot prove these, especially for a WAL-format file.
Only aggregate checks are returned. No backup file or permission is produced.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import stat

if __package__:
    from . import learn18_inventory as inventory
    from .learn18_restore import INDEXES
else:
    import learn18_inventory as inventory
    from learn18_restore import INDEXES


# Fixed identifiers only. Fail closed on unrecognized extensions, including
# views/triggers, rather than reading object names or SQL into the interpreter.
BUSINESS = {
    **inventory.TABLES,
    "chronicle_events": "id umo kind title detail importance positive risk corroborated participants_json "
                        "evidence_ids_json status event_at created_at",
    "chronicle_culture": "id umo name kind meaning usage aliases_json origin_json timeline_json subjects_json "
                         "evidence_ids_json independent_count risk status updated_at",
    "chronicle_volumes": "id umo volume_no title period_start period_end style content event_ids_json "
                         "privacy_revision created_at",
    "chronicle_biographies": "id umo member_id member_name tier points event_count span_days style content "
                             "privacy_revision updated_at",
    "memory_settings": "key value_json updated_at",
    "social_relations": "umo member_a member_b score hits friendly_score hostile_score directed_hits "
                        "reply_hits at_hits active_days reasons last_ts",
    "social_members": "umo member_id member_name message_count last_seen",
}
UNIQUE = {
    "learning_traits": "umo persona_id member_id category trait_key",
    "chronicle_culture": "umo name",
    "chronicle_biographies": "umo member_id style",
    "privacy_hides": "umo target_type target_id",
    "privacy_meta": "umo",
    "memory_settings": "key",
    "social_relations": "umo member_a member_b",
    "social_members": "umo member_id",
}
FTS = {"evidence_fts": "evidence_id", "memories_fts": "memory_id"}
SHADOW = {
    f"{fts}_{suffix}": columns for fts in FTS for suffix, columns in (
        ("data", "id block"), ("idx", "segid term pgno"), ("content", "id c0 c1"),
        ("docsize", "id sz"), ("config", "k v"),
    )
}
TABLES = {**BUSINESS, "sqlite_sequence": "name seq", **SHADOW,
          **{name: f"content {key}" for name, key in FTS.items()}}
WITHOUT_ROWID = {name for name in SHADOW if name.endswith(("_idx", "_config"))}
# Retired declared types. Other business columns are TEXT. Importance is
# integral on chronicle_events but real on memories.
INTEGER = frozenset("""
    id extracted hidden reinforcement_count superseded_by revision trait_id
    positive risk corroborated independent_count volume_no privacy_revision points
    event_count hits directed_hits reply_hits at_hits active_days message_count
""".split())
REAL = frozenset("""
    timestamp importance confidence ttl_days created_at last_accessed_at updated_at
    event_at period_start period_end span_days score friendly_score hostile_score
    last_ts last_seen
""".split())
NULLABLE = {"privacy_meta": {"umo"}, "memory_settings": {"key"},
            "memories": {"superseded_by", "embedding"}, "chronicle_culture": {"origin_json"}}

DENIED = dict(seal_allowed=False, import_allowed=False, binding_allowed=False,
              disk_write_allowed=False, permission_inferred=False, absence_proven=False)


def _require(ok):
    if not ok:
        raise ValueError("unverified input")


def _number(db, query, *args):
    value, = db.execute(query, args).fetchone()
    _require(type(value) is int)
    return value


def _open(path=None):
    target = ":memory:" if path is None else path.as_uri() + "?mode=ro&immutable=1"
    db = sqlite3.connect(target, uri=path is not None, timeout=0, isolation_level=None)
    try:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        if path is not None:
            db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        return db
    except BaseException:
        db.close()
        raise


def _index(db, name, owner, columns, origin):
    _require(_number(db, """
        SELECT count(*) FROM pragma_index_list(?, 'main')
        WHERE name=? AND origin=? AND "unique"=? AND partial=0
    """, owner, name, origin, int(origin != "c")) == 1)
    _require(_number(db, """
        SELECT group_concat(CASE WHEN "desc" THEN '-' ELSE '' END || name,' ')=?
               AND min(coll='BINARY' AND cid>=0)
        FROM (SELECT * FROM pragma_index_xinfo(?, 'main') WHERE key=1 ORDER BY seqno)
    """, columns, name))


def _business_layout(db, name, fields):
    auto = fields.startswith("id ")
    keys = ["id"] if auto else UNIQUE[name].split()
    expected = []
    for key in fields.split():
        kind = "TEXT"
        if key in INTEGER or (name == "chronicle_events" and key == "importance"):
            kind = "INTEGER"
        elif key in REAL:
            kind = "REAL"
        elif key == "embedding":
            kind = "BLOB"
        required = key != "id" and key not in NULLABLE.get(name, ())
        primary = keys.index(key) + 1 if key in keys else 0
        expected.append(f"{kind}/{int(required)}/{primary}")
    _require(_number(db, """
        SELECT group_concat(type || '/' || "notnull" || '/' || pk, ' ')=? FROM
        (SELECT type,"notnull",pk FROM pragma_table_xinfo(?, 'main') ORDER BY cid)
    """, " ".join(expected), name))
    if auto:
        _require(_number(db, """
            SELECT instr(upper(sql),'AUTOINCREMENT')>0 FROM main.sqlite_schema WHERE name=?
        """, name))


SDK_META = "_sdk_schema_meta"


def _has_sdk_meta(db):
    return _number(db, "SELECT count(*) FROM main.sqlite_schema WHERE type='table' AND name=?", SDK_META)


def _sdk_layout(db):
    # The standalone DDL omits this table. The actual SDK creates it in
    # SQLiteStore.init before applying the exact same business schema.
    _require(_number(db, """
        SELECT count(*)=1 FROM main.sqlite_schema
        WHERE type='table' AND name='_sdk_schema_meta'
        AND replace(replace(replace(replace(lower(sql),' ',''),char(10),''),char(13),''),char(9),'')
            ='createtable_sdk_schema_meta(keytextprimarykey,valuetextnotnull)'
    """))
    _index(db, "sqlite_autoindex__sdk_schema_meta_1", SDK_META, "key", "pk")
    _require(_number(db, """
        SELECT count(*)=2 AND sum(key='schema_version' AND value='3')=1
               AND sum(key='updated_at' AND typeof(value)='text' AND cast(value AS REAL)>0
                   AND value NOT GLOB '*[^0-9.]*' AND value NOT LIKE '%.%.%')=1
        FROM main._sdk_schema_meta
    """))


def _inspect(db):
    # Check the virtual module and arguments before interrogating any vtable.
    meta = _has_sdk_meta(db)
    _require(_number(db, "SELECT count(*) FROM main.sqlite_schema") ==
             len(TABLES) + len(INDEXES) + len(UNIQUE) + 2 * meta)
    if meta:
        _sdk_layout(db)
    for name, key in FTS.items():
        _require(_number(db, """
            SELECT count(*) FROM main.sqlite_schema WHERE type='table' AND name=?
            AND replace(replace(replace(replace(lower(sql),' ',''),char(10),''),char(13),''),char(9),'')=?
        """, name, f"createvirtualtable{name}usingfts5(content,{key}unindexed,tokenize='unicode61')") == 1)
    _require(_number(db, """
        SELECT count(*) FROM main.sqlite_schema WHERE type='table'
        AND name NOT IN ('evidence_fts','memories_fts') AND upper(sql) LIKE 'CREATE TABLE %'
    """) == len(TABLES) - len(FTS) + meta)
    for name, fields in TABLES.items():
        kind = "virtual" if name in FTS else "shadow" if name in SHADOW else "table"
        _require(_number(db, """
            SELECT count(*) FROM pragma_table_list
            WHERE schema='main' AND name=? AND type=? AND wr=? AND strict=0
        """, name, kind, int(name in WITHOUT_ROWID)) == 1)
        expected = fields + (f" {name} rank" if name in FTS else "")
        _require(_number(db, """
            SELECT group_concat(name,' ')=? AND sum(hidden)=? FROM
            (SELECT name,hidden FROM pragma_table_xinfo(?, 'main') ORDER BY cid)
        """, expected, 2 if name in FTS else 0, name))
        if name in BUSINESS:
            _business_layout(db, name, fields)
    for name, spec in INDEXES.items():
        _index(db, name, *spec.split(" ", 1), "c")
    for owner, keys in UNIQUE.items():
        origin = "u" if BUSINESS[owner].startswith("id ") else "pk"
        _index(db, f"sqlite_autoindex_{owner}_1", owner, keys, origin)
    _require(_number(db, """
        SELECT count(*) FROM pragma_foreign_key_list('learning_trait_revisions','main')
        WHERE "table"='learning_traits' AND "from"='trait_id' AND "to"='id' AND on_delete='CASCADE'
    """) == 1)
    _require(_number(db, "SELECT count(*)=1 AND min(integrity_check='ok') FROM pragma_integrity_check"))
    _require(_number(db, "SELECT count(*) FROM pragma_foreign_key_check") == 0)
    counts = {name: _number(db, f"SELECT count(*) FROM main.{name} NOT INDEXED") for name in TABLES}
    if meta:
        counts[SDK_META] = 2
    return counts


def _fts_check(copy):
    # Special FTS5 validation commands are confined to disposable memory.
    copy.execute("BEGIN")
    try:
        for name in FTS:
            # In this FTS5 format, data rowids above the two control records
            # encode the segment in the high bits. A missing segment directory
            # can evade the native integrity command on a single-leaf index.
            _require(_number(copy, f"""
                SELECT NOT EXISTS(
                    SELECT id >> 37 FROM main.{name}_data WHERE id>10
                    EXCEPT SELECT segid FROM main.{name}_idx
                ) AND NOT EXISTS(
                    SELECT 1 FROM main.{name}_idx
                    WHERE (segid << 37) + (pgno >> 1) NOT IN
                          (SELECT id FROM main.{name}_data)
                ) AND NOT EXISTS(
                    SELECT id FROM main.{name}_content EXCEPT SELECT id FROM main.{name}_docsize
                ) AND NOT EXISTS(
                    SELECT id FROM main.{name}_docsize EXCEPT SELECT id FROM main.{name}_content
                )
            """))
            copy.execute(f"INSERT INTO main.{name}({name},rank) VALUES('integrity-check',1)")
    finally:
        copy.rollback()


def _projections(db):
    if _has_sdk_meta(db):
        yield SDK_META, "SELECT rowid,typeof(key),key,typeof(value),value FROM main._sdk_schema_meta"
    # Logical schema only. Page numbers and the destination schema cookie may
    # legitimately change during a native backup. No DDL crosses the boundary.
    yield "schema", "SELECT type,name,tbl_name,sql FROM main.sqlite_schema"
    yield "header", """SELECT (SELECT application_id FROM pragma_application_id),
        (SELECT user_version FROM pragma_user_version), (SELECT encoding FROM pragma_encoding),
        (SELECT page_size FROM pragma_page_size), (SELECT auto_vacuum FROM pragma_auto_vacuum)"""
    for name, fields in TABLES.items():
        # Unary + removes affinity in CTAS. Preserve storage class separately
        # because SQLite set operators otherwise equate 1 with 1.0. Each tuple
        # contains a unique rowid or the entire WITHOUT ROWID primary key.
        columns = [] if name in WITHOUT_ROWID else ["rowid AS original_rowid"]
        for key in fields.split():
            columns.extend((f'typeof("{key}")', f'+"{key}" COLLATE BINARY'))
        yield name, f"SELECT {','.join(columns)} FROM main.{name} NOT INDEXED"


def _reference(source, scratch):
    # A separate native read of the source supplies the comparison baseline.
    # TEMP survives replacement of scratch.main. Neither input is ever attached.
    source.backup(scratch)
    for name, select in _projections(scratch):
        scratch.execute(f"CREATE TEMP TABLE ref_{name} AS {select}")


def _compare(copy, scratch):
    # Only the comparator is reused. All actual restores get fresh connections.
    copy.backup(scratch)
    for name, select in _projections(scratch):
        ref = f"SELECT * FROM temp.ref_{name}"
        _require(_number(scratch, f"SELECT NOT EXISTS({select} EXCEPT {ref}) "
                                 f"AND NOT EXISTS({ref} EXCEPT {select})"))


def _restore(source, dest, scratch, counts):
    source.backup(dest)
    _require(_inspect(dest) == counts)
    _fts_check(dest)
    dest.execute("PRAGMA query_only=ON")
    _compare(dest, scratch)


def _stamp(path):
    # Also reject Windows alternate streams, ambiguous trailing characters,
    # device/UNC paths and parent traversal before any SQLite open.
    _require(not path.drive.startswith("\\\\") and all(
        ":" not in part and part.rstrip(" .") == part
        for part in path.parts[1:]))
    # Keep learn18's identity and link checks, allowing standalone .bak
    # and .backup images for the separately supplied comparison file.
    _require(path.name.lower() not in inventory.ACTIVE_NAMES)
    _require(path.suffix.lower() in (".db", ".sqlite", ".sqlite3", ".bak", ".backup"))
    info = inventory._plain(path).lstat()
    _require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_ino != 0
             and 0 < info.st_size <= inventory.MAX_BYTES)
    for suffix in (*inventory.SIDECARS, "-wal2"):
        try:
            path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            continue
        raise ValueError("journal present")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _inspect_file(db, stamp):
    counts = _inspect(db)
    _require(_number(db, """
        SELECT (SELECT page_size FROM pragma_page_size) *
               (SELECT page_count FROM pragma_page_count) = ?
    """, stamp[2]))
    return counts


def _verify(candidate, backup):
    path = Path(candidate).absolute()
    _require(path.name.lower() == "learning.db")
    paths = [path]
    if backup is not None:
        paths.append(Path(backup).absolute())
    stamps = [_stamp(p) for p in paths]
    _require(len({s[:2] for s in stamps}) == len(paths))

    def stable():
        _require([_stamp(p) for p in paths] == stamps)

    with closing(_open(path)) as source, closing(_open()) as scratch:
        stable()
        counts = _inspect_file(source, stamps[0])
        _reference(source, scratch)
        with closing(_open()) as first:
            _restore(source, first, scratch, counts)
            with closing(_open()) as second:
                _restore(first, second, scratch, counts)
        stable()
        if backup is not None:
            with closing(_open(paths[1])) as external, closing(_open()) as third:
                stable()
                _require(_inspect_file(external, stamps[1]) == counts)
                _restore(external, third, scratch, counts)
    stable()
    rows = sum(counts[name] for name in BUSINESS)
    return dict(verified=True, metadata_unchanged=True, schema_verified=True,
                integrity_verified=True, foreign_keys_verified=True, indexes_verified=True,
                table_data_verified=True, fts_integrity_verified=True,
                tables_verified=len(counts), ordinary_tables=len(BUSINESS),
                sdk_metadata_verified=SDK_META in counts,
                indexes=len(INDEXES) + len(UNIQUE) + int(SDK_META in counts), explicit_indexes=len(INDEXES),
                fts_tables_verified=len(FTS), fts_rows=sum(counts[name] for name in FTS),
                total_rows=rows, evidence_rows=counts["evidence"], empty_business_tables=rows == 0,
                restores_verified=2 + int(backup is not None),
                external_backup_verified=backup is not None, **DENIED)


def verify(candidate, *, backup=None):
    """Return only fixed aggregate fields. Never propagate source diagnostics."""
    try:
        return _verify(candidate, backup)
    except (ValueError, TypeError, OSError, RuntimeError, OverflowError, sqlite3.Error, MemoryError):
        pass
    raise ValueError("unverified input")


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("invalid arguments")


def main(argv=None):
    parser = _Parser(prog="learn19_backup", description=__doc__, allow_abbrev=False)
    parser.add_argument("--candidate", required=True, action="append")
    parser.add_argument("--backup", action="append", default=[])
    try:
        args = parser.parse_args(argv)
        _require(len(args.candidate) == 1 and len(args.backup) <= 1)
        result = verify(args.candidate[0], backup=next(iter(args.backup), None))
    except ValueError:
        result = dict(verified=False, **DENIED)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["verified"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
