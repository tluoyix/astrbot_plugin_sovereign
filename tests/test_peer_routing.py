"""Synthetic integration checks for the real DAG, rule router, decision policy and panel."""
import asyncio
from collections import Counter
from copy import deepcopy
from types import SimpleNamespace as Box

import pytest

from astrbot_plugin_sovereign.core import peer_routing as peers, peer_models
from astrbot_plugin_sovereign.core.addressivity import AddressivityRouter
from astrbot_plugin_sovereign.core.config import parse_runtime_config
from astrbot_plugin_sovereign.core.config_panel import ConfigPanel
from astrbot_plugin_sovereign.core.graph import ConversationDAG
from astrbot_plugin_sovereign.core.rule_topic_router import RuleTopicRouter
from astrbot_plugin_sovereign.core.runtime_persistence import export_runtime_state, restore_runtime_state
from astrbot_plugin_sovereign.core.session_runtime import SessionRegistry, SessionRuntime
from astrbot_plugin_sovereign.core.telemetrics import TelemetricsTracker
from astrbot_plugin_sovereign.core.sovereign.runtime import _peer_hint


def replay(mode="shadow", text="两千六，二手的", *, mention=(), second="晚上几点打游戏？", **options):
    raw = dict(peer_relation_mode=mode, **options)
    cfg, warnings = parse_runtime_config(raw)
    assert not warnings
    counts, extras = Counter(), {}
    host = Box(_runtime_config=cfg, _metrics=counts, config=raw, shadow_mode=False,
               _metric=lambda key, n=1: counts.update({key:n}),
               bot_names=("助手",), context=Box(), time_service=Box(time=lambda: 12.),
               _prepared_turn_current=lambda t: t.runtime.epoch == 0,
               _looks_like_strong_address=lambda p,rt: False,
               _coerce_config=lambda value: value)
    dag = ConversationDAG()
    runtime = SessionRuntime("group", "group", "group", "bot", dag=dag)
    router = RuleTopicRouter()
    a = dag.add_message("a", "A", "你显卡买了多少钱？", 1., mentioned_users=["D"])
    b = dag.add_message("b", "bot", second, 4., mentioned_users=["D"])
    node = dag.add_message("d", "D", text, 8., mentioned_users=list(mention))
    for item in a, b, node:
        router.route(runtime, item, bot_names=host.bot_names)
    event = Box(set_extra=extras.__setitem__, get_extra=extras.get, extras=extras)
    turn = Box(node=node, turn_nodes=(node,), runtime=runtime, explicit_platform=False,
               result=Box(last_event=event), poke_context=None, parsed_events=())
    return host, turn


def test_default_settings_and_invalid_parameters_are_passive():
    defaults, _ = parse_runtime_config({})
    assert (defaults.peer_relation_mode, defaults.peer_window, defaults.peer_cache, defaults.peer_top_k) == (
        "shadow", 12, 32, 3)
    cfg, warnings = parse_runtime_config({"peer_relation_mode":"broken","peer_cache":100000,"peer_top_k":True})
    assert warnings and cfg.peer_relation_mode == "shadow" and cfg.peer_cache == 32 and cfg.peer_top_k == 3


@pytest.mark.parametrize("mode", ["off", "shadow", "active"])
def test_real_addressivity_and_ephemeral_gate(mode):
    host, t = replay(mode)
    router = AddressivityRouter("bot", ["助手"])
    meta = t.node.metadata
    original, snapshot = meta["routing"], deepcopy(meta["routing"])
    assert original["addressee_ids"] == ["bot"]
    assert router.compute_addressivity(t.node, t.runtime.dag).score >= .7
    opinion = asyncio.run(peers.evaluate(host, t))
    with peers.for_gate(host,t,opinion):
        assert meta["routing"]["addressee_ids"] == (["A"] if mode=="active" else ["bot"])
        assert (router.compute_addressivity(t.node, t.runtime.dag).score < .2) == (mode=="active")
        if mode=="active":
            assert "peer_estimate" in meta["routing"]["evidence"]
            assert _peer_hint(t.result.last_event)
    assert meta["routing"] is original and original == snapshot
    assert host._metrics["peer_relation_error"] == 0
    assert host._metrics["peer_relation_seen"] == (mode!="off")
    assert host._metrics["peer_relation_bot_to_peer"] == (mode!="off")
    if mode != "active":
        assert not t.result.last_event.extras
    panel = ConfigPanel(host).get_config_panel(refresh=False)
    assert panel["effective"]["peer_relation_mode"] == mode
    assert panel["peer_metrics"].get("seen", 0) == (mode!="off")
    assert all(isinstance(v,int) for v in panel["peer_metrics"].values())


