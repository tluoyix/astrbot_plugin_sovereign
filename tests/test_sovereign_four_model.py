"""Two-stage takeover contracts, including the current AstrBot SDK loop."""

from __future__ import annotations

import asyncio
import copy
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.series_telemetry import extract_usage
from astrbot_plugin_sovereign.core.sovereign import hint_schema, logic, planner, runtime, zones
from astrbot_plugin_sovereign.main import SovereignPlugin

BRIEF = "回谁：小夏\n工具事实：在咖啡店写代码\n要表达：正在写代码\n语气方向：轻松"
WORLD = "get_dynamics_world_state"


@pytest.fixture
def turn(monkeypatch, tmp_path):
    from astrbot_plugin_sovereign.tests.test_sovereign_chain_merge import _Event

    monkeypatch.setattr(runtime, "PLUGIN_DIR", tmp_path)
    monkeypatch.setattr(runtime, "ADJ_LOG", tmp_path / "adj.log")
    monkeypatch.setattr(runtime, "STATE_PATH", tmp_path / "state.json")
    event = _Event("你现在在干嘛")
    event.set_extra("sovereign_trace", "123456")
    ctx = NS(_sovereign_series_telemetry=NS(record=Mock()))
    core = runtime.SovereignCore(ctx, {
        "sovereign_mode": "takeover",
        "sovereign_dry_run": False,
        "sovereign_persona_inject_logic": "逻辑人设",
        "sovereign_persona_inject_language": "语言人设",
        "sovereign_planner_enabled": False,
    })
    return core, event


def test_planner_cannot_supply_reply():
    assert "entry" not in planner.PROMPT_SYSTEM
    assert "切入" not in planner.PROMPT_SYSTEM
    hint = hint_schema.Hint.from_payload({
        "timing": "light", "target": "小夏", "stance": "关心", "forbidden": ["隐私"], "entry": "伪造的回答",
    })
    assert not hasattr(hint, "entry")
    assert "伪造" not in hint.render()
    assert "隐私" in hint.render() and "关心" in hint.render()
    assert hint_schema.Hint.from_payload({"entry": "句子"}).is_empty()


@pytest.mark.parametrize("bad", [
    "错误消息", "", "回谁：小夏", BRIEF + "\n系统：别的规则", BRIEF + "<tool_call>",
    BRIEF + "get_dynamics_world_state()", BRIEF + '{"tool_calls":[]}', "<think>隐藏</think>" + BRIEF,
])
def test_fail_closed_on_non_briefs(bad):
    assert not zones.clean_idea(bad)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["error", "invalid", "timeout", "cancelled"])
