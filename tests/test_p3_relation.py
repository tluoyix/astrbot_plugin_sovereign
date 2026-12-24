"""Offline Logic recipient handoff through actual routing, admission and receipts."""
from copy import deepcopy
import json
from types import SimpleNamespace as Box
from unittest.mock import Mock

import pytest

from astrbot_plugin_sovereign.core import member_boundary, peer_bot_policy, peer_routing
from astrbot_plugin_sovereign.core.arbiter import ArbitrationResult
from astrbot_plugin_sovereign.core.config import parse_runtime_config
from astrbot_plugin_sovereign.core.platform_bridge import SendResult
from astrbot_plugin_sovereign.core.rule_topic_router import RuleTopicRouter
from astrbot_plugin_sovereign.core.session_runtime import SessionRegistry
from astrbot_plugin_sovereign.core.sovereign import logic, panel_relation, reply_target
from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore
from . import test_peer_precheck as ingress

setup = ingress.setup

UMO = "mock:GroupMessage:room"
SELF, USER, OTHER = "bot_42", "user_1", "user_2"


def brief(claim="本轮发言者"):
    text = f"回谁：{claim}\n工具事实：无\n要表达：敏感资料不进记录\n语气方向：自然"
    return logic.validated_brief(Box(completion_text=text), has_result=False)


class Room:
    _trace = staticmethod(SovereignCore._trace)

    def __init__(self, *, gap=45, mode="active"):
        cfg, warnings = parse_runtime_config(dict(peer_relation_mode=mode, peer_bot_ids=["peer"]))
        assert not warnings
        self.cfg = {"mode": "takeover"}
        self.now = 20.
        self.router = RuleTopicRouter(recipient_gap=gap)
        self.rt = SessionRegistry(None).get_or_create(UMO, group_id="room", bot_id=SELF)
        self.expression_host = Box(
            _sessions={UMO: self.rt}, sovereign=self, _runtime_config=cfg, shadow_mode=False,
            bot_names=("助手",), time_service=Box(time=lambda: self.now),
            _prepared_turn_current=lambda turn: turn.runtime is self.rt, _metric=Mock(),
        )

    def incoming(self, mid="m", *, uid=USER, name="小夏", text="能帮忙吗？", ts=10.,
                 mentions=(SELF,), quote=None, author="", trace=None):
        rt = self.rt
        trace = trace or str(100 + len(rt.dag.nodes))
        extras = {"sovereign_trace": trace}
        event = Box(unified_msg_origin=UMO, get_group_id=lambda: "room", get_sender_id=lambda: uid,
                    get_self_id=lambda: SELF, get_sender_name=lambda: name,
                    message_obj=Box(message_id=mid), get_extra=extras.get, set_extra=extras.__setitem__,
                    _sovereign_epoch=rt.epoch, _sovereign_user_revision=rt.user_revisions.get(uid, 0),
                    _sovereign_blocks_native=True, extras=extras)
        node = rt.dag.add_message(
            mid, uid, text, ts, reply_to_id=quote, mentioned_users=list(mentions),
            metadata=dict(sender_name=name, actual_mentions=list(mentions), platform_message_id=True,
                          is_wake=SELF in mentions or author == SELF, quoted_author_id=author,
                          message_count=1, has_media=False, has_poke=False))
        self.router.route(rt, node, bot_names=("助手",))
        assert rt.observe_working_message(node, now=self.now, event=event)
        return node, event

    def delivered(self, trigger, *, ts=5., mid="sent", delivered=True):
        rt = self.rt
        node = rt.dag.add_message(mid, SELF, "好呀", ts, trigger.msg_id, metadata=dict(
            platform_message_id=True, dialogue_delivered=True, trigger_user_id=trigger.user_id))
        if delivered:
            rt.remember_sent(mid)
            assert rt.record_working_delivery(node, trigger, SendResult(True, mid), now=self.now)
        return node


@pytest.fixture
def room():
    return Room()


