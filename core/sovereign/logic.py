"""Run one admitted turn with AstrBot's permission-checked tool loop."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from types import SimpleNamespace

from ..llm_adapter import completion_text
from ..provider_budget import context_budget
from . import composer, horizons_receipt, panel_injection, tool_media, zones
from .budget import BudgetExhausted, TurnBudget
from .panel_budget import mark_dispatch, report_usage
from .turn_authority import Authority, persona_key


@dataclass
class LogicTrace:
    budget: TurnBudget
    available: list[str] = field(default_factory=list)
    called: list[str] = field(default_factory=list)
    results: int = 0
    usage: list[dict] = field(default_factory=list)
    _last_billed_attempt: int = 0

    async def observe(self, event) -> bool:
        """Collect billing metadata for every iteration, without storing messages.

        Args:
            event: Native runner event.

        Returns:
            Whether the event was consumed.
        """
        if event.type == "context.appended":
            meta = (event.data.get("assistant") or {}).get("metadata") or {}
        elif event.type == "message.appended":
            meta = event.data
        else:
            return False
        # A runner may emit both message and context events for the same
        # iteration. Equal token counts on separate iterations still count.
        attempt = self.budget.calls.count("logic")
        if meta.get("usage") and attempt > self._last_billed_attempt:
            usage = meta["usage"]
            self._last_billed_attempt = attempt
            self.usage.append({
                "input_tokens": usage.get("input_tokens", 0),
                "output_tokens": usage.get("output_tokens", 0),
                "cached_tokens": usage.get("cached_input_tokens", 0),
            })
        return True


def _scoped_context(ctx, budget: TurnBudget, stage=None, *, event=None, extra=0, authority=None, evidence=None):
    """Keep Context.tool_loop_agent's native policies and executor.

    The SDK retries *inside* a step and may force one final step. Interpose
    only on this invocation's provider lookup, never on a shared provider.
    """
    from astrbot.core.provider.provider import Provider

    class MeteredProvider(Provider):
        def __init__(self, provider, pid):
            self.pid = pid
            self.delegate = provider
            self.provider_config = provider.provider_config

        def get_model(self):
            return self.delegate.get_model()

        def get_current_key(self):
            return self.delegate.get_current_key()

        def set_key(self, key):
            return self.delegate.set_key(key)

        async def get_models(self):
            return await self.delegate.get_models()

        async def text_chat(self, **kwargs):
            if authority is not None:
                authority.check()
            with budget.attempt("logic", reserve=1):
                # A retry may have used the last available tool round. Even a
                # provider ignoring func_tool=None must not trigger execution.
                if budget.remaining == 1 and budget.tool_slots >= extra:
                    kwargs["func_tool"] = None
                kwargs["request_max_retries"] = 1
                panel_injection.logic_dispatch(budget, stage, kwargs)
                horizons_receipt.tool_dispatch(event, kwargs.get("contexts"))
                # Original context owns the queue. Release before tools, and
                # leave usage to the SDK iteration receipts in run().
                async def invoke():
                    if authority is not None:
                        await authority.refresh()
                    mark_dispatch()
                    return await self.delegate.text_chat(**kwargs)

                response = await context_budget(ctx).run(
                    self.pid, "reply", invoke, external_usage=True,
                )
                report_usage(response)
                if authority is not None:
                    try:
                        await authority.refresh()
                    except BudgetExhausted:
                        authority.core._record_llm_usage(
                            "logic", response, provider_id=self.pid, umo=authority.umo)
                        raise
                if not getattr(kwargs.get("func_tool"), "tools", None) and getattr(response, "tools_call_name", None):
                    budget.panel.logic["reason"] = "unexpected_tool_call"
                    raise BudgetExhausted("unexpected_tool_call")
                if evidence is not None:
                    evidence.expect(response)
                return response

    async def lookup(pid):
        provider = await ctx.provider_manager.get_provider_by_id(pid)
        if not isinstance(provider, Provider):
            raise RuntimeError("no_logic_provider")
        return MeteredProvider(provider, pid)

    local = copy.copy(ctx)
    if local is ctx or getattr(local.tool_loop_agent, "__self__", None) is not local:
        raise RuntimeError("unscoped_logic_runner")
    local.provider_manager = SimpleNamespace(get_provider_by_id=lookup)
    return local


def validated_brief(response, *, has_result=False, evidence=None, budget=None, raw=None, question="") -> str:
    """The legacy has_result flag carries no authority to assert facts."""
    if getattr(response, "tools_call_name", None) or getattr(response, "role", "assistant") != "assistant":
        return ""
    brief = zones.clean_idea(completion_text(response) if raw is None else raw)
    if not brief:
        return ""
    checked, facts = composer.verify_brief(brief, evidence, question=question)
    if budget is not None:
        budget._language_facts = facts
    return checked


async def run(core, event, umo: str, stage, trace: LogicTrace, *, advice=None) -> str:
    """Resolve the session's tools and produce a validated language brief.

    Args:
        core: Owning Sovereign runtime.
        event: Admitted group message.
        umo: Session identifier.
        stage: Per-turn prompt fields, updated with the actual tool surface.
        trace: Metadata for this invocation only.
        advice: Optional, delayed until the actual tool surface is known.

    Returns:
        A validated four-line brief or an empty string.
    """
    try:
        from astrbot.core.agent.runtime import AgentInput, AgentPermissions
    except ModuleNotFoundError as exc:
        # 4.29.4 has no capability admission API. Use only its plain text
        # contract. Never downgrade on a failed permission check or live run.
        if exc.name != "astrbot.core.agent.runtime":
            raise
        from astrbot.core import astr_main_agent
        if not hasattr(astr_main_agent, "MainAgentBuildConfig"):
            raise
        return await _legacy_text(core, event, umo, stage, trace, advice)
    from astrbot.core.agent.hooks import BaseAgentRunHooks
    from astrbot.core.agent.tool import ToolSet
    from astrbot.core.agent_input import admit_agent_input
    from astrbot.core.astr_agent_runtime.context import AstrAgentContext
    from astrbot.core.astr_agent_runtime.main_agent import knowledge_base, web_search
    from astrbot.core.astr_agent_runtime.main_agent.config import MainAgentBuildConfig
    from astrbot.core.astr_agent_runtime.main_agent.persona import apply_safety_instructions
    from astrbot.core.astr_agent_runtime.tools.message_tools import GetGroupMessageHistoryTool
    from astrbot.core.provider.entities import ProviderRequest
    from astrbot.core.resource_settings import resolve_tools
    from astrbot.core.star.agent_capabilities import filter_tools

    # Extra capacity is earned only by a completed, authorized tool call.
    # No-tool turns and transport retries keep the original four-attempt ceiling.
    try:
        extra = min(2, max(0, int(core.cfg.get("tool_followups", 0))))
    except (ValueError, TypeError, OverflowError):
        extra = 0

    class Hooks(BaseAgentRunHooks):
        async def on_tool_start(self, run_context, tool, tool_args):
            trace.called.append(tool.name)
            budget.panel.tool_start(tool)
            panel_injection.tool_event(trace.budget, tool.name)

        async def on_tool_end(self, run_context, tool, tool_args, result):
            media.evidence.confirm(tool.name, result)
            if (result and not getattr(result, "isError", False)
                    and (result.content or result.structuredContent)):
                trace.results += 1
                if (budget.remaining == 1 and budget.tool_slots < extra and not budget.issued
                        and not budget.closed):
                    budget.tool_slots += 1
                    budget.panel.logic["tool_slots"] = budget.tool_slots
                panel_injection.tool_event(trace.budget, tool.name, success=True)
            budget.panel.tool_end(tool, result)

    budget = trace.budget
    if budget.remaining < 2:
        return ""
    ctx = core.context
    # Do not let a direct-result tool mutate the live event or bypass RespondStage.
    local = copy.copy(event)
    local._extras = dict(event.get_extra() or {})

    async def block_delivery(*args, **kwargs):
        raise RuntimeError("Delivery is disabled during logic generation")

    authority = Authority(core, event, budget)
    authority.check()
    media = tool_media.ToolTurn(voice=tool_media.voice_enabled(ctx, umo), authority=authority)
    local.send = media.capture_send
    local.send_streaming = block_delivery
    admitted = AgentInput(event=local, permissions=AgentPermissions.from_event(local), send_to_user=False)
    if not await admit_agent_input(ctx, admitted):
        budget.panel.logic["reason"] = "admission_denied"
        return ""
    local.clear_result()
    pid = str(core.cfg.get("logic_provider_id") or "").strip() or await ctx.get_current_chat_provider_id(umo)
    if not isinstance(pid, str) or not pid.strip():
        raise RuntimeError("no_logic_provider")
    settings = dict(ctx.get_config(umo=umo))
    settings["provider_settings"] = dict(settings.get("provider_settings") or {})
    config = MainAgentBuildConfig.from_config(settings)
    resolved = await ctx.persona_manager.resolve_selected_persona(
        umo=umo, platform_name=event.get_platform_name()
    )
    _, persona, _ = resolved
    authority.persona = persona_key(resolved)
    budget._selected_persona = authority.persona
    authority.check()
    # Intersect the host's admitted plugins with any narrower turn-level policy.
    candidates = filter_tools(event, admitted.plugin_tools).tools
    selected = resolve_tools(persona.get("tools") if persona else None, candidates)
    # The host just validated these instances during admission. Rebuilding a
    # nested ToolSet through its constructor revalidates every schema twice.
    admitted_tools = ToolSet()
    admitted_tools.tools.extend(selected)
    req = ProviderRequest(func_tool=admitted_tools)
    if config.kb_agentic_mode:
        await knowledge_base.apply_knowledge_base(local, req, ctx, config)
    search = web_search.apply_web_search(req, config.provider_settings, event)
    if config.group_message_history_enabled:
        req.func_tool.add_tool(GetGroupMessageHistoryTool())
    guard = core.lib["inject_guard"].InjectGuard(
        allow_tools=core.cfg.get("inject_allow_tools") or (),
        deny_tools=core.cfg.get("inject_deny_tools") or (),
    )
    tools = ToolSet()
    can_offer = budget.remaining + extra >= 3
    for tool in req.func_tool.tools:
        if not tool.active or tool.name == "send_message_to_user":
            continue
        if core.cfg.get("inject_guard_enabled") and not guard._judge_tool(tool.name)[0]:
            continue
        if can_offer:
            authority.remember(tool, any(candidate is tool for candidate in selected))
        tools.add_tool(media.wrap(tool) if can_offer else tool)
    if hasattr(budget, "_social_strategy"):
        from .strategy import prepare
        await prepare(core, stage, budget, tools.tools if can_offer else (), advice)
        authority.check()
    elif advice and not tools.tools:
        stage.scene += await advice()
    elif advice:
        budget.panel.plan("skipped", "reserve_tool_followup")
    permitted_count = len(tools.tools)
    if not can_offer:
        # Only a self-contained brief and its expression still fit.
        tools = ToolSet()
        search = ""
    trace.available = [tool.name for tool in tools.tools]
    req.system_prompt = zones.fill_tools(stage.system_prompt, trace.available)
    if trace.available or media.voice:
        req.system_prompt += media.instruction
    if search:
        req.system_prompt = search + req.system_prompt
    if config.llm_safety_mode:
        apply_safety_instructions(config, req)
    stage.system_prompt = req.system_prompt
    panel_injection.tool_policy(budget, len(req.func_tool.tools), permitted_count, stage, trace.available)

    owner = AstrAgentContext(
        context=ctx, event=local, send_to_user=False,
        permissions=admitted.permissions, plugin_tools=tools,
    )
    response = None
    before = len(budget.calls)
    # The current SDK may perform max_steps PLUS one tool-free conclusion.
    max_steps = max(1, min(int(core.cfg["logic_max_steps"]), budget.remaining + extra - 2))
    try:
        authority.check()
        response = await _scoped_context(
            ctx, budget, stage, event=event, extra=extra, authority=authority, evidence=media.evidence,
        ).tool_loop_agent(
            event=local,
            agent_context=owner,
            agent_hooks=Hooks(),
            chat_provider_id=pid,
            prompt=stage.scene,
            system_prompt=stage.system_prompt,
            tools=tools,
            max_steps=max_steps,
            request_max_retries=1,
            tool_call_timeout=config.tool_call_timeout,
            conversation_event_sink=trace.observe,
        )
        authority.check()
    finally:
        authority.done = True
        # The SDK returns the last response only. Count every reported iteration once.
        for usage in trace.usage:
            core._record_llm_usage("logic", usage, provider_id=pid, umo=umo)
        if not trace.usage and response is not None:
            core._record_llm_usage("logic", response, provider_id=pid, umo=umo)
    if budget.remaining < 1 or len(budget.calls) == before:
        return ""
    if getattr(response, "tools_call_name", None) or getattr(response, "role", "assistant") != "assistant":
        return ""
    raw, choice = media.select(completion_text(response) or "", core._trace(event))
    brief = validated_brief(response, raw=raw, evidence=media.evidence, budget=budget,
                            question=event.get_message_str() or "")
    if not can_offer and brief and not composer.tool_free_brief(zones.clean_idea(raw)):
        # A purported receipt on a tool-free last step violates the original no-action policy.
        return ""
    budget.media = choice if brief else None
    return brief


async def _legacy_text(core, event, umo, stage, trace, advice):
    """Text-only 4.29 path, sharing the admitted turn and budget with Language."""
    from . import turn_authority
    from .budget import attached

    budget = trace.budget
    sender = event.get_sender_id()
    mid = getattr(event.message_obj, "message_id", None)
    ctx = core.context

    def live():
        budget.check_preparation()
        return (not budget.closed and not budget.issued and not event.is_stopped()
                and not getattr(core, "_closing", False) and ctx is core.context
                and not getattr(event, "_sovereign_boundary_silence", False)
                and attached(event) is budget and budget.umo == umo
                and event.get_sender_id() == sender and getattr(event.message_obj, "message_id", None) == mid
                and budget.panel.owner is core._turns.panel.owner
                and turn_authority.stage_current(core, budget)
                and (ctx.get_config(umo=umo).get("provider_settings") or {}).get("enable", True))

    if not live():
        return ""
    if advice is not None and budget.remaining >= 3:
        stage.scene += await advice()
    if not live():
        return ""
    stage.system_prompt = zones.fill_tools(stage.system_prompt, ())
    result = await core._plain_call(umo, budget, "logic", stage.system_prompt, stage.scene, current=live)
    if not live():
        return ""
    return validated_brief(result, budget=budget, question=event.get_message_str())
