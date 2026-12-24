"""Offline provider attempts, including SDK retries, are the source of truth."""

from __future__ import annotations

import asyncio
import copy
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.llm_adapter import LLMAdapter
from astrbot_plugin_sovereign.core.sovereign import budget, planner, runtime, zones
from astrbot_plugin_sovereign.main import SovereignPlugin
from astrbot_plugin_sovereign.tests.test_sovereign_chain_merge import _Event
from astrbot_plugin_sovereign.tests.test_sovereign_jev_merge import _answers, _questions_from


BRIEF = "回谁：小夏\n工具事实：无\n要表达：先听听双方的想法\n语气方向：平静"
CONFLICT = "他们吵架了，现在都让我站队，我该怎么回？"
TOOL = "read_example"


@pytest.fixture
def core(monkeypatch, tmp_path):
    monkeypatch.setattr(runtime, "PLUGIN_DIR", tmp_path)
    monkeypatch.setattr(runtime, "ADJ_LOG", tmp_path / "adj.log")
    monkeypatch.setattr(runtime, "STATE_PATH", tmp_path / "state.json")
    # Verify the original strict four-attempt profile independently of tool extensions.
    return runtime.SovereignCore(NS(), {
        "sovereign_tool_followups": 0,
        "sovereign_mode": "takeover", "sovereign_dry_run": False, "sovereign_baseline_enabled": False,
        "sovereign_jev_provider_id": "same", "sovereign_logic_provider_id": "same",
        "sovereign_planner_provider_id": "same", "sovereign_persona_text": "助手",
        "sovereign_persona_inject_language": "表达专用",
    })


@pytest.fixture
def sdk(core, monkeypatch):
    pytest.importorskip("astrbot.core.astr_agent_runtime.main_agent.config")
    from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
    from astrbot.core.exceptions import EmptyModelOutputError
    from astrbot.core.platform.astr_message_event import AstrMessageEvent, MessageType
    from astrbot.core.provider.entities import LLMResponse
    from astrbot.core.provider.func_tool_manager import FunctionToolManager
    from astrbot.core.provider.provider import Provider
    from astrbot.core.star.context import Context

    monkeypatch.setattr(ToolLoopAgentRunner, "EMPTY_OUTPUT_RETRY_WAIT_MIN_S", 0)
    monkeypatch.setattr(ToolLoopAgentRunner, "EMPTY_OUTPUT_RETRY_WAIT_MAX_S", 0)
    log = NS(script=[], calls=[], requests=[], veto=False, broken_planner=False)

    class Offline(Provider):
        get_current_key = Mock()
        set_key = Mock()
        get_models = AsyncMock()

        async def text_chat(self, **kwargs):
            system = kwargs.get("system_prompt") or ""
            if system == planner.PROMPT_SYSTEM:
                kind = "planner"
            elif system == core.lib["veto"].PROMPT_SYSTEM:
                kind = "veto"
            elif "participation judge" in system:
                kind = "jev"
            elif zones.LANGUAGE_TASK in system:
                kind = "language"
            else:
                kind = "logic"
            log.calls.append(kind)
            log.requests.append(kwargs)
            await asyncio.sleep(0)
            if kind == "jev":
                text = _answers(_questions_from(system, kwargs["prompt"]))
            elif kind == "veto":
                text = '{"speak":false}' if log.veto else '{"speak":true}'
            elif kind == "planner":
                if log.broken_planner:
                    raise RuntimeError("unavailable")
                text = '{"timing":"light","target":"阿岚","stance":"可能怕被误会，先澄清"}'
            elif kind == "language":
                text = "先听听大家的想法吧。"
            else:
                text = log.script.pop(0) if log.script else BRIEF
                if text == "retry":
                    raise EmptyModelOutputError("empty")
                if text == "tool":
                    return LLMResponse(role="assistant", tools_call_name=[TOOL], tools_call_args=[{}],
                                       tools_call_ids=[str(len(log.calls))])
                if text == "fail":
                    raise RuntimeError("logic unavailable")
            return LLMResponse(role="assistant", completion_text=text)  # deliberately no token usage

    provider = Offline({"id": "same"}, {})
    manager = FunctionToolManager()
    log.tool = AsyncMock(return_value="真实离线结果")

    async def read_example(local):
        return await log.tool(local)

    manager.add_func(TOOL, [], TOOL, read_example)
    manager._check_tool_permission = AsyncMock(return_value=None)
    log.persona = {"tools": [TOOL]}
    ctx = object.__new__(Context)
    ctx.conversation_manager = NS()
    ctx.provider_manager = NS(llm_tools=manager, get_provider_by_id=AsyncMock(return_value=provider))
    ctx.get_current_chat_provider_id = AsyncMock(return_value="same")
    ctx.get_config = lambda umo: {"agent": {"config": {"persona": {"safety_mode": True}}}}
    ctx.persona_manager = NS(resolve_selected_persona=AsyncMock(return_value=("p", log.persona, False)))
    ctx.send_message = AsyncMock(side_effect=AssertionError("no delivery"))
    core.context = ctx

    def event(body=CONFLICT, mid="id1", session="100"):
        message = NS(type=MessageType.GROUP_MESSAGE, message=[], self_id="bot", message_id=mid,
                     sender=NS(nickname="小夏", user_id="a"))
        return AstrMessageEvent(body, message, NS(id="test", name="test", support_proactive_message=True), session)

    log.event = event
    log.provider = provider
    return log


