"""Offline checks of the two distinct participation paths and their send boundaries."""
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core import peer_bot_policy
from astrbot_plugin_sovereign.core.agent_bridge import AstrBotAgentBridge
from astrbot_plugin_sovereign.core.arbiter import ArbitrationResult
from astrbot_plugin_sovereign.core.platform_bridge import parse_group_event
from astrbot_plugin_sovereign.core.turn_decision import TurnDecision
from .test_persona_model import BridgeDouble, drain
from .test_plugin_lifecycle import At, MockEvent, _plugin


PEER = "peer_7"
HUMAN = "member_8"


def _setup(monkeypatch, *, persona, sender, draw, address_self=True, enabled=True):
    monkeypatch.setattr(AstrBotAgentBridge, "check", lambda self: persona)
    plugin = _plugin({
        "peer_bot_ids": [PEER],
        "peer_bot_weight_enabled": enabled,
        "sovereign_mode": "takeover",
        "sovereign_dry_run": False,
        "sovereign_group_allow": ["group_100"],
        "daily_rhythm_enabled": False,
        "natural_reply_rhythm_enabled": False,
        "base_thinking_delay": 0,
    })
    assert plugin._persona_mode() is persona
    event = MockEvent("请帮我讲讲这个例子", sender_id=sender, message_id="direct",
                      components=[At("bot_42" if address_self else HUMAN)], is_at_or_wake_command=address_self)
    event._extras = {}
    event.set_extra = event._extras.__setitem__
    event.get_extra = event._extras.get
    event.get_message_str = lambda: event.message_str
    sample = Mock(return_value=draw)
    monkeypatch.setattr(peer_bot_policy, "_sample", sample)
    core = plugin.sovereign
    monkeypatch.setattr(core, "participation_veto", AsyncMock(return_value=(False, "")))
    monkeypatch.setattr(core, "prepare_for_turn", AsyncMock(return_value=None))
    return plugin, event, sample


@pytest.mark.asyncio
@pytest.mark.parametrize("approved,draw,expected", [
    (True, .99, False),
    (True, .01, True),
    (False, .01, False),
])
@pytest.mark.parametrize("bridge", [False, True])
async def test_legacy_merged_gate_owns_native_release(monkeypatch, approved, draw, expected, bridge):
    plugin, event, sample = _setup(monkeypatch, persona=bridge, sender=PEER, draw=draw)
    core = plugin.sovereign
    try:
        # Exercise the real merge_override and inspect the very result consumed by on_turn_flushed.
        merge = Mock(wraps=core.merge_override)
        monkeypatch.setattr(core, "merge_override", merge)
        prior = ArbitrationResult(approved, .9, .6, "original_gate", in_deep_cooling=not approved)
        monkeypatch.setattr(plugin.arbiter, "evaluate", Mock(return_value=prior))
        runtime = plugin._get_or_create_runtime(
            event.unified_msg_origin, group_id=event.group_id, umo=event.unified_msg_origin,
            bot_id=event.self_id,
        )
        event.set_extra("sovereign_exit_request", object())
        await plugin._flush_single_event(parse_group_event(event), event, runtime, native_pipeline=True)
        merge.assert_called_once()
        result = merge.call_args.args[4]
        assert result.metadata["merge_speak"] is expected
        assert sample.call_count == int(approved)
        assert core.participation_veto.await_count == core.prepare_for_turn.await_count == int(expected)
        assert event.call_llm and event._sovereign_blocks_native
        assert not event.replies_sent and not plugin.context.agent_prompts
        node = runtime.dag.get_node(event.message_id)
        if expected:
            assert runtime.native_trigger_node is node
        else:
            assert runtime.native_trigger_node is None
            assert event.get_extra("sovereign_exit_request") is None
            assert node.metadata["outcome"]["suppression_reason"] == (
                "peer_bot_weight" if approved else "original_gate"
            )
            if approved:
                assert runtime._pending_gate_skin is None
                assert runtime._pending_gate_proactive is None
                assert runtime._pending_gate_rhythm is None
    finally:
        await plugin.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("sender,action,draw,enabled,shadow_only,expected", [
    (PEER, "reply", .99, True, False, False),
    (PEER, "reply", .01, True, False, True),
    (HUMAN, "reply", .99, True, False, True),
    (PEER, "ignore", .01, True, False, False),
    (PEER, "reply", .99, False, False, True),
    (PEER, "reply", .99, True, True, True),
])
async def test_persona_filters_only_admitted_peer_turns(
    monkeypatch, sender, action, draw, enabled, shadow_only, expected,
):
    # A pre-existing ignore is tested on a request to a third party. It carries
    # a weightable target, but does not have a mandatory @ receipt.
    plugin, event, sample = _setup(
        monkeypatch, persona=True, sender=sender, draw=draw, address_self=action != "ignore", enabled=enabled,
    )
    # Pin the old Persona branch for a compatibility test of its own gate.
    # Normal takeover ownership, including a working bridge, is tested above
    # and in test_audit_entry. Turning takeover off would disable weighting.
    from astrbot_plugin_sovereign import main
    from astrbot_plugin_sovereign.core import turn_pipeline
    from astrbot_plugin_sovereign.core import native_delivery
    for module in (main, turn_pipeline, native_delivery):
        monkeypatch.setattr(module, "uses_persona", lambda owner, runtime: True)
    if shadow_only:
        object.__setattr__(plugin._runtime_config, "peer_shadow_sessions", frozenset([event.unified_msg_origin]))
    bridge = BridgeDouble()
    plugin.persona_engine.bridge = bridge

    async def no_external_judgement(_event):
        yield None

    monkeypatch.setattr(plugin.sovereign, "adjudicate", no_external_judgement)
    target = (event.message_id,) if action == "reply" else ()
    decision = TurnDecision(action, "focused", target, "回答请求", "brief", "original_model")
    monkeypatch.setattr(plugin.persona_engine, "decide", AsyncMock(return_value=decision))
    try:
        await plugin.on_group_message(event)
        await drain(plugin)
        runtime = plugin._sessions[event.unified_msg_origin]
        node = runtime.dag.get_node(event.message_id)
        plugin.persona_engine.decide.assert_awaited_once()
        plugin.sovereign.prepare_for_turn.assert_not_awaited()
        assert event.call_llm and event._sovereign_blocks_native
        assert sample.call_count == int(enabled and not shadow_only and sender == PEER and action == "reply")
        assert len(bridge.requests) == len(bridge.commits) == len(event.replies_sent) == int(expected)
        if not expected:
            reason = "peer_bot_weight" if action == "reply" else "original_model"
            assert runtime.model_diagnostic["reason_code"] == reason
            assert node.metadata["outcome"]["suppression_reason"] == reason
            assert node.metadata["outcome"]["stage"] == ("gate" if action == "reply" else "persona")
            if reason == "peer_bot_weight":
                assert node.metadata["reply_choice"]["no_reply"] is True
            assert not runtime.peer_bot_rounds[PEER]["sources"]
    finally:
        await plugin.terminate()
