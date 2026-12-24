"""Pre-sealing audit. No seal, restore-to-service, or permission switch exists.

Run this file without arguments for a static inventory of this checkout only.
For acceptance, pass bytes of a closed anonymized sample and its independent
digest to preflight(). All generated files stay in a fresh temporary directory.
"""
from __future__ import annotations

import ast
import base64
from collections import Counter
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import tempfile

if __package__:
    from . import learn13_archive as legacy
else:
    import learn13_archive as legacy


LEGACY = re.compile(r"(?:^|[./\\])learning(?:[./\\]|$)")
TABLE = re.compile(r"\b(?:learning_traits|learning_trait_revisions|memories_fts|memory_fts|"
                   r"privacy_hides|memory_settings)\b|\b(?:FROM|JOIN|INTO|UPDATE|TABLE)\s+"
                   r"(?:IF NOT EXISTS\s+)?[\"'\x60\[]?(?:memories|evidence|review_queue)\b", re.I)
SYMBOLS = {"LearningService", "MemoryStore", "LearningStore", "LearningTrait", "MemoryService"}
PENDING = (
    "external_plugins_and_jobs_unchecked", "dynamic_loading_and_non_python_unverified",
    "real_inventory_and_backup_restore_unverified", "consent_and_withdrawals_require_review",
    "sealing_not_authorized",
)


def scan_python(source):
    """Return line numbers and categories only. Never import scanned code."""
    tree = ast.parse(source)
    hits = set()
    for node in ast.walk(tree):
        line = getattr(node, "lineno", 0)
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            base = getattr(node, "module", None) or ""
            for item in node.names:
                name = ".".join((base, item.name))
                if LEGACY.search(name) or item.name in SYMBOLS:
                    hits.add(("legacy_import", line))
                elif "learning_derive" in name.split("."):
                    hits.add(("active_import", line))
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "attr", getattr(node.func, "id", ""))
            if name in ("__import__", "import_module"):
                arg = node.args[0] if node.args else None
                if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
                    hits.add(("dynamic_unknown", line))
                elif LEGACY.search(arg.value):
                    hits.add(("legacy_dynamic", line))
            if name in SYMBOLS:
                hits.add(("legacy_constructor", line))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if TABLE.search(node.value):
                hits.add(("legacy_storage", line))
            if re.search(r"\bsovereign[./\\]learning(?:[./\\]|$)", node.value):
                hits.add(("legacy_literal", line))
    return sorted(hits)


def _linked(path):
    return path.is_symlink() or getattr(path, "is_junction", lambda: False)()


def dependencies():
    root = Path(__file__).resolve().parents[1]
    findings, skipped = [], []
    scanned = Counter()
    tree_digest = hashlib.sha256()

    def failed(exc):
        skipped.append(Path(exc.filename).relative_to(root).as_posix())

    for directory, dirs, files in os.walk(root, onerror=failed):
        folder = Path(directory)
        dirs.sort()
        for name in dirs.copy():
            path = folder / name
            if name.startswith(".") or name in ("__pycache__", "node_modules", "data", "config"):
                dirs.remove(name)
            elif _linked(path):
                dirs.remove(name)
                skipped.append(path.relative_to(root).as_posix())
        for filename in sorted(files):
            if not filename.endswith(".py"):
                continue
            path = folder / filename
            rel = path.relative_to(root).as_posix()
            area = ("test" if rel.startswith(("tests/", "integration/")) else
                    "tool" if rel.startswith(("scripts/", "tools/")) else "runtime")
            try:
                if _linked(path) or not path.is_file() or path.stat().st_nlink != 1:
                    skipped.append(rel)
                    continue
                data = path.read_bytes()
                hits = scan_python(data)
            except (OSError, SyntaxError, ValueError, RecursionError, UnicodeError):
                skipped.append(rel)
                continue
            scanned[area] += 1
            tree_digest.update(legacy.encode([rel, hashlib.sha256(data).hexdigest()]))
            if rel.startswith("core/sovereign/learning/") or rel == "core/sovereign/learning.py":
                hits.append(("legacy_package", 1))
            for kind, line in hits:
                findings.append(dict(area=area, kind=kind, file=rel, line=line))
    blockers = list(PENDING)
    if skipped or not scanned["runtime"]:
        blockers.append("incomplete_scan")
    if any(h["area"] == "runtime" and h["kind"].startswith("legacy_") for h in findings):
        blockers.append("possible_runtime_dependency")
    if any(h["area"] == "runtime" and h["kind"] == "dynamic_unknown" for h in findings):
        blockers.append("review_dynamic_calls")
    return dict(python_sha256=tree_digest.hexdigest(), scanned=dict(scanned), skipped=skipped,
                findings=findings, unresolved=blockers, seal_allowed=False, import_allowed=False)


