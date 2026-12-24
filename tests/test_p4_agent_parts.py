"""Regression checks independent of the historical agent runner."""

import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core import agent_bridge, agent_history
from astrbot_plugin_sovereign.core.agent_input import prepare_owned_input
from astrbot_plugin_sovereign.core.agent_persona import read_persona_snapshot
from .test_plugin_lifecycle import MockEvent


def manager(cid="c", history="[]"):
    return SimpleNamespace(
        get_curr_conversation_id=AsyncMock(return_value=cid),
        get_conversation=AsyncMock(return_value=SimpleNamespace(history=history, persona_id="quiet")),
        update_conversation=AsyncMock(),
    )


def test_original_imports_and_partial_delivery_preserve_prior_turn_and_tool_chain():
    assert agent_bridge.AgentOutput is agent_history.AgentOutput
    assert agent_bridge.history_with_delivered_reply is agent_history.history_with_delivered_reply
    history = [
        {"role": "assistant", "host_marker": 1, "content": None},
        {"role": "user", "content": "question"},
        {"role": "assistant", "content": "draft", "tool_calls": [{"id": "a"}]},
        {"role": "tool", "tool_call_id": "a", "content": "ok"},
        {"role": "assistant", "content": "unsent"},
        {"role": "user", "content": "inserted by a tool"},
        {"role": "assistant", "content": "sent and unsent"},
    ]
    original = copy.deepcopy(history)
    saved = agent_history.history_with_delivered_reply(history, "sent", turn_start=2)
    assert history == original
    assert saved == [
        *history[:2], {**history[2], "content": ""}, history[3], history[5],
        {"role": "assistant", "content": "sent"},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("cid,history", [("other", "[]"), ("c", "[1]"), ("c", "[]")])
async def test_commit_guards_conversation_and_media(cid, history):
    mgr = manager(cid, history)
    raw = SimpleNamespace(_sovereign_media_archive=Mock())
    output = agent_history.AgentOutput(
        "full", "c", "[]", [{"role": "user", "content": "request"}], media_events=(raw,)
    )
    bridge = agent_bridge.AstrBotAgentBridge(SimpleNamespace(conversation_manager=mgr))
    committed = await bridge.commit(SimpleNamespace(unified_msg_origin="room"), output, "part")
    if cid != "c" or history != "[]":
        assert not committed
        mgr.update_conversation.assert_not_awaited()
        raw._sovereign_media_archive.retain.assert_not_called()
        if cid != "c":
            mgr.get_conversation.assert_not_awaited()
        return
    assert committed
    mgr.update_conversation.assert_awaited_once_with(
        "room", "c", history=[*output.history, {"role": "assistant", "content": "part"}]
    )
    raw._sovereign_media_archive.retain.assert_called_once_with(raw, "room", "c")


@pytest.mark.asyncio
async def test_persona_snapshot_checks_identity_without_loading_a_builder():
    resolve = AsyncMock(return_value=("quiet", {"prompt": "first"}, None, None))
    ctx = SimpleNamespace(
        conversation_manager=manager(),
        get_config=lambda **_: {"provider_settings": {"a": 1}},
        persona_manager=SimpleNamespace(resolve_selected_persona=resolve),
    )
    event = SimpleNamespace(unified_msg_origin="room", get_platform_name=lambda: "mock")
    touch = Mock()
    initial = await read_persona_snapshot(ctx, event, touch=touch)
    touch.assert_called_once_with("room", "c", "[]")
    resolve.assert_awaited_once_with(
        umo="room", conversation_persona_id="quiet", platform_name="mock", provider_settings={"a": 1}
    )
    bridge = agent_bridge.AstrBotAgentBridge(ctx)
    assert await bridge.current(event, initial)
    resolve.return_value = ("quiet", {"prompt": "updated"}, None, None)
    assert not await bridge.current(event, initial)


@pytest.mark.asyncio
@pytest.mark.parametrize("private,managed", [(True, False), (True, True), (False, False)])
async def test_original_input_bound_to_private_clone_only(private, managed):
    raw = MockEvent("original", components=["original"])
    raw.get_platform_name = lambda: "mock"
    raw.get_message_type = lambda: "FRIEND_MESSAGE" if private else "GROUP_MESSAGE"
    if private:
        raw.unified_msg_origin = "mock:FriendMessage:user_1"
    raw._extras = {"provider_request": object(), "visual_media_policy_v1": "stale",
                   "_narrative_managed_v1": managed}
    raw._cd_owned_original_input_v1 = True
    raw._cd_original_input_resolver_v1 = object()
    raw._dynamics_learning_private_scope_v1 = object()
    raw._temporary_local_files = ["existing"]
    raw.stop_event()
    owned = prepare_owned_input(raw, (raw,), "planning")
    clone = owned.event
    assert raw.is_stopped and not clone.is_stopped
    assert clone.message_str == "planning" and raw.message_str == "original"
    assert clone.message_obj is not raw.message_obj and raw.get_messages() == ["original"]
    assert clone._extras == {"_narrative_managed_v1": managed} and len(raw._extras) == 3
    assert clone._temporary_local_files == [] and raw._temporary_local_files == ["existing"]
    assert not hasattr(clone, "_dynamics_learning_private_scope_v1")
    if private and not managed:
        resolver = clone._cd_original_input_resolver_v1
        assert resolver(clone) and "original" in str(resolver(clone))
        assert "planning" not in str(resolver(clone))
        assert resolver(raw) is None and resolver(copy.copy(clone)) is None
        clone.sender_id = "other"
        assert resolver(clone) is None
    else:
        assert not hasattr(clone, "_cd_owned_original_input_v1")
        assert not hasattr(clone, "_cd_original_input_resolver_v1")
    await clone.send("captured")
    assert owned.captured_chains == ["captured"] and not raw.replies_sent
