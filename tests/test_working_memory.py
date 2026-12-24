"""Offline blackboard contracts. No live provider, transport or user store."""
from dataclasses import FrozenInstanceError
import json
from types import SimpleNamespace

import pytest

from astrbot_plugin_sovereign.core import member_boundary
from astrbot_plugin_sovereign.core.platform_bridge import SendResult, build_plain_chain
from astrbot_plugin_sovereign.core.session_runtime import PendingAssignment, SessionRegistry, TopicState
from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore
from astrbot_plugin_sovereign.core.working_memory import (
    MAX_ITEMS, MAX_PARTICIPANTS, MAX_SOURCES, MAX_TEXT, TTL_SECONDS,
)
from .test_member_stop import NativeEvent, _stop_event
from .test_persona_model import drain, flush
from .test_plugin_lifecycle import MockEvent, _plugin
from .test_private_chat_chain import private_event, private_plugin  # noqa: F401

PROMISE = "我承诺明天把整理好的清单发给你。"


def room(key="mock:GroupMessage:room", private=False, registry=None):
    registry = registry or SessionRegistry(None, max_nodes=200)
    return registry.get_or_create(key, group_id="" if private else "room", bot_id="bot",
                                  scope_kind="private" if private else "group")


def user(rt, mid="u", text="怎么设置？", *, uid="alice", ts=1, topic="t", parent=None, direct=True):
    if topic:
        state = rt.routing_state.topics.setdefault(topic, TopicState(topic, label="不可直接转述的旧标题"))
        state.message_ids.append(mid)
        state.updated_at = ts
        state.participants.add(uid)
    node = rt.dag.add_message(mid, uid, text, ts, reply_to_id=parent, metadata={
        "routing": {"topic_id": topic, "topic_status": "committed", "bot_is_addressee": direct,
                    "addressee_ambiguous": False}, "platform_message_id": True,
    })
    assert rt.observe_working_message(node, now=ts)
    return node


def outgoing(rt, trigger, text=PROMISE, *, mid="b", ts=2, parent=None, **meta):
    return rt.dag.add_message(mid, rt.bot_id, text, ts, reply_to_id=parent or trigger.msg_id,
                              metadata={"trigger_user_id": trigger.user_id, "dialogue_delivered": True,
                                        "platform_message_id": True, **meta})


def deliver(rt, trigger, *args, **kwargs):
    bot = outgoing(rt, trigger, *args, **kwargs)
    rt.remember_sent(bot.msg_id)
    assert rt.record_working_delivery(bot, trigger, SendResult(True, bot.msg_id), now=bot.timestamp)
    return bot


def test_empty_no_guess_no_draft_and_no_mutable_view():
    rt = room()
    rt.routing_state.last_topic_id = "stale"
    rt.jev_decision = {"impact": "commitment", "goal": "不要采纳"}
    rt.pending_followup_fragments = [PROMISE]
    rt.dag.add_message("hidden", "alice", "未放行消息？", 0)
    empty = rt.working_memory(now=1)
    assert not (empty.anchor or empty.summary() or empty.participants or empty.goal)
    trigger = user(rt, text="嗯", topic="", direct=False)
    bot = outgoing(rt, trigger)
    rt.remember_sent("b")
    assert not rt.observe_working_message(bot, now=2)
    view = rt.working_memory(now=2)
    assert view.schema_version == 1 and view.version > empty.version
    assert view == rt.working_memory(now=2.5)
    assert view.anchor.message_id == "u" and not view.current_topic
    assert not (view.open_questions or view.goal or view.commitments or view.summary())
    with pytest.raises(FrozenInstanceError):
        view.anchor.author_id = "mallory"


