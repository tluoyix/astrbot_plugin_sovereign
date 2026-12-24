"""Offline cross-group admission and single-owner billing checks for batch 12."""

import asyncio
import copy
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_sovereign.core.llm_adapter import LLMAdapter
from astrbot_plugin_sovereign.core.provider_budget import ProviderBudget, ProviderBudgetBusyError
from astrbot_plugin_sovereign.core.sovereign import budget, jev, jev_bridge
from astrbot_plugin_sovereign.core.systemone.routing import RoutedSystemOneClient
from astrbot_plugin_sovereign.core.systemone.usage_context import record_decision_usage
from .test_sovereign_budget import core as core, sdk as sdk, _enter
from .test_sovereign_jev_merge import _Event, UMO, _ModelContext


def shared(ctx):
    rows = []
    scheduler = ProviderBudget(capacity=2, telemetry=NS(record=lambda **kw: rows.append(kw)))
    scheduler._explicit_limits = True
    ctx._sovereign_provider_budget = scheduler
    return scheduler, rows


@pytest.mark.asyncio
async def test_default_provider_shares_explicit_adapter_queue_with_other_group(core):
    ctx = core.context
    scheduler, rows = shared(ctx)
    hold, entered = asyncio.Event(), asyncio.Event()

    async def generate(**kw):
        entered.set()
        await hold.wait()
        return NS(completion_text="ok")

    provider = NS(meta=lambda: NS(id="same", model="offline"),
                  text_chat=AsyncMock(return_value=NS(completion_text="ok")))
    ctx.get_using_provider = lambda *_: provider
    ctx.llm_generate = generate
    adapter = LLMAdapter(ctx, "same")
    async with scheduler.slot("same", "title"):
        job = asyncio.create_task(adapter.generate(umo="other", prompt="p", system_prompt=""))
        await asyncio.wait_for(entered.wait(), 1)
        call = core._transport(UMO, "jev", "")
        waiting = asyncio.create_task(call("sys", "body", 8))
        await asyncio.sleep(0)
        assert len(scheduler.waiters) == 1 and not provider.text_chat.await_count
        hold.set()
        await job
        assert await asyncio.wait_for(waiting, 1) == "ok"
    assert not scheduler.active and not scheduler.waiters
    assert [r["purpose"] for r in rows] == ["reply", "jev"]
    assert rows[-1]["group_id"] == UMO and rows[-1]["provider_id"] == "same"


@pytest.mark.asyncio
async def test_tool_loop_one_slot_per_transport_no_slot_while_tool_runs(core, sdk):
    from astrbot.core.provider.entities import TokenUsage

    scheduler, rows = shared(core.context)
    original = sdk.provider.text_chat
    observed = []

    async def model(**kw):
        observed.append(scheduler.active.copy())
        response = await original(**kw)
        response.usage = TokenUsage(input_other=7, input_cached=2, output=3)
        return response

    async def tool(*args):
        observed.append(scheduler.active.copy())
        return "ok"

    sdk.provider.text_chat = model
    sdk.tool.side_effect = tool
    sdk.script = ["tool"]
    core.cfg.update(veto_enabled=False)
    event = sdk.event()
    await _enter(core, event)
    await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    assert sdk.calls == budget.attached(event).calls == ["jev", "logic", "logic"]
    assert observed == [{"same": (1, 0)}, {"same": (1, 0)}, {}, {"same": (1, 0)}]
    assert [r["purpose"] for r in rows] == sdk.calls
    assert all(r["group_id"] == event.unified_msg_origin for r in rows)
    assert not scheduler.active


@pytest.mark.asyncio
async def test_standalone_direct_calls_single_receipt_each(core, sdk):
    scheduler, rows = shared(core.context)
    turn = core._turns.standalone(UMO)
    for role in ("logic", "language"):
        await core._plain_call(UMO, turn, role, "sys", "body")
    assert scheduler.counts["reply", "generation"] == 2
    assert [row["purpose"] for row in rows] == turn.calls == ["logic", "language"]
    assert not scheduler.active


