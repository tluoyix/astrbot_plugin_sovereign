"""Offline rehearsal on a closed, anonymized phase-three SQLite copy (32 MiB max).

Use --anonymized-sample FILE --expected-sha256 HEX --as-of UNIX_SECONDS.
Use the exact learn17 controls on stdin with --controls-sha256 HEX. No grants
are inferred. Preview first, then repeat with --confirm-plan PLAN_SHA256.
--public omits the private confirmation token. --cross-process additionally
pipes the backup to a fresh interpreter for independent verification.
An optional --anonymized-backup FILE --backup-sha256 HEX checks a separately
pinned copy against the original. Never pass live files. Closure, anonymization
and the authenticity and completeness of controls require external verification.
No SQLite file connections, output database, import or sealing operation.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import struct
import subprocess
import sys

if __package__:
    from . import learn17_archive as archive
else:
    import learn17_archive as archive

LIMIT = archive.LIMIT
encode = archive.legacy.encode
FTS = {"evidence_fts", "memories_fts"}
REQUIRED = set(archive.TABLES) | {
    "chronicle_events", "chronicle_culture", "chronicle_volumes", "chronicle_biographies",
    "memory_settings", "social_relations", "social_members",
}
# Phase-three explicit indexes. Leading - denotes descending key order.
INDEXES = {
    "idx_evidence_umo_ts": "evidence umo -timestamp -id",
    "idx_evidence_umo_pending": "evidence umo extracted hidden id",
    "idx_evidence_umo_sender": "evidence umo sender_id hidden",
    "idx_memories_umo_status": "memories umo status -last_accessed_at",
    "idx_memories_umo_persona": "memories umo persona_id status",
    "idx_review_queue_umo_status": "review_queue umo status -created_at",
    "idx_review_queue_domain": "review_queue domain status",
    "idx_traits_umo_status": "learning_traits umo persona_id status",
    "idx_trait_rev_trait": "learning_trait_revisions trait_id -revision",
    "idx_chronicle_events_umo": "chronicle_events umo status -event_at",
    "idx_chronicle_culture_umo": "chronicle_culture umo status",
    "idx_chronicle_volumes_umo": "chronicle_volumes umo -volume_no",
    "idx_social_relations_umo_score": "social_relations umo -score",
    "idx_social_members_umo_msgs": "social_members umo -message_count",
}


def _sha(data):
    return sha256(data).hexdigest()


def _check(data, pin):
    if (type(data) is not bytes or not 100 <= len(data) <= LIMIT or _sha(data) != pin
            or data[:16] != b"SQLite format 3\0" or data[18:20] != b"\x01\x01"):
        raise ValueError("invalid closed image or pin")


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def _load(db, data):
    db.deserialize(data)
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")


def _table(db, name, without_rowid):
    """Hash every stored value, preserving rowids, multiplicity and SQLite types."""
    table = _quote(name)
    info = db.execute(f"PRAGMA table_xinfo({table})").fetchall()
    columns = {r[1].lower() for r in info}
    prefix = ""
    if not without_rowid:
        alias = next((k for k in ("rowid", "_rowid_", "oid") if k not in columns), None)
        if not alias:
            raise ValueError("ambiguous rowid")
        prefix = alias + ","
    # Ordinary b-trees scan by rowid or WITHOUT ROWID primary key.
    digest = sha256(encode(info))
    count = 0
    for row in db.execute(f"SELECT {prefix}* FROM main.{table} NOT INDEXED"):
        count += 1
        for value in row:
            if value is None:
                digest.update(b"N")
            elif isinstance(value, int):
                digest.update(b"I" + struct.pack(">q", value))
            elif isinstance(value, float):
                digest.update(b"R" + struct.pack(">d", value))
            else:
                text = isinstance(value, str)
                raw = value.encode("utf-8") if text else value
                digest.update((b"T" if text else b"B") + struct.pack(">Q", len(raw)))
                digest.update(raw)
    return count, digest.hexdigest()


def _inspect(db):
    schema = db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name").fetchall()
    for kind, name, _, sql in schema:
        if kind == "table" and not sql.upper().startswith("CREATE TABLE "):
            if name not in FTS or not re.search(r"\bUSING\s+fts5\s*\(", sql, re.I):
                raise ValueError("unsupported virtual table")
    layout = {r[1]: r[2:] for r in db.execute("PRAGMA main.table_list") if r[1] != "sqlite_schema"}
    if (not REQUIRED <= {n for n, desc in layout.items() if desc[0] == "table"}
            or {n for n, desc in layout.items() if desc[0] == "virtual"} != FTS):
        raise ValueError("incomplete phase-three schema")
    links = db.execute("PRAGMA foreign_key_list(learning_trait_revisions)").fetchall()
    if not any(fk[2:5] == ("learning_traits", "trait_id", "id") and fk[6] == "CASCADE"
               for fk in links):
        raise ValueError("missing revision constraint")
    if (db.execute("PRAGMA integrity_check(1)").fetchone() != ("ok",)
            or db.execute("PRAGMA foreign_key_check").fetchone() is not None):
        raise ValueError("database integrity mismatch")
    indexes, tables, ordinary = {}, {}, set()
    for kind, name, owner, _ in schema:
        if kind == "index":
            keys = db.execute(f"PRAGMA index_xinfo({_quote(name)})").fetchall()
            indexes[name] = (owner, keys)
        elif kind == "table":
            tables[name] = _table(db, name, layout[name][2])
            ordinary.update(row[1] for row in db.execute(f"PRAGMA index_list({_quote(name)})")
                            if not row[2] and not row[4])
    for index, spec in INDEXES.items():
        owner, keys = indexes.get(index, ("", []))
        columns = [("-" if k[3] else "") + (k[2] or "") for k in keys if k[5]]
        if index not in ordinary or [owner, *columns] != spec.split() or any(
                k[4] != "BINARY" for k in keys if k[5]):
            raise ValueError("missing or changed phase-three index")
    versions = {p: db.execute(f"PRAGMA {p}").fetchone()[0]
                for p in ("application_id", "user_version", "encoding", "page_size", "auto_vacuum")}
    return dict(versions=versions, schema=archive._digest([schema, layout, indexes]), tables=tables,
                objects=dict(Counter(r[0] for r in schema)))


def _backup(db):
    with closing(sqlite3.connect(":memory:")) as dest:
        dest.execute("PRAGMA temp_store=MEMORY")
        dest.execute("PRAGMA trusted_schema=OFF")
        db.backup(dest)
        image = dest.serialize()
        # Explicitly verify postings even on SQLite builds whose ordinary
        # integrity_check does not inspect virtual tables.
        # Only the disposable backup receives FTS5's special control command.
        # Never enable writes on a deserialized source or restored connection.
        dest.execute("BEGIN")
        try:
            for name in sorted(FTS):
                dest.execute(f"INSERT INTO {name}({name},rank) VALUES('integrity-check',1)")
        finally:
            dest.rollback()
        if dest.serialize() != image:
            raise ValueError("FTS check changed backup")
        return image


def _cookie(data):
    # sqlite3_backup updates the destination schema cookie, independently of
    # application_id/user_version. A fresh empty destination starts at zero.
    return int.from_bytes(data[40:44], "big")


def _restore(image, pin, expected, cookies, preview, controls):
    _check(image, pin)
    with closing(sqlite3.connect(":memory:")) as db:
        _load(db, image)
        if _cookie(image) not in cookies or _inspect(db) != expected or db.serialize() != image:
            raise ValueError("restore mismatch")
    # The backup has its own physical pin. Only after whole-database equality
    # may we compare its logical projection using the ORIGINAL consent binding.
    original = preview["sample_sha256"]
    now = preview["as_of"]
    ledger = archive._controls(controls, preview["controls_sha256"], original, now)
    tables, omitted = archive._read(image, pin)
    sources = archive._sources(tables, ledger, now)
    rows, result = archive._plan(tables, sources, original, now)
    if (omitted != preview["omitted_tables"] or archive._manifest(rows) != preview["manifest_sha256"]
            or encode(result) != encode({key: preview[key] for key in result})):
        raise ValueError("restriction or projection mismatch")


def _worker():
    """Receive only bounded inputs via anonymous pipes. Return a comparison receipt."""
    stream = sys.stdin.buffer
    params = json.loads(stream.readline(2048))
    sizes = params.pop("sizes")
    if len(sizes) != 3 or any(type(n) is not int or not 0 <= n <= LIMIT for n in sizes):
        raise ValueError("invalid frame")
    parts = [stream.read(n) for n in sizes]
    if list(map(len, parts)) != sizes or stream.read(1):
        raise ValueError("unexpected data")
    sample, backup, controls = parts
    result = rehearse(sample, anonymized=True, controls=controls or None, backup=backup, **params)
    print(archive._digest(result))


def _independent(sample, backup, controls, params, report):
    # Fresh interpreter, no SDK imports, no paths or controls on the command line.
    command = [sys.executable, "-I", "-B", "-S", "-c",
               "import sys; sys.path.insert(0,sys.argv[1]); import learn18_restore; learn18_restore._worker()",
               str(Path(__file__).resolve().parent)]
    parts = (sample, backup, controls or b"")
    header = encode(dict(params, sizes=list(map(len, parts)), backup_sha256=_sha(backup)))
    proc = subprocess.run(command, input=header + b"\n" + b"".join(parts), capture_output=True, timeout=120)
    # The worker treats the piped parent backup as its external copy, in
    # addition to making and restoring its own independently generated backup.
    expected = dict(report, external_backup_verified=True, restores_verified=3)
    if proc.returncode or proc.stdout.strip() != archive._digest(expected).encode("ascii"):
        raise ValueError("independent verification failed")


def rehearse(sample: bytes, *, expected_sha256, as_of, anonymized=False, controls=None,
             controls_sha256=None, confirm_plan=None, backup=None, backup_sha256=None,
             cross_process=False):
    """Verify two fresh restores before allowing learn17 to exercise its isolated stage."""
    if (anonymized is not True or not archive._id(as_of) or not archive._time(as_of)
            or (backup is None) != (backup_sha256 is None)):
        raise ValueError("anonymized pinned copies required")
    if controls is not None and (type(controls) is not bytes or len(controls) > LIMIT):
        raise ValueError("invalid controls")
    _check(sample, expected_sha256)
    if backup is not None:
        _check(backup, backup_sha256)
    params = dict(expected_sha256=expected_sha256, as_of=as_of, controls_sha256=controls_sha256)
    with closing(sqlite3.connect(":memory:")) as db:
        _load(db, sample)
        expected = _inspect(db)
        preview = archive.rehearse(sample, controls=controls, anonymized=True, **params)
        if confirm_plan is not None and (confirm_plan != preview["plan_sha256"]
                                         or not any(preview["planned"].values())):
            raise ValueError("empty or unconfirmed plan")
        image = _backup(db)
        pin = _sha(image)
        for _ in range(2):
            _restore(image, pin, expected, {1}, preview, controls)
        if backup is not None:
            _restore(backup, backup_sha256, expected, {1, _cookie(sample)}, preview, controls)
        if db.serialize() != sample or _inspect(db) != expected:
            raise ValueError("source changed")
    result = preview
    if confirm_plan is not None:
        result = archive.rehearse(sample, anonymized=True, controls=controls, confirm_plan=confirm_plan, **params)
        if (result["plan_sha256"] != preview["plan_sha256"] or not result["accepted"]
                or not result["rollback_verified"] or not result["replay_verified"]
                or result["repeat_inserted"] or result["repeat_removed"] or result["stage_retained"]):
            raise ValueError("migration mismatch")
    # Whitelist only fixed labels, booleans and counts. No per-owner tokens,
    # external table names, raw data, SQL, version values or file fingerprints.
    report = {key: result[key] for key in (
        "counts", "decisions", "planned", "conflicting_memory_ids", "reconciled", "accepted",
        "rollback_verified", "replay_verified", "stage_retained", "quarantined", "seal_allowed",
        "import_allowed", "source_unchanged", "unresolved", "plan_sha256")}
    report.update({key: result.get(key, 0) for key in ("inserted", "removed", "repeat_inserted", "repeat_removed")})
    report.update(objects=expected["objects"], groups_verified=len(result["groups"]),
                  rows_reviewed=sum(result["counts"].values()),
                  restores_verified=2 + int(backup is not None), external_backup_verified=backup is not None,
                  cross_process_verified=False, schema_verified=True, versions_verified=True,
                  indexes_verified=True, table_data_verified=True, restrictions_verified=True,
                  foreign_keys_verified=True, fts_tables_verified=len(FTS), fts_integrity_verified=True)
    if cross_process:
        _independent(sample, image, controls, dict(params, confirm_plan=confirm_plan), report)
        report["cross_process_verified"] = True
    return report


def public_report(report):
    return {k: v for k, v in report.items() if k != "plan_sha256"}


def _read_file(path, pin):
    before = path.stat()
    if before.st_size > LIMIT or archive.legacy._sample_digest(path) != pin:
        raise ValueError("invalid sample")
    with path.open("rb") as stream:
        data = stream.read(LIMIT + 1)
    _check(data, pin)
    return data, (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "invalid, changed or unconfirmed offline input\n")


def main(argv=None):
    parser = _Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                     allow_abbrev=False)
    parser.add_argument("--anonymized-sample", required=True, type=Path)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--as-of", required=True, type=int)
    parser.add_argument("--controls-sha256")
    parser.add_argument("--confirm-plan")
    parser.add_argument("--anonymized-backup", type=Path)
    parser.add_argument("--backup-sha256")
    parser.add_argument("--cross-process", action="store_true")
    parser.add_argument("--public", action="store_true")
    args = parser.parse_args(argv)
    try:
        files = [(args.anonymized_sample, args.expected_sha256)]
        if args.anonymized_backup is not None:
            if args.backup_sha256 is None or args.anonymized_sample.samefile(args.anonymized_backup):
                raise ValueError("separate pinned backup required")
            files.append((args.anonymized_backup, args.backup_sha256))
        inputs = [_read_file(*pair) for pair in files]
        controls = sys.stdin.buffer.read(LIMIT + 1) if args.controls_sha256 is not None else None
        report = rehearse(inputs[0][0], expected_sha256=args.expected_sha256, anonymized=True,
                          as_of=args.as_of, controls=controls, controls_sha256=args.controls_sha256,
                          confirm_plan=args.confirm_plan, backup=inputs[1][0] if len(inputs) == 2 else None,
                          backup_sha256=args.backup_sha256, cross_process=args.cross_process)
        for pair, original in zip(files, inputs):
            if _read_file(*pair) != original:
                raise ValueError("file changed")
    except (ValueError, TypeError, OSError, sqlite3.Error, RecursionError, OverflowError,
            subprocess.SubprocessError, RuntimeError):
        parser.error("offline review failed")
    print(encode(public_report(report) if args.public else report).decode("utf-8"))


if __name__ == "__main__":
    main()
