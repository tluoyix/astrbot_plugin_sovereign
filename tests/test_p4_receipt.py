"""Receipts from the real SDK message shape, with synthetic transports."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from astrbot.core.message.components import Plain
from astrbot.core.message.message_event_result import MessageEventResult, ResultContentType
from astrbot_plugin_sovereign.core.platform_bridge import SendResult
from astrbot_plugin_sovereign.core.integrations import dynamics_learning
from .test_member_stop import NativeEvent, _bot_texts
from .test_plugin_lifecycle import _plugin


@pytest.fixture
def rig(monkeypatch):
    host = _plugin(dict(sovereign_mode="takeover", sovereign_dry_run=False,
                        sovereign_group_allow=["room"], daily_rhythm_enabled=False))
    ev = NativeEvent("测试", sender_id="member", group_id="room", message_id="question")
    key = ev.unified_msg_origin
    rt = host._get_or_create_runtime(key, group_id="room", umo=key, bot_id="bot_42")
    core = host.sovereign
    extras = {"sovereign_exit_umo": key, "sovereign_merge_turn": True,
              "sovereign_merge_zones": {"language_only": True},
              "sovereign_learning_turn": object(), "sovereign_learning_session": key}
    ev.get_extra, ev.set_extra = extras.get, extras.__setitem__
    monkeypatch.setattr(core, "_write", Mock())
    monkeypatch.setattr(core.rt, "on_spoke", Mock())
    monkeypatch.setattr(dynamics_learning, "delivered", Mock())
    return host, rt, core, ev


async def bind(host, ev, replies, content=("第一段", "第二段"), kind=ResultContentType.LLM_RESULT):
    ev.send = AsyncMock(side_effect=replies)
    result = MessageEventResult(chain=[Plain(s) for s in content], result_content_type=kind)
    ev.set_result(result)
    await host.on_decorating_result(ev)
    return result


def verify(rt, core, text):
    assert [r.text for r in core._ledger.lines(rt.umo) if r.is_self] == ([text] if text else [])
    assert core.rt_sent == core.rt.on_spoke.call_count == int(bool(text))
    assert _bot_texts(rt) == ([text] if text else [])
    assert dynamics_learning.delivered.call_count == int(bool(text))
    if text:
        assert dynamics_learning.delivered.call_args.args[-1] == text


@pytest.mark.asyncio
@pytest.mark.parametrize("replies,expected", [
    ([], ""), ([False, False], ""), (["a", False], "第一段"), ([False, "b"], "第二段"),
    (["a", "b"], "第一段\n第二段"), ([None], ""), ([SendResult(True)], "第一段"),
    ([SendResult(True, "x", delivery_uncertain=True)], ""),
    ([SendResult(True, "x", error="unmapped")], ""),
    ([RuntimeError("transport"), "b"], "第二段"),
])
async def test_host_segments_and_duplicate_callback(rig, replies, expected):
    host, rt, core, ev = rig
    try:
        result = await bind(host, ev, replies)
        for component in result.chain[:len(replies)]:
            try:
                await ev.send(result.derive([component]))
            except RuntimeError:
                pass
        result.chain.clear()
        await asyncio.gather(host.after_message_sent(ev), host.after_message_sent(ev))
        await host.after_message_sent(ev)
        verify(rt, core, expected)
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["partial", "invalid", "stale", "changed", "repeat", "stopped"])
async def test_receipt_and_actual_body(rig, case):
    host, rt, core, ev = rig
    try:
        receipt = SendResult(True, "a", error="partial", parts=((1, ("a",)),))
        if case == "invalid":
            receipt = SendResult(True, "a", parts=((4, ("a",)),))
        result = await bind(host, ev, [receipt if case in {"partial", "invalid"} else "a", "a"])
        if case == "changed":
            result.chain = [Plain("最终文字")]
        await ev.send(result.derive(result.chain))
        if case == "stale":
            rt.invalidate()
        if case == "stopped":
            rt.user_revisions["member"] = 1
        if case == "repeat":
            await ev.send(result.derive(result.chain))
        result.chain = [Plain("未送达的新文字")]
        await host.after_message_sent(ev)
        verify(rt, core, {"partial": "第二段", "changed": "最终文字",
                          "repeat": "第一段第二段", "stopped": "第一段第二段"}.get(case, ""))
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_exit_without_send_is_not_delivery(rig, monkeypatch):
    host, rt, core, ev = rig
    try:
        monkeypatch.setattr(core, "take_exit_request", Mock(return_value=object()))
        gen = host.sovereign_exit(ev)
        await anext(gen)
        await bind(host, ev, [])
        with pytest.raises(StopAsyncIteration):
            await anext(gen)
        verify(rt, core, "")
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_overlapping_after_callbacks_commit_once(rig):
    host, rt, core, ev = rig
    try:
        result = await bind(host, ev, ["r1"], ("一条",))
        await ev.send(result)
        async with rt.state_lock:
            tasks = [asyncio.create_task(host.after_message_sent(ev)) for _ in range(2)]
            await asyncio.sleep(0)
        await asyncio.gather(*tasks)
        verify(rt, core, "一条")
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_incomplete_stream_does_not_count_as_sent(rig):
    host, rt, core, ev = rig
    try:
        await bind(host, ev, [], ("草稿",), ResultContentType.STREAMING_RESULT)
        await host.after_message_sent(ev)
        verify(rt, core, "")
        await bind(host, ev, [], ("已结束",), ResultContentType.STREAMING_FINISH)
        await host.after_message_sent(ev)
        verify(rt, core, "已结束")
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before_decoration", "before_send", "between_segments"])
async def test_recall_during_language_or_send(rig, when):
    host, rt, core, ev = rig
    try:
        if when == "before_decoration":
            rt.mark_recalled(ev.message_id)
        result = await bind(host, ev, ["first", "second"])
        if when == "before_decoration":
            assert ev.get_result() is None
        else:
            if when == "between_segments":
                await ev.send(result.derive(result.chain[:1]))
            rt.mark_recalled(ev.message_id)
            await ev.send(result.derive(result.chain[1:]))
        await host.after_message_sent(ev)
        verify(rt, core, "第一段" if when == "between_segments" else "")
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_repeated_stream_finish_only_commits_once(rig):
    host, rt, core, ev = rig
    try:
        await bind(host, ev, [], ("已结束",), ResultContentType.STREAMING_FINISH)
        await host.on_decorating_result(ev)
        await host.after_message_sent(ev)
        verify(rt, core, "已结束")
        assert host._metrics["send_succeeded"] == 1
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("reply,failed,unknown", [
    (False, 1, 0),
    (SendResult(True, "x", delivery_uncertain=True), 0, 1),
    (SendResult(True, "x", delivery_uncertain=True, parts=((0, ()),)), 0, 1),
    (SendResult(False, delivery_uncertain=True), 0, 1),
    (RuntimeError("interrupted"), 0, 1),
    ("unobserved", 0, 1),
])
async def test_unknown_receipt_kept_separate(rig, reply, failed, unknown):
    host, rt, core, ev = rig
    try:
        result = await bind(host, ev, [reply])
        if reply != "unobserved":
            try:
                await ev.send(result)
            except RuntimeError:
                pass
        await host.after_message_sent(ev)
        verify(rt, core, "")
        assert host._metrics["send_failed"] == failed
        assert host._metrics.get("send_unconfirmed", 0) == unknown
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_onebot_exception_only_commits_identified_success(rig):
    host, rt, core, ev = rig
    try:
        ev.get_platform_name = lambda: "aiocqhttp"
        exc = RuntimeError("second part interrupted")
        exc.onebot_dispatch_receipt = {
            "_onebot_dispatch_receipt": True, "delivery_uncertain": True,
            "parts": [(0, {"status": "ok", "retcode": 0, "data": {"message_id": 123}})],
            "error": "interrupted",
        }
        result = await bind(host, ev, [exc])
        with pytest.raises(RuntimeError):
            await ev.send(result)
        await host.after_message_sent(ev)
        verify(rt, core, "第一段")
    finally:
        await host.terminate()
