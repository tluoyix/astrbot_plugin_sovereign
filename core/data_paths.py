"""Stable host-owned storage with non-destructive legacy file preservation."""
from __future__ import annotations

from astrbot.api import logger
import os
import shutil
import tempfile
from pathlib import Path

PLUGIN_NAME = "astrbot_plugin_sovereign"


def _copy_missing(source: Path, target: Path) -> None:
    """Publish a complete copy atomically, never replace an existing target.

    Filesystems without hard links fail explicitly. A replace fallback could
    destroy a concurrent writer; direct exclusive copying exposes partial data.
    """
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            temporary = Path(stream.name)
            with source.open("rb") as original:
                shutil.copyfileobj(original, stream)
        try:
            os.link(temporary, target)
        except FileExistsError:
            pass
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def resolve_data_root(legacy_dir: Path) -> Path:
    """Use AstrBot's persistent plugin directory; preserve old memory files.

    The fallback supports offline unit doubles and old SDKs lacking StarTools.
    Real host directory failures propagate instead of silently changing storage.
    """
    legacy_dir = Path(legacy_dir)
    try:
        from astrbot.api.star import StarTools
    except ImportError:
        legacy_dir.mkdir(parents=True, exist_ok=True)
        return legacy_dir
    getter = getattr(StarTools, "get_data_dir", None)
    if not callable(getter):
        legacy_dir.mkdir(parents=True, exist_ok=True)
        return legacy_dir
    target = Path(getter(PLUGIN_NAME)).resolve()
    target.mkdir(parents=True, exist_ok=True)
    if legacy_dir.resolve() == target or not legacy_dir.is_dir():
        return target
    for source in legacy_dir.iterdir():
        if (source.suffix != ".json" or not source.name.startswith(("mood_", "notebook_"))
                or source.is_symlink() or not source.is_file()):
            continue
        destination = target / source.name
        if destination.exists():
            continue
        try:
            _copy_missing(source, destination)
        except OSError as exc:
            logger.error("Legacy memory migration failed; refusing to switch data directory type=%s", type(exc).__name__)
            raise
    return target


def seed_runtime_state(target: Path, *sources: Path) -> None:
    """Import a still-present local state file once, without overwriting host data."""
    from .sovereign.prepare_state_upgrade import decode_state

    if target.exists() or target.is_symlink():
        return
    for old in sources:
        if old == target or old.is_symlink() or not old.is_file():
            continue
        try:
            saved = decode_state(old.read_bytes())
        except (ValueError, OSError):
            logger.warning("[Sovereign] Unreadable legacy state left untouched")
            return
        if saved:
            _copy_missing(old, target)
        return
