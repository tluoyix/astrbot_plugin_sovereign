"""Read-only budget evidence using B2's offline providers and the SDK's actual tool loop."""

import asyncio
import json
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.llm_adapter import LLMAdapter
from astrbot_plugin_sovereign.core.sovereign import budget, panel_budget as panel
from astrbot_plugin_sovereign.main import SovereignPlugin
from .test_peer_models import provider_for, rank_messages, row
from .test_plugin_lifecycle import _plugin
from .test_sovereign_budget import CONFLICT, _enter, core as core, sdk as sdk


def read(core, event, *, current=False):
    umo = event.unified_msg_origin
    trace = None if current else event.get_extra("sovereign_trace")
    result = panel.snapshot(core, umo=umo, trace=trace)
    assert result["available"] and result["reason"] is None
    data = result["data"]
    assert data["limit"] == budget.LIMIT == 4
    assert data["used"] == len(data["calls"]) == 4 - data["unused"]
    assert data["calls"] == budget.attached(event).calls
    assert data["remaining"] == budget.attached(event).remaining
    assert data["host_retries"] is None
    return data


def missing(core, umo, trace=None):
    result = panel.snapshot(core, umo=umo, trace=trace)
    assert result == {"available": False, "reason": result["reason"], "data": {}}
    assert result["reason"]
    return result["reason"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("script", "causes"), [
    (["retry", "tool"], ["initial", "retry", "tool_followup"]),
    (["tool", "tool"], ["initial", "tool_followup", "tool_followup"]),
])
async def test_order_tool_and_receipt(core, sdk, script, causes):
    from astrbot.core.provider.entities import TokenUsage

    event = sdk.event("查一下 SECRET-PROMPT")
    sdk.script = script.copy()
    await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    data = read(core, event)
    assert data["planner"] == {"status": "skipped", "reason": "not_needed", "ms": None}
    assert data["language"] == "prepared" and data["remaining"] == 1
    assert data["logic"]["status"] == "ok" and data["logic"]["ms"] >= 0
    assert data["tools"] == sdk.tool.await_count == script.count("tool")
    assert [e["kind"] for e in data["events"]] == [
        kind for action in script + ["end"] for kind in (["model", "tool"] if action == "tool" else ["model"])
    ]
    calls = [e for e in data["events"] if e["kind"] == "model"]
    assert [e["cause"] for e in calls] == causes
    assert all(e["reserve"] == 1 and set(e["tokens"].values()) == {None} for e in calls)
    assert all(e["ms"] >= 0 for e in data["events"])
    assert all(e["status"] == "ok" for e in data["events"] if e["kind"] == "tool")
    if "retry" in script:
        assert calls[0]["status"] == "empty_output"
    req = core.take_exit_request(event)
    assert read(core, event)["language"] == "issued" and not core.take_exit_request(event)
    assert core.merge_apply_prompt(event, req)
    core.claim_language(event)
    sent = read(core, event)
    assert sent["language"] == "handoff" and sent["used"] == 4 and sent["remaining"] == 0
    assert sent["events"][-1]["status"] == "dispatched" and sent["events"][-1]["ms"] is None
    assert sent["calls"] == sdk.calls + ["language"]
    response = NS(completion_text="SECRET-REPLY", reasoning_content="SECRET-THINK",
                  usage=TokenUsage(input_other=12, input_cached=5, output=3))
    core.record_language(event, response)
    final = read(core, event)
    receipt = final["events"][-1]
    assert receipt["kind"] == "handoff" and receipt["ms"] >= 0 and receipt["status"] == "ok"
    assert receipt["tokens"] == {"input": 17, "cached_input": 5, "output": 3}
    assert "SECRET" not in json.dumps(final, ensure_ascii=False)
    assert "真实离线结果" not in str(final) and "回谁" not in str(final)
    assert sent["events"][-1]["status"] == "dispatched"  # detached previous snapshot
    receipt["tokens"]["input"] = -1
    final["planner"].clear()
    assert read(core, event)["events"][-1]["tokens"]["input"] == 17
    assert read(core, event)["planner"]["reason"] == "not_needed"
    assert sdk.calls == ["logic"] * 3
    core.context.send_message.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("prefix", "tools", "enabled", "broken", "status", "reason"), [
    (0, True, False, False, "skipped", "disabled"),
    (1, True, True, False, "skipped", "reserve_tool_followup"),
    (1, False, True, False, "ok", None),
    (2, False, True, False, "skipped", "reserve_logic_language"),
    (0, True, True, True, "degraded", "error"),
])
async def test_planner_paths(core, sdk, prefix, tools, enabled, broken, status, reason):
    core.cfg.update(planner_enabled=enabled, veto_enabled=prefix == 2)
    event = sdk.event(CONFLICT)
    if not tools:
        sdk.persona["tools"] = []
    sdk.broken_planner = broken
    if prefix:
        await _enter(core, event)
    if prefix == 2:
        assert not (await core.participation_veto(event, event.unified_msg_origin, time.time()))[0]
    await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    data = read(core, event)
    assert (data["planner"]["status"], data["planner"]["reason"]) == (status, reason)
    assert (data["planner"]["ms"] is None) == (status == "skipped")
    assert data["calls"] == sdk.calls
    assert ("planner" in sdk.calls) == (status != "skipped")
    assert all(e["reserve"] == 2 for e in data["events"][:-1])
    if broken:
        assert data["events"][0]["status"] == "error"


