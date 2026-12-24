"""Read-only aggregate inventory for a quiescent copy of the retired unified store.

No settings, service or plugin is loaded. Discovery uses file metadata only.
Only an explicitly supplied candidate can be opened, and only for aggregate
counts. Use --candidate for a known inactive learning.db or an explicitly
identified renamed copy. Never use it on a live database or the active
learning.sqlite3. No import, export, backup, checkpoint or seal operation.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3
import stat

if __package__:
    from .learn17_archive import TABLES
else:
    from learn17_archive import TABLES


# The internal v2 adapter used learning.db despite a different standalone default.
LEGACY_NAMES = frozenset(("learning.db", "dynamics_memory.db"))
ACTIVE_NAMES = frozenset(("learning.sqlite3", "dynamics_world.db", "horizons.sqlite3",
                          "decision-learning.sqlite3", "series-telemetry.sqlite3",
                          "narrative-delivery.sqlite3", "chat_dynamics.db"))
AUXILIARY = ("chronicle_events", "chronicle_culture", "chronicle_volumes", "chronicle_biographies",
             "memory_settings", "social_relations", "social_members")
SIDECARS = ("-wal", "-shm", "-journal")
ROOTS = ("astrbot_plugin_sovereign", "astrbot_plugin_chat_dynamics", "dynamics_memory",
         "astrbot_plugin_dynamics_memory", "astrbot_plugin_dynamics_learning")
MAX_ENTRIES = 20000
MAX_DEPTH = 6
MAX_BYTES = 512 * 1024 * 1024


def _link(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def _plain(path):
    path = Path(path).absolute()
    if ".." in path.parts or any(_link(part.lstat()) for part in (*reversed(path.parents), path)):
        raise ValueError("indirect path")
    return path


def _stamp(path):
    info = _plain(path).lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not 0 < info.st_size <= MAX_BYTES
            or path.name.lower() in ACTIVE_NAMES or path.suffix.lower() not in (".sqlite", ".sqlite3", ".db")):
        raise ValueError("not an eligible legacy candidate")
    for ending in SIDECARS:
        try:
            path.with_name(path.name + ending).lstat()
        except FileNotFoundError:
            continue
        raise ValueError("journal present")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def discover(plugin_data):
    """Find historical owners and possible backups. Never traverse unrelated plugins."""
    base = _plain(plugin_data)
    counts, skipped = Counter(), Counter()
    budget = MAX_ENTRIES
    seen = 0
    if not base.is_dir():
        raise ValueError("missing directory")

    def visit(folder, depth):
        nonlocal budget
        if depth > MAX_DEPTH:
            skipped["depth_limit"] += 1
            return
        try:
            for entry in folder.iterdir():
                if budget <= 0:
                    skipped["entry_limit"] += 1
                    return
                budget -= 1
                info = entry.lstat()
                name = entry.name.lower()
                if _link(info):
                    skipped["link"] += 1
                elif stat.S_ISDIR(info.st_mode):
                    if name not in ("attachments", "cache", "logs", "__pycache__", "node_modules"):
                        visit(entry, depth + 1)
                elif stat.S_ISREG(info.st_mode):
                    if name in LEGACY_NAMES:
                        counts[name] += 1
                    elif name in ACTIVE_NAMES:
                        counts["other_known_store"] += 1
                    elif name.endswith(SIDECARS):
                        counts["sidecar"] += 1
                    elif re.search(r"[.](db|sqlite3?|bak|zip|7z|tar|gz|backup)(?:$|[._-])", name):
                        counts["renamed_or_backup"] += 1
        except OSError:
            skipped["unreadable"] += 1

    for entry in base.iterdir():
        name = entry.name.lower()
        if name not in ROOTS and not any(
                name.startswith(owner + suffix) for owner in ROOTS
                for suffix in (".v1-bak", ".bak", "-bak", "_bak", "-backup", "_backup", ".backup")):
            continue
        try:
            info = entry.lstat()
            if _link(info) or not stat.S_ISDIR(info.st_mode):
                skipped["indirect_root"] += 1
                continue
        except OSError:
            skipped["unreadable"] += 1
            continue
        seen += 1
        visit(entry, 0)
    return dict(owner_directories=seen, by_kind=dict(counts), skipped=dict(skipped),
                metadata_only=True, absence_proven=False, seal_allowed=False, import_allowed=False)


def _summary(db):
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("PRAGMA query_only=ON")
    db.execute("BEGIN")
    # Do not read auxiliary tables until all legacy identity columns are verified.
    objects = dict(db.execute("SELECT name,type FROM sqlite_schema WHERE type IN ('table','view')"))
    for name, columns in TABLES.items():
        if objects.get(name) != "table":
            raise ValueError("missing retired table")
        info = db.execute(f"PRAGMA main.table_xinfo({name})").fetchall()
        if any(row[6] for row in info) or [row[1] for row in info] != columns.split():
            raise ValueError("wrong schema")
    types = {r[1]: r[2] for r in db.execute("PRAGMA main.table_list") if r[0] == "main"}
    names = [*TABLES, *(name for name in AUXILIARY if name in objects)]
    if any(types.get(name) != "table" for name in names):
        raise ValueError("ordinary tables required")

    # All queries return numbers. Do not load user text, names, IDs, embeddings,
    # settings or authorization documents into Python, even for rejected records.
    counts = {name: db.execute(f"SELECT count(*) FROM main.{name}").fetchone()[0] for name in names}
    missing = [name for name in AUXILIARY if name not in objects]
    groups = db.execute("""
        SELECT count(*), coalesce(sum(n),0), coalesce(sum(unbound),0),
               coalesce(sum(hidden),0), coalesce(sum(processed),0)
        FROM (
            SELECT count(*) n, sum(CASE WHEN trim(umo)='' OR trim(persona_id)='' OR trim(sender_id)=''
                       OR umo IS NULL OR persona_id IS NULL OR sender_id IS NULL THEN 1 ELSE 0 END) unbound,
                   sum(CASE WHEN hidden=0 THEN 0 ELSE 1 END) hidden,
                   sum(CASE WHEN extracted=1 THEN 1 ELSE 0 END) processed
            FROM main.evidence GROUP BY umo, persona_id, sender_id
        )
    """).fetchone()
    if groups[1] != counts["evidence"]:
        raise ValueError("group totals changed")
    blank = {
        key: db.execute(f"SELECT count(*) FROM main.evidence WHERE {key} IS NULL OR trim({key})=''").fetchone()[0]
        for key in ("umo", "persona_id", "sender_id", "message_id")
    }
    return dict(blank_identifiers=blank, ordinary_tables=counts, missing_auxiliary=missing, total_rows=sum(counts.values()),
                evidence_groups=groups[0], evidence_rows=groups[1], incomplete_identity=groups[2],
                hidden_or_unknown=groups[3], extracted=groups[4],
                full_text_indexes=sum(types.get(n) == "virtual" for n in ("evidence_fts", "memories_fts")),
                schema_matched=True, seal_allowed=False, import_allowed=False, permission_inferred=False)


def inventory(candidate):
    path = Path(candidate).absolute()
    before = _stamp(path)
    # Immutable mode suppresses WAL/SHM creation. Only use with a quiescent
    # candidate. Recheck its identity, metadata and journals after closing.
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0)) as db:
        result = _summary(db)
    if _stamp(path) != before:
        raise ValueError("candidate changed")
    return dict(result, bytes=before[2], metadata_unchanged=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    task = parser.add_mutually_exclusive_group(required=True)
    task.add_argument("--plugin-data", type=Path, help="metadata only, current and historical plugin folders")
    task.add_argument("--candidate", type=Path, help="aggregate counts only on a known inactive legacy database")
    args = parser.parse_args()
    try:
        result = discover(args.plugin_data) if args.plugin_data is not None else inventory(args.candidate)
    except (ValueError, OSError, sqlite3.Error, RecursionError, OverflowError):
        parser.error("unverified or changing input, no inventory available")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