def test_topic_watermark_visibility_and_same_member_only():
    rt = room()
    goal = user(rt, "a", "请帮我查一下版本")
    user(rt, "b", "另一个项目？", topic="other", ts=2)
    user(rt, "c", "别人的问题？", uid="bob", ts=3)
    question = user(rt, "d", "需要哪份文件？", ts=4)
    user(rt, "e", "后来的话？", ts=4)
    view = rt.working_memory(now=5, anchor_id="d")
    assert view.current_topic.topic_id == "t"
    assert view.goal.message_id == goal.msg_id and view.goal.timestamp == 1
    assert [p.author_id for p in view.participants] == ["alice", "bob"]
    assert [q.message_id for q in view.open_questions] == ["d"]
    assert json.loads(view.summary()) == {"目标": goal.text, "未决问题": question.text}
    assert not rt.working_memory(now=5, anchor_id="missing").summary()
    assert not rt.working_memory(now=5, anchor_id="d", eligible_ids=frozenset({"a"})).summary()
    assert not rt.working_memory(now=5, anchor_id="d", eligible_ids=frozenset({"d"})).goal
    rt.routing_state.pending_assignments["d"] = PendingAssignment("d")
    unresolved = rt.working_memory(now=5, anchor_id="d")
    assert not unresolved.current_topic and not unresolved.goal
    assert unresolved.version > view.version
    rt.routing_state.pending_assignments.clear()
    question.metadata["routing"]["topic_ambiguous"] = True
    assert not rt.working_memory(now=5, anchor_id="d").current_topic
    rt.routing_state.clear()
    assert not rt.working_memory(now=5).current_topic


def test_only_verified_pending_items_and_no_side_effect_on_queues():
    rt = room()
    hover = user(rt, "hover", "稍后再看", direct=False)
    rt.remember_hover(hover, now=1)
    user(rt, "later", "请帮我核对清单", ts=2)
    rt.natural_rhythm_state = {
        "pending_items": [
            {"msg_id": "missing", "author_id": "alice", "status": "pending"},
            {"msg_id": "later", "author_id": "alice", "text": "未核实的快照", "status": "pending"},
        ],
        "delivery_ledger": {"later": "pending"},
    }
    view = rt.working_memory(now=3)
    assert [i.basis for i in view.pending_items] == ["rhythm", "hover"]
    assert view.pending_items[0].text == "请帮我核对清单"
    rt.natural_rhythm_state["delivery_ledger"]["later"] = "uncertain"
    assert not rt.working_memory(now=122).pending_items
    assert rt.pending_hover is hover and len(rt.natural_rhythm_state["pending_items"]) == 2


@pytest.mark.parametrize("receipt", [
    None, SendResult(False, "b"), SendResult(True), SendResult(True, "other"),
    SendResult(True, "b", error="partial"), SendResult(True, "b", delivery_uncertain=True),
    SendResult(True, "b", message_ids=("a", "b")), SendResult(True, "b", parts=((1, ()),)),
])
def test_receipt_must_uniquely_confirm_the_message(receipt):
    rt = room()
    trigger = user(rt)
    bot = outgoing(rt, trigger)
    rt.remember_sent("b")
    assert not rt.record_working_delivery(bot, trigger, receipt, now=2)
    assert not rt.working_memory(now=2).commitments


@pytest.mark.parametrize("meta", [
    {"dialogue_delivered": False}, {"platform_message_id": False}, {"narration": True},
    {"trigger_user_id": "bob"}, {"has_poke": True}, {"hidden": True},
])
def test_ineligible_bot_node(meta):
    rt = room()
    trigger = user(rt)
    bot = outgoing(rt, trigger, **meta)
    rt.remember_sent("b")
    assert not rt.record_working_delivery(bot, trigger, SendResult(True, "b"), now=2)


@pytest.mark.parametrize("text", [
    "我承诺吗？", "他说我承诺发清单。", "我承诺如果有空就发清单", "我答应你了吗？",
    "我保证不了。", "我承诺尽量试试。", "“我承诺明天发清单”", "我会想想", "我承诺" + "发" * 200,
    "我保证这是真的。", "我承诺过给你看清单。", "我答应你明天帮你看看，如果有空。",
])
def test_not_a_commitment(text):
    rt = room()
    trigger = user(rt, text=PROMISE)
    deliver(rt, trigger, text)
    assert not rt.working_memory(now=2).commitments