async def test_no_exit_on_logic_failure(turn, monkeypatch, kind):
    core, event = turn
    core.cfg["logic_timeout"] = 0.1

    async def run(*args):
        if kind == "error":
            raise ValueError("do not log this message")
        if kind == "timeout":
            await asyncio.sleep(1)
        if kind == "cancelled":
            raise asyncio.CancelledError
        return ""

    monkeypatch.setattr(logic, "run", run)
    if kind == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    else:
        await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    assert not core.take_exit_request(event)
    assert not event.get_extra("sovereign_merge_turn")
    assert not getattr(event, "_sovereign_owned_request", False)
    assert (await core._web_trace())["data"]["items"][0]["logic_stage"]["status"] == kind
    assert "do not log" not in runtime.ADJ_LOG.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_exit_hooks_keep_language_clean_and_account_once(turn, monkeypatch):
    core, event = turn
    run = AsyncMock(return_value=BRIEF)
    monkeypatch.setattr(logic, "run", run)
    monkeypatch.setattr(core, "_ask_planner", AsyncMock(side_effect=AssertionError))
    monkeypatch.setattr(core, "_learning_context_for", lambda *a: "学习资料")
    monkeypatch.setattr(core, "_horizons_context_for", lambda *a: "见闻资料")
    projection = Mock(side_effect=AssertionError("unexpected eager world read"))
    monkeypatch.setattr(core, "internal_world", NS(get_reply_extra=projection))
    now = time.time()
    await core.prepare_for_turn(event, event.unified_msg_origin, now)
    await core.prepare_for_turn(event, event.unified_msg_origin, now)
    run.assert_awaited_once()
    stage = run.await_args.args[3]
    assert "学习资料" in stage.scene and "见闻资料" in stage.scene
    assert "学习资料" not in stage.system_prompt and "见闻资料" not in stage.system_prompt
    assert "你现在在干嘛" in stage.scene and "语言人设" not in stage.system_prompt
    projection.assert_not_called()
    plugin = NS(
        sovereign=core, _shutting_down=False, _persona_mode=lambda: False, shadow_mode=False,
        _event_in_scope=lambda e: "", series_telemetry=core.context._sovereign_series_telemetry,
    )
    gen = SovereignPlugin.sovereign_exit(plugin, event)
    request = copy.copy(await anext(gen))
    assert core.take_exit_request(event) is None
    request.func_tool = NS(tools=[NS(name="send_meme")])
    request.extra_user_content_parts = ["tool instruction"]
    request.contexts = [{"role": "tool", "content": "private"}]
    request.system_prompt = "foreign tools"
    request.prompt = "modified"
    request.tool_calls_result = [object()]
    await SovereignPlugin.sovereign_inject_finish(plugin, event, request)
    assert request.func_tool is None and request.tool_calls_result is None
    assert request.extra_user_content_parts == request.contexts == []
    assert "语言人设" in request.prompt and BRIEF in request.prompt
    assert all(s not in request.prompt + request.system_prompt for s in (
        "学习资料", "见闻资料", "逻辑人设", WORLD, "你现在在干嘛", "foreign tools",
    ))
    other = NS(system_prompt="other", prompt="other", func_tool=object())
    assert core.merge_apply_prompt(event, other) is False and other.func_tool
    response = NS(role="assistant", completion_text="在写代码", model="chat", usage={"input_tokens": 20})
    await SovereignPlugin.on_llm_response(plugin, event, response)
    await SovereignPlugin.on_llm_response(plugin, event, response)
    plugin.series_telemetry.record.assert_called_once()
    assert plugin.series_telemetry.record.call_args.kwargs["purpose"] == "language"
    from astrbot_plugin_sovereign.tests.test_sovereign_single_exit import Plain

    event.set_result(NS(chain=[Plain("在写代码"), NS(type="image")]))
    event.clear_result()
    core.after_host_send(event)
    assert core.rt_sent == 0
    core.after_host_send(event, delivered_text="在写代码", session_key=event.unified_msg_origin)
    with pytest.raises(StopAsyncIteration):
        await anext(gen)
    assert core.rt_sent == 1
    data = (await core._web_trace())["data"]
    assert "snapshots" not in data
    assert data["items"][0]["language_stage"]["status"] == "ok"
    assert data["items"][0]["exit"]["said"] == "在写代码"
    assert "咖啡店" not in runtime.ADJ_LOG.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_retired_hint_flag_does_not_change_logic_or_language(turn, monkeypatch):
    from astrbot_plugin_sovereign.tests.test_sovereign_chain_merge import _Event

    core, _ = turn
    run = AsyncMock(return_value=BRIEF)
    monkeypatch.setattr(logic, "run", run)
    assert not hasattr(runtime.SovereignCore, "inject_hint")
    assert not hasattr(runtime.SovereignCore, "_attach_hint")
    assert not hasattr(runtime.SovereignCore, "_world_context_for")
    samples = []
    now = time.time()
    for enabled in (False, True):
        config = {
            "sovereign_mode": "takeover", "sovereign_dry_run": False,
            "sovereign_hint_inject_enabled": enabled,
            "sovereign_persona_inject_logic": "逻辑人设",
            "sovereign_persona_inject_language": "语言人设",
            "sovereign_planner_enabled": False,
        }
        local = runtime.SovereignCore(core.context, config)
        assert "hint_inject_enabled" not in local.cfg
        assert config["sovereign_hint_inject_enabled"] is enabled
        event = _Event("你现在在干嘛")
        event.set_extra("sovereign_hint", "废弃的直注约束")
        event.set_extra("sovereign_peer_hint", "本轮对象提示")
        await local.prepare_for_turn(event, event.unified_msg_origin, now)
        stage = run.await_args.args[3]
        req = local.take_exit_request(event)
        assert req and local.merge_apply_prompt(event, req) and req.func_tool is None
        assert "本轮对象提示" in stage.scene and "逻辑人设" in stage.system_prompt
        assert "语言人设" in req.prompt and BRIEF in req.prompt
        assert "语言人设" not in req.system_prompt and BRIEF not in req.system_prompt
        assert "逻辑人设" not in req.system_prompt + req.prompt
        assert "本轮对象提示" not in stage.system_prompt + req.system_prompt + req.prompt
        assert WORLD not in req.system_prompt + req.prompt
        sample = (stage.system_prompt, stage.scene, req.system_prompt, req.prompt)
        assert all("废弃的直注约束" not in part for part in sample)
        samples.append(sample)
    assert run.await_count == 2 and samples[0] == samples[1]