@pytest.mark.asyncio
async def test_queued_veto_timeout_does_not_authorize_a_reply(core, sdk):
    scheduler, rows = shared(core.context)
    event = sdk.event()
    core.cfg.update(veto_enabled=True, veto_timeout=.05)
    async with scheduler.slot("same", "title"), scheduler.slot("same", "reply"):
        result = await core.participation_veto(event, event.unified_msg_origin, time.time())
        assert result == (True, "veto_budget")
        assert not scheduler.waiters
    turn = budget.attached(event)
    assert turn.closed and turn.calls == ["veto"]
    assert not sdk.calls and not rows and not scheduler.active


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [True, False])
async def test_duplicate_questionnaire_during_and_after_attempt(core, cancel):
    ctx = core.context = _ModelContext(fail=not cancel)
    scheduler, rows = shared(ctx)
    event = _Event("应该怎么做？")
    intent = jev.Intent(act=jev.ACT_REPLY, weight=.9)
    from functools import wraps
    original = ctx.llm_generate
    hold, entered = asyncio.Event(), asyncio.Event()

    @wraps(original)
    async def generate(**kw):
        entered.set()
        await hold.wait()
        return await original(**kw)

    ctx.llm_generate = generate

    async def ask(ev):
        return await core._model_intent(ev, UMO, time.time(), intent, None, False, history=[])

    first = asyncio.create_task(ask(event))
    await asyncio.wait_for(entered.wait(), 1)
    clone = copy.deepcopy(event)
    assert (await ask(clone))[0].silent
    if cancel:
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
    else:
        hold.set()
        assert await first == (intent, None)
    assert (await ask(event))[0].silent
    assert budget.attached(event).calls == ["jev"]
    assert scheduler.counts["routing", "generation"] == 1
    assert not scheduler.active
    # This request did reach the provider. The clone must not create another record.
    assert len(rows) == 1 and rows[0]["purpose"] == "jev"
    assert rows[0]["ok"] is False and rows[0]["response"] is None
    assert rows[0]["error_type"] == ("CancelledError" if cancel else "RuntimeError")
    assert rows[0]["queue_seconds"] >= 0 and rows[0]["generation_seconds"] >= 0


def test_only_platform_reply_evidence_is_used_for_recipient():
    from astrbot_plugin_sovereign.core.jev_decision import _aimed_only_at_others

    reply = type("Reply", (), {"id": "quoted", "sender_id": "peer", "sender_nickname": "nickname"})()
    quote = jev_bridge.platform_quote(_Event("x", [reply]))
    turn = jev_bridge.build_turn(
        [NS(sender_id="peer", message_id="quoted", text="history", reply_to="nickname")],
        author="a", bot_id="bot", message_id="current", quote=quote,
        text="x", session_key=UMO, now=1,
    )
    assert turn.messages[0].message_id == "current" and turn.background[0].message_id == "quoted"
    assert not turn.background[0].reply_to and _aimed_only_at_others(turn)
    reply.sender_id = ""
    assert jev_bridge.platform_quote(_Event("x", [reply])) is None


@pytest.mark.asyncio
async def test_systemone_count_and_evaluate_share_capacity_and_one_bill():
    seen = []

    async def count(**kw):
        seen.append(scheduler.active.copy())

    async def evaluate(**kw):
        seen.append(scheduler.active.copy())
        record_decision_usage(provider, {"input_tokens": 8, "output_tokens": 3})
        return {"ok": True}

    provider = NS(is_systemone_provider=True, systemone_evaluate=evaluate, get_model=lambda: "model",
                  systemone_count_tokens=count)
    host = NS(context=NS(get_provider_by_id=lambda _: provider),
              _runtime_config=NS(decision_provider_id="same", decision_backend="jev"))
    scheduler, rows = shared(host.context)
    router = RoutedSystemOneClient(host, NS())
    assert await router.evaluate(state={}, questions={}, group_id=UMO) == {"ok": True}
    assert seen == [{"same": (1, 0)}] * 2 and not scheduler.active
    assert len(rows) == 1 and rows[0]["purpose"] == "decision"
    assert rows[0]["response"]["usage"]["input_tokens"] == 8


