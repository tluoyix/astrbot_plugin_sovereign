"""Offline rehearsal on a closed, already anonymized SQLite copy only.

No plugin imports, discovery, settings, network, or target database. All records
remain quarantined, including approved ones. Undo removes only the identical
export if it can still be reconstructed from the unchanged sample.
"""
from __future__ import annotations

import argparse
import base64
from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

# Retired unified schema. FTS indexes, settings and unrelated tables are excluded.
COLUMNS = {
    "evidence": "id umo persona_id sender_id message_id hidden",
    "memories": "id umo persona_id status evidence_ids_json superseded_by",
    "review_queue": "id umo persona_id status evidence_ids_json before_json",
    "learning_traits": "id umo persona_id member_id revision status evidence_ids_json",
    "learning_trait_revisions": "id trait_id revision evidence_ids_json",
    "privacy_hides": "umo target_type target_id",
    "privacy_meta": "umo revision",
    "member_privacy_mutes": "scope member muted",
    "withdrawn_review_sources": "scope member message_id",
}


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":")).encode("utf-8")


def cell(value):
    if isinstance(value, bytes):
        return {"base64": base64.b64encode(value).decode("ascii")}
    return value


def _sample_digest(source):
    if source.is_symlink() or not source.is_file() or source.stat().st_nlink != 1:
        raise ValueError("use a standalone SQLite sample")
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(str(source) + suffix)
        if sidecar.exists() or sidecar.is_symlink():
            raise ValueError("use a closed, standalone SQLite sample")
    with source.open("rb") as stream:
        # Even a mode=ro connection can create sidecars for a checkpointed WAL database.
        header = stream.read(20)
        if header[:16] != b"SQLite format 3\0" or header[18:20] != b"\x01\x01":
            raise ValueError("expected a standalone rollback-journal SQLite sample")
        stream.seek(0)
        digest = hashlib.sha256()
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
        return digest.hexdigest()