@pytest.mark.asyncio
async def test_missing_world_only_reports_unavailability_on_explicit_question(turn):
    import json
    from astrbot_plugin_sovereign.tests.test_sovereign_chain_merge import _Event

    core, _ = turn
    core.internal_world = None
    ask = SovereignPlugin.get_dynamics_world_state
    plugin = NS(sovereign=core)
    for text in ("你好", "别告诉我你现在在干嘛", "“你现在在干嘛”"):
        assert json.loads(await ask(plugin, _Event(text))) == {"available": False}
    result = json.loads(await ask(plugin, _Event("你现在在干嘛")))
    assert result["available"] is False and "未就绪" in result["reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize("ask_world", [True, False])
async def test_sdk_executes_only_requested_tools(turn, monkeypatch, ask_world):
    pytest.importorskip("astrbot.core.astr_agent_runtime.main_agent.config")
    from astrbot.core.platform.astr_message_event import AstrMessageEvent, MessageType
    from astrbot.core.provider.entities import LLMResponse, TokenUsage
    from astrbot.core.provider.func_tool_manager import FunctionToolManager
    from astrbot.core.provider.provider import Provider
    from astrbot.core.star.context import Context

    core, _ = turn
    core.cfg.update(planner_enabled=True, logic_provider_id="logic-provider" if ask_world else "", prompt_snapshot=True)
    text = "你现在在干嘛" if ask_world else "你好"
    msg = NS(type=MessageType.GROUP_MESSAGE, message=[], self_id="bot", sender=NS(nickname="小夏", user_id="a"))
    event = AstrMessageEvent(text, msg, NS(id="test", name="test", support_proactive_message=True), "100")
    event.set_extra("sovereign_trace", "314159")
    manager = FunctionToolManager()
    world = AsyncMock(return_value="咖啡店写代码")
    core.internal_world = NS(tool_get_world_state=world)

    async def get_state(local):
        return await SovereignPlugin.get_dynamics_world_state(NS(sovereign=core), local)

    for name in (WORLD, "disabled", "excluded", "send_meme", "send_message_to_user", "denied"):
        manager.add_func(name, [], name, get_state)
    manager.get_func("disabled").active = False
    manager._check_tool_permission = AsyncMock(return_value=None)
    calls = []

    class OfflineProvider(Provider):
        get_current_key = Mock()
        set_key = Mock()
        get_models = AsyncMock()

        async def text_chat(self, **kwargs):
            calls.append(kwargs)
            usage = TokenUsage(input_other=9, input_cached=2, output=3)
            if ask_world and len(calls) == 1:
                return LLMResponse(
                    role="assistant", tools_call_name=[WORLD], tools_call_args=[{}], tools_call_ids=["world"],
                    usage=usage,
                )
            return LLMResponse(
                role="assistant", completion_text=BRIEF if ask_world else BRIEF.replace("在咖啡店写代码", "无").replace("正在写代码", "回应问候"),
                usage=usage, reasoning_content="never forward this",
            )

    provider = OfflineProvider({"id": "logic-provider"}, {})
    context = object.__new__(Context)
    context.conversation_manager = NS()
    context.get_current_chat_provider_id = AsyncMock(return_value="session-provider")
    context.provider_manager = NS(llm_tools=manager, get_provider_by_id=AsyncMock(return_value=provider))
    context.get_config = lambda umo: {"agent": {"config": {"persona": {"safety_mode": False}}}}
    context.persona_manager = NS(resolve_selected_persona=AsyncMock(return_value=(
        "persona", {"tools": [WORLD, "send_meme", "disabled", "denied", "send_message_to_user"]}, False,
    )))
    context._sovereign_series_telemetry = core.context._sovereign_series_telemetry
    core.context = context
    core.cfg.update(inject_guard_enabled=True, inject_deny_tools=["denied"])
    hint = hint_schema.Hint.from_payload({"timing": "direct", "target": "小夏", "stance": "轻松"})
    monkeypatch.setattr(core, "_ask_planner", AsyncMock(return_value=hint))
    await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    core._ask_planner.assert_not_awaited()
    assert len(calls) == (2 if ask_world else 1)
    assert [tool.name for tool in calls[0]["func_tool"].tools] == [WORLD, "send_meme"]
    assert "逻辑人设" in str(calls[0]["contexts"]) and "对象：小夏" not in str(calls[0]["contexts"])
    assert "语言人设" not in str(calls[0]["contexts"])
    context.provider_manager.get_provider_by_id.assert_awaited_once_with(
        "logic-provider" if ask_world else "session-provider"
    )
    assert context.get_current_chat_provider_id.await_count == int(not ask_world)
    assert manager._check_tool_permission.await_count == world.await_count == int(ask_world)
    if ask_world:
        assert "咖啡店写代码" in str(calls[1]["contexts"])
        assert world.await_args.args[0] is not event
    req = core.take_exit_request(event)
    assert req and req.func_tool is None and "never forward this" not in req.prompt
    data = (await core._web_trace())["data"]
    assert data["items"][0]["logic_stage"]["calls"] == int(ask_world)
    assert data["snapshots"]["314159"]["prepared"]["prompt"]["chars"] == len(req.prompt)
    assert "语言人设" not in str(data["snapshots"])
    records = context._sovereign_series_telemetry.record.call_args_list
    assert len(records) == len(calls)
    assert all(c.kwargs["purpose"] == "logic" for c in records)
    assert sum(extract_usage(c.kwargs["response"]).total_tokens for c in records) == 14 * len(calls)
    assert extract_usage(LLMResponse("assistant", usage=TokenUsage(9, 2, 3))).cached_tokens == 2

    # Run the unbound request through the actual host builder and model loop.
    from astrbot.core.astr_agent_runtime import hooks
    from astrbot.core.astr_agent_runtime.main_agent import builder
    from astrbot.core.astr_agent_runtime.main_agent.config import MainAgentBuildConfig

    plugin = NS(
        sovereign=core, _shutting_down=False, _persona_mode=lambda: False,
        shadow_mode=False, _event_in_scope=lambda e: "", series_telemetry=context._sovereign_series_telemetry,
    )
    seen = []

    async def request_hook(ev, event_type, request, **kwargs):
        seen.append("request")
        assert request.func_tool.get_tool("send_message_to_user")
        await SovereignPlugin.sovereign_inject_finish(plugin, ev, request)
        return False

    async def response_hook(ev, event_type, *args, **kwargs):
        if event_type.name == "OnLLMResponseEvent":
            seen.append("response")
            await SovereignPlugin.on_llm_response(plugin, ev, args[0])
        return False

    monkeypatch.setattr(builder, "call_event_hook", request_hook)
    monkeypatch.setattr(hooks, "call_event_hook", response_hook)
    event.set_extra("provider_request", req)
    config = MainAgentBuildConfig(
        tool_call_timeout=5, call_request_hook=True, streaming_response=False,
        kb_agentic_mode=True, add_cron_tools=False,
    )
    model = OfflineProvider({"id": "language-provider"}, {})
    model.text_chat = AsyncMock(return_value=LLMResponse("assistant", "在写代码", usage=TokenUsage(3, 1, 2)))
    result = await builder.build_main_agent(
        event=event, plugin_context=context, provider=model, req=copy.copy(req), config=config,
    )
    async for _ in result.agent_runner.step_until_done(2):
        pass
    assert seen == ["request", "response"]
    audit = core._snapshot_view()["314159"]
    await core.flush_prompt_snapshots()
    assert audit["status"] == "dispatched"
    assert audit["dispatched"]["prompt"]["chars"] == len(result.provider_request.prompt)
    assert result.provider_request.func_tool is None
    assert model.text_chat.await_count == 1
    host_args = model.text_chat.await_args.kwargs
    assert not host_args["func_tool"] and "语言人设" in str(host_args["contexts"])
    assert "逻辑人设" not in str(host_args["contexts"]) and WORLD not in str(host_args["contexts"])
    assert records[-1].kwargs["purpose"] == "language"
    assert len(records) == len(calls) + 1


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["veto", "timeout", "success"])
async def test_direct_wake_cannot_trigger_native_fallback(turn, monkeypatch, outcome):
    from astrbot_plugin_sovereign.core.turn_pipeline import _PreparedTurn

    core, event = turn
    event.is_at_or_wake_command = True
    core.cfg["logic_timeout"] = 0.1
    session = NS(state_lock=asyncio.Lock(), touch=Mock(), generation_task=None)
    result = NS(session_id="test", last_event=event, metadata={"native_pipeline": True})
    prepared = object.__new__(_PreparedTurn)
    prepared.node = NS(metadata={})
    prepared.explicit_platform = True

    def finish(_):
        result.metadata["merge_speak"] = True

    async def generate(*args):
        assert not session.state_lock.locked()
        assert event.call_llm and not event.is_stopped()
        if outcome == "timeout":
            await asyncio.sleep(1)
        return BRIEF

    monkeypatch.setattr(core, "participation_veto", AsyncMock(return_value=(outcome == "veto", "")))
    wall = time.time()
    if outcome == "success":
        event._text = "他俩吵架都要我站队，我该怎么回？"
        core.cfg["planner_enabled"] = True
        monkeypatch.setattr(core, "_make_planner_call", lambda umo: AsyncMock(
            return_value='{"timing":"direct","target":"小夏","stance":"轻松","forbidden":[]}'
        ))
    run = AsyncMock(side_effect=generate)
    monkeypatch.setattr(logic, "run", run)
    plugin = NS(
        _shutting_down=False, sovereign=core, _sessions={"test": session}, _metric=Mock(),
        debounce=NS(is_result_current=lambda r: True, finish_result=Mock(), release_result_media=Mock()),
        time_service=NS(time=lambda: 4200.0, wall_time=lambda: wall),
        _persona_mode=lambda: True, _prepare_turn_locked=lambda r: prepared,
        _prepared_turn_current=lambda t: True, _finish_turn_locked=finish,
        _enrich_topic_background=Mock(), _create_background_task=Mock(),
    )
    plugin._suppress_native_llm = SovereignPlugin._suppress_native_llm.__get__(plugin)
    await SovereignPlugin.on_turn_flushed(plugin, result)
    session.touch.assert_called_once_with(4200.0)
    assert core.participation_veto.await_args.args[2] == wall
    if outcome == "success":
        log = runtime.ADJ_LOG.read_text(encoding="utf-8")
        planner_line = next(line for line in log.splitlines() if " | planner=ok" in line)
        assert planner_line.startswith(time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(wall)))
        assert (await core._web_trace())["data"]["items"][0]["planner"]["target"] == "小夏"
    assert event.call_llm and event._sovereign_blocks_native and not event.is_stopped()
    assert run.await_count == int(outcome != "veto")
    requests = [req async for req in SovereignPlugin.sovereign_exit(plugin, event)]
    assert len(requests) == int(outcome == "success")
    assert not [req async for req in SovereignPlugin.sovereign_exit(plugin, event)]