async def _enter(core, event):
    state = core.rt.state(event.unified_msg_origin, time.time())
    state.energy.value = 100
    state.last_spoke_ts = 0
    core.rt._rng = lambda: 0.0
    assert not [x async for x in core.adjudicate(event)]


async def _finish(core, event):
    req = core.take_exit_request(event)
    assert req is not None and not core.take_exit_request(event)
    plugin = NS(sovereign=core, _shutting_down=False)
    req.func_tool = NS(tools=[TOOL])
    await SovereignPlugin.sovereign_inject_finish(plugin, event, req)
    assert not req.func_tool and not event.is_stopped()
    assert "表达专用" in req.prompt and "回谁：小夏" in req.prompt and "阿岚" not in req.prompt
    await core.context.llm_generate(chat_provider_id="same", prompt=req.prompt, system_prompt=req.system_prompt)
    return req


@pytest.mark.asyncio
@pytest.mark.parametrize(("jev", "veto", "tools", "body", "script", "expected"), [
    (False, False, True, "你好呀", [], "logic language"),
    (True, False, True, "你现在在干嘛", ["tool"], "jev logic logic language"),
    (True, True, True, CONFLICT, [], "jev veto logic language"),
    (True, False, False, CONFLICT, [], "jev planner logic language"),
    (False, False, True, CONFLICT, ["tool"], "planner logic logic language"),
    (True, False, True, CONFLICT, ["tool"], "jev logic logic language"),
    (False, False, True, "查查今天的安排", ["tool", "tool"], "logic logic logic language"),
    (False, False, True, "再查查", ["retry", "tool"], "logic logic logic language"),
    (True, False, True, "今天吃什么", ["retry"], "jev logic logic language"),
])
async def test_actual_attempts(core, sdk, jev, veto, tools, body, script, expected):
    core.cfg.update(jev_backend="model" if jev else "rules", veto_enabled=veto)
    if not tools:
        sdk.persona["tools"] = []
    sdk.script = list(script)
    event = sdk.event(body)
    umo = event.unified_msg_origin
    await _enter(core, event)
    assert not (await core.participation_veto(event, umo, time.time()))[0]
    await core.prepare_for_turn(event, umo, time.time())
    req = await _finish(core, event)
    assert budget.attached(event).calls == sdk.calls == expected.split()
    assert len(sdk.calls) <= 4
    assert all(r["request_max_retries"] == 1 for r in sdk.requests[:-1])
    assert sdk.tool.await_count == script.count("tool")
    logic_inputs = [r for k, r in zip(sdk.calls, sdk.requests) if k == "logic"]
    if sdk.tool.await_count:
        assert "真实离线结果" in str(logic_inputs[-1]["contexts"])
        assert all(call.args[0] is not event for call in sdk.tool.await_args_list)
    if len(sdk.calls) == 4:
        assert not logic_inputs[-1]["func_tool"]
    if "planner" in sdk.calls:
        assert "可能怕被误会" in str(logic_inputs[0]["contexts"])
        assert "可能怕被误会" not in req.prompt
    assert not sdk.requests[-1]["func_tool"]