def _snapshot(source):
    source = Path(source)
    digest = _sample_digest(source)
    source = source.resolve(strict=True)
    tables = {}
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN")
        if db.execute("PRAGMA quick_check(1)").fetchone() != ("ok",):
            raise ValueError("SQLite integrity check failed")
        schema = {name: sql for name, sql in db.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='table'")}
        if "evidence" not in schema:
            raise ValueError("unrecognized sample")
        for name, required in COLUMNS.items():
            if name not in schema:
                continue
            if not schema[name].upper().startswith("CREATE TABLE"):
                raise ValueError("expected ordinary table")
            cursor = db.execute(f'SELECT * FROM "{name}"')
            columns = [desc[0] for desc in cursor.description]
            if not set(required.split()).issubset(columns):
                raise ValueError("unexpected columns in " + name)
            tables[name] = sorted((dict(zip(columns, map(cell, row))) for row in cursor), key=encode)
    if digest != _sample_digest(source):
        raise ValueError("sample changed during read")
    return tables, digest


def read_sample(source):
    return _snapshot(source)[0]


def inventory(tables):
    traits = {r["id"]: r for r in tables.get("learning_traits", [])}
    evidence = {r["id"]: r for r in tables["evidence"]}
    counts = Counter()
    for name, rows in tables.items():
        for row in rows:
            owner = traits.get(row.get("trait_id"), {}) if name == "learning_trait_revisions" else row
            scope = owner.get("umo") or owner.get("scope") or ""
            persona = owner.get("persona_id") or ""
            member = owner.get("member_id") or owner.get("sender_id") or owner.get("member") or ""
            if name == "privacy_hides" and row["target_type"] == "member":
                member = row["target_id"]
            reason = "permission_unverified"
            if not scope or not persona or not member:
                reason = "identity_incomplete"
            if "evidence_ids_json" in row:
                try:
                    refs = json.loads(row["evidence_ids_json"])
                except (TypeError, ValueError):
                    refs = None
                if not isinstance(refs, list) or not refs or any(
                    type(i) is not int or i not in evidence or evidence[i]["hidden"] != 0
                    or evidence[i]["umo"] != scope or evidence[i]["persona_id"] != persona
                    or not evidence[i]["message_id"] or not evidence[i]["sender_id"]
                    or (member and evidence[i]["sender_id"] != member) for i in refs
                ):
                    reason = "source_unverified"
            if name == "evidence" and (row["hidden"] != 0 or not row["message_id"]):
                reason = "hidden_or_missing_source"
            counts[name, scope, persona, member, reason] += 1
    return [dict(table=t, scope=s, persona=p, member=m, reason=r, count=n)
            for (t, s, p, m, r), n in sorted(counts.items())]


def _archive_bytes(tables):
    # Preserve byte compatibility with the batch-13 quarantined archive.
    return encode({"format": "learning13-v1", "quarantined": True, "import_allowed": False,
                   "inventory": inventory(tables), "tables": tables})


def _reconcile(tables):
    """Warnings are aggregate counts only. Never treat a clean count as consent."""
    warnings = Counter()
    by_id = {}
    for name, rows in tables.items():
        if "id" not in COLUMNS[name].split():
            continue
        index = by_id[name] = {}
        for row in rows:
            key = row["id"]
            if type(key) is not int or key in index:
                raise ValueError("ambiguous record identity in " + name)
            index[key] = row
    revisions = set()
    for rev in tables.get("learning_trait_revisions", []):
        owner = by_id.get("learning_traits", {}).get(rev["trait_id"])
        key = (rev["trait_id"], rev["revision"])
        if not owner:
            warnings["orphan_revision"] += 1
        elif type(key[1]) is not int or key[1] < 1 or key in revisions:
            warnings["invalid_revision"] += 1
        revisions.add(key)
    for trait in tables.get("learning_traits", []):
        if (trait["id"], trait["revision"]) not in revisions:
            warnings["missing_current_revision"] += 1
    memories = by_id.get("memories", {})
    successors = {}
    for key, row in memories.items():
        next_id = row["superseded_by"]
        if next_id is None:
            continue
        target = memories.get(next_id)
        if not target or any(target[k] != row[k] for k in ("umo", "persona_id")):
            warnings["broken_successor"] += 1
        else:
            successors[key] = next_id
    while successors:
        current = next(iter(successors))
        seen = set()
        while current in successors:
            seen.add(current)
            current = successors.pop(current)
        if current in seen:
            warnings["successor_cycle"] += 1
    muted = {(r["scope"], r["member"]) for r in tables.get("member_privacy_mutes", []) if r["muted"] != 0}
    hidden = {(r["umo"], r["target_id"]) for r in tables.get("privacy_hides", []) if r["target_type"] == "member"}
    withdrawn = {(r["scope"], r["member"], r["message_id"]) for r in tables.get("withdrawn_review_sources", [])}
    for row in tables["evidence"]:
        owner = (row["umo"], row["sender_id"])
        if owner in muted or owner in hidden or (*owner, row["message_id"]) in withdrawn:
            warnings["restricted_evidence"] += 1
    return dict(warnings)


def inspect_sample(source, *, archive=None, expected_sha256=None):
    """Read-only inventory or exact comparison. Does not create a directory or sidecar."""
    tables, digest = _snapshot(source)
    if expected_sha256 is not None and expected_sha256 != digest:
        raise ValueError("sample digest mismatch")
    warnings = _reconcile(tables)
    counts = {name: len(rows) for name, rows in tables.items()}
    reasons = Counter()
    for item in inventory(tables):
        reasons[item["reason"]] += item["count"]
    if sum(reasons.values()) != sum(counts.values()):
        raise ValueError("inventory mismatch")
    result = dict(quarantined=True, import_allowed=False, sample_sha256=digest,
                  counts=counts, missing_tables=sorted(COLUMNS.keys() - tables.keys()),
                  reasons=dict(reasons), warnings=warnings, archive_verified=False)
    if archive is not None:
        data = _archive_bytes(tables)
        checksum = hashlib.sha256(data).hexdigest()
        path = Path(archive)
        if (path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1
                or path.name != "learn13-" + checksum + ".json" or path.stat().st_size != len(data)
                or path.read_bytes() != data):
            raise ValueError("archive differs or missing")
        result.update(archive_verified=True, archive_sha256=checksum)
    return result


def rehearse(source, directory, *, undo=False):
    """A content-addressed sidecar, never a write to either learning store."""
    directory = Path(directory).resolve(strict=True)
    if not directory.is_dir():
        raise ValueError("an existing rehearsal directory is required")
    tables = read_sample(source)
    data = _archive_bytes(tables)
    digest = hashlib.sha256(data).hexdigest()
    destination = directory / ("learn13-" + digest + ".json")
    if destination.is_symlink() or destination == Path(source).resolve():
        raise ValueError("unsafe output")
    if destination.exists():
        if not destination.is_file() or destination.stat().st_nlink != 1 or destination.read_bytes() != data:
            raise ValueError("archive differs; refusing to replace or undo")
        if undo:
            destination.unlink()
    elif not undo:
        with destination.open("xb") as stream:
            stream.write(data)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--anonymized-sample", required=True, type=Path)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--directory", type=Path, help="explicitly export the anonymized sample")
    action.add_argument("--inventory-only", action="store_true")
    action.add_argument("--verify-archive", type=Path)
    parser.add_argument("--expected-sha256", help="pin sample bytes during inventory or verification")
    parser.add_argument("--undo", action="store_true")
    args = parser.parse_args()
    if args.directory is None:
        if args.undo:
            parser.error("--undo requires --directory")
        print(encode(inspect_sample(args.anonymized_sample, archive=args.verify_archive,
                                    expected_sha256=args.expected_sha256)).decode("utf-8"))
        return
    if args.expected_sha256 is not None:
        parser.error("--expected-sha256 requires --inventory-only or --verify-archive")
    path = rehearse(args.anonymized_sample, args.directory, undo=args.undo)
    print("absent" if args.undo else "quarantined", path.name)


if __name__ == "__main__":
    main()