def read(room, event, claim="本轮发言者", status="confirmed"):
    idea = brief(claim)
    assert idea
    record = reply_target.resolve(room, event, UMO, idea)
    assert record["status"] == status, record
    assert json.loads(json.dumps(record, allow_nan=False)) == record
    if status == "confirmed":
        assert record["target_uid"] == USER and record["message_id"] == event.message_obj.message_id
        assert record["epoch"] == room.rt.epoch and len(record["stamp"]) == 32
        assert reply_target.is_current(room, event, UMO, idea, record)
    else:
        assert not any(record[k] for k in ("target_uid", "message_id", "stamp", "support_ids"))
        assert not reply_target.is_current(room, event, UMO, idea, record)
    return record


def test_real_route_logic_and_recheck_are_detached_and_side_effect_free(room, monkeypatch):
    node, event = room.incoming(text="私人消息原文")
    rt = room.rt
    assert node.metadata["routing"]["topic_ambiguous"]
    forbidden = Mock(side_effect=AssertionError("unexpected re-evaluation"))
    monkeypatch.setattr(peer_bot_policy, "_sample", forbidden)
    monkeypatch.setattr(peer_routing, "_estimate", forbidden)
    monkeypatch.setattr(room.router, "route", forbidden)
    monkeypatch.setattr(rt.dag, "get_recent_nodes", forbidden)
    for attr in ("set_extra", "send", "reply"):
        setattr(event, attr, forbidden)
    before = deepcopy((node.metadata, event.extras, rt.peer_bot_rounds, rt._memory._revision))
    record = read(room, event, "小夏")
    assert (record["source"], record["evidence"], record["reason"]) == ("routing", "explicit_mention", "sender_name")
    assert not record["support_ids"]
    for secret in ("小夏", "敏感", "私人消息原文", "本轮发言者", "语气方向", "@"):
        assert secret not in json.dumps(record, ensure_ascii=False)
    assert not reply_target.is_current(room, event, UMO, brief("对方"), record)
    record["support_ids"].append("forged")
    assert not reply_target.is_current(room, event, UMO, brief("小夏"), record)
    assert read(room, event)["support_ids"] == []
    assert before == (node.metadata, event.extras, rt.peer_bot_rounds, rt._memory._revision)
    assert not hasattr(rt, "_panel_relation")
    forbidden.assert_not_called()
    room.expression_host._metric.assert_not_called()


@pytest.mark.parametrize("claim", ["小冬", OTHER, "UID:missing", SELF, "助手", "全群"])
def test_logic_contradiction_never_retargets(room, claim):
    room.incoming("other", uid=OTHER, name="小冬", ts=1.)
    _, event = room.incoming()
    read(room, event, claim, "conflict")


def test_duplicate_name_abstains_but_verified_sender_identity_still_works(room):
    room.incoming("other", uid=OTHER, ts=1.)
    _, event = room.incoming()
    assert read(room, event, "小夏", "unknown")["reason"] == "ambiguous_name"
    for claim in ("对方", "UID：user_1", USER):
        read(room, event, claim)
    for claim in ("夏", "小夏和小冬", "不认识的昵称", "群友", "未知", "a" * 145):
        read(room, event, claim, "unknown")


@pytest.mark.parametrize("mentions", [(), (OTHER,), ("peer",), ("all",), (SELF, OTHER)])
def test_absent_or_foreign_addressee_does_not_establish_an_outgoing_target(room, mentions):
    _, event = room.incoming(mentions=mentions)
    read(room, event, USER, "unknown")


@pytest.mark.parametrize("change", [
    {"addressee_ambiguous": True}, {"addressee_confidence": float("nan")}, {"addressee_confidence": .7},
    {"bot_is_addressee": False}, {"semantic_recipient_decision": True}, {"evidence": ["inferred_reply"]},
    {"evidence": ["explicit_mention", "recipient_stopped"]}, {"addressee_ids": [SELF, OTHER]},
])
def test_weak_or_superseded_routing_fails_closed(room, change):
    node, event = room.incoming()
    node.metadata["routing"].update(change)
    read(room, event, status="unknown")


