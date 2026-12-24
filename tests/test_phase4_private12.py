"""Private identity and permission must still hold when debounce flushes."""
import pytest

from astrbot_plugin_sovereign.core import member_boundary
from .test_private_chat_chain import private_plugin as private_plugin, private_event, flush, drain


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["shield", "other_origin", "other_sender", "disabled", "recall", "reset"])
async def test_revalidate_before_writing_private_history(private_plugin, monkeypatch, change):
    plugin, bridge = private_plugin
    first = private_event("第一条", message_id="a")
    tail = private_event("第二条", message_id="b")
    try:
        await plugin.on_private_message(first)
        await plugin.on_private_message(tail)
        key = first.unified_msg_origin
        rt = plugin._sessions[key]
        if change == "shield":
            peek = member_boundary.peek
            monkeypatch.setattr(member_boundary, "peek", lambda *a: ({"mode": "shield"}, *peek(*a)[1:]))
        elif change == "other_origin":
            tail.unified_msg_origin = "other:PrivateMessage:user_1"
        elif change == "other_sender":
            tail.sender_id = "user_2"
        elif change == "disabled":
            plugin.private_chat_enabled = False
        elif change == "recall":
            rt.recalled_id_set.add("a")
        else:
            plugin._sessions.pop(key)
        await flush(plugin, first)
        await drain(plugin)
        assert not bridge.requests and not rt.dag.nodes
        assert not first.replies_sent and not tail.replies_sent
        if change == "reset":
            assert key not in plugin._sessions
    finally:
        await plugin.terminate()


@pytest.mark.asyncio
async def test_same_private_sender_and_id_on_two_origins(private_plugin):
    plugin, bridge = private_plugin
    events = [private_event(origin, umo=origin + ":PrivateMessage:user_1") for origin in ("alpha", "beta")]
    try:
        for event in events:
            await plugin.on_private_message(event)
            await flush(plugin, event)
            await drain(plugin)
        assert len(bridge.requests) == 2
        for event in events:
            rt = plugin._sessions[event.unified_msg_origin]
            assert rt.dag.get_node("dm-1").text == event.message_str
            assert len(event.replies_sent) == 1 and not rt.jev_decision
    finally:
        await plugin.terminate()