@pytest.mark.asyncio
@pytest.mark.parametrize("script", [["retry"], ["tool"], ["fail"], [BRIEF.replace("：无", "：捏造结果")]])
async def test_last_logic_slot_cannot_execute_or_retry(core, sdk, script):
    event = sdk.event()
    umo = event.unified_msg_origin
    core.cfg["veto_enabled"] = True
    sdk.script = list(script)
    await _enter(core, event)
    await core.participation_veto(event, umo, time.time())
    await core.prepare_for_turn(event, umo, time.time())
    await core.prepare_for_turn(event, umo, time.time())
    assert sdk.calls == ["jev", "veto", "logic"]
    assert not sdk.requests[-1]["func_tool"]
    assert not core.take_exit_request(event) and not sdk.tool.await_count


@pytest.mark.asyncio
async def test_failed_planner_and_failed_followup_never_buy_an_extra_attempt(core, sdk):
    sdk.broken_planner = True
    sdk.script = ["tool", "retry"]
    event = sdk.event()
    await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    assert sdk.calls == ["planner", "logic", "logic"]
    assert sdk.tool.await_count == 1 and not core.take_exit_request(event)
    assert "planner_error" not in str(sdk.requests[1]["contexts"])


@pytest.mark.asyncio
async def test_replays_and_concurrent_turns_do_not_share_or_restart(core, sdk):
    first = sdk.event()
    replay = sdk.event()
    other = sdk.event(session="101")
    await asyncio.gather(*(_enter(core, ev) for ev in (first, replay, other, first)))
    assert sdk.calls == ["jev", "jev"]
    assert budget.attached(replay).closed
    await asyncio.gather(*(core.prepare_for_turn(ev, ev.unified_msg_origin, time.time())
                           for ev in (first, first, replay, other)))
    assert not core.take_exit_request(replay)
    requests = await asyncio.gather(_finish(core, first), _finish(core, other))
    for ev in (first, other):
        assert budget.attached(ev).calls == ["jev", "logic", "language"]
    assert sdk.calls.count("logic") == sdk.calls.count("language") == 2
    again = copy.copy(requests[0])
    again.func_tool = NS(tools=[TOOL])
    await SovereignPlugin.sovereign_inject_finish(NS(sovereign=core, _shutting_down=False), first, again)
    assert first.is_stopped() and not again.func_tool


@pytest.mark.asyncio
async def test_veto_single_flight_and_no_budget_fails_closed(core, sdk):
    core.cfg.update(veto_enabled=True)
    sdk.veto = True
    ev = sdk.event()
    umo = ev.unified_msg_origin
    results = await asyncio.gather(*(core.participation_veto(ev, umo, time.time()) for _ in range(3)))
    assert all(denied for denied, _ in results)
    await core.prepare_for_turn(ev, umo, time.time())
    assert sdk.calls == ["veto"] and not core.take_exit_request(ev)
    second = sdk.event(mid="next")
    turn = core._turns.get(second, umo)
    turn.charge("jev")
    turn.charge("routing")
    assert await core.participation_veto(second, umo, time.time()) == (True, "veto_budget")
    await core.prepare_for_turn(second, umo, time.time())
    assert sdk.calls == ["veto"] and not core.take_exit_request(second)


@pytest.mark.asyncio
async def test_only_inline_routing_spends_this_budget(core):
    event = _Event("一起聊聊")
    umo = event.unified_msg_origin
    turn = core._turns.get(event, umo)
    generate = AsyncMock(return_value=NS(completion_text="ok"))
    router = LLMAdapter(NS(llm_generate=generate), "same")

    async def call():
        await router.generate(umo=umo, purpose="routing", prompt="x", system_prompt="y")

    with budget.routing_scope(event):
        assert budget.charge_routing("peer_rank")
        await call()
        assert generate.await_args.kwargs["request_max_retries"] == 1
        with pytest.raises(budget.BudgetExhausted):
            await call()
    await call()
    assert turn.calls == ["peer_rank", "routing"] and turn.closed
    assert generate.await_count == 2 and "request_max_retries" not in generate.await_args.kwargs