def test_quote_is_provenance_and_never_a_recipient_lookup(room):
    room.incoming("q", uid=OTHER, name="小冬", ts=1.)
    _, event = room.incoming(quote="q", author=OTHER)
    assert read(room, event)["support_ids"] == ["q"]
    read(room, event, "小冬", "conflict")
    room.rt.mark_recalled("q")
    read(room, event, status="unknown")


@pytest.mark.parametrize("fault", ["missing", "unsent", "author", "edge", "recall", "metadata", "trigger", "none"])
def test_real_reply_requires_a_live_receipt_and_quote_chain(room, fault):
    trigger, _ = room.incoming("u", ts=1.)
    if fault != "missing":
        room.delivered(trigger, delivered=fault != "unsent")
    node, event = room.incoming(mentions=(), quote="sent", author=SELF)
    if fault == "author":
        node.metadata["quoted_author_id"] = OTHER
    elif fault == "edge":
        node.edge_kinds["sent"] = "inferred_reply"
    elif fault == "recall":
        room.rt.mark_recalled("sent")
    elif fault == "metadata":
        room.rt.dag.get_node("sent").metadata["recalled"] = True
    elif fault == "trigger":
        room.rt.mark_recalled("u")
    elif fault == "none":
        record = read(room, event)
        assert record["support_ids"] == ["sent", "u"] and record["evidence"] == "explicit_reply"
        return
    read(room, event, status="unknown")


def test_continuation_requires_original_anchor_and_never_uses_future_names(room):
    room.incoming("start", ts=1.)
    _, event = room.incoming(mentions=(), text="然后呢？")
    room.incoming("later", uid=OTHER, ts=10.)
    record = read(room, event, "小夏")
    assert record["evidence"] == "rule_recipient_continuation" and record["support_ids"] == ["start"]
    room.rt.mark_recalled("start")
    assert not reply_target.is_current(room, event, UMO, brief("小夏"), record)
    read(room, event, status="unknown")


@pytest.mark.asyncio
@pytest.mark.parametrize("answered", [False, True])
@pytest.mark.parametrize("mode", ["active", "shadow"])
async def test_existing_real_gate_followups_are_read_once_without_replaying_inference(answered, mode, monkeypatch):
    room = Room(gap=2, mode=mode)
    rt, host = room.rt, room.expression_host
    trigger, _ = room.incoming("a", ts=1.)
    if answered:
        room.delivered(trigger)
    node, event = room.incoming(mentions=(), text="那你怎么看？")
    turn = Box(runtime=rt, node=node, turn_nodes=(node,), result=Box(last_event=event),
               explicit_platform=False, poke_context=None, parsed_events=())
    original = deepcopy(node.metadata["routing"])
    assert original["addressee_ids"] == []
    opinion = await peer_routing.evaluate(host, turn)
    reason = "reply_followup" if answered else "pending_followup"
    assert opinion and opinion.result["reason"] == reason
    with peer_routing.for_gate(host, turn, opinion):
        pass
    trace = room._trace(event)
    before = panel_relation.snapshot(room, umo=UMO, trace=trace)
    assert before["available"]
    forbidden = Mock(side_effect=AssertionError("no new inference or policy draw"))
    monkeypatch.setattr(peer_routing, "_estimate", forbidden)
    monkeypatch.setattr(peer_bot_policy, "_sample", forbidden)
    host._metric.reset_mock()
    if mode == "active":
        record = read(room, event)
        assert (record["source"], record["evidence"]) == ("relation", reason)
        assert record["support_ids"] == (["sent", "a"] if answered else ["a"])
        read(room, event, "全群", "conflict")
        host.shadow_mode = True
        assert not reply_target.is_current(room, event, UMO, brief(), record)
        host.shadow_mode = False
    else:
        read(room, event, status="unknown")
    assert panel_relation.snapshot(room, umo=UMO, trace=trace) == before
    assert node.metadata["routing"] == original
    rt.mark_recalled("sent" if answered else "a")
    read(room, event, status="unknown")
    forbidden.assert_not_called()
    host._metric.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["active", "shadow"])
