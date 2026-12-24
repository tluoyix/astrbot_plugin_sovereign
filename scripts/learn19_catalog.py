"""Count legacy backup candidates under explicitly named project backup locations.

Only filesystem metadata and ZIP central directories are inspected. Never open
members, follow links, extract archives or treat a filename as a verified backup.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import stat
import zipfile

if __package__:
    from . import learn18_inventory as inventory
else:
    import learn18_inventory as inventory


MAX_FILES = 30000
MAX_DEPTH = 8
MAX_ZIP = 64 * 1024 * 1024
SKIP = {"attachments", "cache", "logs", "__pycache__", "node_modules", ".git", ".venv", "venv"}


def classify(name):
    name = name.lower()
    if name.endswith((*inventory.SIDECARS, "-wal2")):
        return "journal"
    if name in inventory.LEGACY_NAMES:
        return "legacy_name"
    if name in inventory.ACTIVE_NAMES:
        return "other_known_store"
    if re.fullmatch(r"(?:learning|dynamics_memory)[.]db[._-].+", name):
        return "legacy_name_with_suffix"
    if name.endswith((".zip", ".7z", ".tar", ".rar", ".tgz", ".gz", ".xz", ".bz2")):
        return "archive"
    if re.search(r"[.](?:db3?|sqlite3?|bak|backup)(?:$|[._-])", name):
        return "possible_copy"
    return None


def catalog(locations):
    paths = list(locations)
    if not paths:
        raise ValueError("explicit project folder or ZIP required")
    seen, files, members, limits = set(), Counter(), Counter(), Counter()
    remaining = MAX_FILES
    zips = 0

    def archive(path, info):
        nonlocal remaining, zips
        if info.st_size > MAX_ZIP:
            limits["oversized_zip"] += 1
            return
        local = Counter()
        try:
            with zipfile.ZipFile(path, "r") as store:
                for entry in store.infolist():
                    if remaining <= 0:
                        limits["entry_limit"] += 1
                        return
                    remaining -= 1
                    if entry.is_dir():
                        continue
                    kind = classify(entry.filename.replace(chr(92), "/").split("/")[-1])
                    if kind:
                        local[kind] += 1
            after = path.lstat()
            if (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns) != (
                    after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
                limits["changing_zip"] += 1
                return
        except (OSError, ValueError, zipfile.BadZipFile, NotImplementedError, OverflowError):
            limits["unreadable_zip"] += 1
            return
        members.update(local)
        zips += 1
        if local["archive"]:
            limits["nested_archive"] += local["archive"]

    def visit(path, depth):
        nonlocal remaining
        if depth > MAX_DEPTH:
            limits["depth_limit"] += 1
            return
        if remaining <= 0:
            limits["entry_limit"] += 1
            return
        remaining -= 1
        try:
            info = path.lstat()
            if inventory._link(info) or not info.st_ino:
                limits["indirect"] += 1
                return
            key = info.st_dev, info.st_ino
            if key in seen:
                return
            seen.add(key)
            if stat.S_ISDIR(info.st_mode):
                if path.name.lower() in SKIP:
                    limits["excluded_directory"] += 1
                    return
                for child in path.iterdir():
                    visit(child, depth + 1)
                    if remaining <= 0:
                        limits["entry_limit"] += 1
                        return
            elif stat.S_ISREG(info.st_mode):
                kind = classify(path.name)
                if kind:
                    files[kind] += 1
                if info.st_nlink != 1:
                    limits["hard_link"] += 1
                elif path.suffix.lower() == ".zip":
                    archive(path, info)
                elif kind == "archive":
                    limits["other_archive"] += 1
        except OSError:
            limits["unreadable"] += 1

    for location in paths:
        try:
            root = inventory._plain(location)
        except (ValueError, OSError):
            limits["unavailable_root"] += 1
            continue
        if root == Path(root.anchor):
            raise ValueError("explicit project folder required")
        visit(root, 0)
    return dict(requested_locations=len(paths), files_by_kind=dict(files),
                zip_directories_checked=zips, members_by_kind=dict(members), limitations=dict(limits),
                file_metadata_only=True, archive_members_opened=False, absence_proven=False,
                external_backup_verified=False, seal_allowed=False, import_allowed=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--location", type=Path, action="append", required=True)
    args = parser.parse_args()
    try:
        result = catalog(args.location)
    except (OSError, ValueError):
        parser.error("invalid inventory scope")
    print(json.dumps(result, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