def test_delivered_only_traceable_dedup_and_recall_both_directions():
    rt = room()
    trigger = user(rt)
    bot = outgoing(rt, trigger)
    receipt = SendResult(True, "b")
    assert not rt.record_working_delivery(bot, trigger, receipt, now=2)
    rt.remember_sent("b")
    assert rt.record_working_delivery(bot, trigger, receipt, now=2)
    view = rt.working_memory(now=2)
    promise, = view.commitments
    assert (promise.author_id, promise.owner_id, promise.trigger_id, promise.message_id,
            promise.timestamp, promise.text) == ("bot", "alice", "u", "b", 2, PROMISE)
    assert not rt.record_working_delivery(bot, trigger, receipt, now=2)
    assert not rt.working_memory(now=2, eligible_ids=frozenset({"b"})).commitments
    rt.mark_recalled("b")
    assert not rt.working_memory(now=2).commitments
    deliver(rt, trigger, mid="b2", ts=3)
    rt.mark_recalled("u")
    assert not rt.working_memory(now=4).anchor
    assert not rt.observe_working_message(trigger, now=4)
    assert not rt.tool_executions and not rt.model_queue and not rt.followup_queue


def test_confirmation_scoped_answer_and_retraction():
    rt = room()
    trigger = user(rt)
    deliver(rt, trigger, "确认使用这个版本吗？", dialogue_action="clarify")
    user(rt, "other", "可以", uid="bob", ts=3, parent="b")
    user(rt, "next", "我先看看", ts=4)
    view = rt.working_memory(now=4)
    assert view.pending_confirmations[0].message_id == "b" and view.open_questions
    user(rt, "yes", "确认", ts=5, parent="b")
    assert not rt.working_memory(now=5).pending_confirmations
    rt.mark_recalled("yes")
    assert rt.working_memory(now=5).pending_confirmations
    answer = user(rt, "answer", "版本 2", ts=6)
    answer.metadata["routing"].update(evidence=["active_dialogue_answer"], parent_message_id="b")
    assert not rt.working_memory(now=6).pending_confirmations


def test_resolution_requires_fresh_reply_and_recalling_evidence_reopens():
    rt = room()
    user(rt)
    evidence = user(rt, "a", "已经找到设置了", parent="u", ts=2)
    before = rt.working_memory(now=2)
    assert rt.resolve_working_item(before, "u", evidence, now=2)
    after = rt.working_memory(now=2)
    assert not after.open_questions and after.version > before.version
    assert not rt.resolve_working_item(before, "u", evidence, now=2)
    rt.mark_recalled("a")
    assert rt.working_memory(now=3).open_questions


@pytest.mark.parametrize("change", ["turn", "user", "epoch", "revision", "stop", "recall", "reset",
                                   "invalidate", "drop", "route", "time", "room", "edited"])
def test_async_result_cannot_cross_a_barrier(change):
    registry = SessionRegistry(None)
    rt = room(registry=registry)
    user(rt)
    evidence = user(rt, "a", "问题解决了", parent="u", ts=2)
    view = rt.working_memory(now=2)
    now = 3
    if change == "turn":
        user(rt, "new", "新的问题？", ts=3)
    elif change == "user":
        rt.user_revisions["alice"] = 1
    elif change == "epoch":
        rt.epoch += 1
    elif change == "revision":
        rt.revision += 1
    elif change == "stop":
        rt.topic_stop_revisions["alice"] = 1
    elif change == "recall":
        rt.mark_recalled("a")
    elif change == "reset":
        rt.reset_conversation_state()
        user(rt)
        evidence = user(rt, "a", "问题解决了", parent="u", ts=2)
    elif change == "invalidate":
        rt.invalidate()
    elif change == "drop":
        registry.drop(rt.session_key)
    elif change == "route":
        evidence.metadata["routing"]["topic_status"] = "pending"
    elif change == "time":
        now = TTL_SECONDS + 2
    elif change == "room":
        rt.group_id = "elsewhere"
    elif change == "edited":
        evidence.text = "我还没找到"
    assert not rt.resolve_working_item(view, "u", evidence, now=now)
    assert rt.working_memory(now=now).version > view.version


def test_fragment_chain_requires_head_in_the_visible_dag():
    rt = room()
    trigger = user(rt)
    head = deliver(rt, trigger, "好的")
    tail = deliver(rt, trigger, ts=3, mid="tail", parent=head.msg_id)
    view = rt.working_memory(now=3)
    assert view.commitments[0].message_id == tail.msg_id
    assert not rt.working_memory(now=3, eligible_ids=frozenset({"u", "tail"})).commitments
    rt.mark_recalled(head.msg_id)
    assert not rt.working_memory(now=3).commitments