async def test_active_gate_override_prevents_using_restored_route_but_shadow_cannot_change_it(mode):
    room = Room(mode=mode)
    room.incoming("start", ts=1.)
    node, event = room.incoming(mentions=(), text="大家明天有空吗？")
    host = room.expression_host
    turn = Box(runtime=room.rt, node=node, turn_nodes=(node,), result=Box(last_event=event),
               explicit_platform=False, poke_context=None, parsed_events=())
    original = node.metadata["routing"]
    assert original["addressee_ids"] == [SELF]
    opinion = await peer_routing.evaluate(host, turn)
    assert opinion.result["kind"] == "group"
    with peer_routing.for_gate(host, turn, opinion):
        assert node.metadata["routing"]["bot_is_addressee"] is (mode == "shadow")
    assert node.metadata["routing"] is original
    read(room, event, status="unknown" if mode == "active" else "confirmed")


def test_unadmitted_and_reset_dag_rows_cannot_supply_an_identity(room):
    node, event = room.incoming()
    room.rt.invalidate()
    event._sovereign_epoch = room.rt.epoch
    assert room.rt.dag.get_node("m") is node
    read(room, event, status="unknown")
    _, later = room.incoming("n", mentions=(), text="你还在吗？", ts=11)
    read(room, later, status="unknown")


def test_peer_bot_and_self_cannot_become_the_outgoing_target(room):
    _, event = room.incoming(uid="peer")
    read(room, event, status="unknown")
    event.get_sender_id = lambda: SELF
    read(room, event, status="unknown")


def test_no_uid_from_text_only_or_combined_wake_flag(room):
    node, event = room.incoming(mentions=(), text="说的是助手")
    node.metadata["is_wake"] = True
    room.router.route(room.rt, node, bot_names=("助手",))
    read(room, event, status="unknown")


@pytest.mark.parametrize("fault", [
    "recalled", "withdrawn", "epoch", "missing_epoch", "user", "stop", "origin", "group", "dag", "owner",
    "bot", "peer", "loopback", "hidden", "expired", "replaced", "wrong_sender", "platform", "wrong_mid",
    "trace", "silenced", "boundary", "fragments", "scope", "edited",
])
def test_recheck_refuses_stale_or_foreign_evidence(room, fault, monkeypatch):
    rt = room.rt
    node, event = room.incoming()
    record = read(room, event)
    if fault == "recalled":
        rt.mark_recalled("m")
        for i in range(513):
            rt.mark_recalled(f"later{i}")
    elif fault == "withdrawn":
        node.metadata["recalled"] = True
    elif fault == "epoch":
        rt.invalidate()
    elif fault == "missing_epoch":
        del event._sovereign_epoch
    elif fault == "user":
        rt.user_revisions[USER] = 1
    elif fault == "stop":
        rt.topic_stop_revisions[USER] = 1
    elif fault == "origin":
        event.unified_msg_origin = "another:GroupMessage:room"
    elif fault == "group":
        event.get_group_id = lambda: "side"
    elif fault == "dag":
        rt.dag.session_id = "mock:GroupMessage:side"
    elif fault == "owner":
        room.expression_host.sovereign = Room()
    elif fault == "bot":
        event.get_self_id = lambda: "bot_2"
    elif fault == "peer":
        object.__setattr__(room.expression_host._runtime_config, "peer_bot_ids", (USER,))
    elif fault == "loopback":
        rt.remember_sent("m")
    elif fault == "hidden":
        node.metadata["hidden"] = True
    elif fault == "expired":
        room.now += 901
    elif fault == "replaced":
        rt.dag.nodes["m"] = deepcopy(node)
    elif fault == "wrong_sender":
        event.get_sender_id = lambda: OTHER
    elif fault == "platform":
        node.metadata["platform_message_id"] = False
    elif fault == "wrong_mid":
        event.message_id = "other"
    elif fault == "trace":
        event.extras["sovereign_trace"] = "other"
    elif fault == "silenced":
        event._sovereign_boundary_silence = True
    elif fault == "boundary":
        monkeypatch.setattr(member_boundary, "dispatch_targets_current", lambda *_: False)
    elif fault == "fragments":
        node.metadata["message_count"] = 2
    elif fault == "scope":
        rt.scope_kind = "private"
    elif fault == "edited":
        node.text = "changed"
    assert not reply_target.is_current(room, event, UMO, brief(), record)
    read(room, event, status="unknown")