@pytest.mark.parametrize("name", ["助手", "星澜"])
def test_estimate_uses_configured_identity_without_changing_wake_names(name):
    host, turn = replay("shadow", text=f"{name}，你怎么看？")
    host.bot_names = []
    host.sovereign = Box(cfg={"self_name": name})
    result = peers._estimate(host, [], turn.node, turn.runtime.bot_id)
    assert result["ids"] == ["bot"] and result["reason"] == "direct_name"
    assert not host.bot_names
    host.sovereign.cfg["self_name"] = "小舟"
    assert not peers._estimate(host, [], turn.node, turn.runtime.bot_id)["ids"]
    host.bot_names = [name]
    assert peers._estimate(host, [], turn.node, turn.runtime.bot_id)["ids"] == ["bot"]
    turn.node.text = "小舟，你怎么看？"
    assert not peers._estimate(host, [], turn.node, turn.runtime.bot_id)["ids"]


def test_gate_exception_always_restores():
    host,t = replay("active")
    original = t.node.metadata["routing"]
    with pytest.raises(RuntimeError):
        with peers.for_gate(host,t,asyncio.run(peers.evaluate(host,t))):
            assert t.node.metadata["routing"] is not original
            raise RuntimeError("gate")
    assert t.node.metadata["routing"] is original


@pytest.mark.parametrize("mode",["shadow","active"])
def test_early_jev_preview_is_local_and_opt_in(mode):
    host,t = replay(mode)
    p = Box(has_poke=False, has_media=False, message_id="d", sender_id="D", text=t.node.text,
            reply_to_id=None, platform_mentions=())
    event = t.result.last_event
    peers.before_jev(host,t.runtime,event,p)
    assert bool(_peer_hint(event, "sovereign_peer_preview")) == (mode=="active")
    assert not host._metrics


@pytest.mark.parametrize("change", ["epoch","edit","stop","routing","policy"])
def test_async_changes_are_rejected(change,monkeypatch):
    host,t = replay("active")
    opinion = asyncio.run(peers.evaluate(host,t))
    assert opinion is not None
    if change=="epoch":
        t.runtime.epoch += 1
    elif change=="edit":
        t.runtime.dag.get_node("a").text = "edited"
    elif change=="stop":
        t.runtime.topic_stop_revisions["A"]=1
    elif change=="policy":
        monkeypatch.setattr(peers.member_boundary,"dispatch_targets_current",lambda *_:False)
    else:
        t.node.metadata["routing"]["addressee_ids"] = ["X"]
    assert peers.gate_view(host,t,opinion) is None
    assert host._metrics["peer_relation_stale"] == 1 and not t.result.last_event.extras


def test_filtered_rows_never_reach_models(monkeypatch):
    host,t = replay("active","这个我也不懂",peer_reranker_provider="local",peer_llm_provider="chat")
    calls=[]
    def filter_frames(_host,_event,frames,**kwargs):
        return [{**f,"text":"filtered"} for f in frames if f["author_uid"]!="A"], peers.member_boundary.BoundaryState()
    async def judge(adapter,umo,history,node,bot,estimate):
        calls.append(([r.user_id for r in history],node.text,t.runtime.state_lock.locked()))
        return None
    monkeypatch.setattr(peers.member_boundary,"filter_frames",filter_frames)
    monkeypatch.setattr(peer_models,"disambiguate",judge)
    opinion=asyncio.run(peers.evaluate(host,t))
    assert calls==[(["bot"],"filtered",False)]
    assert opinion.result["ambiguous"] and not host._metrics["peer_relation_error"]
    assert not host._metrics["peer_relation_rank_calls"]


def test_model_tie_break_is_bounded_and_not_a_wake(monkeypatch):
    host,t=replay("active",second="耳机多少钱？",peer_reranker_provider="local",peer_llm_provider="chat")
    calls=[]
    async def rank(ctx,pid,history,node,**options):
        assert pid=="local" and not t.runtime.state_lock.locked()
        calls.append("rank")
        return {"a":.98,"b":.02}
    monkeypatch.setattr(peer_models,"rank_messages",rank)
    opinion=asyncio.run(peers.evaluate(host,t))
    assert calls==["rank"] and opinion.result["ids"]==["A"]
    assert not host._metrics["peer_relation_llm_calls"]
    assert peers.gate_view(host,t,opinion)["addressee_ids"]==["A"]
    opinion.result.update(ids=["bot"],confidence=.99,reason="peer_llm")
    assert peers.gate_view(host,t,opinion) is None


