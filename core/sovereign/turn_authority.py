"""Fresh authority for a single Logic run. Never mutate a shared SDK tool."""

from __future__ import annotations

import copy
from hashlib import sha256
from types import SimpleNamespace

from .budget import BudgetExhausted, attached, event_account
from .persona_split import FIELD_KEYS, MAX_FIELD_CHARS


def policy(ctx, event, umo):
    from astrbot.core.agent.runtime import AgentPermissions

    config = ctx.get_config(umo=umo)
    provider = config.get("provider_settings") or {}
    return (
        provider.get("enable", True),
        tuple(config.get("plugin_set") or ()),
        tuple(config.get("disabled_plugins") or ()),
        tuple(event.plugins_name) if event.plugins_name is not None else None,
        AgentPermissions.from_event(event),
        provider.get("web_search"),
        provider.get("group_message_history_enable"),
    )


def persona_key(resolved):
    name, persona, special = resolved
    fields = ("tools", "name", "prompt", "id", "version", "revision", "updated_at", "system_prompt")
    return _stamp((name, special, *(copy.deepcopy((persona or {}).get(k)) for k in fields)))


def _stamp(values):
    return sha256(repr(values).encode("utf-8", "surrogatepass")).digest()


def persona_source(core):
    """Identity and content revision, including in-place edits to the SDK's v3 cache."""
    cfg = core.cfg
    manager = getattr(getattr(core, "context", None), "persona_manager", None)
    name = cfg.get("persona_id") or getattr(manager, "default_persona", "")
    cards = getattr(manager, "personas_v3", None)
    if not isinstance(cards, (tuple, list)):
        cards = ()
    card = next((p for p in (cards or ()) if isinstance(p, dict) and p.get("name") == name), {})
    return _stamp((name, cfg.get("persona_text") or "", card.get("prompt"),
                   card.get("version"), card.get("updated_at")))


def persona_version(core):
    return _stamp((persona_source(core), getattr(core, "_persona_generation", 0),
                   *(core.cfg.get(k) for k in FIELD_KEYS.values())))


def current_cache(core):
    if hasattr(core, "_cache_source") and core._cache_source != persona_source(core):
        return ""
    return core._persona_cache or ""


def remember_segments(core):
    source = persona_source(core)
    core._segment_owners = {k: (_stamp(core.cfg.get(k)), source) for k in FIELD_KEYS.values()}


def segment(core, key):
    """Keep saved custom fields intact, but never reuse unchanged segments under another identity."""
    if key not in FIELD_KEYS.values():
        return ""
    if not hasattr(core, "_segment_owners"):
        remember_segments(core)
    value = core.cfg.get(key)
    fingerprint, source = _stamp(value), persona_source(core)
    old, owner = core._segment_owners[key]
    if old != fingerprint:
        core._segment_owners[key] = (fingerprint, source)
    elif owner != source:
        return ""
    if not isinstance(value, str) or len(value) > MAX_FIELD_CHARS or "\0" in value:
        return ""
    return value.strip()


def stage_current(core, budget):
    stamp = getattr(budget, "_persona_version", None)
    return stamp is None or stamp == persona_version(core)


def language_seal(event, zones):
    return _stamp((event.unified_msg_origin, event_account(event), event.get_sender_id(),
                   getattr(getattr(event, "message_obj", None), "message_id", None),
                   *(zones.get(k) for k in ("system_prompt", "prompt", "idea", "wording", "language_only"))))


async def check_language(core, event):
    """One final SDK selection check after the host has built its own request."""
    turn = attached(event)
    stamp = getattr(turn, "_selected_persona", None)
    if turn is not None and not stage_current(core, turn):
        raise ValueError("stale_language_persona")
    if stamp is not None:
        selected = await core.context.persona_manager.resolve_selected_persona(
            umo=turn.umo, platform_name=event.get_platform_name())
        if (attached(event) is not turn or persona_key(selected) != stamp
                or event.is_stopped() or not stage_current(core, turn)):
            raise ValueError("stale_language_persona")