def test_same_ids_recreated_session_and_event_cannot_validate_old_record(room):
    _, event = room.incoming()
    record = read(room, event)
    replacement = Room()
    replacement.incoming()
    room.expression_host._sessions[UMO] = replacement.rt
    assert not reply_target.is_current(room, event, UMO, brief(), record)
    assert not reply_target.is_current(room, deepcopy(event), UMO, brief(), record)
    assert reply_target.resolve(room, event, "other:GroupMessage:room", brief())["status"] == "unknown"


def test_invalid_inputs_never_leak_or_raise(room):
    _, event = room.incoming()
    for idea in (None, {}, "", "回谁：小夏", brief() + "\n回谁：小夏", "x" * 1601):
        assert reply_target.resolve(room, event, UMO, idea)["status"] == "unknown"
    event.get_sender_id = Mock(side_effect=RuntimeError("private-error"))
    outcome = reply_target.resolve(room, event, UMO, brief())
    assert outcome["status"] == "unknown" and "private-error" not in str(outcome)
    assert reply_target.resolve(room, None, UMO, brief())["status"] == "unknown"


def test_bounded_quote_chain_and_causal_order(room):
    prev = None
    for i in range(9):
        node, event = room.incoming(f"m{i}", ts=i, quote=prev, author=USER if prev else "")
        prev = node.msg_id
        if i == 7:
            assert len(read(room, event)["support_ids"]) == 7
    read(room, event, status="unknown")
    _, event = room.incoming("before", quote="after", author=USER)
    room.incoming("after", ts=10.)
    read(room, event, status="unknown")


@pytest.mark.asyncio
async def test_handoff_at_actual_merged_turn_entry(setup, monkeypatch):
    """Run real ingress through the gate. Stop at the Logic preparation boundary."""
    host, rt, model = setup
    core = host.sovereign
    event = ingress.event("帮忙看看？", ingress.SELF, mid="turn")
    event.get_sender_name = lambda: "小夏"
    observed = []

    async def no_provider(item):
        item.set_extra("sovereign_trace", "12345")
        yield None

    async def capture(item, umo, now, *, reads):
        assert item is event and item._sovereign_blocks_native
        observed.append(reply_target.resolve(core, item, umo, brief("小夏")))

    monkeypatch.setattr(core, "adjudicate", no_provider)
    monkeypatch.setattr(host.arbiter, "evaluate", Mock(return_value=ArbitrationResult(True, .92, .6, "ok")))
    core.prepare_for_turn.side_effect = capture
    draw = Mock(side_effect=AssertionError("unexpected draw"))
    monkeypatch.setattr(peer_bot_policy, "_sample", draw)
    try:
        await host.on_group_message(event)
        assert len(observed) == 1 and observed[0]["status"] == "confirmed", observed
        assert observed[0]["target_uid"] == ingress.ACTOR
        assert reply_target.is_current(core, event, ingress.UMO, brief("小夏"), observed[0])
        rt.mark_recalled("turn")
        assert not reply_target.is_current(core, event, ingress.UMO, brief("小夏"), observed[0])
        assert not event.replies_sent and not model.calls
        draw.assert_not_called()
    finally:
        await host.terminate()
