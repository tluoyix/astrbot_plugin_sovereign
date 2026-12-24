"""Trace-scoped projections of synthetic turns. No model, service or platform calls."""
import json
from copy import deepcopy
from types import SimpleNamespace as Box
from unittest.mock import Mock

import pytest

from astrbot_plugin_sovereign.core import member_boundary, peer_bot_policy, peer_precheck, peer_routing
from astrbot_plugin_sovereign.core.arbiter import ArbitrationResult
from astrbot_plugin_sovereign.core.platform_bridge import parse_group_event
from astrbot_plugin_sovereign.core.runtime_persistence import export_runtime_state
from astrbot_plugin_sovereign.core.sovereign.panel_relation import snapshot
from astrbot_plugin_sovereign.core.time_service import VirtualClock
from . import test_peer_precheck as fixtures
from .test_peer_bot_policy import exchanges
from .test_peer_precheck import ACTOR, OTHER, SELF, SIDE, UMO, event, mode
from .test_peer_routing import replay


setup = fixtures.setup


def _data(core, trace=None, umo=UMO):
    result = snapshot(core, umo=umo, trace=trace)
    assert result["available"] and result["reason"] is None, result
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    return result["data"]


def _missing(core, trace=None, umo=UMO):
    result = snapshot(core, umo=umo, trace=trace)
    assert result == {"available": False, "reason": result["reason"], "data": {}}
    assert result["reason"]
    return result["reason"]


def _trace(item, trace):
    item.set_extra("sovereign_trace", trace)
    return item


def _check(host, rt, item, trace, answer=None):
    with peer_precheck.observe(host, rt, item, parse_group_event(item)):
        _trace(item, trace)
        probe = peer_precheck.current(host.sovereign, item)
        assert probe is not None
        if answer == "skip":
            assert probe.filter_enabled
            probe.skipped = True
        elif answer:
            peer_precheck.dispatched(host.sovereign, rt.umo)
            probe.compare(Box(action=answer, reason_code="test", secret="hidden"))
    return probe


@pytest.mark.asyncio
@pytest.mark.parametrize("policy,applied", [("active", True), ("shadow", False)])
async def test_validated_gate_freezes_previous_view_candidates_and_effect(setup, policy, applied):
    host, _, _ = setup
    original_host, turn = replay(policy)
    rt = turn.runtime
    rt.umo = rt.session_key = UMO
    rt.group_id = "group_100"
    original_host.sovereign = core = host.sovereign
    core.expression_host = original_host
    original_host._sessions = {UMO: rt}
    turn.result.last_event = _trace(event("敏感原文", sender="D", mid="d"), "one")
    routing = turn.node.metadata["routing"]
    routing.update(prompt="secret", reasoning="private")
    routing["evidence"].append("not_a_public_code")
    before = deepcopy(routing)
    try:
        opinion = await peer_routing.evaluate(original_host, turn)
        opinion.result["candidates"][0]["text"] = "sensitive candidate"
        with peer_routing.for_gate(original_host, turn, opinion):
            assert turn.node.metadata["routing"]["addressee_ids"] == (["A"] if applied else ["bot"])
        assert routing == before
        data = _data(core, "one")
        assert "round_limits" not in data
        rel = data["turns"][0]["relation"]
        assert rel["mode"] == policy and rel["applied"] is rel["hint_published"] is applied
        assert rel["previous"]["ids"] == ["bot"] and rel["different"]
        assert rel["estimate"]["ids"] == ["A"] and rel["estimate"]["support_ids"] == ["a"]
        assert rel["estimate"]["candidates"][0]["user_id"] == "A"
        assert rel["estimate"]["reason"] == "question_answer"
        assert data["stats"]["relation"]["compared"] == data["stats"]["relation"]["different"] == 1
        assert data["stats"]["relation"]["agreement_rate"] == 0
        assert ("D", "A", "gate" if applied else "shadow") in [
            (e["source"], e["target"], e["mode"]) for e in data["edges"]]
        for text in ("敏感原文", "两千六", "private", "secret", "sensitive candidate", "not_a_public_code"):
            assert text not in json.dumps(data, ensure_ascii=False)
        rel["estimate"]["candidates"].clear()
        routing["addressee_ids"].clear()
        opinion.result["ids"].clear()
        again = _data(core, "one")["turns"][0]["relation"]
        assert again["estimate"]["candidates"] and again["estimate"]["ids"] == ["A"]
        assert again["previous"]["ids"] == ["bot"]
        rt.mark_recalled("a")
        _missing(core, "one")
    finally:
        core.expression_host = host
        await host.terminate()


