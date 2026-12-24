"""Recall alignment for host replies, streaming and partial platform receipts."""
import asyncio
from types import SimpleNamespace as NS

import pytest
from astrbot.core.message.message_event_result import ResultContentType
from astrbot_plugin_sovereign.core.platform_bridge import SendResult
from astrbot_plugin_sovereign.core.sovereign.tool_exec import recall_text
from .test_p4_receipt import rig as rig, bind, verify, NativeEvent


def recall(rt, mid):
    return NS(unified_msg_origin=rt.umo, message_obj=NS(raw_message={
        "notice_type": "group_recall", "message_id": mid, "group_id": rt.group_id, "self_id": rt.bot_id,
    }))


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["calls", "components", "opaque", "early", "anonymous", "partial"])
async def test_recall_segment_only_once(rig, kind):
    host, rt, core, ev = rig
    try:
        replies = {
            "calls": ["a", "b"], "early": ["a", "b"], "anonymous": [None, "b"],
            "components": [SendResult(True, "b", message_ids=("a", "b"),
                                      parts=((0, ("a",)), (1, ("b",))))],
            "opaque": [SendResult(True, "b", message_ids=("a", "b"))],
            "partial": [SendResult(True, "a", error="partial", parts=((0, ("a",)),))],
        }[kind]
        result = await bind(host, ev, replies)
        if len(replies) == 2:
            for part in result.chain:
                await ev.send(result.derive([part]))
        else:
            await ev.send(result)
        if kind == "early":
            await host.on_platform_recall_notice(recall(rt, "a"))
        await asyncio.gather(host.after_message_sent(ev), host.after_message_sent(ev))
        core._ledger.add("other", text="第一段", message_id="a")
        assert core._ledger.count(rt.umo) == core.rt_sent == 1
        if kind == "anonymous":
            assert not recall_text(core._ledger.lines(rt.umo), "第一段")
        await host.on_platform_recall_notice(recall(rt, "a"))
        await host.on_platform_recall_notice(recall(rt, "a"))
        rows = core._ledger.lines(rt.umo)
        assert core._ledger.count("other") == 1
        assert not recall_text(rows, "第一段")
        if kind in {"opaque", "partial"}:
            assert not rows
        else:
            assert "第二段" in recall_text(rows, "第二段")
            if kind != "anonymous":
                assert rows[0].text == "第二段" and rows[0].message_id == "b"
            if kind in {"calls", "components"}:
                assert rt.dag.get_node("b").metadata["recalled"]
            await host.on_platform_recall_notice(recall(rt, "b"))
            assert not recall_text(core._ledger.lines(rt.umo), "第二段")
        assert core.rt_sent == 1
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_independent_stream_event_copies_and_empty_finish(rig):
    host, rt, core, ev = rig
    clone = NativeEvent("测试", sender_id="member", group_id="room", message_id="question")
    extra = {"sovereign_exit_umo": rt.umo, "sovereign_merge_turn": True}
    clone.get_extra, clone.set_extra = extra.get, extra.__setitem__
    try:
        await bind(host, ev, [], ("",), ResultContentType.STREAMING_FINISH)
        verify(rt, core, "")
        await asyncio.gather(*(bind(host, current, [], ("已完成",), ResultContentType.STREAMING_FINISH)
                               for current in (ev, clone)))
        verify(rt, core, "已完成")
        assert host._metrics["send_succeeded"] == 1
        assert not recall_text(core._ledger.lines(rt.umo), "已完成")
    finally:
        await host.terminate()
