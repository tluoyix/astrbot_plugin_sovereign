"""Native empty-output retries and one-shot Language handoff, entirely offline."""

import copy
import json
import time
from dataclasses import fields
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.sovereign import budget, panel_budget, runtime
from astrbot_plugin_sovereign.main import SovereignPlugin
from .test_sovereign_budget import BRIEF, CONFLICT, _enter, core  # noqa: F401
from .test_sovereign_chain_merge import _Event
from .test_sovereign_jev_merge import _answers, _questions_from


def _snapshot(core, event):
    turn = budget.attached(event)
    data = panel_budget.snapshot(core, umo=turn.umo, trace=turn.panel.trace)["data"]
    assert data["used"] == data["local_attempts"] + data["host_handoffs"] == len(turn.calls)
    assert data["remaining"] == turn.remaining and data["host_retries"] is None
    return data


@pytest.mark.asyncio
@pytest.mark.parametrize(("empty", "attempts", "receipts"), [(0, 1, 1), (1, 2, 1), (2, 3, 1), (3, 3, 0)])
async def test_native_empty_output_boundary(core, empty, attempts, receipts):
    """Run 4.30.3's real retry loop with its original waits, one provider and one step."""
    pytest.importorskip("astrbot.core.astr_agent_runtime.main_agent.config")
    from astrbot.core.agent.hooks import BaseAgentRunHooks
    from astrbot.core.agent.run_context import ContextWrapper
    from astrbot.core.astr_agent_runtime.context import AstrAgentContext
    from astrbot.core.astr_agent_runtime.runner import AgentRunner
    from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
    from astrbot.core.exceptions import EmptyModelOutputError
    from astrbot.core.platform.astr_message_event import AstrMessageEvent, MessageType
    from astrbot.core.provider.entities import LLMResponse, ProviderRequest, TokenUsage
    from astrbot.core.provider.func_tool_manager import FunctionToolManager
    from astrbot.core.provider.provider import Provider
    from astrbot.core.star.context import Context

    assert "request_max_retries" not in {f.name for f in fields(ProviderRequest)}
    provider = Mock(spec=Provider, provider_config={"id": "same"})
    provider.get_model.return_value = "offline"

    async def local(**kw):
        system = kw.get("system_prompt") or ""
        if "participation judge" in system:
            text = _answers(_questions_from(system, kw["prompt"]))
        elif system == core.lib["veto"].PROMPT_SYSTEM:
            text = '{"speak":true}'
        else:
            text = BRIEF
        return LLMResponse("assistant", text)

    provider.text_chat = AsyncMock(side_effect=local)
    ctx = core.context = object.__new__(Context)
    ctx.provider_manager = NS(llm_tools=FunctionToolManager(), get_provider_by_id=AsyncMock(return_value=provider))
    ctx.get_config = lambda umo: {}
    ctx.persona_manager = NS(resolve_selected_persona=AsyncMock(return_value=("p", {"tools": []}, False)))
    ctx.send_message = AsyncMock(side_effect=AssertionError("no delivery"))
    message = NS(type=MessageType.GROUP_MESSAGE, message=[], message_id="1", self_id="bot",
                 sender=NS(nickname="小夏", user_id="a"))
    event = AstrMessageEvent(CONFLICT, message, NS(id="test", name="test", support_proactive_message=True), "100")
    core.cfg["veto_enabled"] = True
    await _enter(core, event)
    assert not (await core.participation_veto(event, event.unified_msg_origin, time.time()))[0]
    await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    assert budget.attached(event).calls == ["jev", "veto", "logic"]
    local_count = provider.text_chat.await_count
    assert local_count == 3
    request = copy.copy(core.take_exit_request(event))
    plugin = NS(sovereign=core, _shutting_down=False, _persona_mode=lambda: True)
    await SovereignPlugin.sovereign_inject_finish(plugin, event, request)
    assert not event.is_stopped() and request.func_tool is None
    assert BRIEF in request.prompt and not core.take_exit_request(event)
    before = _snapshot(core, event)
    assert before["calls"] == ["jev", "veto", "logic", "language"]
    assert before["used"] == before["limit"] == 4 and before["host_handoffs"] == 1
    assert before["host_receipt"] == "unobserved"

    # Install the response hook on this runner only. Never patch SDK classes or global retry settings.
    seen = []

    class Hooks(BaseAgentRunHooks):
        async def on_llm_response(self, run_context, llm_response):
            seen.append(llm_response.role)
            await SovereignPlugin.on_llm_response(plugin, run_context.context.event, llm_response)

    provider.text_chat.side_effect = [EmptyModelOutputError("empty") for _ in range(empty)] + [
        LLMResponse("assistant", "SECRET", usage=TokenUsage(input_other=9, output=3))
    ]
    runner = AgentRunner()
    agent = AstrAgentContext(context=ctx, event=event, send_to_user=False)
    await runner.reset(provider=provider, request=request, run_context=ContextWrapper(context=agent),
                       tool_executor=FunctionToolExecutor(), agent_hooks=Hooks(), streaming=False, request_max_retries=1)
    async for _ in runner.step_until_done(1):
        pass
    assert provider.text_chat.await_count == local_count + attempts
    assert all(c.kwargs["request_max_retries"] == 1 and not c.kwargs["func_tool"]
               for c in provider.text_chat.await_args_list[local_count:])
    assert seen == ["assistant"] * receipts
    assert runner.get_final_llm_resp().role == ("assistant" if receipts else "err")
    after = _snapshot(core, event)
    assert after["calls"] == before["calls"] and after["host_handoffs"] == 1
    assert after["host_receipt"] == ("ok" if receipts else "unobserved")
    assert after["events"][-1]["tokens"]["input"] == (9 if receipts else None)
    assert before["events"][-1]["status"] == "dispatched"
    if not receipts:
        assert after == before  # exhausted runner did not report an answer to the plugin
    assert "SECRET" not in json.dumps(after)
    ctx.send_message.assert_not_awaited()