@pytest.mark.asyncio
async def test_tick_and_rehearsal_only_use_logic_then_language(core, sdk):
    core.cfg["dry_run"] = True
    await core._deliver(None, "test:GroupMessage:101", time.time(), NS(addressed=False), trigger="安静了一会儿")
    assert sdk.calls == ["logic", "language"]
    assert all(not r.get("func_tool") for r in sdk.requests)
    assert BRIEF in sdk.requests[-1]["prompt"] and "安静了一会儿" not in sdk.requests[-1]["prompt"]
    core.context.send_message.assert_not_awaited()
    core.cfg["veto_enabled"] = True
    sdk.veto = True
    await core._deliver(None, "test:GroupMessage:101", time.time(), NS(addressed=False), trigger="安静了一会儿")
    assert sdk.calls == ["logic", "language", "veto"]


@pytest.mark.asyncio
async def test_legacy_poke_text_uses_filtered_context_and_no_delivery(core, sdk):
    core.cfg["veto_enabled"] = True
    ev = sdk.event("戳一戳")
    umo = ev.unified_msg_origin
    core._ledger.add(umo, text="未授权的群历史")
    core.rt.state(umo, time.time()).energy.value = 100
    assert await core.poke_reply(ev, "来自过滤后的记录", 1)
    assert not await core.poke_reply(ev, "重复投递", 1)
    assert sdk.calls == ["veto", "logic", "language"]
    assert "未授权的群历史" not in str(sdk.requests)
    assert "来自过滤后的记录" in sdk.requests[1]["prompt"]
    assert "来自过滤后的记录" not in sdk.requests[2]["prompt"]
    assert not any(r.get("func_tool") for r in sdk.requests)
    core.context.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_concurrent_recall_is_session_bound(core, sdk):
    core.cfg["veto_enabled"] = True
    sessions = [sdk.event("昨天那件事怎么了？", mid="mid-1", session=s) for s in ("101", "102")]
    for i, ev in enumerate(sessions):
        for n, text in enumerate((f"昨天那件事是群{i}的", ev.get_message_str())):
            core._ledger.add(ev.unified_msg_origin, text=text, message_id=f"mid-{n}",
                             sender_id="a", sender_name="小夏", ts=time.time())
    await asyncio.gather(*(core.participation_veto(ev, ev.unified_msg_origin, time.time()) for ev in sessions))
    assert sdk.calls == ["veto", "veto"]
    for i in (0, 1):
        prompts = [r["prompt"] for r in sdk.requests if f"群{i}的" in r["prompt"]]
        assert len(prompts) == 1 and f"群{1-i}的" not in prompts[0]
        assert prompts[0].count(f"群{i}的") == 2  # in both history and same-session recall


@pytest.mark.asyncio
async def test_unavailable_provider_is_not_an_attempt_and_lost_exit_budget_is_terminal(core, sdk):
    core.cfg.update(jev_provider_id="", planner_provider_id="")
    core.context.get_using_provider = Mock(return_value=None)
    event = sdk.event()
    await _enter(core, event)
    assert not budget.attached(event).calls and core.jev_fallback == 1
    await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    assert sdk.calls == budget.attached(event).calls == ["logic"]
    req = core.take_exit_request(event)
    assert req
    del event._sovereign_budget
    req.func_tool = NS(tools=[TOOL])
    await SovereignPlugin.sovereign_inject_finish(NS(sovereign=core, _shutting_down=False), event, req)
    assert event.is_stopped() and not req.func_tool and not core.take_exit_request(event)


@pytest.mark.asyncio
async def test_attempts_are_not_refunded_after_failure_or_cancellation():
    turn = budget.TurnBudget("test")
    with pytest.raises(RuntimeError):
        await turn.bind("jev", AsyncMock(side_effect=RuntimeError))()
    with pytest.raises(asyncio.CancelledError):
        await turn.bind("veto", AsyncMock(side_effect=asyncio.CancelledError))()
    assert turn.calls == ["jev", "veto"] and copy.deepcopy(turn) is turn
    assert turn.begin_reply() and not turn.begin_reply()
    turn.charge("logic", reserve=1)
    turn.charge("language")
    with pytest.raises(budget.BudgetExhausted):
        turn.charge("language")
    assert len(turn.calls) == 4


