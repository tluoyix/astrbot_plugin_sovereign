"""Count native and plugin-owned fragments against the same peer budget."""

import asyncio

import pytest

from .test_member_stop import NativeEvent
from .test_plugin_lifecycle import _plugin


async def _bind(plugin, runtime, mid, *, fail=False, sender="peer"):
    event = NativeEvent("hi", sender_id=sender, group_id="g", message_id=mid)
    event._sovereign_peer_round_source = mid
    original_send = event.send

    async def send(chain):
        await asyncio.sleep(0)
        if fail:
            raise OSError("synthetic failure")
        return await original_send(chain)

    event.send = send
    event.set_result(event.plain_result("hello"))
    await plugin.on_decorating_result(event)
    context = plugin._native_context_by_event[(runtime.session_key, id(event))]
    assert context.installed
    return event


@pytest.mark.asyncio
async def test_native_first_segment_commits_once_and_shares_owned_budget():
    plugin = _plugin({"peer_bot_ids": ["peer"], "peer_bot_max_rounds": 1})
    runtime = plugin._get_or_create_runtime("mock:GroupMessage:g", group_id="g", bot_id="bot_42")
    try:
        failed = await _bind(plugin, runtime, "failed", fail=True)
        with pytest.raises(OSError):
            await failed.send(failed.get_result())
        await plugin.after_message_sent(failed)
        assert not runtime.peer_bot_rounds["peer"]["sources"]
        events = [await _bind(plugin, runtime, str(i)) for i in range(4)]
        await asyncio.gather(*(event.send(event.get_result()) for event in events))
        sent, = [event for event in events if event.replies_sent]
        assert runtime.peer_bot_rounds["peer"]["sources"] == [sent.message_id]
        for event in events:
            await plugin.after_message_sent(event)
        assert (await plugin._send_owned(runtime, sent, "tail")).success
        assert runtime.peer_bot_rounds["peer"]["sources"] == [sent.message_id]
        next_peer = NativeEvent("hi", group_id="g", sender_id="peer", message_id="new")
        assert not plugin._peer_reply_allowed(runtime, next_peer)
        assert not (await plugin._send_owned(runtime, next_peer, "blocked")).success
        assert not runtime.peer_bot_send_lock.locked()
        human = await _bind(plugin, runtime, "other", sender="human")
        await human.send(human.get_result())
        await plugin.after_message_sent(human)
        assert human.replies_sent == ["hello"]
        assert runtime.peer_bot_rounds["peer"]["sources"] == [sent.message_id]
    finally:
        await plugin.terminate()


@pytest.mark.asyncio
async def test_late_native_send_after_epoch_change_does_not_repopulate_counter():
    plugin = _plugin({"peer_bot_ids": ["peer"], "peer_bot_max_rounds": 1})
    runtime = plugin._get_or_create_runtime("mock:GroupMessage:g", group_id="g", bot_id="bot_42")
    try:
        event = await _bind(plugin, runtime, "race")
        task = asyncio.create_task(event.send(event.get_result()))
        await asyncio.sleep(0)
        assert runtime.peer_bot_send_lock.locked()
        runtime.invalidate()
        runtime.reset_conversation_state()
        await task
        await plugin.after_message_sent(event)
        assert not runtime.peer_bot_rounds
        assert not runtime.peer_bot_send_lock.locked()
    finally:
        await plugin.terminate()


@pytest.mark.asyncio
async def test_completed_stream_commits_source_without_a_second_send():
    from astrbot.core.message.components import Plain
    from astrbot.core.message.message_event_result import MessageEventResult, ResultContentType

    plugin = _plugin({"peer_bot_ids": ["peer"], "peer_bot_max_rounds": 1})
    runtime = plugin._get_or_create_runtime("mock:GroupMessage:g", group_id="g", bot_id="bot_42")
    try:
        event = NativeEvent("hi", sender_id="peer", group_id="g", message_id="stream")
        event._sovereign_peer_round_source = "stream"
        event.set_result(MessageEventResult(
            chain=[Plain("complete")],
            result_content_type=ResultContentType.STREAMING_FINISH,
        ))
        await plugin.on_decorating_result(event)
        await plugin.after_message_sent(event)
        assert runtime.peer_bot_rounds["peer"]["sources"] == ["stream"]
        assert not event.replies_sent
    finally:
        await plugin.terminate()
