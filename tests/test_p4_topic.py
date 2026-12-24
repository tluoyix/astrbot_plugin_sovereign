"""Charge the delivered gap to the topic that supplied it, even after a new turn."""

import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_sovereign.core.decision_gate import DynamicsDecisionGate
from astrbot_plugin_sovereign.core.native_delivery import _NativeEventContext
from astrbot_plugin_sovereign.core.platform_bridge import build_plain_chain
from astrbot_plugin_sovereign.core.useful_proactive import UsefulProactiveGate

from .test_member_stop import NativeEvent
from .test_plugin_lifecycle import _plugin


WALL = time.mktime((2026, 5, 6, 14, 10, 0, 0, 0, -1))
MONO = 1000.0
CFG = NS(daily_rhythm_enabled=False, social_manners_enabled=False,
         private_field_enabled=False, newcomer_caution_enabled=False,
         proactive_quota_per_hour=2, proactive_quota_per_topic=1)


def _node(text, topic, age=0, **routing):
    return NS(text=text, user_id="u", timestamp=MONO - age, msg_id=text,
              metadata={"routing": {"topic_id": topic, **routing}})


def _question(gate, text, topic, session_id="g", **kwargs):
    nodes = [_node(text, topic, age=60), _node("嗯", "aside")]
    return gate.evaluate(session_id=session_id, user_id="u", text="嗯", cfg=CFG,
                         recent_nodes=nodes, node_now=MONO, **kwargs)


def _delivered(gate, result):
    assert result.should_speak
    gate.note_spoke("g", skin=result.skin, proactive=result.proactive, rhythm=result.rhythm)


def test_new_topic_gets_its_own_quota_but_the_hour_cap_still_applies():
    gate = DynamicsDecisionGate(wall_now=lambda: WALL)
    first = _question(gate, "还有谁参加？", "A")
    assert first.proactive.quota_topic == "A"
    assert "quota_topic" not in first.proactive.as_dict()
    # A prepared or failed attempt has not consumed either quota or the gap.
    retry = _question(gate, "还有谁参加？", "A")
    assert retry.should_speak and retry.proactive.quota_used == 0
    second = _question(gate, "有人在线吗？", "B")
    _delivered(gate, retry)
    _delivered(gate, retry)
    assert gate.useful.quota_status("g", now=WALL)["proactive_used"] == 1
    assert _question(gate, "还有谁参加？", "A").reason_code == "gap_wait"
    assert _question(gate, "谁来带队？", "A").reason_code == "proactive_quota"
    assert _question(gate, "有人在线吗？", "B").should_speak
    _delivered(gate, second)
    assert _question(gate, "你们吃饭了吗？", "C").reason_code == "proactive_quota"
    named = _question(gate, "你们吃饭了吗？", "C", explicit=True)
    assert named.should_speak and not named.proactive.proactive


def test_topic_survives_hour_rollover_and_receipt_uses_delivery_hour():
    gate = DynamicsDecisionGate(wall_now=lambda: WALL + 3600)
    first = _question(gate, "有人去吗？", "A", now=WALL)
    _delivered(gate, first)
    assert gate.useful.quota_status("g", now=WALL)["proactive_used"] == 0
    assert gate.useful.quota_status("g", now=WALL + 3600)["proactive_used"] == 1
    assert _question(gate, "有人带路吗？", "A", now=WALL + 7200).reason_code == "proactive_quota"
    assert _question(gate, "有人领队吗？", "B", now=WALL + 7200).should_speak
    gate.reset_session("g")
    assert _question(gate, "有人去吗？", "A").should_speak


@pytest.mark.parametrize("routing", [
    {"topic_id": "t", "topic_status": "pending"},
    {"topic_id": "t", "topic_status": "unknown"},
    {"topic_id": "t", "topic_status": "unformed"},
    {"topic_id": "t", "topic_ambiguous": True},
    {"topic_id": "UNKNOWN"},
    {"thread_id": "thread"},
])
def test_unconfirmed_question_cannot_borrow_trigger_or_thread(routing):
    gate = DynamicsDecisionGate(wall_now=lambda: WALL)
    question = _node("谁在线？", "", age=60)
    question.metadata = {"topic_id": "stale", "routing": routing}
    tip = _node("嗯", "B")
    result = gate.evaluate(session_id="g", user_id="u", text="嗯", cfg=CFG,
                           trigger_node=tip, recent_nodes=[question, tip], node_now=MONO)
    assert result.proactive.quota_topic.startswith("hour:")
    _delivered(gate, result)
    assert _question(gate, "还有人吗？", "").reason_code == "proactive_quota"
    assert _question(gate, "还有人吗？", "B").should_speak
    assert _question(gate, "还有人吗？", "", now=WALL + 3600).should_speak


