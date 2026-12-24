"""Synthetic transports for part, cancellation, replay and dispatch accounting."""
import asyncio
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from astrbot.api.event import MessageChain
from astrbot.core.message.components import Image, Plain, Record
from astrbot.core.star.context import Context

from astrbot_plugin_sovereign.core import action_receipt
from astrbot_plugin_sovereign.core.integrations import dynamics_learning
from astrbot_plugin_sovereign.core.platform_bridge import SendResult, as_send_result
from astrbot_plugin_sovereign.core.session_delivery import send_session
from .test_p4_receipt import rig as rig, bind
from .test_phase4_scope11 import KEY, tick_fixture


def sdk_context(platform):
    owner = object.__new__(Context)
    owner.get_config = lambda **kwargs: {}
    owner.platform_manager = NS(platform_insts=[platform])
    return owner


@pytest.mark.asyncio
@pytest.mark.parametrize("indices", [(0,), (1,), (2,), (0, 1), (1, 2), (0, 2), (0, 1, 2), ()])
async def test_confirm_only_delivered_parts_and_repeat_callback(rig, indices):  # noqa: F811
    host, rt, core, event = rig
    try:
        ids = ("caption", "image", "voice")
        receipt = SendResult(True, "wrong", parts=tuple((i, (ids[i],)) for i in indices))
        result = await bind(host, event, [receipt], ("draft",))
        result.chain = [Plain("posted"), Image(file="offline.png"), Record(file="offline.wav")]
        await event.send(result)
        result.chain.clear()
        await asyncio.gather(host.after_message_sent(event), host.after_message_sent(event))
        await host.after_message_sent(event)
        rows = [r for r in core._ledger.lines(rt.umo) if r.is_self]
        assert len(rows) == core.rt_sent == core.rt.on_spoke.call_count == int(bool(indices))
        assert dynamics_learning.delivered.call_count == int(0 in indices)
        if not indices:
            assert rt.last_bot_node is None
            return
        row = rows[0]
        text = "posted" if 0 in indices else ""
        assert row.text == rt.last_bot_node.text == text
        assert core.rt.on_spoke.call_args.args[-1] == len(text)
        assert tuple(rt.last_bot_node.metadata["receipt_ids"]) == tuple(ids[i] for i in indices)
        assert row.media_receipts == tuple(((ids[i],), ids[i]) for i in indices if i)
        assert rt.sent_id_set == {ids[i] for i in indices}
        assert host._metrics["send_succeeded"] == 1 and row.ts > 0
        if text:
            assert dynamics_learning.delivered.call_args.args[-2:] == ("caption", text)
        for i in indices:
            assert core._ledger.forget(rt.umo, ids[i])
        assert not any(r.is_self for r in core._ledger.lines(rt.umo))
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["control", "stopped", "reset", "recalled", "replayed", "cancelled"])
async def test_image_first_then_interruption(rig, state):  # noqa: F811
    host, rt, core, event = rig
    try:
        cancel = asyncio.CancelledError()
        cancel.sovereign_send_result = SendResult(True, error="partial", parts=((0, ("asset",)),))
        result = await bind(host, event, [cancel if state == "cancelled" else "asset", False])
        result.chain = [Image(file="offline.png"), Plain("draft")]
        if state == "cancelled":
            with pytest.raises(asyncio.CancelledError):
                await event.send(result)
        else:
            await event.send(result.derive(result.chain[:1]))
            await event.send(result.derive(result.chain[1:]))
        if state == "replayed":
            rt.remember_sent("asset")
        if state == "reset":
            rt.invalidate()
        if state == "stopped":
            rt.user_revisions["member"] = 1
        if state == "recalled":
            rt.mark_recalled("asset")
        await host.after_message_sent(event)
        assert core.rt_sent == core.rt.on_spoke.call_count == int(state in {"control", "stopped", "cancelled"})
        assert not dynamics_learning.delivered.called
        assert not rt.followup_queue
        assert event.send.await_count == (1 if state == "cancelled" else 2)
    finally:
        await host.terminate()


