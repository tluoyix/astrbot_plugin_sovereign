"Map host-bound group sessions into the three embedded services."

from __future__ import annotations

import re

_GROUP = re.compile(r"[^:\s|,*，]+(?::[^:\s|,*，]+)*:GroupMessage:([^:\s|,*，]+)")


def valid(umo, group, account):
    match = _GROUP.fullmatch(umo) if isinstance(umo, str) and len(umo) <= 256 else None
    return bool(match and umo.count(":GroupMessage:") == 1 and match[1] == str(group)
                and str(account or "").strip())


def configure(core, config):
    config = config if isinstance(config, dict) else {}
    core._all_groups = bool(config.get("enable", True) and config.get("takeover_all"))
    raw = config.get("exclude_groups") or ()
    core._scope_excluded = {str(g).strip() for g in (raw.split(",") if isinstance(raw, str) else raw)}


def groups(core):
    """Do not expand a group number across adapters or use a display name as an ID."""
    host = getattr(core, "expression_host", None)
    allow = set(getattr(core, "_takeover_groups", ()))
    excluded = getattr(core, "_scope_excluded", ())
    all_groups = getattr(core, "_all_groups", False)
    out = []
    for key, rt in getattr(host, "_sessions", {}).items():
        if (rt.scope_kind != "group" or key != rt.umo or rt.session_key != key
                or not valid(key, rt.group_id, rt.bot_id)
                or rt.group_id in excluded or not (all_groups or rt.group_id in allow)):
            continue
        out.append(key)
    return out


def conflict(host, key, account):
    runtime = host._sessions.get(key)
    return bool(runtime and runtime.scope_kind == "group" and runtime.bot_id and account
                and str(account) != str(runtime.bot_id))


def refresh(host, *, removed=""):
    """Apply only membership changes. Ordinary events never scan the job database."""
    core = getattr(host, "sovereign", None)
    if core is None or not hasattr(core, "_scope_excluded") or getattr(core, "_closing", False):
        return
    from .settings import _update_children

    _update_children(core, {"takeover_groups"}, membership_only=True)
    if removed:
        engine = getattr(core.internal_horizons, "engine", None)
        if engine is not None:
            from .horizons_derive.core import feedback_access
            try:
                feedback_access.invalidate(engine, umo=removed)
            except Exception:
                engine._feedback_fault = True
                from astrbot.api import logger
                logger.warning("[Sovereign] Feedback disabled after session removal failed")