@pytest.mark.asyncio
async def test_missing_provider_and_invalid_planner_do_not_fabricate_calls(core, sdk, monkeypatch):
    core.cfg["planner_provider_id"] = ""
    core.context.get_using_provider = Mock(return_value=None)
    event = sdk.event()
    await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    data = read(core, event)
    assert data["planner"]["status"] == "skipped" and data["planner"]["reason"] == "unavailable"
    assert data["calls"] == sdk.calls == ["logic"]
    monkeypatch.setattr(core, "_make_planner_call", lambda *_: AsyncMock(return_value="secret"))
    other = sdk.event(mid="other")
    await core.prepare_for_turn(other, other.unified_msg_origin, time.time())
    assert read(core, other)["planner"]["reason"] == "bad_json"
    assert read(core, other)["used"] == 2


@pytest.mark.asyncio
async def test_veto_gate_and_rejected_retry(core, sdk):
    core.cfg["veto_enabled"] = True
    event = sdk.event()
    umo = event.unified_msg_origin
    sdk.veto = True
    await _enter(core, event)
    assert (await core.participation_veto(event, umo, time.time()))[0]
    core.discard_exit_request(event)
    data = read(core, event)
    assert data["calls"] == ["jev", "veto"] and data["closed_by"] == "veto"
    assert data["unused"] == 2 and data["remaining"] == 0 and data["planner"]["reason"] == "veto"
    second = sdk.event(mid="second")
    await _enter(core, second)
    core.discard_exit_request(second)
    assert read(core, second)["closed_by"] == "gate"
    third = sdk.event(mid="third")
    sdk.veto = False
    sdk.script = ["retry"]
    await _enter(core, third)
    assert not (await core.participation_veto(third, umo, time.time()))[0]
    await core.prepare_for_turn(third, umo, time.time())
    data = read(core, third)
    assert data["calls"] == ["jev", "veto", "logic"]
    assert data["denied"] == {"stage": "logic", "reserve": 1, "reason": "reserve", "after": 3}
    assert not core.take_exit_request(third) and data["remaining"] == 0 and data["unused"] == 1
    assert read(core, event)["closed_by"] == "veto"


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [True, False])
async def test_cancellation_timeout_and_running_snapshot(core, sdk, monkeypatch, cancel):
    started = asyncio.Event()

    async def wait(**kw):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(sdk.provider, "text_chat", wait)
    event = sdk.event("你好")
    core.cfg["logic_timeout"] = 10 if cancel else .25
    task = asyncio.create_task(core.prepare_for_turn(event, event.unified_msg_origin, time.time()))
    await asyncio.wait_for(started.wait(), 3)
    row = read(core, event)["events"][0]
    assert row["status"] == "running" and row["ms"] is None
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    else:
        await task
    data = read(core, event)
    assert data["logic"]["status"] == ("cancelled" if cancel else "timeout")
    assert data["calls"] == ["logic"] and data["events"][0]["status"] == "cancelled"
    assert not core.take_exit_request(event)