@pytest.mark.parametrize("raw", [
    None, True, {}, object(), NS(id="adapter"), NS(message_id="x", send_by_session=Mock()),
    {"accepted": True}, {"success": True, "status": "queued"}, {"status": 202},
    {"retcode": 100, "message_id": "no"}, {"status": "pending", "id": "ticket"},
    {"delivery_uncertain": True, "ok": True}, [{"message_id": "a"}, False],
    {"_onebot_dispatch_receipt": True, "parts": [False, (-1, "id"), ("0", True)]},
    SendResult(True, "bad", parts=((0, "id"),)),
])
def test_unknown_not_proof(raw):
    assert not action_receipt.confirmed(as_send_result(raw, onebot=True), "draft").success


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [False, True, None, object(), {"status": "pending"}, {"message_id": "receipt"}])
async def test_sdk_tick_route_match_and_duplicate_tick(monkeypatch, raw):
    host, core, runtime = tick_fixture(monkeypatch)
    try:
        core._ledger.add(KEY, text="hello", message_id="post", ts=time.time()-140)
        platform = NS(meta=lambda: NS(id=KEY.split(":")[0], name="test"),
                      send_by_session=AsyncMock(return_value=raw))
        owner = sdk_context(platform)
        core.context.send_message = owner.send_message
        before = core.rt.state(KEY, time.time()).energy.value
        await core._tick_once()
        await core._tick_once()
        ok = isinstance(raw, dict) and "message_id" in raw
        assert owner.platform_manager.platform_insts[0] is platform
        assert platform.send_by_session.await_count == core._standalone_speech.await_count == 1
        assert core.rt_sent == host.decision_gate.useful.quota_status(KEY)["proactive_used"] == int(ok)
        assert core._ledger.tail(KEY).is_self == ok
        assert core._ledger.tail(KEY).message_id == ("receipt" if ok else "post")
        if not ok:
            assert core.rt.state(KEY, time.time()).energy.value == before
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_concurrent_receipts_do_not_cross():
    async def send(session, chain):
        await asyncio.sleep(0)
        return {"message_id": session.session_id}
    platform = NS(meta=lambda: NS(id=KEY.split(":")[0], name="test"), send_by_session=send)
    ctx = sdk_context(platform)
    calls = [send_session(ctx, KEY.rsplit(":", 1)[0]+":"+str(i), MessageChain().message("reply"))
             for i in range(1, 9)]
    assert [x.message_id for x in await asyncio.gather(*calls)] == list(map(str, range(1, 9)))


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["cancel", "rejected", "unknown", "success"])
async def test_onebot_wire_stops_on_first_unconfirmed_component(monkeypatch, tmp_path, case):
    from astrbot.api.message_components import File
    from astrbot_plugin_sovereign.core.platform_bridge import send_onebot_chain
    from astrbot.core.platform.sources.aiocqhttp import aiocqhttp_message_event as sdk
    document = tmp_path / "sample.txt"
    document.write_text("offline")
    chain = MessageChain([Plain("first"), File(name=document.name, file=str(document)), Plain("last")])
    raw = {"cancel": asyncio.CancelledError(), "rejected": False, "unknown": None, "success": {"message_id": 2}}
    bot = NS(send_group_msg=AsyncMock(side_effect=[{"message_id": 1}, raw[case], {"message_id": 3}]))
    monkeypatch.setattr(sdk.asyncio, "sleep", AsyncMock())
    try:
        result = await send_onebot_chain(bot, chain, session_id="55")
        assert case != "cancel"
    except asyncio.CancelledError as exc:
        assert case == "cancel"
        result = exc.onebot_dispatch_receipt
    sent = action_receipt.confirmed(as_send_result(result, onebot=True), chain)
    assert bot.send_group_msg.await_count == (3 if case == "success" else 2)
    assert sent.success and sent.message_ids == (("1", "2", "3") if case == "success" else ("1",))
    assert sent.delivered_text(chain, media_placeholder=False) == ("firstlast" if case == "success" else "first")


@pytest.mark.asyncio
@pytest.mark.parametrize("raw,success", [({"message_id": 7}, True), (False, False), (None, False)])
async def test_onebot_void_contract_preserves_actual_transport_result(monkeypatch, raw, success):
    from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_message_event import AiocqhttpMessageEvent
    from astrbot.core.platform.sources.aiocqhttp.aiocqhttp_platform_adapter import AiocqhttpAdapter
    from astrbot.core.platform.platform import Platform
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot_plugin_sovereign.core.native_delivery import NativeDeliveryGuard
    monkeypatch.setattr(Platform, "send_by_session", AsyncMock())
    monkeypatch.setattr(AstrMessageEvent, "send", AsyncMock())
    transport = NS(send_group_msg=AsyncMock(return_value=raw))
    chain = MessageChain([Plain("wire")])
    adapter = object.__new__(AiocqhttpAdapter)
    adapter.meta = lambda: NS(id=KEY.split(":")[0], name="aiocqhttp")
    adapter.bot = transport
    receipt = await send_session(sdk_context(adapter), KEY, chain)
    assert receipt.success is success
    assert receipt.message_id == ("7" if success else None)
    assert transport.send_group_msg.await_count == 1
    event = object.__new__(AiocqhttpMessageEvent)
    event.bot = transport
    event.message_obj = NS(raw_message=None)
    event.get_result = lambda: chain
    event.get_group_id = lambda: "42"
    event.get_sender_id = lambda: "53"
    event.get_platform_name = lambda: "aiocqhttp"
    guard = NativeDeliveryGuard(event, chain, lambda: True, lambda: False)
    assert guard.install()
    try:
        assert await event.send(chain) is None
        outcome, text = guard.delivery()
        assert outcome.success is success and text == ("wire" if success else "")
        assert transport.send_group_msg.await_count == 2
    finally:
        guard.restore()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, None, asyncio.CancelledError()])
async def test_tick_cancellation_stops_tail_after_one_confirmation(monkeypatch, failure):
    host, core, rt = tick_fixture(monkeypatch)
    try:
        core.cfg["bubble_delay"] = 0
        core._ledger.add(KEY, text="hello", message_id="post", ts=time.time()-140)
        core._standalone_speech.return_value = NS(ok=True, bubbles=["first", "pending", "last"])
        core.context.send_message.side_effect = [{"message_id": "one"}, failure, {"message_id": "three"}]
        core.rt.on_spoke = Mock()
        if isinstance(failure, asyncio.CancelledError):
            with pytest.raises(asyncio.CancelledError):
                await core._tick_once()
        else:
            await core._tick_once()
        assert core.rt_sent == core.rt.on_spoke.call_count == 1
        assert core.rt.on_spoke.call_args.args[-1] == 5
        assert core.context.send_message.await_count == 2
        assert [line.text for line in core._ledger.lines(KEY) if line.is_self] == ["first"]
        assert rt.sent_id_set == {"one"}
    finally:
        await host.terminate()