@pytest.mark.parametrize("variant",["shadow","at","weak","disabled","private","stopped","combined","profile","media"])
def test_no_unnecessary_model_calls(variant):
    host,t=replay("shadow" if variant=="shadow" else "active",
                  text="哈哈哈" if variant=="weak" else "这个我也不懂",
                  mention=["A"] if variant=="at" else [],
                  rule_topic_routing_enabled=variant!="disabled",peer_llm_provider="chat",
                  discussion_judgment_mode="llm" if variant=="combined" else "rerank",
                  peer_reranker_provider="local")
    if variant=="private":
        t.runtime.scope_kind="private"
    if variant=="stopped":
        t.node.metadata["routing"]["evidence"]=["recipient_stopped"]
    if variant=="profile":
        host.is_session_shadow_mode=lambda *a,**kw:True
    if variant=="media":
        t.parsed_events=(Box(has_media=True),)
    opinion=asyncio.run(peers.evaluate(host,t))
    assert not host._metrics["peer_relation_error"]
    assert not host._metrics["peer_relation_rank_calls"] and not host._metrics["peer_relation_llm_calls"]
    assert peers.gate_view(host,t,opinion) is None


def test_supplement_does_not_inherit_a_false_direct_wake():
    host,t=replay("active","大家有谁玩这个游戏？")
    opinion=asyncio.run(peers.evaluate(host,t))
    assert opinion.result["kind"]=="group"
    view=peers.gate_view(host,t,opinion)
    assert view["addressee_ids"]==[] and not view["bot_is_addressee"]


@pytest.mark.parametrize("mode", ["shadow", "active"])
@pytest.mark.parametrize("initial", [None, False, True])
def test_broadcast_blocks_supplement_only_during_active_gate(mode, initial):
    host, turn = replay(mode, "大家有谁玩这个游戏？")
    flags = {} if initial is None else {"peer_directed": initial}
    turn.result.metadata = dict(flags)
    turn.node.metadata["routing"]["addressee_ids"] = []
    opinion = asyncio.run(peers.evaluate(host, turn))
    with pytest.raises(RuntimeError, match="exit"):
        with peers.for_gate(host, turn, opinion):
            assert turn.result.metadata.get("peer_directed") is (True if mode == "active" else initial)
            raise RuntimeError("exit")
    assert turn.result.metadata == flags


def test_pending_semantic_routing_keeps_exclusive_ownership_of_the_gate():
    host, turn = replay("active")
    opinion = asyncio.run(peers.evaluate(host, turn))
    turn.semantic_routing = ({"topic": "existing"}, {})
    assert asyncio.run(peers.evaluate(host, turn)) is None
    with peers.for_gate(host, turn, opinion):
        turn.node.metadata["routing"]["topic_id"] = "committed"
    assert turn.node.metadata["routing"]["topic_id"] == "committed"
    assert not turn.result.last_event.extras


@pytest.mark.parametrize("guard", ["takeover", "allow", "dry_run", "shadow", "off", "wake"])
def test_host_scope_and_strong_wake_never_compete_with_recipient_estimate(guard):
    host, turn = replay("active")
    host.is_runtime_scope_enabled = lambda _: guard != "takeover"
    host.sovereign = Box(_permitted=lambda _: guard != "allow",
                         cfg={"mode": guard if guard in ("off", "shadow") else "takeover",
                              "dry_run": guard == "dry_run"})
    turn.explicit_platform = guard == "wake"
    opinion = asyncio.run(peers.evaluate(host, turn))
    if guard in {"allow", "takeover"}:
        assert opinion is None
    elif guard == "wake":
        assert opinion.protected
    else:
        assert opinion.mode == "shadow"
    assert peers.gate_view(host, turn, opinion) is None
    assert not turn.result.last_event.extras
    assert not host._metrics["peer_relation_error"]


