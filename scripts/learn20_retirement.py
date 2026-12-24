"""In-place, no-migration retirement for the known incomplete legacy cohort.

Default: verify a private sidecar. With explicit authorization, --record-in-place
creates *only* learning.db.retired.json. Never copies, moves, edits, imports,
deletes, or grants access to a database. No plugin import, service, or deployment.
The sidecar is a retention decision and change detector, not a filesystem lock.
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import stat
import tempfile

if __package__:
    from . import learn18_inventory as inventory, learn19_backup as backup
    from . import retirement_guard
    from .series_layout import CORE
else:
    import learn18_inventory as inventory
    import learn19_backup as backup
    import retirement_guard
    from series_layout import CORE


MARKER = "learning.db.retired.json"
POLICY = dict(format=1, item="04.12", handling="retain_in_place", retention="indefinite",
              legacy_use=False, identity_assignment=False, migration=False, training=False,
              recall=False, replication=False, deletion=False)
DENY = dict(migrated=0, bound=0, copied=0, deleted=0, database_writes=0, consent_inferred=False)


def _require(condition):
    if not condition:
        raise ValueError("retirement check failed")


def _digest(path):
    before = backup._stamp(path)
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        _require((opened.st_dev, opened.st_ino) == before[:2])
        value = hashlib.file_digest(stream, "sha256").hexdigest()
    _require(backup._stamp(path) == before)
    return value


def _existing(path, expected):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    _require(stat.S_ISREG(info.st_mode) and not inventory._link(info)
             and info.st_nlink == 1 and info.st_size == len(expected))
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        _require((opened.st_dev, opened.st_ino) == (info.st_dev, info.st_ino))
        _require(stream.read(len(expected) + 1) == expected)
    return True


@contextmanager
def _pending_marker(folder, content):
    # Stage only the small decision document. Publish with a no-replace
    # hard link, so an interrupted write cannot replace an existing policy.
    with tempfile.NamedTemporaryFile(dir=folder, prefix=".retirement-", suffix=".tmp",
                                     delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        yield temp
    finally:
        temp.unlink(missing_ok=True)


def _review(candidate, expected_rows, record):
    _require(type(expected_rows) is int and expected_rows > 0 and type(record) is bool)
    db = Path(candidate).absolute()
    _require(db.name == "learning.db" and db.parent.name == CORE and db.parent.parent.name == "plugin_data")
    first = backup._stamp(db)
    root = inventory._plain(db.parent.parent.parent / "plugins" / CORE)
    marker = db.with_name(MARKER)
    runtime = retirement_guard.audit(root)
    _require(runtime["isolated"] and runtime["current_binding"])
    pin = _digest(db)
    info = inventory.inventory(db)
    # Retention does not require a fresh copy, a second data source or
    # cross-store matching. Verify schema, cardinality and health in place.
    with closing(backup._open(db)) as conn:
        counts = backup._inspect_file(conn, first)
    _require(info["total_rows"] == info["evidence_rows"] == expected_rows
             and info["blank_identifiers"]["persona_id"] == expected_rows
             and counts["evidence"] == expected_rows
             and sum(counts[name] for name in backup.BUSINESS) == expected_rows
             and counts["learning_traits"] == counts["memories"] == counts["review_queue"] == 0)
    # Only the local marker has a file pin. No record-level data or IDs.
    content = (json.dumps(dict(POLICY, evidence_rows=expected_rows, source_sha256=pin),
                          sort_keys=True, separators=(",", ":")) + chr(10)).encode("ascii")

    def unchanged():
        _require(first == backup._stamp(db) and _digest(db) == pin)

    unchanged()
    created = False
    if not _existing(marker, content):
        _require(record)
        with _pending_marker(marker.parent, content) as temp:
            unchanged()
            os.link(temp, marker)
        created = True
    unchanged()
    _require(_existing(marker, content))
    return dict(policy=POLICY.copy(), held=expected_rows, marker_created=created,
                marker_verified=True, source_unchanged=True, current_binding=True,
                runtime_reference_count=len(runtime["direct_references"]),
                installed_legacy_sources=runtime["retired_code_present"],
                structure_verified=True,
                external_backup_verified=False, **DENY)


def review(candidate, *, expected_rows, record=False):
    """Recheck all inputs on every invocation. Never replace a stale decision."""
    try:
        return _review(candidate, expected_rows, record)
    except (ValueError, TypeError, OSError, sqlite3.Error, RuntimeError, MemoryError, OverflowError):
        pass
    raise ValueError("retirement check failed")


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("invalid arguments")


def main(argv=None):
    parser = _Parser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--candidate", required=True, action="append")
    parser.add_argument("--expected-rows", required=True, type=int, action="append")
    parser.add_argument("--record-in-place", action="store_true",
                        help="record an already authorized indefinite retention decision")
    try:
        args = parser.parse_args(argv)
        _require(len(args.candidate) == len(args.expected_rows) == 1)
        result = review(args.candidate[0],
                        expected_rows=args.expected_rows[0], record=args.record_in_place)
    except ValueError:
        result = dict(marker_verified=False, action="review_required", **DENY)
    print(json.dumps(result, allow_nan=False, sort_keys=True))
    return 0 if result["marker_verified"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
