"""Receipts describe only actions actually observed on the platform."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from astrbot.api.event import MessageChain
from astrbot.api.message_components import Image, Plain

from astrbot_plugin_sovereign.core.action_receipt import confirmed, visible
from astrbot_plugin_sovereign.core.agent_bridge import AgentOutput
from astrbot_plugin_sovereign.core.bridge_tools import BridgeTools
from astrbot_plugin_sovereign.core.platform_bridge import SendResult, as_send_result
from .test_jev_decision_layer import jev_plugin as jev_plugin
from .test_persona_model import drain, flush
from .test_plugin_lifecycle import At, MockEvent


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("scope", ["group", "private", "internal"])
def test_tool_surface_is_request_local(scope, enabled):
    policy = BridgeTools.for_turn(internal=scope == "internal", private=scope == "private", enabled=enabled)
    original = NS(tools=[NS(name=name) for name in ("stop_conversation", "alpha", "get_dynamics_world_state")])
    request = NS(func_tool=original)
    runner = NS(_skill_like_raw_tool_set=original)
    policy.apply(request, runner, poke_only=True)
    assert request.func_tool is runner._skill_like_raw_tool_set
    assert len(original.tools) == 3
    if scope == "internal":
        assert request.func_tool is None
    else:
        expected = ["alpha"] if scope == "group" and enabled else ["alpha", "get_dynamics_world_state"]
        assert [t.name for t in request.func_tool.tools] == expected
    request.func_tool = None
    assert not policy.can_stream(request, runner)
    runner._skill_like_raw_tool_set = None
    assert policy.can_stream(request, runner) == (scope == "group" and enabled)


@pytest.mark.parametrize("raw", [{"success": True, "delivery_uncertain": True, "message_id": "draft"},
                                 NS(success=True, delivery_uncertain=True), SendResult(True, "draft", error="partial")])
def test_unidentified_delivery_is_not_proof(raw):
    result = confirmed(as_send_result(raw), "draft")
    assert not result.success and result.delivery_uncertain and not result.message_id


def test_only_identified_components_contribute_to_history():
    fragment = MessageChain([Plain("first"), Plain("second"), Image(file="/offline.png")])
    fragment._cd_delivery_text_v1 = "draft, including an image"
    receipt = SendResult(True, "invalid", delivery_uncertain=True, parts=(
        (0, ("a",)), (0, ("b",)), (1, ("a",)), (2, ()), (7, ("c",)), (False, ("d",))))
    sent = confirmed(receipt, fragment)
    assert sent.success and sent.error and sent.message_ids == ("a",)
    assert sent.delivered_text(fragment) == "firstsecond"
    assert sent.identified_messages(fragment, "ignored") == [("a", "firstsecond")]
    subset = visible(fragment, sent)
    assert len(subset.chain) == 2 and not hasattr(subset, "_cd_delivery_text_v1")
    assert confirmed(sent, fragment) == sent


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["ok", "unknown", "failed", "tail_failed"])
async def test_poke_then_text_records_actual_effects(jev_plugin, outcome):
    p, bridge = jev_plugin
    event = MockEvent("给我看看", sender_id="1001", group_id="444", message_id="q", components=[At("bot_42")])
    event.get_platform_name = lambda: "aiocqhttp"
    poke = {"ok": True, "message_id": "p-id"}
    if outcome == "unknown":
        poke["delivery_uncertain"] = True
    if outcome == "failed":
        poke = False
    dispatch = AsyncMock(return_value=poke)
    event.bot = NS(call_action=dispatch)
    event.send = AsyncMock(return_value=False if outcome == "tail_failed" else "t-id")
    bridge.generate = AsyncMock(return_value=AgentOutput("正文", "conv", "[]", [],
        reply_mode="poke_text", requested_reply_mode="poke_text", poke_target_uid="1001"))
    try:
        await p.on_group_message(event)
        await flush(p, event)
        await drain(p)
        node = p._sessions[event.unified_msg_origin].dag.get_node("q")
        rows = node.metadata["reply_choice"]["action_receipts"]
        assert rows[0]["actions"] == ["poke"]
        assert rows[0]["status"] == (outcome if outcome in ("failed", "unknown") else "confirmed")
        assert "1001" not in repr(rows) and "正文" not in repr(rows)
        if outcome in {"ok", "tail_failed"}:
            assert rows[1]["actions"] == ["text"]
            assert rows[1]["status"] == ("confirmed" if outcome == "ok" else "failed")
            assert ("正文" in bridge.commits[-1]) == (outcome == "ok")
        if outcome == "unknown":
            assert not bridge.commits and not event.send.await_count
            assert not node.metadata["reply_choice"]["delivered"]
        dispatch.assert_awaited_once_with("send_poke", user_id="1001", group_id="444")
    finally:
        await p.terminate()
