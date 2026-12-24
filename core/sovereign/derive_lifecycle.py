"""Serialize service startup/teardown. An obsolete instance cannot be restarted."""
from __future__ import annotations

import asyncio
from functools import wraps


def _lock(service):
    if not hasattr(service, "_lifecycle_lock"):
        service._lifecycle_lock = asyncio.Lock()
    return service._lifecycle_lock


def initialize(fn):
    @wraps(fn)
    async def start(service):
        async with _lock(service):
            if service.ready or service.closed or service._stopping:
                return
            # Cancelling an executor await cannot stop its SQLite constructor.
            # Let construction settle, then clean up the exact instance.
            task = asyncio.create_task(fn(service))
            try:
                await asyncio.shield(task)
                if service._stopping:
                    service.ready = False
            except BaseException:
                service._stopping = True
                await asyncio.gather(task, return_exceptions=True)
                await service.terminate.__wrapped__(service)
                raise
    return start


def terminate(fn):
    @wraps(fn)
    async def stop(service):
        service._stopping = True
        service.ready = False
        if getattr(service, "engine", None) is not None:
            service.engine.closed = True
        async with _lock(service):
            if service.closed and not service.tasks:
                return
            task = asyncio.create_task(fn(service))
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                await task
                raise
            finally:
                service.tasks[:] = [t for t in service.tasks if not t.done()]
    return stop


def rest_blocked(core, session, now):
    """A fresh, still-owned explicit sleep signal can withhold a tick, never grant it."""
    from . import baseline, panel_emotion
    try:
        if core.cfg.get("baseline_enabled") is not True or not baseline._scope_allowed(core, session.umo):
            return False
        rows = getattr(core, "_panel_emotion", {}).get(session.umo, ())
        if not rows:
            return False
        row = rows[-1]
        if not row.source.matches(session, panel_emotion._identity(core, baseline._persona(core))):
            return False
        sample = row.sample
        if row.reuse_error(now) or not sample.rechecked:
            return False
        service = sample._service_ref() if sample._service_ref else None
        if service is None:
            return False
        from .fish_heart_bridge import _allows, _call, PLUGIN
        cfg = core.context.get_config(umo=session.umo)
        meta = core.context.get_registered_star(PLUGIN)
        if (not _allows(cfg.get("plugin_set", ["*"])) or PLUGIN in cfg.get("disabled_plugins", [])
                or getattr(meta, "activated", False) is not True or getattr(meta, "star_cls", None) is not service):
            return False
        caps = _call(service, "fish_heart_capabilities")
        sleep = sample.sleep or {}
        return (caps.get("enabled") is True and caps.get("sleep") is True
                and sleep.get("state") == "asleep" and sleep.get("asleep") is True)
    except Exception:
        return False


def scope_changed(host, before, after):
    """Invalidate pending reads immediately. Journal invalidation stays on the ordered writer."""
    fields = ("enabled", "shadow_mode", "takeover_all", "takeover_groups", "exclude_groups",
              "narrative_enabled", "narrative_sessions", "narrative_all_groups", "narrative_private_chat_enabled")
    if before is None or not any(getattr(before, k, None) != getattr(after, k, None) for k in fields):
        return
    core = getattr(host, "sovereign", None)
    for name in ("internal_world", "internal_horizons", "internal_learning"):
        service = getattr(core, name, None)
        if service is None:
            continue
        if name == "internal_world":
            service._epoch = getattr(service, "_epoch", 0) + 1
            rt = getattr(service, "world", None)
            if rt is not None and hasattr(rt, "_generation"):
                rt._generation += 1
        engine = getattr(service, "engine", None)
        if engine is not None:
            engine.generation = getattr(engine, "generation", 0) + 1
    manager = getattr(host, "narrative", None)
    if manager is not None and hasattr(manager, "invalidate_pending"):
        manager.invalidate_pending(after)