@pytest.mark.parametrize("global_mode", ["off", "shadow", "active"])
@pytest.mark.parametrize("allowed", [False, True])
def test_shadow_session_is_local_even_if_ordinary_groups_go_active(global_mode, allowed, monkeypatch):
    key = "sample:GroupMessage:1234"
    host, t = replay(global_mode, peer_shadow_sessions=[key], peer_reranker_provider="rank",
                     peer_llm_provider="llm", second="耳机多少钱？")
    host.is_runtime_scope_enabled = lambda _: True
    t.runtime.umo, t.runtime.group_id = key, "1234"
    host.sovereign = Box(_permitted=lambda _: allowed, cfg={"mode": "takeover"})
    def forbidden(*args, **kwargs):
        pytest.fail("local observation must never request a model")
    monkeypatch.setattr(peer_models, "rank_messages", forbidden)
    monkeypatch.setattr(peer_models, "disambiguate", forbidden)
    event = t.result.last_event
    peers.before_jev(host, t.runtime, event, Box(has_poke=False, has_media=False, text="然后呢？"))
    original = deepcopy(t.node.metadata)
    opinion = asyncio.run(peers.evaluate(host, t))
    enabled = global_mode != "off"
    assert (opinion.mode if opinion else "off") == ("shadow" if enabled else "off")
    with peers.for_gate(host, t, opinion):
        assert t.node.metadata == original
    assert not event.extras
    assert host._metrics["peer_relation_shadow_only_seen"] == int(enabled)
    assert host._metrics["peer_relation_shadow_only_different"] == int(enabled)
    for key in ("error", "applied", "rank_calls", "llm_calls"):
        assert not host._metrics["peer_relation_" + key]


def test_extra_session_respects_platform_exclusion_and_live_removal():
    key = "sample:GroupMessage:1234"
    host, t = replay("active", peer_shadow_sessions=[key])
    host.sovereign = Box(_permitted=lambda _: False, cfg={"mode": "takeover"})
    host.is_runtime_scope_enabled = lambda _: True
    t.runtime.group_id = "1234"
    for wrong in ("another:GroupMessage:1234", "1234", "sample:FriendMessage:1234", key+"0"):
        t.runtime.umo = wrong
        assert peers._mode(host, t.runtime) == "off"
    t.runtime.umo = key
    t.runtime.scope_kind = "private"
    assert peers._mode(host, t.runtime) == "off"
    t.runtime.scope_kind = "group"
    host.is_runtime_scope_enabled = lambda _: False
    assert peers._mode(host, t.runtime) == "off"
    host.is_runtime_scope_enabled = lambda _: True
    assert ConfigPanel(host).get_config_panel(refresh=False)["effective"]["peer_shadow_sessions"] == [key]
    opinion = asyncio.run(peers.evaluate(host, t))
    assert opinion.mode == "shadow"
    host._runtime_config = parse_runtime_config({"peer_relation_mode":"active"})[0]
    assert peers.gate_view(host, t, opinion) is None
    assert not host._metrics["peer_relation_seen"]
    assert not t.result.last_event.extras


@pytest.mark.parametrize("kind", ["pending", "delivered", "other", "withdrawn", "failed"])
def test_filtered_followup_is_only_an_observation(kind):
    host, turn = replay("shadow", text="睡着了？" if kind == "pending" else "你怎么看？")
    first, reply = turn.runtime.dag.get_node("a"), turn.runtime.dag.get_node("b")
    first.user_id = "D"
    first.text = ""
    first.metadata["actual_mentions"] = ["bot"]
    reply.mentioned_users = []
    reply.metadata.update(actual_mentions=[], trigger_user_id="D" if kind != "other" else "X",
                          dialogue_delivered=kind != "failed")
    if kind != "delivered" and kind != "other":
        if kind == "pending":
            reply.user_id, reply.text = "C", "哈哈哈"
        else:
            first.metadata["recalled"] = True
            reply.metadata["recalled"] = kind == "withdrawn"
    original = deepcopy(turn.node.metadata)
    opinion = asyncio.run(peers.evaluate(host, turn))
    assert opinion
    with peers.for_gate(host, turn, opinion):
        assert turn.node.metadata == original and not turn.result.last_event.extras
    assert (opinion.result["ids"] == ["bot"]) == (kind in ("pending", "delivered"))
    assert host._metrics["peer_relation_pending_followup"] == (kind == "pending")
    assert host._metrics["peer_relation_reply_followup"] == (kind == "delivered")
    assert not host._metrics["peer_relation_applied"]


def test_media_history_not_inferred_or_sent():
    host,t = replay("active")
    t.runtime.dag.get_node("a").metadata["has_media"] = True
    opinion = asyncio.run(peers.evaluate(host,t))
    assert not any(c["user_id"]=="A" for c in opinion.result["candidates"])
    assert "A" not in opinion.targets
    t.node.metadata["has_media"] = True
    assert asyncio.run(peers.evaluate(host,t)) is None


