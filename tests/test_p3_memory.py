"""DAG-only working-memory handoff. No transport, model or long-term store."""
import json

import pytest

from astrbot_plugin_sovereign.core import working_memory
from astrbot_plugin_sovereign.core.session_runtime import PendingAssignment
from .test_panel_memory import core_for, data, incoming
from .test_plugin_lifecycle import MockEvent
from .test_working_memory import PROMISE, deliver, room, user


def test_conflicting_routing_cannot_answer_two_questions():
    rt = room()
    first = user(rt)
    deliver(rt, first, "确认版本吗？", dialogue_action="clarify")
    deliver(rt, first, "确认地址吗？", mid="addr", ts=3, dialogue_action="clarify")
    answer = user(rt, "yes", "确认", ts=4, parent="b")
    answer.metadata["routing"].update(evidence=["active_dialogue_answer"], parent_message_id="addr")
    view = rt.working_memory(now=4)
    assert [q.message_id for q in view.pending_confirmations] == ["addr"]
    assert json.loads(view.summary())["已确认"] == "确认版本吗？"
    assert view.open_questions
    rt.mark_recalled("yes")
    assert len(rt.working_memory(now=5).pending_confirmations) == 2


@pytest.mark.parametrize("reply", ["可以吗？", "还没确认", "如果改成周五就好了", "“取消”", "不确定", "改成周五吗"])
def test_routed_answer_is_not_proof_for_doubt_or_quotes(reply):
    rt = room()
    deliver(rt, user(rt), "确认日期吗？", dialogue_action="clarify")
    answer = user(rt, "a", reply, ts=3)
    answer.metadata["routing"].update(evidence=["active_dialogue_answer"], parent_message_id="b")
    assert rt.working_memory(now=3).pending_confirmations


@pytest.mark.parametrize("reply,kind", [("取消", "cancelled"), ("不用了。", "cancelled"),
                                        ("已解决", "resolved"), ("改成周五发送", "changed")])
def test_scoped_delivery_update_is_reversible_and_trace_stays_historical(reply, kind):
    rt = room()
    req = incoming(rt)
    deliver(rt, req)
    before = data(rt, "101")
    rt.user_revisions["alice"] = 1  # ordinary new turn, not a stop
    evidence = incoming(rt, "act", reply, parent="b", ts=3, trace="102")
    view = rt.working_memory(now=3)
    assert not view.commitments and PROMISE not in view.summary()
    assert req.text not in view.summary()
    assert (view.goal.text if view.goal else None) == (reply if kind == "changed" else None)
    update, = view.updates
    assert (update.kind, update.target.message_id, update.evidence.message_id) == (kind, "b", "act")
    assert not rt.resolve_working_item(view, "b", evidence, now=3)
    assert data(rt, "101") == before and not data(rt, "102")["commitments"]
    assert [e["kind"] for e in data(rt)["changes"]].count(kind) == 1
    user(rt, "again", reply, parent="b", ts=4)
    assert len(rt.working_memory(now=4).updates) == 1
    rt.mark_recalled("again")
    rt.mark_recalled("act")
    restored = rt.working_memory(now=5)
    assert restored.commitments and restored.goal and not restored.updates


def test_confirming_delivery_does_not_fulfil_it_or_close_siblings():
    rt = room()
    req = user(rt)
    deliver(rt, req)
    deliver(rt, req, "我承诺明天帮你检查文件。", mid="other", ts=3)
    ack = user(rt, "ack", "可以", parent="b", ts=4)
    view = rt.working_memory(now=4)
    assert len(view.commitments) == 2 and view.updates[0].kind == "confirmed"
    assert not rt.resolve_working_item(view, "b", ack, now=4)
    user(rt, "cancel", "取消", parent="b", ts=5)
    assert [f.message_id for f in rt.working_memory(now=5).commitments] == ["other"]
    assert not rt.model_queue and not rt.followup_queue and not rt.tool_executions


@pytest.mark.parametrize("case", ["member", "topic", "undirected", "unlinked", "ambiguous", "before"])
def test_no_accidental_transfer(case):
    rt = room()
    deliver(rt, user(rt))
    other = user(rt, "x", "取消", uid="bob" if case == "member" else "alice",
                 parent=None if case == "unlinked" else "b", ts=1 if case == "before" else 3,
                 topic="elsewhere" if case == "topic" else "t", direct=case != "undirected")
    if case == "ambiguous":
        other.metadata["routing"]["addressee_ambiguous"] = True
    user(rt, "next", "刚刚答应的事", ts=4)
    view = rt.working_memory(now=4)
    assert view.commitments and not view.updates


def test_restricted_snapshot_cannot_reclose_hidden_resolution_or_superseded_goal():
    rt = room()
    user(rt)
    first = user(rt, "one", "已经找到设置了", parent="u", ts=2)
    assert rt.resolve_working_item(rt.working_memory(now=2), "u", first, now=2)
    second = user(rt, "two", "后来找到了", parent="u", ts=3)
    subset = rt.working_memory(now=3, anchor_id="two", eligible_ids=frozenset({"u", "two"}))
    assert subset.open_questions
    assert not rt.resolve_working_item(subset, "u", second, now=3)
    rt.mark_recalled("two")
    assert not rt.working_memory(now=4).open_questions
    first.metadata["routing"].update(topic_id="other")
    user(rt, "next", "请接着说", ts=5)
    assert rt.working_memory(now=5).open_questions
    user(rt, "old", "请帮我整理清单", ts=6)
    user(rt, "new", "请帮我核对地址", ts=7)
    answer = user(rt, "done", "我办好了", ts=8, parent="old")
    masked = rt.working_memory(now=8, anchor_id="done", eligible_ids=frozenset({"old", "done"}))
    assert masked.goal.message_id == "old"
    assert not rt.resolve_working_item(masked, "old", answer, now=8)