@pytest.mark.asyncio
async def test_no_telemetry_replay_on_internal_type_error_or_nested_busy():
    rows = []

    def fail_after_commit(**kw):
        rows.append(kw)
        raise TypeError("already committed")

    scheduler = ProviderBudget(telemetry=NS(record=fail_after_commit))
    assert await scheduler.run("p", "reply", lambda: "ok") == "ok"
    with pytest.raises(ProviderBudgetBusyError):
        await scheduler.run("p", "routing", AsyncMock(side_effect=ProviderBudgetBusyError()))
    assert len(rows) == 2 and not scheduler.active

@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["circuit_open", "memory_pressure", "daily_budget_exceeded"])
async def test_queued_background_rechecks_guards_before_dispatch(reason):
    scheduler = ProviderBudget(capacity=2, circuit_breaker_threshold=2, daily_token_hard_limit=100)
    pressure = {"state": "ok"}
    scheduler._memory_watermark = lambda: pressure
    invoke = AsyncMock()
    async with scheduler.slot("same", "title"):
        waiting = asyncio.create_task(scheduler.run("same", "learning", invoke))
        await asyncio.sleep(0)
        assert len(scheduler.waiters) == 1
        if reason == "circuit_open":
            scheduler._record_provider_outcome("same", ok=False, exc=RuntimeError("429"))
        elif reason == "memory_pressure":
            pressure["state"] = "hard"
        else:
            scheduler._budget_cache = (time.monotonic(), True, True)
    with pytest.raises(ProviderBudgetBusyError) as exc:
        await waiting
    assert exc.value.reason == reason
    invoke.assert_not_awaited()
    assert not scheduler.active and not scheduler.waiters and not scheduler._plugin_active
    assert await scheduler.run("same", "reply", lambda: "ok") == "ok"


@pytest.mark.asyncio
async def test_logic_uses_attempt_identity_not_token_equality():
    from astrbot_plugin_sovereign.core.sovereign.logic import LogicTrace

    turn = budget.TurnBudget(UMO)
    trace = LogicTrace(turn)
    meta = {"usage": {"input_tokens": 8, "output_tokens": 7, "cached_input_tokens": 1}}
    for _ in range(2):
        turn.charge("logic", reserve=1)
        await trace.observe(NS(type="message.appended", data=meta))
        await trace.observe(NS(type="context.appended", data={"assistant": {"metadata": meta}}))
    assert trace.usage == [{"input_tokens": 8, "output_tokens": 7, "cached_tokens": 1}] * 2

@pytest.mark.asyncio
async def test_real_questionnaire_does_not_rescue_low_confidence_reply_to_peer(core):
    from .test_sovereign_jev_merge import _WobblyContext

    ctx = core.context = _WobblyContext()
    scheduler, rows = shared(ctx)
    reply = type("Reply", (), {"id": "q1", "sender_id": "other"})()
    event = _Event("这件事该怎么办？", [reply])
    event.message_obj = NS(message_id="q2")
    rule = jev.Intent(act=jev.ACT_REPLY, weight=.9)

    async def ask(ev):
        return await core._model_intent(ev, UMO, time.time(), rule, None, False, history=[])

    intent, mapped = await ask(event)
    assert mapped is not None and intent.silent
    assert (await ask(copy.copy(event)))[0].silent
    assert len(ctx.calls) == len(rows) == 1 and not scheduler.active
    assert rows[0]["purpose"] == "jev" and budget.attached(event).calls == ["jev"]


@pytest.mark.asyncio
async def test_planner_import_is_background_while_veto_uses_reserved_capacity(core, sdk):
    scheduler, rows = shared(core.context)
    scheduler._memory_watermark = lambda: {"state": "hard"}
    with pytest.raises(ProviderBudgetBusyError):
        await core._make_planner_call("", purpose="persona_import")("system", "body", 8)
    core.cfg.update(veto_enabled=True)
    event = sdk.event()
    allowed = await core.participation_veto(event, event.unified_msg_origin, time.time())
    assert allowed[0] is False and sdk.calls == ["veto"]
    assert [r["purpose"] for r in rows] == ["veto"]
    assert not scheduler.active