def _issued(core):
    event = _Event("SECRET")
    event.set_extra("sovereign_trace", "123")
    turn = core._turns.get(event, event.unified_msg_origin)
    assert turn.begin_reply()
    turn.charge("logic", reserve=1)
    event.set_extra("sovereign_exit_request", NS(_sovereign_trace="123", _sovereign_language=True))
    request = core.take_exit_request(event)
    event.set_extra("sovereign_language_started", time.monotonic())
    return event, request


def test_block_is_terminal_without_a_handoff(core):
    event, req = _issued(core)
    clone = copy.deepcopy(event)
    budget.language_blocked(event, NS(_sovereign_language=True, _sovereign_trace="other"), "stale")
    assert _snapshot(core, event)["remaining"] == 3
    budget.language_blocked(event, req, "privacy")
    budget.language_blocked(clone, req, "finalization")
    with pytest.raises(budget.BudgetExhausted):
        core.claim_language(clone, req)
    data = _snapshot(core, event)
    assert data["language"] == data["closed_by"] == "blocked" and data["language_block"] == "privacy"
    assert data["unused"] == 3 and data["remaining"] == data["host_handoffs"] == 0
    assert data["host_receipt"] is None and data["calls"] == ["logic"]


@pytest.mark.parametrize("status", ["ok", "error"])
def test_receipt_belongs_to_one_handoff_even_across_event_copies(core, status):
    event, req = _issued(core)
    wrong = NS(_sovereign_language=True, _sovereign_trace="other")
    with pytest.raises(ValueError):
        core.claim_language(event, wrong)
    other = copy.copy(core)
    other._turns = budget.TurnRegistry()
    with pytest.raises(ValueError):
        other.claim_language(event, req)
    reply = NS(role="assistant" if status == "ok" else "err", completion_text="SECRET", usage={"input_tokens": 7})
    core.record_language(event, reply)  # issued but not claimed
    core.claim_language(event, req)
    duplicate = copy.deepcopy(event)
    with pytest.raises(budget.BudgetExhausted):
        core.claim_language(duplicate, copy.copy(req))
    before = _snapshot(core, event)
    other.record_language(event, reply)
    event.set_extra("sovereign_trace", "other")
    core.record_language(event, reply)
    event.set_extra("sovereign_trace", "123")
    core.record_language(event, NS(is_chunk=True, completion_text="partial"))
    core.record_language(event, NS(role="tool", completion_text="tool"))
    core.record_language(event, NS(role="assistant", tools_call_name=["tool"], completion_text="partial"))
    stale = copy.deepcopy(event)
    stale.set_extra("sovereign_language_started", -1)
    core.record_language(stale, reply)
    foreign = copy.deepcopy(event)
    foreign.unified_msg_origin = "another:GroupMessage:1"
    core.record_language(foreign, reply)
    assert _snapshot(core, event) == before
    core.record_language(event, reply)
    core.record_language(duplicate, NS(completion_text="replay", usage={"input_tokens": 999}))
    assert event.get_extra("sovereign_language_started") is duplicate.get_extra("sovereign_language_started") is None
    after = _snapshot(core, event)
    assert after["host_receipt"] == after["events"][-1]["status"] == status
    assert after["events"][-1]["tokens"]["input"] == 7
    assert after["used"] == 2 and after["unused"] == 2 and after["remaining"] == 0
    log = runtime.ADJ_LOG.read_text(encoding="utf-8")
    assert log.count("language_dispatch=") == log.count("language_stage=") == 1
    assert f"trace=123 | language_stage={status} | ms={int(after['events'][-1]['ms'])}" in log
    assert "SECRET" not in log + json.dumps(after)


def test_direct_language_and_replay_never_create_host_evidence(core):
    first, replay, other = (_Event("SECRET") for _ in range(3))
    other.unified_msg_origin = "other:GroupMessage:100"
    for event in (first, replay, other):
        event.message_obj = NS(message_id="42")
        event.set_extra("sovereign_trace", "123")
    turn = core._turns.get(first, first.unified_msg_origin)
    with turn.attempt("logic", reserve=1):
        pass
    with turn.attempt("language", reserve=0):
        pass
    assert core._turns.get(replay, turn.umo).closed
    assert not core._turns.get(other, other.unified_msg_origin).closed
    data = _snapshot(core, first)
    assert data["local_attempts"] == 2 and data["language"] == "direct"
    assert data["host_handoffs"] == 0 and data["host_receipt"] is None
    assert _snapshot(core, other)["used"] == 0