@pytest.mark.asyncio
async def test_planner_disabled_and_advice_do_not_change_system_prefix(core, sdk):
    for i, enabled in enumerate((False, True)):
        core.cfg["planner_enabled"] = enabled
        event = sdk.event(mid=str(i + 1))
        await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
        assert core.take_exit_request(event)
    assert sdk.calls == ["logic", "planner", "logic"]
    first, last = sdk.requests[0]["contexts"], sdk.requests[-1]["contexts"]
    assert first[0] == last[0] and "可能怕被误会" not in str(first)
    assert "可能怕被误会" in str(last)


def test_demand_is_social_not_length_or_participant_count():
    assert planner.needs_planner("他嘴上说随便，却一直没理我")
    assert planner.needs_planner("那我该怎么回", ["他们俩吵架了"])
    assert planner.needs_planner("这句的潜台词是什么")
    for body in ("早上好", "今天有空吗", "请帮我看下这段代码" * 40, "Git 合并冲突怎么处理"):
        assert not planner.needs_planner(body, ["他们俩吵架了"])


def test_missing_turn_does_not_restart_at_flush_without_message_id(core):
    ev = _Event("一起聊聊")
    with budget.routing_scope(ev, core):
        assert budget.charge_routing("peer_rank")
    assert budget.attached(ev).calls == ["peer_rank"]
    del ev._sovereign_budget
    assert core._turns.get(ev, ev.unified_msg_origin).closed


@pytest.mark.asyncio
async def test_host_language_retry_is_below_the_last_plugin_hook(core, sdk, monkeypatch):
    """Document the SDK boundary using its real native runner and a local fake."""
    from astrbot.core.astr_agent_runtime.main_agent import builder
    from astrbot.core.astr_agent_runtime.main_agent.config import MainAgentBuildConfig
    from astrbot.core.exceptions import EmptyModelOutputError
    from astrbot.core.provider.entities import LLMResponse

    ev = sdk.event()
    core.cfg["veto_enabled"] = True
    await _enter(core, ev)
    await core.participation_veto(ev, ev.unified_msg_origin, time.time())
    await core.prepare_for_turn(ev, ev.unified_msg_origin, time.time())
    req = core.take_exit_request(ev)
    assert req is not None and sdk.calls == ["jev", "veto", "logic"]
    hooks = []

    async def request_hook(event, event_type, request, **kwargs):
        hooks.append(event_type)
        await SovereignPlugin.sovereign_inject_finish(NS(sovereign=core, _shutting_down=False), event, request)
        return event.is_stopped()

    monkeypatch.setattr(builder, "call_event_hook", request_hook)
    language = AsyncMock(side_effect=[EmptyModelOutputError("empty"), LLMResponse("assistant", "好")])
    monkeypatch.setattr(sdk.provider, "text_chat", language)
    config = MainAgentBuildConfig(
        tool_call_timeout=5, call_request_hook=True, streaming_response=False, request_max_retries=1,
        kb_agentic_mode=True, add_cron_tools=False,
    )
    ev.set_extra("provider_request", req)
    result = await builder.build_main_agent(event=ev, plugin_context=core.context, provider=sdk.provider,
                                            req=copy.copy(req), config=config)
    async for _ in result.agent_runner.step_until_done(1):
        pass
    assert len(hooks) == budget.attached(ev).calls.count("language") == 1
    assert language.await_count == 2  # independent EmptyModelOutputError retry inside AstrBot 4.30.3
    assert all(not c.kwargs["func_tool"] for c in language.await_args_list)
    assert len(sdk.calls) + language.await_count == 5
    from astrbot_plugin_sovereign.core.sovereign.panel_budget import snapshot
    observed = snapshot(core, umo=ev.unified_msg_origin, trace=ev.get_extra("sovereign_trace"))["data"]
    assert observed["used"] == 4 and observed["host_retries"] is None
    assert [row["kind"] for row in observed["events"]] == ["model", "model", "model", "handoff"]