@pytest.mark.asyncio
async def test_missing_stage_cannot_restore_host_tools(turn, monkeypatch):
    core, event = turn
    monkeypatch.setattr(logic, "run", AsyncMock(return_value=BRIEF))
    await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    request = core.take_exit_request(event)
    request.func_tool = NS(tools=[NS(name=WORLD)])
    event.set_extra("sovereign_merge_zones", None)
    await SovereignPlugin.sovereign_inject_finish(NS(sovereign=core, _shutting_down=False), event, request)
    assert request.func_tool is None and event.is_stopped()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["current", "foreign", "other_turn", "privacy", "epoch", "stopped"])
async def test_native_language_request_only_admits_its_own_turn(turn, monkeypatch, case):
    core, event = turn
    monkeypatch.setattr(logic, "run", AsyncMock(return_value=BRIEF))
    await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    request = copy.copy(core.take_exit_request(event))
    assert not getattr(event, "_sovereign_owned_request", False)
    if case == "foreign":
        request = NS()
    elif case == "other_turn":
        request._sovereign_trace = "different"
    session = NS(last_media_gate={"privacy_hit": case == "privacy"})
    plugin = NS(
        _shutting_down=False, shadow_mode=False, _boundary_blocks_event=lambda ev: False,
        _event_in_scope=lambda ev: "group", _sessions={"group": session}, _metric=Mock(),
        _event_epoch_is_current=lambda ev, key: case != "epoch",
        _event_user_revision_is_current=lambda ev, rt: case != "stopped",
    )
    plugin._suppress_native_llm = SovereignPlugin._suppress_native_llm.__get__(plugin)
    plugin._suppress_native_llm(event)
    await SovereignPlugin.on_llm_request(plugin, event, request)
    assert event.call_llm and event.is_stopped() == (case != "current")
    if case == "current":
        assert core.merge_apply_prompt(event, request)
        assert request.func_tool is None