@pytest.mark.asyncio
async def test_concurrency_trace_and_instance_boundaries(core, sdk):
    first, second, other = sdk.event("你好"), sdk.event("你好", mid="next"), sdk.event("你好", session="101")
    umo = first.unified_msg_origin
    for event, trace in ((first, "101"), (second, "102"), (other, "101")):
        event.set_extra("sovereign_trace", trace)
    await asyncio.gather(*(core.prepare_for_turn(e, e.unified_msg_origin, time.time())
                           for e in (first, second, other, first)))
    assert sdk.calls == ["logic"] * 3
    assert core.take_exit_request(first)
    assert read(core, second, current=True)["trace"] == "102"
    assert read(core, first)["language"] == "issued" and read(core, other)["language"] == "prepared"
    assert missing(core, other.unified_msg_origin, "102") == "no_evidence"
    assert missing(NS(_turns=budget.TurnRegistry()), umo, "101") == "no_evidence"
    assert missing(NS(), umo) == "unavailable"
    for bad in ("", "100", "test::100", "test:GroupMessage:", " " + umo, None):
        assert missing(core, bad) == "invalid_umo"
    for bad in ("-", "", " ", 101, "101\n", "?" * 100):
        assert missing(core, umo, bad) == "invalid_trace"
    assert missing(core, umo, "999") == "no_evidence"
    replay = sdk.event("你好")
    assert core._turns.get(replay, umo).closed and read(core, second, current=True)["trace"] == "102"
    duplicate = sdk.event("你好", mid="dup")
    duplicate.set_extra("sovereign_trace", "101")
    await core.prepare_for_turn(duplicate, umo, time.time())
    assert missing(core, umo, "101") == "ambiguous_trace"


@pytest.mark.asyncio
async def test_routing_debits_and_background_isolation(core, sdk):
    event = sdk.event()
    umo = event.unified_msg_origin
    context, _ = provider_for([NS(index=0, relevance_score=.5)])
    generate = AsyncMock(return_value=NS(completion_text="ok", usage={"input_tokens": 12, "output_tokens": 2}))
    router = LLMAdapter(NS(llm_generate=generate), "same")
    with budget.routing_scope(event, core):
        await rank_messages(context, "offline", [row(0)], row(1, "other"))
        await router.generate(umo=umo, purpose="routing", prompt="x", system_prompt="y")
        with pytest.raises(budget.BudgetExhausted):
            await router.generate(umo=umo, purpose="routing", prompt="x", system_prompt="y")
    await router.generate(umo=umo, purpose="routing", prompt="x", system_prompt="y")
    data = read(core, event)
    assert data["calls"] == ["peer_rank", "routing"] and data["closed_by"] == "reserve"
    assert data["events"][1]["tokens"] == {"input": 12, "output": 2, "cached_input": None}
    assert all(e["ms"] >= 0 and e["reserve"] == 2 for e in data["events"])
    assert generate.await_count == 2 and "request_max_retries" not in generate.await_args.kwargs


@pytest.mark.asyncio
async def test_recall_merged_source_and_reset_cannot_resurrect(core, sdk):
    first, second, other = sdk.event("你好"), sdk.event("你好", mid="next"), sdk.event("你好", session="101")
    umo = first.unified_msg_origin
    for e in (first, other):
        await core.prepare_for_turn(e, e.unified_msg_origin, time.time())
    with budget.routing_scope(second, core, sources=[first, second]):
        await core.prepare_for_turn(second, umo, time.time())
    notice = NS(unified_msg_origin=umo, message_obj=NS(raw_message={
        "notice_type": "group_recall", "message_id": "id1", "group_id": "100"}))
    plugin = NS(sovereign=core, enabled=True, _shutting_down=False, _sessions={})
    await SovereignPlugin.on_platform_recall_notice(plugin, notice)
    for e in (first, second):
        missing(core, umo, e.get_extra("sovereign_trace"))
    missing(core, umo)
    assert read(core, other)["used"] == 1
    new = sdk.event("你好", mid="new")
    await core.prepare_for_turn(new, umo, time.time())
    host = _plugin()
    host.sovereign = core
    host._invalidate_pending_generation = Mock()
    host._reset_session_state(umo, invalidate=False)
    host._invalidate_pending_generation.assert_not_called()
    assert core.take_exit_request(new)  # observing reset did not touch the live claim
    missing(core, umo, new.get_extra("sovereign_trace"))
    missing(core, umo)
    assert read(core, other)["used"] == 1