def test_pending_topic_does_not_make_two_unrelated_topics_match():
    rt = room()
    deliver(rt, user(rt, topic="first"))
    user(rt, "x", "取消", parent="b", topic="second", ts=3)
    for mid in ("u", "x"):
        rt.routing_state.pending_assignments[mid] = PendingAssignment(mid)
    assert not rt.working_memory(now=3).commitments
    rt.routing_state.pending_assignments.clear()
    user(rt, "next", "继续", ts=4, topic="first")
    assert rt.working_memory(now=4).commitments


def test_old_snapshot_or_hover_cannot_override_current_ledger():
    rt = room()
    req = user(rt, text="请帮我核对清单")
    rt.remember_hover(req, now=1)
    row = {"msg_id": "u", "author_id": "alice", "status": "pending"}
    ledger = {"u": "uncertain"}
    rt.natural_rhythm_state = {"pending_items": [row], "delivery_ledger": ledger}
    assert not rt.working_memory(now=2).pending_items and not data(rt)["pending_items"]
    rt.clear_hovers()
    ledger.clear()
    assert not rt.working_memory(now=2).pending_items
    ledger["u"] = "pending"
    row["topic_id"] = "other"
    assert not rt.working_memory(now=2).pending_items
    row["topic_id"] = "t"
    assert rt.working_memory(now=2).pending_items
    user(rt, "cancel", "不用了", ts=3, parent="u")
    assert not rt.working_memory(now=3).pending_items
    assert ledger == {"u": "pending"} and row["status"] == "pending"


def test_logic_rejects_obsolete_event_and_reuses_features(monkeypatch):
    rt = room()
    deliver(rt, user(rt))
    user(rt, "next", "继续", ts=3)
    event = MockEvent("继续", sender_id="alice", group_id="room", message_id="next", self_id="bot")
    host = core_for(rt).expression_host
    assert PROMISE in working_memory.summary_for_event(host, event)
    user(rt, "cancel", "取消", ts=4, parent="b")
    assert not working_memory.summary_for_event(host, event)
    assert rt.working_memory(now=5, anchor_id="next").commitments  # explicit historical read
    monkeypatch.setattr(working_memory, "analyze_text", lambda *_: pytest.fail("recomputed features"))
    for n in [5, 10]:
        view = rt.working_memory(now=n)
        assert not view.commitments and not data(rt)["commitments"]
        for limit in (0, 7, 35, 240, 999):
            raw = view.summary(max_chars=limit)
            assert len(raw) <= min(limit, 480) and (not raw or json.loads(raw))


def test_live_logic_mask_cannot_revive_a_cancelled_commitment():
    rt = room()
    deliver(rt, user(rt, text="请帮我核对清单"))
    user(rt, "cancel", "取消", ts=3, parent="b")
    user(rt, "next", "继续", ts=4)
    event = MockEvent("继续", sender_id="alice", group_id="room", message_id="next", self_id="bot")
    host = core_for(rt).expression_host
    scope = frozenset({"u", "b", "next"})
    assert not rt.working_memory(now=5, eligible_ids=scope).commitments
    result = working_memory.summary_for_event(host, event, eligible_ids=scope)
    assert PROMISE not in result and "核对清单" not in result and "取消" not in result
    rt.mark_recalled("cancel")
    assert PROMISE in working_memory.summary_for_event(host, event, eligible_ids=scope)


def test_reset_reusing_ids_cannot_handoff_old_event_or_close_new_work():
    rt = room()
    host = core_for(rt).expression_host

    def turn():
        event = MockEvent("继续", sender_id="alice", group_id="room", message_id="same", self_id="bot")
        deliver(rt, user(rt))
        evidence = incoming(rt, "same", "继续", ts=3, parent="b", event=event)
        assert PROMISE in working_memory.summary_for_event(host, event)
        return event, evidence, rt.working_memory(now=3)

    past, _, previous = turn()
    rt.reset_conversation_state()
    _, current, _ = turn()
    assert not working_memory.summary_for_event(host, past)
    assert not rt.resolve_working_item(previous, "b", current, now=4)
    assert rt.working_memory(now=4).commitments


def test_topicless_private_change_needs_a_new_delivery_and_recall_removes_its_chain():
    rt = room("mock:PrivateMessage:alice", private=True)
    deliver(rt, user(rt, topic=""), "确认日期吗？", dialogue_action="clarify")
    change = user(rt, "move", "改到星期三", parent="b", ts=3, topic="", direct=False)
    view = rt.working_memory(now=3)
    assert not view.pending_confirmations and not view.commitments and not view.open_questions
    assert view.goal.message_id == "move"
    deliver(rt, change, "我承诺星期三发送清单。", mid="later", ts=4)
    assert rt.working_memory(now=4).commitments[0].trigger_id == "move"
    rt.mark_recalled("move")
    restored = rt.working_memory(now=5)
    assert restored.pending_confirmations and restored.open_questions and not restored.commitments
    assert not restored.goal and not restored.updates


def test_bot_fragment_is_never_manual_completion_evidence():
    rt = room()
    req = user(rt)
    head = deliver(rt, req)
    tail = deliver(rt, req, "完成了", mid="tail", parent=head.msg_id, ts=3)
    view = rt.working_memory(now=3)
    assert view.commitments and not rt.resolve_working_item(view, "b", tail, now=3)
    assert rt.working_memory(now=3).commitments