def tools_current(core, manager, event, tools):
    from astrbot.core.agent.tool import ToolSet
    from astrbot.core.star.agent_capabilities import filter_tools

    cfg = core.cfg
    guard = None
    if cfg.get("inject_guard_enabled"):
        guard = core.lib["inject_guard"].InjectGuard(
            allow_tools=cfg.get("inject_allow_tools") or (),
            deny_tools=cfg.get("inject_deny_tools") or (),
        )
    available = ToolSet()
    for name, (tool, raw, handler, path, registered, resource) in tools.items():
        if (
            not tool.active
            or not raw.active
            or raw.name != name
            or raw.handler is not handler
            or raw.handler_module_path != path
            or (guard and not guard._judge_tool(name)[0])
        ):
            return False
        if registered:
            if (
                manager.get_func(name) is not raw
                or getattr(getattr(tool, "resource_ref", None), "key", None) != resource
            ):
                return False
            available.tools.append(tool)
    return len(filter_tools(event, available).tools) == len(available.tools)

class Authority:
    """Check cancellation after suspensions, including the host permission await."""

    def __init__(self, core, event, budget):
        self.core, self.event, self.budget = core, event, budget
        self.ctx, self.umo = core.context, budget.umo
        self.trace = core._trace(event)
        self.sender = event.get_sender_id()
        self.mid = getattr(event.message_obj, "message_id", None)
        self.owner = budget.panel.owner
        self.generation = getattr(core, "_persona_generation", None)
        self.version = getattr(budget, "_persona_version", None) or persona_version(core)
        self.manager = self.ctx.get_llm_tool_manager()
        self.policy = copy.deepcopy(policy(self.ctx, event, self.umo))
        self.persona = None
        self.tools = {}
        self.done = False

    def stop(self, reason):
        self.budget.closed = True
        self.budget.media = None
        self.budget.panel.logic["reason"] = reason
        raise BudgetExhausted(reason)

    def remember(self, tool, registered):
        raw = getattr(tool, "_wrapped", tool)
        self.tools[tool.name] = (
            tool,
            raw,
            raw.handler,
            tool.handler_module_path,
            registered,
            getattr(getattr(tool, "resource_ref", None), "key", None),
        )

    def check(self):
        if self.done:
            raise BudgetExhausted("expired_logic")
        core, ev, budget = self.core, self.event, self.budget
        try:
            budget.check_preparation()
            live = (
                not budget.closed
                and not budget.issued
                and attached(ev) is budget
                and not getattr(core, "_closing", False)
                and core.context is self.ctx
                and core._trace(ev) == self.trace
                and ev.get_sender_id() == self.sender
                and getattr(ev.message_obj, "message_id", None) == self.mid
                and self.owner is core._turns.panel.owner
                and not ev.is_stopped()
                and not getattr(ev, "_sovereign_boundary_silence", False)
                and persona_version(core) == self.version
                and self.ctx.get_llm_tool_manager() is self.manager
                and self.policy[0]
                and policy(self.ctx, ev, self.umo) == self.policy
                and tools_current(core, self.manager, ev, self.tools)
            )
        except Exception:
            live = False
        if not live:
            self.stop("stale_logic")

    async def refresh(self):
        self.check()
        try:
            resolved = await self.ctx.persona_manager.resolve_selected_persona(
                umo=self.umo, platform_name=self.event.get_platform_name()
            )
            if persona_key(resolved) != self.persona:
                self.stop("persona_changed")
        except BudgetExhausted:
            raise
        except Exception:
            self.stop("persona_unavailable")
        self.check()

    async def executable(self, tool):
        await self.refresh()
        row = self.tools.get(tool.name)
        if not row or row[0] is not tool:
            self.stop("tool_changed")
        if not row[4]:
            return tool
        # AstrBot 4.30 wraps every registered tool. Keep its call implementation,
        # including handler/generator semantics. Add our final barrier to this
        # invocation's copy only; the SDK awaits its manager immediately before
        # invoking the raw callback. Exceptions in on_tool_start alone are ignored.
        manager = getattr(tool, "_mgr", None)
        if manager is not self.manager or getattr(tool, "_wrapped", None) is not row[1]:
            self.stop("unverifiable_tool")

        async def checked_permission(*args, **kwargs):
            self.check()
            error = await manager._check_tool_permission(*args, **kwargs)
            if error is None:
                await self.refresh()
            return error

        guarded = copy.copy(tool)
        guarded._mgr = SimpleNamespace(_check_tool_permission=checked_permission)
        return guarded