def test_later_messages_do_not_shift_causal_window():
    host,t = replay("active")
    for i in range(40):
        t.runtime.dag.add_message(str(i), "C", "后续问题", 8.+i)
    opinion = asyncio.run(peers.evaluate(host,t))
    assert opinion.result["ids"] == ["A"] and "C" not in opinion.targets


def test_direct_wake_does_not_get_a_competing_preview():
    host,t = replay("active")
    host._looks_like_strong_address=lambda *_: True
    event = t.result.last_event
    peers.before_jev(host,t.runtime,event,Box(has_poke=False,has_media=False,text="助手，帮我看看"))
    assert not event.extras and not host._metrics


def _snapshot_host(clock):
    timer = Box(time=lambda: clock, wall_time=lambda: 1000.)
    return Box(time_service=timer, _registry=SessionRegistry(timer),
               telemetrics=TelemetricsTracker(time_service=timer), _metrics=Counter(),
               _shadow_decisions=[], _umo_by_session={}, _last_bot_nodes={})


@pytest.mark.parametrize("variant", ["text", "has_media", "has_poke", "legacy", "recalled", "quoted_recalled"])
def test_restart_preserves_evidence_filters(variant):
    host, t = replay("active")
    source, target = _snapshot_host(12.), _snapshot_host(999.)
    source._registry.runtimes["group"] = t.runtime
    row = t.runtime.dag.get_node("a")
    row.metadata.update(turn_id="first", has_media=False, has_poke=False)
    if variant in ("has_media", "has_poke"):
        row.metadata[variant] = True
    elif variant == "legacy":
        del row.metadata["has_media"]
    elif variant == "recalled":
        t.runtime.mark_recalled("a")
    elif variant == "quoted_recalled":
        row.reply_to_id = "archived"
        row.metadata["quoted_author_id"] = "C"
        t.runtime.mark_recalled("archived")
    saved = export_runtime_state(source)
    assert not row.metadata.get("recalled") and not row.metadata.get("quoted_recalled")
    restore_runtime_state(target, saved)
    t.runtime = target._registry.get("group")
    t.node = t.runtime.dag.get_node("d")
    t.turn_nodes = (t.node,)
    opinion = asyncio.run(peers.evaluate(host, t))
    assert opinion and ("A" in opinion.targets) == (variant == "text")
    assert not host._metrics["peer_relation_error"]


@pytest.mark.parametrize("change", ["current", "source", "parent", "late"])
def test_withdrawal_or_late_insert_invalidates_inflight_opinion(change):
    host, t = replay("active")
    if change == "parent":
        t.runtime.dag.get_node("a").reply_to_id = "p"
        t.runtime.dag.get_node("a").metadata["quoted_author_id"] = "C"
    opinion = asyncio.run(peers.evaluate(host, t))
    assert opinion and "A" in opinion.targets
    if change == "current":
        t.node.metadata["recalled"] = True
    elif change == "late":
        t.runtime.dag.add_message("delayed", "Z", "多少元？", 3.)
    else:
        t.runtime.mark_recalled("p" if change == "parent" else "a")
    assert peers.gate_view(host, t, opinion) is None
    assert host._metrics["peer_relation_stale"] == 1 and not t.result.last_event.extras
    updated = asyncio.run(peers.evaluate(host, t))
    if change == "current":
        assert updated is None
    elif change == "late":
        assert "Z" in updated.targets
    else:
        assert "A" not in updated.targets


def test_preview_retry_uses_original_dag_position_and_respects_recall(monkeypatch):
    host, t = replay("active")
    event = t.result.last_event
    parsed = Box(has_poke=False, has_media=False, message_id="d", sender_id="D", text=t.node.text,
                 reply_to_id=None, platform_mentions=())
    t.runtime.dag.add_message("x", "C", "同一时刻到达的下一条", 8.)
    t.runtime.dag.add_message("y", "E", "未来消息", 9.)
    seen = []
    estimate = peers._estimate
    def capture(host, history, *args):
        seen.append([n.msg_id for n in history])
        return estimate(host, history, *args)
    monkeypatch.setattr(peers, "_estimate", capture)
    peers.before_jev(host, t.runtime, event, parsed)
    assert seen == [["a", "b"]] and event.extras
    event.extras.clear()
    t.node.metadata["recalled"] = True
    peers.before_jev(host, t.runtime, event, parsed)
    assert len(seen) == 1 and not event.extras and not host._metrics