@pytest.mark.asyncio
async def test_language_result_preserves_all_paragraphs_and_native_delivery_guard(turn, monkeypatch):
    from astrbot.core.message.components import Plain
    from astrbot.core.message.message_event_result import MessageEventResult, ResultContentType
    from astrbot_plugin_sovereign.tests.test_member_stop import NativeEvent
    from astrbot_plugin_sovereign.tests.test_plugin_lifecycle import _plugin

    core, _ = turn
    # Only the takeover fixture below should prepare this event. The helper
    # plugin's random shadow interjection can otherwise consume the same turn.
    plugin = _plugin({"daily_rhythm_enabled": False, "sovereign_mode": "off"})
    event = NativeEvent("今天有什么安排？", is_at_or_wake_command=True)
    event._extras = {}
    event.get_extra = event._extras.get
    event.set_extra = event._extras.__setitem__
    event.get_message_str = lambda: event.message_str
    event.get_sender_name = lambda: "小夏"
    text = "今天没什么大安排。\n\n早上整理了干花。\n\n现在要收拾厨房。"
    result = MessageEventResult(chain=[Plain(text)], result_content_type=ResultContentType.LLM_RESULT)
    try:
        await plugin.on_group_message(event)
        plugin.sovereign = core
        monkeypatch.setattr(logic, "run", AsyncMock(return_value=BRIEF))
        await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
        req = core.take_exit_request(event)
        assert core.merge_apply_prompt(event, req)
        plugin.pacer.shape_and_fragment = Mock(side_effect=AssertionError("legacy fragmentation"))
        plugin.style_shaper.adapt_style = Mock(side_effect=AssertionError("legacy style"))
        plugin._send_owned = AsyncMock(side_effect=AssertionError("private send"))
        await plugin.on_llm_response(event, NS(role="assistant", completion_text=text))
        event.set_result(result)
        await plugin.on_decorating_result(event)
        assert event.get_result() is result and result.is_llm_result()
        assert result.chain[0].text == text and core.rt_sent == 0
        context = plugin._native_context_by_event[(event.unified_msg_origin, id(event))]
        assert context.installed and not context.streamed and context.fragments == (text,)
        await event.send(result.derive(result.chain))
        await plugin.after_message_sent(event)
        assert event.replies_sent == [text] and core.rt_sent == 1
        plugin._send_owned.assert_not_awaited()
        plugin.pacer.shape_and_fragment.assert_not_called()
    finally:
        await plugin.terminate()


