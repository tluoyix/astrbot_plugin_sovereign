"""Offline read-only panel contract. All transports and events are doubles."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from astrbot_plugin_sovereign.core import member_boundary, working_memory
from astrbot_plugin_sovereign.core.platform_bridge import SendResult, build_plain_chain
from astrbot_plugin_sovereign.core.session_runtime import PendingAssignment, TopicState
from astrbot_plugin_sovereign.core.sovereign.panel_memory import snapshot
from .test_member_stop import NativeEvent, _stop_event
from .test_persona_model import drain, flush
from .test_plugin_lifecycle import MockEvent, _plugin
from .test_private_chat_chain import private_event, private_plugin  # noqa: F401
from .test_working_memory import PROMISE, deliver, outgoing, room, user


def core_for(*rooms, now=10):
    host = SimpleNamespace(_sessions={r.umo: r for r in rooms}, time_service=SimpleNamespace(time=lambda: now))
    host.sovereign = SimpleNamespace(expression_host=host)
    return host.sovereign


def attach(event, trace):
    event.get_extra = lambda key, default=None: trace if key == "sovereign_trace" else default
    return event


def incoming(rt, mid="u", text="请帮我核对清单", *, trace="101", ts=1, uid="alice",
             parent=None, topic="t", event=None, **meta):
    if topic:
        rt.routing_state.topics.setdefault(topic, TopicState(topic)).message_ids.append(mid)
    node = rt.dag.add_message(mid, uid, text, ts, reply_to_id=parent, metadata={
        "routing": {"topic_id": topic, "topic_status": "committed", "bot_is_addressee": True,
                    "addressee_ambiguous": False}, "platform_message_id": True, **meta,
    })
    if event is None:
        event = attach(MockEvent(text, uid, rt.group_id, mid, rt.bot_id), trace)
        event.unified_msg_origin = rt.umo
    assert rt.observe_working_message(node, event=event, now=ts)
    return node


def data(rt, trace=None, *, now=10, core=None):
    value = snapshot(core or core_for(rt, now=now), umo=rt.umo, trace=trace)
    assert value["available"] and value["reason"] is None, value
    assert json.loads(json.dumps(value, allow_nan=False)) == value
    return value["data"]


def unavailable(rt, trace=None, *, now=10, reason=None):
    value = snapshot(core_for(rt, now=now), umo=rt.umo, trace=trace)
    assert value == {"available": False, "reason": reason or value["reason"], "data": {}}
    assert value["reason"]


def test_trace_has_receipt_and_only_its_sources():
    rt = room()
    trigger = incoming(rt, wall_timestamp=1800000000.0)
    deliver(rt, trigger)
    result = data(rt, "101")
    assert result["mode"] == "trace" and result["scope_kind"] == "group"
    assert result["schema_version"] == 1 and result["trace"] == "101"
    goal, promise = result["goal"], result["commitments"][0]
    assert goal["summary"] == "核对 · 清单" and result["current_topic"]["source_ref"] == goal["source_ref"]
    assert promise["status"] == "delivered" and promise["basis"] == "receipt"
    request, receipt = result["sources"]
    assert request["ref"] == goal["source_ref"] == result["anchor_ref"] == receipt["trigger_ref"]
    assert receipt["ref"] == promise["source_ref"] and receipt["version"] == result["version"]
    assert request["wall_timestamp"] == 1800000000 and receipt["wall_timestamp"] is None
    assert request["dag_timestamp"] == 1 and receipt["dag_timestamp"] == 2
    assert [r["kind"] for r in result["changes"]] == ["delivered", "requested"]
    assert not result["pending_items"] and not result["open_questions"]


@pytest.mark.parametrize("umo", [None, "", "room", "mock:room", "mock:GroupMessage:",
                                 ":GroupMessage:room", "mock:GroupMessage:room\n", "mock:Other:room"])
def test_never_fall_back_to_partial_scope(umo):
    rt = room()
    incoming(rt)
    core = core_for(rt)
    core.expression_host._sessions[umo] = rt
    assert snapshot(core, umo=umo) == {"available": False, "reason": "invalid_umo", "data": {}}


@pytest.mark.parametrize("trace", ["", "-", 101, " 101", "１０１", "2" * 25, "x", "101\n"])
def test_invalid_trace_is_never_a_current_read(trace):
    rt = room()
    incoming(rt)
    unavailable(rt, trace, reason="invalid_trace")


def test_exact_instance_platform_private_target_and_dag_binding():
    rt, other, peer = room(), room("other:GroupMessage:room"), room("mock:FriendMessage:alice", private=True)
    incoming(rt)
    incoming(other, text="配置版本？")
    incoming(peer, text="帮我整理文件", topic="")
    core = core_for(rt, other, peer)
    assert data(rt, "101", core=core)["goal"]["summary"] == "核对 · 清单"
    assert data(other, "101", core=core)["open_questions"][0]["summary"] == "配置 · 版本"
    assert data(peer, "101", core=core)["goal"]["summary"] == "整理 · 文件"
    missing = snapshot(core, umo="wrong:GroupMessage:room")
    assert not missing["available"] and len(core.expression_host._sessions) == 3
    impostor = SimpleNamespace(expression_host=core.expression_host)
    assert not snapshot(impostor, umo=rt.umo)["available"]
    second = room()
    incoming(second, text="帮我设置时间")
    assert data(second)["goal"]["summary"] == "设置 · 时间"
    core.expression_host._sessions[rt.umo] = other
    assert not snapshot(core, umo=rt.umo)["available"]
    rt.dag.session_id = other.umo
    unavailable(rt, reason="scope_mismatch")
    other.group_id = "elsewhere"
    unavailable(other, reason="scope_mismatch")
    incoming(peer, mid="alien", uid="bob", trace="201")
    unavailable(peer, "201", reason="scope_mismatch")
    unavailable(peer, reason="scope_mismatch")


def test_missing_unverifiable_and_duplicate_trace():
    rt = room()
    unavailable(rt, reason="no_evidence")
    user(rt)
    unavailable(rt, "101", reason="trace_unavailable")
    assert data(rt)["sources"][0]["trace"] is None
    bad = attach(MockEvent("", "alice", "room", "wrong", "bot"), "101")
    incoming(rt, "a", event=bad)
    unavailable(rt, "101")
    bad.message_obj.message_id = "b"
    bad._sovereign_epoch = rt.epoch + 1
    incoming(rt, "b", event=bad)
    unavailable(rt, "101")
    incoming(rt, "c")
    incoming(rt, "d")
    unavailable(rt, "101")
    rt.mark_recalled("d")
    unavailable(rt, "101")
    assert all(s["trace"] is None for s in data(rt)["sources"])


@pytest.mark.parametrize("attr,value", [("sender_id", "bob"), ("self_id", "another-bot"),
                                        ("group_id", "elsewhere"), ("unified_msg_origin", "other:GroupMessage:room"),
                                        ("_sovereign_user_revision", 7), ("_sovereign_epoch", 4),
                                        ("_sovereign_boundary_silence", True)])
def test_trace_needs_matching_admitted_event(attr, value):
    rt = room()
    event = attach(MockEvent("", "alice", "room", "u", "bot"), "101")
    setattr(event, attr, value)
    incoming(rt, event=event)
    unavailable(rt, "101", reason="trace_unavailable")
    if attr in ("_sovereign_boundary_silence", "_sovereign_epoch"):
        unavailable(rt, reason="no_evidence")


def test_reset_and_same_message_ids_do_not_rebind_old_evidence():
    rt = room()
    old = incoming(rt)
    deliver(rt, old)
    old_ref = data(rt)["anchor_ref"]
    rt.reset_conversation_state()
    incoming(rt, trace="202")
    unavailable(rt, "101")
    assert data(rt)["anchor_ref"] != old_ref
    assert not data(rt, "202")["commitments"]
    late = outgoing(rt, old, ts=3)
    rt.remember_sent(late.msg_id)
    assert not rt.record_working_delivery(late, old, SendResult(True, late.msg_id), now=3)
    assert not data(rt)["commitments"]


def test_trace_frozen_pending_hover_respects_its_shorter_ttl():
    rt = room()
    node = rt.dag.add_message("u", "alice", "配置在哪里？", 1, metadata={"platform_message_id": True})
    rt.remember_hover(node, now=1)
    event = attach(MockEvent("", "alice", "room", "u", "bot"), "101")
    assert rt.observe_working_message(node, event=event, now=1)
    assert data(rt, "101", now=121)["pending_items"]
    assert not data(rt, "101", now=122)["pending_items"]
    assert rt.pending_hover is node


def test_historical_trace_does_not_import_later_routing_queue_or_other_member():
    rt = room()
    first = incoming(rt, text="配置文件在哪？")
    answer = deliver(rt, first, "需要确认版本吗？", dialogue_action="clarify")
    before = data(rt, "101")
    assert before["open_questions"] and before["pending_confirmations"]
    first.metadata["routing"].update(bot_is_addressee=False, topic_status="pending")
    rt.routing_state.pending_assignments["u"] = PendingAssignment("u")
    answer.metadata["dialogue_action"] = "close"
    rt.remember_hover(first, now=2)
    assert not data(rt)["current_topic"] and data(rt)["pending_confirmations"] == []
    incoming(rt, "a2", "确认", parent="b", ts=3, trace="102")
    incoming(rt, "a3", "帮我整理文件", uid="bob", ts=4, trace="103")
    rt.working_memory(now=5)
    assert data(rt, "101") == before
    assert data(rt, "102")["pending_confirmations"] == []
    assert data(rt)["goal"]["summary"] == "整理 · 文件"
    unavailable(rt, "404")


def test_late_receipt_out_of_order_and_equal_ticks_never_replace_latest_input():
    rt = room()
    first = incoming(rt)
    incoming(rt, "new", "版本怎么设置？", ts=3, uid="bob", trace="103")
    incoming(rt, "old", "请帮我整理文件", ts=2, trace="102")
    deliver(rt, first, ts=3)
    assert data(rt)["open_questions"] and not data(rt)["commitments"]
    assert data(rt, "101")["commitments"] and data(rt, "102")["goal"]
    assert not data(rt, "103")["commitments"]
    incoming(rt, "latest", "帮我检查配置", ts=3, uid="bob", trace="104")
    assert data(rt)["goal"]["summary"] == "检查 · 配置"
    deliver(rt, first, ts=5, mid="late")
    assert not data(rt)["commitments"] and len(data(rt, "101")["commitments"]) == 2
    assert data(rt, now=2)["goal"]["summary"] == "整理 · 文件"
    unavailable(rt, "104", now=2)


@pytest.mark.parametrize("barrier", ["recall", "stop", "epoch", "reset", "invalidate", "hidden",
                                     "ttl", "dag_ttl", "evict", "edit", "changed_id", "replace"])
def test_immediate_invalidation_without_read_side_cleanup(barrier):
    rt = room()
    node = incoming(rt)
    deliver(rt, node)
    assert data(rt, "101")["commitments"]
    now = 10
    if barrier == "recall":
        rt.mark_recalled("u")
    elif barrier == "stop":
        rt.topic_stop_revisions["alice"] = 1
    elif barrier == "epoch":
        rt.epoch += 1
    elif barrier == "reset":
        rt.reset_conversation_state()
    elif barrier == "invalidate":
        rt.invalidate()
    elif barrier == "hidden":
        node.metadata["visibility"] = "hidden"
    elif barrier == "ttl":
        now = working_memory.TTL_SECONDS + 1
    elif barrier == "dag_ttl":
        rt.dag.ttl_seconds = 9
    elif barrier == "evict":
        rt.dag.prune(max_nodes=1, current_time=3)
    elif barrier == "edit":
        node.text = "请帮我设置时间"
    elif barrier == "changed_id":
        node.msg_id = "other"
    elif barrier == "replace":
        rt.dag = room().dag
    before = (rt._memory._revision, tuple(rt._memory._entries), rt._memory._scope)
    unavailable(rt, now=now)
    unavailable(rt, "101", now=now)
    assert before == (rt._memory._revision, tuple(rt._memory._entries), rt._memory._scope)


def test_no_draft_or_ambiguous_receipt_and_recalled_chain_head():
    rt = room()
    rt.jev_decision = {"text": PROMISE}
    rt.pending_followup_fragments = [PROMISE]
    first = incoming(rt)
    bot = outgoing(rt, first)
    rt.remember_sent(bot.msg_id)
    for receipt in (SendResult(False, "b"), SendResult(True, "b", delivery_uncertain=True),
                    SendResult(True, "b", message_ids=("b", "b2"))):
        assert not rt.record_working_delivery(bot, first, receipt, now=2)
        assert not data(rt, "101")["commitments"]
    head = deliver(rt, first, "好的。", mid="head", ts=3)
    deliver(rt, first, mid="tail", parent=head.msg_id, ts=4)
    assert data(rt, "101")["commitments"]
    rt.mark_recalled("head")
    assert not data(rt, "101")["commitments"]
    assert len(data(rt)["sources"]) == 1


def test_stop_scoped_old_result_and_recall_resolution():
    rt = room()
    first = incoming(rt, text="版本设置在哪？")
    incoming(rt, "bob", uid="bob", ts=2, trace="102")
    done = incoming(rt, "done", "找到了", parent="u", ts=3, trace="103")
    before = rt.working_memory(now=3)
    assert rt.resolve_working_item(before, "u", done, now=3)
    assert not data(rt)["open_questions"] and data(rt)["changes"][0]["kind"] == "resolved"
    assert data(rt, "101")["open_questions"] and not data(rt, "103")["changes"]
    rt.mark_recalled("done")
    # Bob is now the most recent speaker, and cannot inherit Alice's question.
    assert data(rt)["goal"] and not data(rt)["open_questions"]
    incoming(rt, "again", "我再看看", ts=4, trace="105")
    assert data(rt)["open_questions"]
    rt.topic_stop_revisions["alice"] = 1
    unavailable(rt, "101")
    assert [s["trace"] for s in data(rt)["sources"]] == ["102"]
    assert data(rt, "102")["goal"]
    late = outgoing(rt, first, mid="late", ts=4)
    rt.remember_sent("late")
    assert not rt.record_working_delivery(late, first, SendResult(True, "late"), now=4)
    incoming(rt, "a", "新的问题？", ts=5, trace="104")
    assert not data(rt)["commitments"] and not rt.resolve_working_item(before, "u", done, now=5)


def test_change_evidence_closes_and_reopens_without_claiming_fulfillment():
    rt = room()
    incoming(rt)
    incoming(rt, "new", "帮我整理文件", ts=2, trace="102")
    q = incoming(rt, "q", "怎么设置时间？", ts=3, trace="103")
    deliver(rt, q, "打开设置。", ts=4, dialogue_action="reply")
    assert not data(rt)["open_questions"]
    assert {r["kind"] for r in data(rt)["changes"]} >= {"goal_changed", "replied"}
    rt.mark_recalled("b")
    assert data(rt)["open_questions"]
    deliver(rt, q, "确认版本吗？", mid="c", ts=5, dialogue_action="clarify")
    assert data(rt)["pending_confirmations"]
    incoming(rt, "yes", "确认", ts=6, parent="c", trace="104")
    assert not data(rt)["pending_confirmations"] and data(rt)["changes"][0]["kind"] == "responded"
    rt.mark_recalled("yes")
    assert data(rt)["pending_confirmations"]
    rt.mark_recalled("c")
    assert not data(rt)["pending_confirmations"]


def test_side_effect_free_read_no_retrieval_and_detached_return(monkeypatch):
    rt = room()
    trigger = incoming(rt)
    rt.remember_hover(trigger, now=1)
    rt.natural_rhythm_state = {"pending_items": [{"msg_id": "u", "status": "pending", "author_id": "alice"}]}
    view = rt.working_memory(now=3)
    state = deepcopy(rt.natural_rhythm_state)
    before = (rt._memory._revision, rt._memory._inputs, rt.revision, rt.epoch, rt.last_activity,
              tuple(rt.dag.nodes), deepcopy(trigger.metadata), tuple(rt.pending_hovers))

    def forbidden(*a, **kw):
        pytest.fail("panel performed a mutating read, retrieval or analysis")

    monkeypatch.setattr(member_boundary, "peek", forbidden)
    monkeypatch.setattr(working_memory, "analyze_text", forbidden)
    monkeypatch.setattr(working_memory.WorkingMemory, "read", forbidden)
    monkeypatch.setattr(working_memory.WorkingMemory, "_bind", forbidden)
    original = data(rt)
    assert original["pending_items"] and not data(rt, "101")["pending_items"]
    copy = data(rt)
    copy["sources"].clear()
    copy["goal"]["summary"] = "污染"
    assert original == data(rt)
    assert rt.natural_rhythm_state == state and rt._memory._revision == view.version
    assert before == (rt._memory._revision, rt._memory._inputs, rt.revision, rt.epoch, rt.last_activity,
                      tuple(rt.dag.nodes), trigger.metadata, tuple(rt.pending_hovers))
    assert not rt.tool_executions and not rt.model_queue and not rt.followup_queue
    rt.natural_rhythm_state["delivery_ledger"] = {"u": "uncertain"}
    after = data(rt, now=125)
    assert not after["pending_items"] and after["state_id"] != original["state_id"]
    assert rt.pending_hover is trigger and rt._memory._revision == view.version


def test_redaction_size_time_and_non_leaking_failures():
    rt = room()
    token = "SECRET-PAYLOAD"
    first = incoming(rt, "id" + token, text="请帮我核对配置 token=" + token + " <think>心声</think>",
                     uid="name" + token, topic="topic" + token, wall_timestamp=float("nan"),
                     system_prompt="不可打印", reasoning=token)
    deliver(rt, first, "我承诺明天整理并发送机密报表。", mid="bot" + token)
    for trace in (None, "101"):
        result = data(rt, trace)
        assert result["goal"]["summary"] == "明确目标" and result["sources"][0]["wall_timestamp"] is None
        encoded = json.dumps(result, ensure_ascii=False, allow_nan=False)
        for secret in (token, "心声", "think", "机密报表", "不可打印", "核对配置", rt.umo, first.text):
            assert secret not in encoded
    unavailable(rt, now=float("inf"), reason="clock_unavailable")

    def broken():
        raise RuntimeError(token)

    core = core_for(rt)
    core.expression_host.time_service.time = broken
    assert snapshot(core, umo=rt.umo) == {"available": False, "reason": "memory_unavailable", "data": {}}


def test_bounded_storage_changes_and_source_closure():
    rt = room()
    for i in range(75):
        incoming(rt, str(i), "如何设置版本？", ts=i, uid=str(i), trace=str(i))
    for i in range(10):
        incoming(rt, f"goal{i}", "请帮我整理文件", ts=100 + i, trace=str(100 + i))
        incoming(rt, f"question{i}", "怎么设置？", ts=100 + i, trace=str(200 + i))
    result = data(rt, now=120)
    unavailable(rt, "0", now=120)
    assert len(rt._memory._entries) == working_memory.MAX_SOURCES
    assert len(result["participants"]) == working_memory.MAX_PARTICIPANTS
    assert len(result["open_questions"]) == working_memory.MAX_ITEMS
    assert len(result["changes"]) == 12
    refs = {s["ref"] for s in result["sources"]}
    assert len(refs) == len(result["sources"]) < working_memory.MAX_SOURCES
    assert set(result["participants"]) <= refs
    for event in result["changes"]:
        assert event["source_ref"] in refs and (event["target_ref"] is None or event["target_ref"] in refs)


@pytest.mark.asyncio
async def test_group_ingress_receipt_and_member_stop_on_mock_transport():
    plugin = _plugin({"base_thinking_delay": 0.0, "daily_rhythm_enabled": False})
    try:
        event = attach(NativeEvent("小助手，怎么配置文件？", sender_id="alice", group_id="memory",
                                   message_id="trigger", is_at_or_wake_command=True), "1234")
        await plugin.on_group_message(event)
        rt = plugin._sessions[event.unified_msg_origin]
        plugin.pacer.shape_and_fragment = lambda *a, **kw: [PROMISE]
        event.set_result(build_plain_chain(PROMISE))
        await plugin.on_decorating_result(event)
        core = plugin.sovereign or core_for(rt, now=plugin.time_service.time())
        assert not data(rt, "1234", core=core)["commitments"]
        await event.send(event.get_result())
        await plugin.after_message_sent(event)
        assert data(rt, "1234", core=core)["commitments"]
        assert len(event.replies_sent) == 1 and not plugin.context.llm_prompts
        await plugin.cmd_stop_reply(_stop_event(event, "alice"))
        assert not snapshot(core, umo=rt.umo, trace="1234")["available"]
    finally:
        await plugin.terminate()


@pytest.mark.asyncio
async def test_private_pipeline_uses_exact_event_without_extra_requests(private_plugin):  # noqa: F811
    plugin, bridge = private_plugin
    bridge.response = PROMISE
    event = attach(private_event("请帮我整理一份清单", sender="alice"), "2034")
    try:
        await plugin.on_private_message(event)
        await flush(plugin, event)
        await drain(plugin)
        rt = plugin._sessions[event.unified_msg_origin]
        core = plugin.sovereign or core_for(rt, now=plugin.time_service.time())
        assert data(rt, "2034", core=core)["commitments"] and data(rt, core=core)["goal"]
        assert len(bridge.requests) == len(event.replies_sent) == 1
        assert not rt.tool_executions and not plugin.persona_engine.decide.await_count
    finally:
        await plugin.terminate()