def test_memory_not_serialized_or_reconstructed_from_history():
    from collections import deque
    from astrbot_plugin_sovereign.core.runtime_persistence import export_runtime_state, restore_runtime_state
    from astrbot_plugin_sovereign.core.telemetrics import TelemetricsTracker

    def host():
        clock = SimpleNamespace(time=lambda: 10.0)
        return SimpleNamespace(
            time_service=clock, _registry=SessionRegistry(clock), telemetrics=TelemetricsTracker(time_service=clock),
            _metrics={}, _shadow_decisions=deque(maxlen=50), _umo_by_session={}, _last_bot_nodes={},
        )

    source, target = host(), host()
    rt = room(registry=source._registry)
    trigger = user(rt)
    deliver(rt, trigger)
    assert rt.working_memory(now=3).commitments
    snapshot = export_runtime_state(source)
    assert "_memory" not in snapshot["sessions"][0]
    restore_runtime_state(target, snapshot)
    restored = target._registry.get(rt.umo)
    assert restored.dag.get_node("b") is not None
    assert not restored.working_memory(now=10).anchor


@pytest.mark.asyncio
async def test_legacy_fragment_only_after_owned_delivery():
    plugin = _plugin({"pipeline_mode": "exclusive", "daily_rhythm_enabled": False, "base_thinking_delay": 0})
    plugin.pacer.calculate_typing_delay = lambda *a, **kw: 0.0
    plugin.pacer.shape_and_fragment = lambda *a, **kw: [PROMISE]

    async def fake_reply(*a, **kw):
        return PROMISE

    plugin._run_native_reply = fake_reply
    event = MockEvent("小助手，请帮我核对清单", sender_id="alice", message_id="request", is_at_or_wake_command=True)
    try:
        await plugin.on_group_message(event)
        await flush(plugin, event)
        await drain(plugin)
        rt = plugin._sessions[event.unified_msg_origin]
        result = rt.working_memory(now=plugin.time_service.time())
        assert len(event.replies_sent) == 1 and result.commitments[0].text == PROMISE
    finally:
        await plugin.terminate()


def test_late_receipt_or_changed_bot_text_cannot_create_promise():
    rt = room()
    trigger = user(rt)
    bot = deliver(rt, trigger, "收到")
    bot.text = PROMISE
    assert not rt.working_memory(now=2).commitments
    rt.user_revisions["alice"] = 1
    late = outgoing(rt, trigger, mid="late", ts=3)
    rt.remember_sent("late")
    assert not rt.record_working_delivery(late, trigger, SendResult(True, "late"), now=3)


def test_topic_source_only_and_no_reuse_of_unverified_caption():
    rt = room()
    raw = rt.dag.add_message("media", "alice", "帮我准备明天的讲稿", 1, metadata={
        "topic_source_text": "[图片]", "routing": {"bot_is_addressee": True, "addressee_confidence": .98},
    })
    assert rt.observe_working_message(raw, now=1)
    assert not rt.working_memory(now=1).goal
    user(rt, "question", "能看清吗？", ts=2)
    assert not rt.working_memory(now=1).open_questions
    assert rt.working_memory(now=2).open_questions


def test_unrelated_question_does_not_request_confirmation_or_close_open_question():
    rt = room()
    trigger = user(rt)
    deliver(rt, trigger, "吃饭了吗？", dialogue_action="reply")
    view = rt.working_memory(now=2)
    assert not view.pending_confirmations and view.open_questions
    answer = deliver(rt, trigger, "请打开设置页。", dialogue_action="reply", mid="answer", ts=3)
    assert not rt.working_memory(now=3).open_questions
    rt.mark_recalled(answer.msg_id)
    assert rt.working_memory(now=3).open_questions