def test_legacy_planner_recovery_needs_matching_session_and_long_trace():
    from astrbot_plugin_sovereign.core.sovereign.web_snapshot import parse_logic_chains

    trace = "1797676745196081200"
    day = "2026-12-19"
    row = f"{day} 18:39:05 | mode=takeover | trace={trace} | umo=x | text='hi'"
    old = f"1970-01-07 18:39:10 | umo=x | trace={trace} | planner=ok timing=direct target='小夏'"
    raw = row + "\n" + old
    assert parse_logic_chains(raw, day)["items"][0]["planner"]["target"] == "小夏"
    assert parse_logic_chains(old, day)["count"] == 0
    for rejected in (raw.replace(trace, "123456"), row + "\n" + old.replace("umo=x", "umo=y"),
                     raw.replace("1970-01-07", "2026-12-18")):
        assert "planner" not in parse_logic_chains(rejected, day)["items"][0]


def test_config_shows_running_models_and_rejects_invalid_values(turn):
    from astrbot_plugin_sovereign.core.config import parse_runtime_config
    from astrbot_plugin_sovereign.core.config_panel import ConfigPanel

    core, _ = turn
    core.cfg["logic_max_steps"] = 4
    base = parse_runtime_config({})[0]
    panel = ConfigPanel(NS(
        sovereign=core, _runtime_config=base, context=NS(get_provider_by_id=lambda name: None),
    ))
    schema = panel._config_schema()
    assert panel.get_effective_config()["sovereign_logic_max_steps"] == 4
    assert panel.get_effective_config(runtime_config=base)["sovereign_logic_max_steps"] == 6
    for key, value in [("sovereign_logic_max_steps", 17), ("sovereign_logic_timeout", 0)]:
        with pytest.raises(ValueError):
            panel._normalize_config_update_value(key, value, schema[key])
    for role in ("jev", "planner", "logic"):
        key = f"sovereign_{role}_provider_id"
        assert schema[key]["_special"] == "select_provider"
        panel._validate_model_selection(base, {key: ""})
        with pytest.raises(ValueError):
            panel._validate_model_selection(base, {key: "unknown"})