@pytest.mark.asyncio
async def test_standalone_direct_language_has_no_host_claim(core, sdk):
    event = sdk.event("戳一戳")
    umo = event.unified_msg_origin
    core.rt.state(umo, time.time()).energy.value = 100
    assert await core.poke_reply(event, "资料", 1)
    data = read(core, event)
    assert data["planner"]["reason"] == "poke" and data["trace"] is None
    assert data["language"] == "direct" and data["calls"] == ["logic", "language"]
    assert all(e["kind"] == "model" for e in data["events"])
    missing(core, umo, "12345")
    core.context.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_history_and_tool_bounds_no_sensitive_data(core):
    umo = "platform:GroupMessage:1"
    for index in range(panel.MAX_TURNS + 1):
        turn = core._turns.standalone(umo)
        turn.panel.identify(str(index))
    missing(core, umo, "0")
    secret = "SECRET-DO-NOT-COPY"
    with pytest.raises(ValueError):
        await turn.bind("jev", AsyncMock(side_effect=ValueError(secret)))()
    for i in range(panel.MAX_TOOLS + 4):
        tool = NS(name=secret)
        turn.panel.tool_start(tool)
        turn.panel.tool_end(tool, NS(content=secret, isError=True))
    data = panel.snapshot(core, umo=umo)["data"]
    assert data["tools_truncated"] and data["tools"] == panel.MAX_TOOLS + 4
    assert len(data["events"]) == panel.MAX_TOOLS + 1
    assert all(e["status"] == "error" for e in data["events"])
    assert secret not in json.dumps(data, allow_nan=False)
    for i in range(panel.MAX_SESSIONS):
        core._turns.standalone(f"other:GroupMessage:{i}")
    missing(core, umo)
    assert len(core._turns.panel.sessions) == panel.MAX_SESSIONS


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["privacy", "stale", "epoch", "finalization"])
async def test_block_before_handoff_is_not_a_debit(core, sdk, reason):
    event = sdk.event("你好")
    umo = event.unified_msg_origin
    await core.prepare_for_turn(event, umo, time.time())
    req = core.take_exit_request(event)
    plugin = NS(
        sovereign=core, _shutting_down=False, shadow_mode=False, _boundary_blocks_event=lambda _: False,
        _event_in_scope=lambda _: umo, _sessions={umo: NS(last_media_gate={"privacy_hit": reason == "privacy"})},
        _event_epoch_is_current=lambda *_: reason != "epoch",
        _event_user_revision_is_current=lambda *_: reason != "stale", _suppress_native_llm=Mock(),
    )
    if reason == "finalization":
        event.set_extra("sovereign_merge_zones", None)
        await SovereignPlugin.sovereign_inject_finish(plugin, event, req)
    else:
        await SovereignPlugin.on_llm_request(plugin, event, req)
    data = read(core, event)
    assert event.is_stopped() and data["language"] == "blocked" and data["language_block"] == reason
    assert data["calls"] == sdk.calls == ["logic"]


@pytest.mark.asyncio
async def test_real_usage_is_per_attempt_not_inferred_from_text(core, sdk, monkeypatch):
    from astrbot.core.provider.entities import TokenUsage

    original = sdk.provider.text_chat

    async def with_usage(**kwargs):
        response = await original(**kwargs)
        # SDK's default zero cannot establish whether a cache field was reported.
        response.usage = TokenUsage(input_other=len(sdk.calls) * 10, output=1)
        return response

    monkeypatch.setattr(sdk.provider, "text_chat", with_usage)
    event = sdk.event()
    sdk.script = ["tool"]
    await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    data = read(core, event)
    assert data["calls"] == ["planner", "logic", "logic"]
    assert [r["tokens"] for r in data["events"] if r["kind"] == "model"] == [
        {"input": i, "output": 1, "cached_input": None} for i in (10, 20, 30)
    ]