@pytest.mark.asyncio
async def test_observation_group_keeps_quote_direction_and_repeated_followups_local(setup, monkeypatch):
    host, _, model = setup
    core = host.sovereign
    mode(host, "active")
    forbidden = Mock(side_effect=AssertionError("observation must stay local"))
    monkeypatch.setattr(core, "adjudicate", forbidden)
    monkeypatch.setattr(peer_bot_policy, "_sample", forbidden)
    try:
        for item in [event("你怎么看？", SELF, mid="a", group="side"),
                     event("睡着了？", mid="b", group="side"),
                     event("你还在吗？", mid="c", group="side"),
                     event("你还在吗？", mid="c", group="side"),
                     event("看一下", OTHER, mid="d", quote="source", group="side")]:
            await host.on_group_message(item)
            assert not item.replies_sent
        data = _data(core, umo=SIDE)
        assert len(data["turns"]) == data["stats"]["relation"]["local_only"] == 4
        assert data["stats"]["relation"]["pending_followup"] == 2
        assert data["stats"]["relation"]["applied"] == data["stats"]["precheck"]["calls"] == 0
        assert {r["trace"] for r in data["turns"]} == {None}
        assert data["turns"][1]["relation"]["estimate"]["support_ids"] == ["a"]
        edges = {(e["kind"], e["source"], e["target"]) for e in data["edges"] if e["message_id"] == "d"}
        assert ("quote", ACTOR, "source") in edges and ("estimate", ACTOR, OTHER) in edges
        assert ("estimate", ACTOR, "source") not in edges
        _missing(core, "d", SIDE)
        _missing(core)
        rt = host._sessions[SIDE]
        rt.mark_recalled("a")
        assert [row["message_id"] for row in _data(core, umo=SIDE)["turns"]] == ["d"]
        rt.mark_recalled("quoted")
        _missing(core, umo=SIDE)
        assert not model.calls
        forbidden.assert_not_called()
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_precheck_counts_only_real_attempt_signals_and_separates_actual_filter(setup, monkeypatch):
    host, rt, model = setup
    core = host.sovereign
    mode(host, "shadow")
    try:
        for index, outcome in enumerate(["ignore", "reply", "other", None]):
            _check(host, rt, event("把资料发我", OTHER, mid=f"m{index}"), f"t{index}", outcome)
        _check(host, rt, event("大家来吗？", mid="public"), "p", "ignore")
        mode(host, "active")
        _check(host, rt, event("发一份给我", OTHER, mid="s"), "skipped", "skip")
        monkeypatch.setattr(peer_routing, "_estimate", Mock(side_effect=AssertionError))
        monkeypatch.setattr(core, "adjudicate", Mock(side_effect=AssertionError))
        frozen = deepcopy(host._metrics)
        totals = _data(core)["stats"]["precheck"]
        assert totals == dict(observed=6, candidate=5, calls=4, would_save=3, potential_rate=.75,
                              skipped=1, agree=1, conflict=1, unresolved=1, agreement_rate=.5)
        conflict = _data(core, "t1")
        assert conflict["stats"]["precheck"]["conflict"] == 1
        assert conflict["stats"]["precheck"]["skipped"] == 0
        assert conflict["turns"][0]["precheck"]["mode"] == "shadow"
        skipped = _data(core, "skipped")
        assert skipped["stats"]["precheck"]["potential_rate"] is None
        assert skipped["stats"]["precheck"]["agreement_rate"] is None
        assert skipped["edges"][0]["mode"] == "skip"
        assert host._metrics == frozen and not model.calls
        core.adjudicate.assert_not_called()
        peer_routing._estimate.assert_not_called()
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_reply_followup_after_delivered_bot_reply_and_recall(setup):
    host, rt, _ = setup
    try:
        rt.dag.add_message("reply", SELF, "我在", host.time_service.time() - 3,
                           metadata={"dialogue_delivered": True, "trigger_user_id": ACTOR})
        _check(host, rt, event("那你怎么看？"), "trace1")
        preview = _data(host.sovereign, "trace1")["turns"][0]["precheck"]["preview"]
        assert preview["reason"] == "reply_followup" and preview["support_ids"] == ["reply"]
        rt.mark_recalled("reply")
        for i in range(513):
            rt.mark_recalled(f"later{i}")
        _missing(host.sovereign, "trace1")
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("sender,text,mentions,scene,factor,target", [
    (ACTOR, "你怎么看？", ("peer",), "human_asks", .75, "peer"),
    ("peer", "晚上八点", (ACTOR,), "answers_human", .70, ACTOR),
    ("peer", "什么时候来？", (ACTOR,), "asks_human", .80, ACTOR),
    ("peer", "大家来吗？", (), "broadcast", .80, "all"),
    ("peer", "收到", ("other",), "pair", .50, "other"),
    ("peer", "助手，你好", (), "direct", .90, SELF),
])
async def test_one_actual_draw_all_scenes_and_trace_frozen_roles(
        setup, monkeypatch, sender, text, mentions, scene, factor, target):
    host, rt, _ = setup
    cfg = host._runtime_config
    object.__setattr__(cfg, "peer_bot_ids", frozenset({"peer", "other"}))
    draw = Mock(return_value=factor)
    monkeypatch.setattr(peer_bot_policy, "_sample", draw)
    item = _trace(event(text, *mentions, sender=sender), "w")
    node = rt.dag.add_message("m", sender, text, 100., mentioned_users=list(mentions),
                              metadata={"actual_mentions": list(mentions), "platform_message_id": True})
    try:
        assert peer_bot_policy.withhold(host, rt, [node], [item])
        object.__setattr__(cfg, "peer_bot_ids", frozenset())
        object.__setattr__(cfg, "peer_bot_" + scene, .01)
        for _ in range(3):
            data = _data(host.sovereign, "w")
            value = data["turns"][0]["weight"]
            assert (value["scene"], value["factor"], value["scene_factor"]) == (scene, factor, factor)
            assert value["sample_rejected"] and value["blocked"]
            assert data["stats"]["bot"]["weight_blocked"] == 1
            assert dict((n["id"], n["role"]) for n in data["nodes"])["peer"] == "peer_bot"
            assert [(e["source"], e["target"], e["mode"]) for e in data["edges"]] == [(sender, target, "blocked")]
        draw.assert_called_once()
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("depth,chain", [(1, .95), (2, .8), (3, .65), (4, .5)])
async def test_chain_min_and_sample_rejection_is_distinct_from_final_block(setup, monkeypatch, depth, chain):
    host, rt, _ = setup
    for row in exchanges(depth - 1):
        rt.dag.add_message(row.msg_id, SELF if row.user_id == "self" else row.user_id,
                           row.text, row.timestamp, row.reply_to_id, metadata=row.metadata)
    draw = Mock(return_value=.99 if depth == 4 else .01)
    monkeypatch.setattr(peer_bot_policy, "_sample", draw)
    monkeypatch.setattr(member_boundary, "dispatch_targets_current", lambda *_: False)
    node = rt.dag.add_message("m", "peer", "你好", 100.,
                              metadata={"actual_mentions": [SELF], "platform_message_id": True})
    try:
        assert not peer_bot_policy.withhold(host, rt, [node], [_trace(event("你好", SELF, sender="peer"), "w")])
        value = _data(host.sovereign, "w")["turns"][0]["weight"]
        assert (value["depth"], value["chain_factor"], value["factor"]) == (depth, chain, min(.9, chain))
        assert value["sample_rejected"] == (depth == 4) and not value["blocked"]
        draw.assert_called_once()
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_hard_limit_before_trace_and_immutable_delivery_history(setup, monkeypatch):
    host, rt, _ = setup
    core = host.sovereign
    host.time_service = clock = VirtualClock(initial_time=5000)
    try:
        for n in range(3):
            item = event("你好", sender="peer", mid=f"m{n}")
            assert host._peer_reply_allowed(rt, item, touch=True)
            _trace(item, f"tr{n}")
            assert host._peer_reply_allowed(rt, item, delivered=True)
            assert host._peer_reply_allowed(rt, item, delivered=True)
        fourth = event("再问", SELF, sender="peer", mid="m3")
        await host.on_group_message(fourth)
        assert fourth.is_stopped and not fourth.replies_sent
        frozen = deepcopy(rt.peer_bot_rounds)
        monkeypatch.setattr(host, "_peer_reply_allowed", Mock(side_effect=AssertionError))
        live = _data(core)
        assert live["round_limits"] == [dict(peer_id="peer", used=3, limit=3, remaining=0, reset_in=1800.)]
        assert live["stats"]["bot"]["round_blocked"] == 1
        assert live["turns"][0]["round"]["stage"] == "ingress"
        assert live["turns"][0]["trace"] is None and len(live["turns"]) == 4
        _missing(core, "m3")
        first = _data(core, "tr0")
        assert "round_limits" not in first and first["turns"][0]["round"]["used"] == 1
        assert first["edges"][0]["source"] == SELF and first["edges"][0]["target"] == "peer"
        await clock.advance(1800)
        assert not _data(core)["round_limits"]
        assert _data(core, "tr0") == first and rt.peer_bot_rounds == frozen
        host._peer_reply_allowed.assert_not_called()
        rt.reset_conversation_state()
        _missing(core)
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_trace_session_isolation_collision_reset_and_eviction(setup):
    host, rt, _ = setup
    core = host.sovereign
    other = "another:GroupMessage:group_100"
    rt2 = host._get_or_create_runtime(other, group_id="group_100", umo=other, bot_id=SELF)
    try:
        _missing(core)
        assert not hasattr(rt, "_panel_relation")
        _check(host, rt, event("你好吗？", OTHER), "shared")
        second = event("来吗？", "other", sender="second")
        second.unified_msg_origin = other
        _check(host, rt2, second, "shared")
        assert _data(core, "shared")["turns"][0]["sender_id"] == ACTOR
        assert _data(core, "shared", other)["turns"][0]["sender_id"] == "second"
        for bad in ["", "group_100", ":GroupMessage:group_100", "mock:FriendMessage:group_100", UMO + " "]:
            _missing(core, "shared", bad)
        for bad in ["", " ", "-", "missing", 123]:
            _missing(core, bad)
        other_core = Box(expression_host=host)
        _missing(other_core, "shared")
        _check(host, rt, event("来吗？", OTHER, mid="collision"), "shared")
        assert _missing(core, "shared") == "trace_ambiguous"
        for i in range(34):
            _check(host, rt, event("来吗？", OTHER, mid=f"m{i}"), f"t{i}")
        _missing(core, "shared")
        _missing(core, "t1")
        assert len(_data(core)["turns"]) == 32
        assert "t33" not in json.dumps(export_runtime_state(host), default=str)
        rt.invalidate()
        _missing(core, "t33")
        _missing(core)
        assert _data(core, "shared", other)
        host._sessions.pop(other)
        _missing(core, "shared", other)
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["recall", "reset", "stop", "boundary", "evict", "wrong_id"])
async def test_in_flight_probe_cannot_repopulate_stale_session(setup, change):
    host, rt, _ = setup
    item = event("把资料发我", OTHER)
    try:
        with peer_precheck.observe(host, rt, item, parse_group_event(item)):
            _trace(item, "obsolete")
            if change == "recall":
                rt.mark_recalled("m")
            elif change == "reset":
                rt.reset_conversation_state()
            elif change == "stop":
                rt.topic_stop_revisions[ACTOR] = 1
            elif change == "wrong_id":
                item.message_id = "other"
            elif change == "boundary":
                item._sovereign_boundary_silence = True
            else:
                host._sessions.pop(UMO)
        _missing(host.sovereign, "obsolete")
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_integrated_precheck_gate_and_round_share_one_source(setup, monkeypatch):
    host, rt, model = setup
    core = host.sovereign
    mode(host, "shadow", "shadow")
    draw = Mock(return_value=.96)
    monkeypatch.setattr(peer_bot_policy, "_sample", draw)
    monkeypatch.setattr(host.arbiter, "evaluate", Mock(return_value=ArbitrationResult(True, .92, .6, "ok")))
    item = event("请帮我看一下", SELF, sender="peer", mid="example")
    try:
        assert host._peer_reply_allowed(rt, item, touch=True)
        _check(host, rt, item, "1001")
        item.set_extra("sovereign_exit_request", object())
        await host._flush_single_event(parse_group_event(item), item, rt, native_pipeline=True)
        data = _data(core, "1001")
        assert len(data["turns"]) == 1
        row = data["turns"][0]
        assert row["round"]["allowed"] and not row["precheck"]["called"]
        assert row["relation"]["mode"] == "shadow" and not row["relation"]["applied"]
        assert row["weight"]["blocked"] and row["weight"]["scene"] == "direct"
        assert rt.dag.get_node("example").metadata["outcome"]["suppression_reason"] == "peer_bot_weight"
        draw.assert_called_once()
        assert not model.calls and not item.replies_sent
        assert _data(core, "1001") == data
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_global_shadow_hard_check_is_not_an_actual_block(setup):
    host, rt, _ = setup
    host.shadow_mode = True
    rt.peer_bot_rounds["peer"] = dict(sources=["a", "b", "c"], last_activity=host.time_service.wall_time())
    try:
        assert not host._peer_reply_allowed(rt, event("你好", sender="peer"), touch=True)
        data = _data(host.sovereign)
        check = data["turns"][0]["round"]
        assert check["shadow"] and not check["allowed"] and not check["blocked"]
        assert not data["stats"]["bot"]["round_blocked"]
    finally:
        await host.terminate()