def test_commitment_close_requires_evidence_and_can_be_retracted():
    rt = room()
    trigger = user(rt)
    bot = deliver(rt, trigger)
    done = user(rt, "cancel", "不用再发清单了", ts=3, parent=bot.msg_id)
    view = rt.working_memory(now=3)
    assert not rt.resolve_working_item(view, "u", done, now=3)
    assert rt.resolve_working_item(view, bot.msg_id, done, now=3)
    assert not rt.working_memory(now=3).commitments
    rt.mark_recalled("cancel")
    assert rt.working_memory(now=3).commitments


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["changed", "segmented", "no_id", "failed"])
async def test_native_observer_cannot_credit_draft_or_uncertain_result(mode):
    plugin = _plugin({"base_thinking_delay": 0.0, "daily_rhythm_enabled": False})
    try:
        event = NativeEvent("小助手，怎么配置文件？", sender_id="alice", group_id="memory",
                            message_id="trigger", is_at_or_wake_command=True)
        await plugin.on_group_message(event)
        rt = plugin._sessions[event.unified_msg_origin]
        plugin.pacer.shape_and_fragment = lambda *a, **kw: [PROMISE]

        async def fake_send(chain):
            return {"changed": "id", "segmented": "id", "no_id": None, "failed": False}[mode]

        event.send = fake_send
        event.set_result(build_plain_chain(PROMISE))
        await plugin.on_decorating_result(event)
        result = event.get_result()
        if mode == "changed":
            result.chain = build_plain_chain("实际只发送了这一段。").chain
        await event.send(result)
        if mode == "segmented":
            await event.send(result)
        if mode == "changed":
            result.chain = build_plain_chain(PROMISE).chain
        await plugin.after_message_sent(event)
        assert not rt.working_memory(now=plugin.time_service.time()).commitments
    finally:
        await plugin.terminate()


def test_limits_prune_no_revival_and_no_partial_json():
    rt = room()
    for i in range(MAX_SOURCES + 5):
        user(rt, str(i), f"消息 {i}？", uid=str(i), ts=i)
    for i in range(10):
        user(rt, "a" + str(i), "如何设置？", ts=100 + i)
    view = rt.working_memory(now=110)
    assert len(rt._memory._entries) <= MAX_SOURCES
    assert len(view.participants) == MAX_PARTICIPANTS
    assert len(view.open_questions) == MAX_ITEMS
    assert not rt.working_memory(now=110, anchor_id="0").anchor
    user(rt, "long", "帮我" + "写" * MAX_TEXT, ts=111)
    assert not rt.working_memory(now=111).goal
    for budget in (0, 8, 19, 60, 480, 1000):
        summary = rt.working_memory(now=111).summary(max_chars=budget)
        assert len(summary) <= min(budget, 480)
        assert not summary or json.loads(summary)
    rt.dag.prune(max_nodes=1, current_time=111)
    assert not rt.working_memory(now=111).open_questions
    assert not rt.working_memory(now=111 + TTL_SECONDS).anchor
    assert not rt.working_memory(now=111).anchor


def test_no_recipient_guess_and_no_leak_across_sessions():
    registry = SessionRegistry(None)
    first = room(registry=registry)
    other = room("p:GroupMessage:room", registry=registry)
    private = room("mock:PrivateMessage:alice", private=True, registry=registry)
    group_node = user(first, text="机密的群问题？", direct=False)
    group_node.metadata["routing"].update(bot_is_addressee=True, addressee_ambiguous=True)
    user(other, text="其他平台群？")
    private_node = user(private, text="私聊问题？", topic="", direct=False)
    assert not first.working_memory(now=1).open_questions
    assert not other.observe_working_message(private_node, now=1)
    assert "私聊" not in other.working_memory(now=1).summary()
    assert "群" not in private.working_memory(now=1).summary()
    assert private.working_memory(now=1).open_questions[0].text == private_node.text
    registry.clear()
    assert all(rt.working_memory(now=1).anchor is None for rt in (first, other, private))


def test_identical_ids_versions_cannot_cross_runtime():
    a, b = room(), room()
    user(a)
    user(b)
    e1 = user(a, "a", "已经好了", parent="u", ts=2)
    e2 = user(b, "a", "已经好了", parent="u", ts=2)
    view = a.working_memory(now=2)
    assert b.working_memory(now=2).version == view.version
    assert not b.resolve_working_item(view, "u", e2, now=2)
    assert not a.resolve_working_item(view, "u", e2, now=2)
    assert a.resolve_working_item(view, "u", e1, now=2)