@pytest.mark.asyncio
async def test_wrong_trace_receipt_recall_and_foreign_registry(core, sdk):
    event = sdk.event("你好")
    umo = event.unified_msg_origin
    await core.prepare_for_turn(event, umo, time.time())
    trace = event.get_extra("sovereign_trace")
    req = core.take_exit_request(event)
    assert core.merge_apply_prompt(event, req)
    core.claim_language(event)
    event.set_extra("sovereign_trace", "another")
    core.record_language(event, NS(completion_text="foreign", usage={"input_tokens": 22}))
    assert read(core, event, current=True)["events"][-1]["status"] == "dispatched"
    missing(core, umo, "another")
    core.expression_host = NS(_sessions={umo: NS(recalled_id_set={"id1"})})
    missing(core, umo, trace)
    core.expression_host = None
    foreign = NS(_turns=budget.TurnRegistry())
    assert foreign._turns.get(event, umo) is budget.attached(event)
    missing(foreign, umo, trace)
    missing(core, umo, trace)


@pytest.mark.asyncio
async def test_logic_admission_refusal_and_tool_violation(core, sdk, monkeypatch):
    from astrbot.core import agent_input

    event = sdk.event()
    await _enter(core, event)
    with monkeypatch.context() as m:
        m.setattr(agent_input, "admit_agent_input", AsyncMock(return_value=False))
        await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    data = read(core, event)
    assert data["calls"] == ["jev"] and data["logic"]["reason"] == "admission_denied"
    assert data["planner"]["reason"] == "admission_denied"
    assert not core.take_exit_request(event)
    other = sdk.event(mid="other")
    sdk.persona["tools"] = []
    sdk.script = ["tool"]
    await core.prepare_for_turn(other, other.unified_msg_origin, time.time())
    second = read(core, other)
    assert second["logic"]["reason"] == "unexpected_tool_call"
    assert second["tools"] == 0 and not core.take_exit_request(other)


@pytest.mark.asyncio
async def test_older_completion_cannot_overwrite_newer_turn_or_revive_reset(core, sdk):
    first, second = sdk.event(), sdk.event(mid="new")
    umo = first.unified_msg_origin
    first.set_extra("sovereign_trace", "1000")
    second.set_extra("sovereign_trace", "1001")
    waiting, release = asyncio.Event(), asyncio.Event()

    async def invoke(event, value):
        turn = core._turns.get(event, umo)
        with turn.attempt("jev", reserve=2):
            if event is first:
                waiting.set()
                await release.wait()
            panel.report_usage(NS(usage={"input_tokens": value, "cached_input_tokens": 0}))

    task = asyncio.create_task(invoke(first, 11))
    await asyncio.wait_for(waiting.wait(), 1)
    await invoke(second, 22)
    release.set()
    await task
    assert read(core, first)["events"][0]["tokens"]["input"] == 11
    current = read(core, second, current=True)
    assert current["events"][0]["tokens"] == {"input": 22, "output": None, "cached_input": 0}
    waiting.clear()
    release.clear()
    task = asyncio.create_task(invoke(first, 33))
    await asyncio.wait_for(waiting.wait(), 1)
    panel.invalidate(core, umo)
    release.set()
    await task
    missing(core, umo)
    missing(core, umo, "1000")


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [True, False])
async def test_planner_interruption(core, sdk, monkeypatch, cancel):
    started = asyncio.Event()

    async def slow(*args):
        started.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(core, "_make_planner_call", lambda *_: slow)
    core.cfg["planner_timeout"] = 10 if cancel else .1
    event = sdk.event()
    task = asyncio.create_task(core.prepare_for_turn(event, event.unified_msg_origin, time.time()))
    await asyncio.wait_for(started.wait(), 2)
    if cancel:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not core.take_exit_request(event)
    else:
        await task
    data = read(core, event)
    assert data["planner"]["status"] == ("cancelled" if cancel else "degraded")
    assert data["planner"]["reason"] == (None if cancel else "timeout")
    assert data["calls"] == (["planner"] if cancel else ["planner", "logic"])
    assert data["events"][0]["status"] == "cancelled"
