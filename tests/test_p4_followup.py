"""One regenerated reply may consume only its own supplemental input."""

import asyncio

import pytest

from astrbot_plugin_sovereign.core.debounce import DebounceBuffer

from .test_jev_decision_layer import jev_plugin as jev_plugin
from .test_member_stop import _stop_event
from .test_persona_model import drain, flush
from .test_plugin_lifecycle import At, MockEvent

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("flushed, message_id", [(False, "detail"), (True, "detail"), (True, "")])
async def test_supplement_regenerates_once_and_preserves_active_generation(jev_plugin, flushed, message_id):
    plugin, bridge = jev_plugin
    first = MockEvent("小助手帮我写邮件", message_id="first", is_at_or_wake_command=True)
    detail = MockEvent("补充：不要超过一百字", message_id=message_id)
    key = first.unified_msg_origin
    versions = plugin.debounce.current_generations(key, first.sender_id)
    generate = bridge.generate
    channels = []

    async def capture(*args, **kwargs):
        channels.append(kwargs["deferred_reply_media"])
        return await generate(*args, **kwargs)

    bridge.generate = capture

    async def supplement():
        if len(bridge.requests) == 1:
            bridge.response = "旧草稿"
            await plugin.on_group_message(detail)
            if flushed:
                await flush(plugin, detail)
        else:
            bridge.response = "新草稿"

    bridge.before_reply = supplement
    try:
        await plugin.on_group_message(first)
        await flush(plugin, first)
        await drain(plugin)
        await flush(plugin, detail)
        await drain(plugin)
        runtime = plugin._sessions[key]
        assert not first.replies_sent and detail.replies_sent == ["新草稿"]
        assert bridge.commits == ["新草稿"]
        assert len(plugin.jev.calls) == 1 and len(bridge.requests) == 2
        assert plugin._metrics["followup_merged_regeneration"] == 1
        assert plugin.debounce.current_generations(key, first.sender_id) == versions
        assert not runtime.model_queue and not runtime.pending_reply_followups
        assert plugin.debounce.get_pending_count(key, first.sender_id) == 0
        payload = bridge.requests[-1][0]
        assert payload["conversation"]["text"] == first.message_str + "\n" + detail.message_str
        ids = [message["message_id"] for message in payload["conversation"]["messages"]]
        assert len(ids) == 2 and ids[0] == "first"
        assert ids[1] and ids[1] == runtime.last_bot_node.reply_to_id
        assert payload["response_plan"]["target_message_ids"][0] == ids[1]
        assert runtime.dag.get_node(ids[1]).text == detail.message_str
        assert channels[-1].item.events[-1] is detail
        assert await channels[-1].is_current()
        runtime.mark_recalled(ids[1])
        assert not await channels[-1].is_current()
    finally:
        await plugin.terminate()


@pytest.mark.parametrize("interrupt", ["stop", "recall", "reset", "discard"])
async def test_interruption_during_regeneration_blocks_reply_and_mandatory_fallback(jev_plugin, interrupt):
    plugin, bridge = jev_plugin
    # Only a buffered name wake has a debounce result. Immediate @ turns
    # instead use the member/session revisions and need the fallback check.
    first = (MockEvent("小助手帮我写邮件", message_id="first", is_at_or_wake_command=True)
             if interrupt == "discard" else
             MockEvent("帮我写邮件", message_id="first", components=[At("bot_42")]))
    detail = MockEvent("补充：不要超过一百字", message_id="detail")
    key = first.unified_msg_origin
    entered, release = asyncio.Event(), asyncio.Event()

    async def during_generation():
        if len(bridge.requests) == 1:
            await plugin.on_group_message(detail)
            await flush(plugin, detail)
            return
        entered.set()
        await release.wait()

    bridge.before_reply = during_generation
    try:
        await plugin.on_group_message(first)
        await flush(plugin, first)
        await asyncio.wait_for(entered.wait(), 2)
        runtime = plugin._sessions[key]
        if interrupt == "stop":
            await plugin.cmd_stop_reply(_stop_event(first, first.sender_id))
        elif interrupt == "reset":
            plugin._reset_session_state(key)
        elif interrupt == "discard":
            assert runtime.active_model_turn.debounce_result is not None
            await plugin.debounce.discard(key, user_id=first.sender_id)
        else:
            notice = MockEvent("", message_id="notice")
            notice.message_obj.raw_message = {
                "notice_type": "group_recall", "group_id": first.group_id,
                "message_id": detail.message_id, "user_id": detail.sender_id,
            }
            await plugin.on_platform_recall_notice(notice)
            assert runtime.is_recalled(detail.message_id)
        release.set()
        await drain(plugin)
        assert len(bridge.requests) == 2
        assert not first.replies_sent and not detail.replies_sent and not bridge.commits
    finally:
        release.set()
        await plugin.terminate()


async def test_take_followups_keeps_unrelated_fragments_and_other_members():
    buffer = DebounceBuffer(semantic=True)
    detail, unrelated, other = object(), object(), object()
    flushed = []

    async def record(result):
        flushed.append(result.last_event)

    try:
        for uid, event in [("a", detail), ("a", unrelated), ("b", other)]:
            await buffer.ingest("group", uid, "补充", event, record)
        assert buffer.take_followups("group", "a", [detail, other]) == {id(detail): ""}
        await buffer.flush()
        assert set(flushed) == {unrelated, other}
    finally:
        await buffer.close(flush=False)


async def test_take_followups_does_not_cancel_a_mixed_flushed_snapshot():
    buffer = DebounceBuffer(semantic=True)
    first, second = object(), object()
    results = []

    async def record(result):
        results.append(result)

    try:
        for event in [first, second]:
            await buffer.ingest("group", "a", "补充", event, record)
        await buffer.flush()
        assert not buffer.take_followups("group", "a", [second])
        result, = results
        assert buffer.is_result_current(result) and result.raw_events == [first, second]
        assert not result.metadata.get("recalled")
    finally:
        await buffer.close(flush=False)


@pytest.mark.parametrize("flushed", [False, True])
@pytest.mark.parametrize("text", ["换个话题，明天有空吗", "  另外问个问题"])
async def test_topic_change_and_its_fragments_stay_separate(flushed, text):
    buffer = DebounceBuffer(semantic=True)
    start, detail = object(), object()
    results = []

    async def record(result):
        results.append(result)

    try:
        await buffer.ingest("group", "a", text, start, record)
        await buffer.ingest("group", "a", "想去看展", detail, record)
        if flushed:
            await buffer.flush()
        assert not buffer.take_followups("group", "a", [start, detail])
        assert not buffer.take_followups("group", "a", [detail])
        await buffer.flush()
        result, = results
        assert buffer.is_result_current(result)
        assert result.raw_events == [start, detail]
    finally:
        await buffer.close(flush=False)