def test_member_stop_is_scoped_and_late_receipt_is_not_rebound():
    rt = room()
    a = user(rt)
    deliver(rt, a)
    user(rt, "bob", "别人的提问？", uid="bob", ts=3)
    rt.topic_stop_revisions["alice"] = 1
    assert rt.working_memory(now=3).open_questions[0].owner_id == "bob"
    assert not rt.working_memory(now=3, anchor_id="b").anchor
    assert not rt.observe_working_message(a, now=3)
    late = outgoing(rt, a, mid="late", ts=4)
    rt.remember_sent("late")
    assert not rt.record_working_delivery(late, a, SendResult(True, "late"), now=4)
    new = user(rt, "new", "新的问题？", ts=5)
    assert rt.working_memory(now=5).open_questions[0].message_id == new.msg_id
    assert not rt.working_memory(now=5).commitments


def test_consumer_uses_exact_scope_visibility_clock_and_current_policy(monkeypatch):
    rt = room()
    trigger = user(rt, text="请帮我校对")
    deliver(rt, trigger)
    user(rt, "next", "好", ts=3)
    host = SimpleNamespace(_sessions={rt.umo: rt}, time_service=SimpleNamespace(time=lambda: 3))
    core = SimpleNamespace(expression_host=host)
    event = MockEvent("好", sender_id="alice", group_id="room", message_id="next", self_id="bot")

    def summary(**kw):
        return SovereignCore.working_memory_summary(core, event, **kw)

    assert "已送达承诺" in json.loads(summary())
    assert PROMISE not in summary(eligible_ids=frozenset({"next", "b"}))
    assert not summary(eligible_ids=frozenset())
    assert not summary(max_chars=1)
    event.unified_msg_origin = "room"
    assert not summary()
    event.unified_msg_origin = rt.umo
    event.sender_id = "bob"
    assert not summary()
    event.sender_id = "alice"
    event.group_id = ""
    assert not summary()
    event.group_id = rt.group_id
    monkeypatch.setattr(member_boundary, "peek", lambda *args: (
        {"mode": "shield"}, None, member_boundary.BoundaryState(available=True)))
    assert not summary()
    assert set(host._sessions) == {rt.umo}


@pytest.mark.asyncio
async def test_real_private_hooks_no_extra_model_or_send(private_plugin):  # noqa: F811
    plugin, bridge = private_plugin
    bridge.response = PROMISE
    event = private_event("请帮我整理一份清单", sender="alice")
    try:
        await plugin.on_private_message(event)
        await flush(plugin, event)
        await drain(plugin)
        rt = plugin._sessions[event.unified_msg_origin]
        view = rt.working_memory(now=plugin.time_service.time())
        assert view.goal.text == event.message_str and view.commitments[0].text == PROMISE
        assert view.commitments[0].trigger_id == event.message_id
        assert len(bridge.requests) == len(event.replies_sent) == 1
        assert plugin.persona_engine.decide.await_count == 0
        assert not rt.tool_executions
    finally:
        await plugin.terminate()


@pytest.mark.asyncio
async def test_native_guard_exact_receipt_then_stop():
    plugin = _plugin({"base_thinking_delay": 0.0, "daily_rhythm_enabled": False})
    try:
        event = NativeEvent("小助手，怎么配置文件？", sender_id="alice", group_id="memory",
                            message_id="trigger", is_at_or_wake_command=True)
        await plugin.on_group_message(event)
        rt = plugin._sessions[event.unified_msg_origin]
        assert rt.native_trigger_node is rt.dag.get_node(event.message_id) is not None
        plugin.pacer.shape_and_fragment = lambda *a, **kw: [PROMISE]
        event.set_result(build_plain_chain(PROMISE))
        await plugin.on_decorating_result(event)
        assert not rt.working_memory(now=plugin.time_service.time()).commitments
        await event.send(event.get_result())
        await plugin.after_message_sent(event)
        view = rt.working_memory(now=plugin.time_service.time())
        assert view.commitments[0].text == PROMISE
        assert view.commitments[0].trigger_id == event.message_id
        assert len(event.replies_sent) == 1 and not plugin.context.llm_prompts
        await plugin.cmd_stop_reply(_stop_event(event, "alice"))
        assert not rt.working_memory(now=plugin.time_service.time()).anchor
    finally:
        await plugin.terminate()
