"""Apply a settings change in one event-loop turn. Never start a second plugin."""
from __future__ import annotations

import asyncio
import copy
import weakref

_SCOPE = {"enable", "shadow_mode", "takeover_all", "takeover_groups", "exclude_groups",
          "peer_shadow_sessions", "sovereign_mode", "sovereign_dry_run",
          "sovereign_chain_merge", "sovereign_group_allow", "sovereign_self_name"}
_PROTECTED = _SCOPE | {"sovereign_persona_id", "sovereign_persona_text",
                       "sovereign_inject_plugin_allow", "sovereign_plugin_set_enabled",
                       "sovereign_inject_guard_enabled", "sovereign_inject_allow_tools",
                       "sovereign_inject_deny_tools"}
_TICK = {"sovereign_tick_enabled", "sovereign_tick_interval"}


def base_groups(config):
    """Keep basic intake and the narrower speaking scope independent."""
    if not isinstance(config, dict) or config.get("enable", True) is False:
        return []
    def normalized(raw):
        items = raw.split(",") if isinstance(raw, str) else raw or ()
        return [str(g).strip() for g in items if str(g).strip()]
    excluded = set(normalized(config.get("exclude_groups")))
    return list(dict.fromkeys(g for g in normalized(config.get("takeover_groups")) if g not in excluded))


def _settings(service):
    seen = set()
    for obj in (service, getattr(service, "engine", None)):
        values = getattr(obj, "config", None)
        if isinstance(values, dict) and id(values) not in seen:
            seen.add(id(values))
            yield values


def _update_children(core, changes, *, membership_only=False):
    if not changes.intersection(_SCOPE | {
        "sovereign_expression_examples", "sovereign_expression_style_enabled",
        "sovereign_persona_id", "sovereign_persona_text", "sovereign_horizons_bilibili_shared_cookie",
        "sovereign_horizons_bilibili_poll_jitter_max",
    }):
        return
    scope = bool(changes & _SCOPE)
    learner = core.internal_learning
    if learner is not None and (scope or changes.intersection({
            "sovereign_expression_examples", "sovereign_expression_style_enabled"})):
        from .learning_derive.core.phrasing import parse_examples
        incoming = core._learning_config()
        engine = getattr(learner, "engine", None)
        old = set(learner.config.get("sessions", ()))
        fields = ["expression_style_enabled", "expression_examples"]
        if scope:
            fields.extend(("sessions", "sessions_allowlist_empty", "expression_sessions"))
        for values in _settings(learner):
            for key in fields:
                values[key] = copy.deepcopy(incoming[key])
        versions = getattr(engine, "scope_generations", None)
        if scope and isinstance(versions, dict):
            for session in old.symmetric_difference(incoming["sessions"]):
                versions[session] = versions.get(session, 0) + 1
                bump = getattr(engine, "bump_projection_generation", None)
                if callable(bump):
                    bump(session)
        expressions = getattr(engine, "expressions", None)
        if expressions is not None and not membership_only:
            expressions.manual = parse_examples(incoming["expression_examples"])
    if core.internal_horizons is not None:
        hz = core._horizons_config()
        for values in _settings(core.internal_horizons):
            if scope:
                values["sessions"] = list(hz["sessions"])
                values["sessions_allowlist_empty"] = hz["sessions_allowlist_empty"]
            if "sovereign_horizons_bilibili_shared_cookie" in changes:
                if "bilibili_shared_cookie" in hz:
                    values["bilibili_shared_cookie"] = hz["bilibili_shared_cookie"]
                else:
                    values.pop("bilibili_shared_cookie", None)
            if "sovereign_horizons_bilibili_poll_jitter_max" in changes:
                values["bilibili_poll_jitter_max"] = hz["bilibili_poll_jitter_max"]
        engine = getattr(core.internal_horizons, "engine", None)
        if not membership_only and engine is not None and (scope or changes.intersection({"sovereign_persona_id", "sovereign_persona_text"})):
            from .horizons_derive.core import feedback_access
            if getattr(core, "expression_host", None) is not None:
                engine._feedback_owner = weakref.ref(core)
            feedback_access.invalidate(engine, identity_changed=bool(
                changes.intersection({"sovereign_persona_id", "sovereign_persona_text"})))
    world = core.internal_world
    if world is not None and (scope or "sovereign_persona_id" in changes):
        raw = core._world_config()
        patch = {k: raw[k] for k in ("narrative_sessions", "persona_id", "self_name")}
        runtime = getattr(world, "world", None)
        service = getattr(runtime, "config_service", None)
        for values in (world.config, getattr(runtime, "config", None), getattr(service, "_base", None)):
            if isinstance(values, dict):
                values.update(copy.deepcopy(patch))


def _tick(core):
    if not core._settings_started or core._closing:
        return
    existing = core._tick_task
    if existing and not existing.done():
        existing.cancel()
    core._tick_task = None
    if core.cfg.get("tick_enabled"):
        loop = asyncio.get_running_loop()
        core._tick_task = loop.create_task(core._tick_loop())


def apply_live(host, previous, source, *, force=False, epochs=None):
    from .runtime import DEFAULT_CONFIG, GATE_KEYS, SovereignCore
    from .gate import DEFAULTS

    owner = getattr(host, "sovereign", None)
    if not isinstance(owner, SovereignCore) or owner._closing:
        return
    previous = previous or {}
    dirty = {k for k in previous.keys() | source.keys() if previous.get(k) != source.get(k)}
    current = copy.deepcopy(owner.cfg)
    for name in (*DEFAULT_CONFIG, *GATE_KEYS):
        key = "sovereign_" + name
        if key not in dirty and not force:
            continue
        fallback = DEFAULT_CONFIG.get(name, DEFAULTS.get(name))
        value = source.get(key, source.get(name, fallback) if name in ("mode", "dry_run", "group_allow") else fallback)
        if value is None:
            value = fallback
        if current.get(name) != value or name in GATE_KEYS and owner.rt.cfg.get(name) != value:
            current[name] = copy.deepcopy(value)
            dirty.add(key)
    new_groups = base_groups(source)
    if new_groups != owner._takeover_groups:
        dirty.add("takeover_groups")
    if not dirty and not force:
        return
    changed = dirty | (_SCOPE if force else set())
    owner.cfg.update(current)
    if dirty.intersection({"sovereign_prompt_snapshot", "sovereign_prompt_snapshot_keep"}):
        owner._snapshot_writer.configure(owner.cfg)
    owner.rt.cfg.update({k: current.get(k, DEFAULTS[k]) for k in (*GATE_KEYS, "mode")})
    owner._takeover_groups = new_groups
    owner._allow = owner._normalise_allow(current.get("group_allow") or [])
    from .session_scope import configure
    configure(owner, source)
    if dirty.intersection({"sovereign_persona_id", "sovereign_persona_text"}):
        owner._persona_cache = None
        owner._persona_generation += 1
    _update_children(owner, changed)
    if dirty & _TICK:
        _tick(owner)
    owner._view_cache.clear()
    if dirty & _PROTECTED:
        for key, runtime in list(getattr(host, "_sessions", {}).items()):
            # The base scope switch already cancels disallowed sessions and shadow transitions.
            if epochs is not None and key in epochs and epochs[key] != runtime.epoch:
                continue
            if getattr(runtime, "scope_kind", "group") != "group":
                continue
            host._invalidate_pending_generation(key)
            host.debounce.invalidate_session(key)
        # A subsequent event must recompute any plugin-owned scope restriction.
        # Retain signatures so an unrelated host override can never be deleted.
        owner._plugin_set_swept.clear()
