"""Serialize writes through the host saver and publish the verified runtime snapshot."""
from __future__ import annotations

import asyncio
from copy import deepcopy
import hmac
import inspect
import json
import secrets

_PERSONA = frozenset("sovereign_persona_inject_" + part for part in ("logic", "language", "planner", "jev"))
_COOKIE = "sovereign_horizons_bilibili_shared_cookie"
_JITTER = "sovereign_horizons_bilibili_poll_jitter_max"
_PRIVATE_KEYS = {"persona": _PERSONA, "bilibili": frozenset((_COOKIE, _JITTER))}
_PROCESS_KEY = secrets.token_bytes(32)
_ABSENT = object()


class ConfigConflict(ValueError):
    """A section has changed since its editor was opened."""


def revision(plugin, section):
    # Compare the editor's version without exposing even a bare digest of a credential.
    config = plugin.config
    rows = [(k, config.get(k)) for k in sorted(_PRIVATE_KEYS[section])]
    return hmac.digest(_PROCESS_KEY, json.dumps(rows, ensure_ascii=True).encode(), "sha256").hex()


async def _write(host):
    saver = getattr(host.config, "save_config", None)
    if not callable(saver):
        saver = getattr(host, "save_config", None)
    if not callable(saver):
        return False
    result = saver()
    if inspect.isawaitable(result):
        result = await result
    if result is False:
        raise RuntimeError("save_config returned false")
    return True


async def commit_locked(host, patch, publish, restore=None):
    """Caller owns _config_lock. Validate before mutation and never rebuild unrelated keys."""
    absent = _ABSENT
    before = {k: host.config.get(k, absent) for k in patch}
    before = {k: deepcopy(v) if v is not absent else absent for k, v in before.items()}
    host._config_save_in_progress = True
    persisted = False
    published = False
    try:
        for key, value in patch.items():
            try:
                host.config[key] = deepcopy(value)
            except Exception as exc:
                raise RuntimeError(f"failed to set {key}: {type(exc).__name__}") from exc
        persisted = await _write(host)
        host._config_save_in_progress = False
        published = True
        publish()
        if persisted:
            host._config_persistence_uncertain = False
        return persisted
    except BaseException as failure:
        for key, value in before.items():
            if value is absent:
                host.config.pop(key, None)
            elif host.config.get(key, absent) != value:
                host.config[key] = value
        host._config_save_in_progress = False
        try:
            if published and restore:
                restore()
        finally:
            if persisted or isinstance(failure, asyncio.CancelledError):
                # A cancelled asynchronous saver may already have replaced the file.
                # Reapply the previous snapshot while our existing lock is still held.
                host._config_persistence_uncertain = True
                try:
                    restored = await asyncio.wait_for(_write(host), timeout=1.0)
                except (Exception, asyncio.CancelledError):
                    # Preserve the original failure. A saver that never confirms is
                    # not evidence that the previous version is durable.
                    pass
                else:
                    host._config_persistence_uncertain = not restored
        raise
    finally:
        host._config_save_in_progress = False


def _section_targets(host, updates):
    core = getattr(host, "sovereign", None)
    cfg = getattr(core, "cfg", None)
    if isinstance(cfg, dict):
        yield cfg, {k.removeprefix("sovereign_"): v for k, v in updates.items()}
    if _COOKIE in updates or _JITTER in updates:
        service = getattr(core, "internal_horizons", None)
        for owner in (service, getattr(service, "engine", None)):
            target = getattr(owner, "config", None)
            if isinstance(target, dict):
                yield target, {k.removeprefix("sovereign_horizons_"): v for k, v in updates.items()}


async def save_section(host, section, updates, expected=None):
    if section not in _PRIVATE_KEYS or not updates or not set(updates) <= _PRIVATE_KEYS[section]:
        raise ValueError("无可保存的专页字段")
    lock = getattr(host, "_config_lock", None)
    if lock is None:
        lock = host._config_lock = asyncio.Lock()
    async with lock:
        if getattr(host, "_shutting_down", False):
            raise RuntimeError("plugin is shutting down")
        if expected is not None and (not isinstance(expected, str) or not expected.isascii()
                                     or not hmac.compare_digest(revision(host, section), expected)):
            raise ConfigConflict("配置冲突，请重新读取本页后再保存")
        targets = list(_section_targets(host, updates))
        old = [(mapping, {k: mapping.get(k, _ABSENT) for k in change})
               for mapping, change in targets]

        def publish():
            for mapping, change in targets:
                for k, v in change.items():
                    if k == "bilibili_shared_cookie" and not v:
                        mapping.pop(k, None)
                    else:
                        mapping[k] = v
            # Keep any unrelated host changes pending the next regular sync.
            snapshot = getattr(host, "_config_source_snapshot", None)
            if isinstance(snapshot, dict):
                snapshot.update(updates)

        def restore():
            for mapping, change in old:
                for k, v in change.items():
                    if v is _ABSENT:
                        mapping.pop(k, None)
                    else:
                        mapping[k] = v

        persisted = await commit_locked(host, updates, publish, restore)
        return revision(host, section), persisted