def _restore_rows(path, payload):
    """Restore quarantined values to anonymous columns only. No imported SQL or indexes."""
    def decode(cell):
        if isinstance(cell, dict):
            if set(cell) != {"base64"}:
                raise ValueError("unexpected cell type")
            return base64.b64decode(cell["base64"], validate=True)
        return cell

    def typed(rows):
        # Multiplicity, column order and SQLite storage classes all matter.
        return Counter(tuple((type(v), v) for v in row) for row in rows)

    restored = 0
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source, closing(
            sqlite3.connect(":memory:")) as scratch:
        source.execute("PRAGMA query_only=ON")
        source.execute("PRAGMA trusted_schema=OFF")
        for table, rows in payload.items():
            if table not in legacy.COLUMNS:
                raise ValueError("unexpected table")
            cursor = source.execute(f'SELECT * FROM "{table}"')
            names = [col[0] for col in cursor.description]
            columns = ",".join(f"c{i}" for i in range(len(names)))
            slots = ",".join("?" for _ in names)
            scratch.execute(f'CREATE TABLE "{table}"({columns})')
            for row in rows:
                if row.keys() != set(names):
                    raise ValueError("column mismatch")
                scratch.execute(f'INSERT INTO "{table}" VALUES({slots})', tuple(decode(row[k]) for k in names))
            if typed(cursor) != typed(scratch.execute(f'SELECT * FROM "{table}"')):
                raise ValueError("restored values differ")
            restored += len(rows)
    return restored


def _roundtrip(path, checksum, directory):
    report = legacy.inspect_sample(path, expected_sha256=checksum)
    tables = legacy.read_sample(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA trusted_schema=OFF")
        omitted = sum(name not in legacy.COLUMNS for (name,) in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))
    out = legacy.rehearse(path, directory)
    first = out.read_bytes()
    if legacy.rehearse(path, directory) != out or out.read_bytes() != first:
        raise ValueError("non-idempotent export")
    verified = legacy.inspect_sample(path, expected_sha256=checksum, archive=out)
    restored = json.loads(first)
    if (restored["quarantined"] is not True or restored["import_allowed"] is not False
            or restored["tables"] != tables or restored["inventory"] != legacy.inventory(tables)):
        raise ValueError("quarantine round-trip mismatch")
    restored_rows = _restore_rows(path, restored["tables"])
    for _ in range(2):
        legacy.rehearse(path, directory, undo=True)
        if out.exists() or set(directory.iterdir()) != {path}:
            raise ValueError("rollback incomplete")
    rebuilt = legacy.rehearse(path, directory)
    if rebuilt.read_bytes() != first or legacy.inspect_sample(
            path, expected_sha256=checksum, archive=rebuilt) != verified:
        raise ValueError("replay mismatch")
    legacy.rehearse(path, directory, undo=True)
    if out.exists() or legacy.inspect_sample(path, expected_sha256=checksum) != report:
        raise ValueError("source or rollback mismatch")
    return dict(verified, omitted_tables=omitted, rollback_verified=True, replay_verified=True,
                archive_retained=False, restored_rows=restored_rows, seal_allowed=False)


def preflight(sample: bytes, *, expected_sha256, anonymized=False):
    if (anonymized is not True or type(sample) is not bytes or len(sample) > 32 * 1024 * 1024
            or sample[:16] != b"SQLite format 3\0" or sample[18:20] != b"\x01\x01"
            or hashlib.sha256(sample).hexdigest() != expected_sha256):
        raise ValueError("expected pinned, closed anonymized sample")
    with tempfile.TemporaryDirectory(prefix="learn15-") as tmp:
        directory = Path(tmp).resolve()
        path = directory / "learn15-legacy.db"
        with path.open("xb") as stream:
            stream.write(sample)
        result = _roundtrip(path, expected_sha256, directory)
    audit = dependencies()
    unresolved = audit["unresolved"].copy()
    for key in ("warnings", "missing_tables", "omitted_tables"):
        if result[key]:
            unresolved.append("sample_" + key)
    if any(result["reasons"].values()):
        unresolved.append("quarantined_rows_require_individual_review")
    if not result["counts"].get("evidence"):
        unresolved.append("no_sample_evidence")
    return dict(result, dependencies=audit, unresolved=unresolved)


if __name__ == "__main__":
    print(legacy.encode(dependencies()).decode("utf-8"))