def test_trigger_anchors_gap_before_delayed_turn_and_topic_is_frozen():
    gate = DynamicsDecisionGate(wall_now=lambda: WALL)
    question = _node("谁在线？", "A", age=120)
    tip = _node("嗯", "B", age=30)
    later = _node("都走了", "C")
    result = gate.evaluate(session_id="g", user_id="u", text="嗯", cfg=CFG, node_now=MONO,
                           trigger_node=tip, recent_nodes=[question, tip, later])
    question.metadata["routing"]["topic_id"] = "D"
    _delivered(gate, result)
    assert _question(gate, "下次呢？", "A").reason_code == "proactive_quota"
    assert _question(gate, "下次呢？", "D").should_speak


def test_help_followup_keeps_original_help_topic_after_other_messages():
    useful = UsefulProactiveGate()
    help_node = _node("帮我看下报错", "help")
    useful.evaluate(session_id="g", user_id="u", text=help_node.text, explicit=True, cfg=CFG,
                    now=WALL, node_now=MONO, recent_nodes=[help_node])
    help_node.metadata["routing"]["topic_id"] = "other"
    tip = _node("路过", "tail")
    result = useful.evaluate(session_id="g", user_id="u", text=tip.text, cfg=CFG, now=WALL + 95,
                             node_now=MONO + 95, trigger_node=tip, recent_nodes=[tip])
    assert result.gap_kind == "help_followup" and result.quota_topic == "help"
    useful.reset_session("g")
    assert not useful.evaluate(session_id="g", cfg=CFG, now=WALL + 96).proactive


@pytest.mark.parametrize("appointment", [True, False])
def test_appointment_and_cold_nudge_use_trigger(appointment):
    tip = _node("路过", "current")
    memory = NS(list_all=lambda sid: {"reminders": [{"id": "appointment", "text": "约吃饭", "due_at": WALL + 50, "public": True}]}) if appointment else None
    result = UsefulProactiveGate().evaluate(
        session_id="g", user_id="u", text=tip.text, cfg=CFG, now=WALL, node_now=MONO,
        recent_nodes=[tip], group_memory=memory, presence_knob="lively",
        public_memory_snippet="周年纪念", telemetrics=NS(mpm=1.2),
    )
    assert result.gap_kind == ("appointment_gap" if appointment else "cold_memory_nudge")
    assert result.quota_topic == "current"


@pytest.mark.asyncio
async def test_native_failed_later_turn_and_replayed_callback_do_not_steal_first_topic():
    plugin = _plugin({"daily_rhythm_enabled": False})
    try:
        gate = plugin.decision_gate
        gate._wall_now = lambda: WALL
        events = []
        for topic, receipt in (("A", "receipt-A"), ("B", False)):
            event = NativeEvent("嗯", sender_id="u", group_id="room", message_id=topic)
            key = event.unified_msg_origin
            runtime = plugin._get_or_create_runtime(key, group_id="room", umo=key, bot_id="bot_42")
            decision = _question(gate, f"还有谁来{topic}？", topic, session_id=key)
            assert decision.should_speak
            seed = _NativeEventContext(event=event, epoch=runtime.epoch, owner_user_id="u", gate=decision)
            plugin._set_native_context((key, id(event)), seed, overwrite=True)
            event.send = AsyncMock(return_value=receipt)
            event.set_result(build_plain_chain("我来"))
            await plugin.on_decorating_result(event)
            events.append(event)

        first, later = events
        await later.send(later.get_result())
        await plugin.after_message_sent(later)
        assert gate.useful.quota_status(key, now=WALL)["proactive_used"] == 0
        await first.send(first.get_result())
        await plugin.after_message_sent(first)
        await plugin.after_message_sent(first)
        assert gate.useful.quota_status(key, now=WALL)["proactive_used"] == 1
        assert _question(gate, "谁带路？", "A", session_id=key).reason_code == "proactive_quota"
        assert _question(gate, "谁带路？", "B", session_id=key).should_speak
    finally:
        await plugin.terminate()
