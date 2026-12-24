"""Check the complete handoff without changing a message or dispatching externally."""
import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core import native_delivery as native
from astrbot_plugin_sovereign.core.platform_bridge import SendResult
from astrbot_plugin_sovereign.core.sovereign import budget, target_handoff, zones
from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore
from .test_p3_relation import OTHER, UMO, USER, Room, brief


async def prepared(claim="本轮发言者", duplicate=False):
    pytest.importorskip("astrbot.core.astr_agent_runtime.main_agent.persona")
    core = Room()
    core._turns = budget.TurnRegistry()
    core._write = Mock()
    core.merge_enabled = lambda: True
    core.lib = {"zones": zones}
    if duplicate:
        core.incoming("earlier", uid=OTHER, ts=1.)
    node, event = core.incoming(mid="private-mid")
    idea = brief(claim)
    stage = zones.Zones(prompt=idea, idea=idea)
    core._zones_for = AsyncMock(return_value=stage)
    await SovereignCore._merge_prepare(core, event, UMO, core.now, None, None)
    req = SovereignCore.take_exit_request(core, event)
    assert req is not None and SovereignCore.take_exit_request(core, event) is None
    return core, node, event, req, budget.attached(event)


def dispatch(core, event, req):
    req.func_tool = object()
    req.contexts = [{"content": "not for Language"}]
    prompt = req.prompt
    assert SovereignCore.merge_apply_prompt(core, event, req)
    assert req.func_tool is None and req.contexts == [] and req.prompt == prompt
    SovereignCore.claim_language(core, event, req)
    assert budget.attached(event).calls == ["language"]


@pytest.mark.asyncio
@pytest.mark.parametrize("claim,duplicate,status", [
    ("本轮发言者", False, "confirmed"), ("小夏", True, "unknown"), ("全群", False, "conflict")])
async def test_prepared_language_keeps_only_existing_brief(claim, duplicate, status):
    core, _, ev, req, turn = await prepared(claim, duplicate)
    assert turn.panel.logic["target"] == status
    assert bool(turn._reply_target) == (status == "confirmed")
    dispatch(core, ev, req)
    assert req.prompt == brief(claim)
    assert "target_uid" not in repr(ev.extras) + repr(req)
    snapshot = json.dumps(turn.panel.view(4), ensure_ascii=False)
    assert all(s not in snapshot for s in (USER, "private-mid", "小夏", "敏感资料", "stamp"))
    assert USER not in repr(turn)


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["recall", "reset", "late", "discard", "block"])
async def test_stale_evidence_does_not_reach_receipt(change):
    core, _, ev, req, turn = await prepared()
    assert turn._reply_target
    if change == "discard":
        SovereignCore.discard_exit_request(core, ev)
    elif change == "block":
        budget.language_blocked(ev, req, "stop")
    else:
        if change == "recall":
            core.rt.mark_recalled("private-mid")
        elif change == "reset":
            core.rt.invalidate()
        dispatch(core, ev, req)
        if change == "late":
            core.rt.mark_recalled("private-mid")
        target_handoff.receipt(core, ev, ("matched", 1), SendResult(True))
        assert turn.panel.logic["target"] == "stale"
    assert not turn._reply_target and "native_address" not in turn.panel.logic


def component(kind, **kwargs):
    return type(kind, (), kwargs)()


@pytest.mark.asyncio
@pytest.mark.parametrize("chain, expected", [
    ([component("At", qq=USER)], "matched"),
    ([component("At", qq=OTHER)], "conflict"),
    ([component("Poke", id=USER)], "matched"),
    ([component("Poke", target_id=lambda self: OTHER)], "conflict"),
    ([component("AtAll")], "conflict"),
    ([component("Plain", text="@" + USER)], "unspecified"),
    ([component("Reply", id="different")], "unknown"),
    ([component("Reply", id="private-mid")], "matched"),
    ([component("Reply", id="other"), component("At", qq=OTHER)], "conflict"),
    ([], None),
])
async def test_observe_without_retargeting(chain, expected):
    core, _, ev, req, turn = await prepared()
    dispatch(core, ev, req)
    result = NS(chain=list(chain))
    ev.get_result = lambda: result
    ev.send = Mock(return_value="sent")
    guard = native.NativeDeliveryGuard(ev, result, lambda: True, lambda: False)
    assert guard.install()
    try:
        assert ev.send(result) == "sent" and result.chain == chain
        target_handoff.receipt(core, ev, guard.addressing, guard.outcome)
        target_handoff.receipt(core, ev, ("conflict", 1), guard.outcome)
        assert turn.panel.logic.get("native_address") == expected
        assert turn._reply_target is None
    finally:
        guard.restore()
    ev.send.assert_called_once_with(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome,expected", [
    (SendResult(True, parts=((0, ("x",)), (1, ("y",)))), "matched"),
    (SendResult(True, parts=((1, ("y",)),)), "unknown"),
    (SendResult(True, error="partial"), "unknown"),
    (SendResult(True, delivery_uncertain=True), "unknown"),
    (SendResult(False), None),
])
async def test_native_partial_or_failed_address(outcome, expected):
    core, _, ev, req, turn = await prepared()
    dispatch(core, ev, req)
    target_handoff.receipt(core, ev, ("matched", 2), outcome)
    assert turn.panel.logic.get("native_address") == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["strip", "sdk_at", "twice", "failed", "stream"])
async def test_real_native_callback_and_original_send_guard(mode):
    from astrbot.api.message_components import At, Plain, Reply
    core, node, ev, req, turn = await prepared()
    dispatch(core, ev, req)
    host = core.expression_host
    result = NS(chain=[At(qq=USER), Plain("收到")] if mode != "strip" else [Plain("收到")])
    ev.get_result = lambda: result
    original = ev.send = AsyncMock(return_value=False if mode == "failed" else "sent")
    guard = native.NativeDeliveryGuard(ev, result, lambda: True, lambda: False,
                                       strip_automatic_quote_to="private-mid")
    assert guard.install()
    if mode == "strip":
        result.chain.insert(0, Reply(id="private-mid"))
    if mode != "stream":
        await ev.send(result)
    if mode == "twice":
        await ev.send(result)
    key = (UMO, id(ev))
    context = native._NativeEventContext(
        event=ev, result=result, trigger_node=node, guard=guard, installed=True,
        epoch=core.rt.epoch, owner_user_id=USER, streamed=mode == "stream")
    host._native_context_by_event = {key: context}
    host._persona_mode = lambda: False
    host._shutting_down = False
    host._is_command_event = lambda _: False
    host._event_in_scope = lambda _: UMO
    host._is_owned_send = lambda *_: False
    host._track_hook_task = host._clear_pending_gate = Mock()
    host._drop_native_context = lambda k: host._native_context_by_event.pop(k).guard.restore()
    host._bounded_text = lambda text, *_: text
    host._remember_sent_id = host._schedule_neural_embed = host._observe_routed_bot = Mock()
    host._next_outgoing_id = lambda: "generated"
    host._last_bot_nodes = {}
    host.arbiter = Mock()
    host._commit_pending_gate_spoke = Mock()
    host._user_revision_is_current = lambda *_: True
    await native.after_message_sent(host, ev)
    assert ev.send is original
    assert turn.panel.logic.get("native_address") == {"strip": "unspecified", "sdk_at": "matched"}.get(mode)
    if mode == "strip":
        assert len(result.chain) == 1 and isinstance(result.chain[0], Plain)
