"""Synthetic, platform-only evidence. No provider, host data or real groups."""
from types import SimpleNamespace as Box
from unittest.mock import Mock

import pytest

from astrbot_plugin_sovereign.core import member_boundary, peer_bot_policy as policy
from astrbot_plugin_sovereign.core.graph import ConversationDAG, ConversationNode
from astrbot_plugin_sovereign.core.session_runtime import SessionRuntime


SESSION = "offline:GroupMessage:room"
BOT, PEER, OTHER, HUMAN = "self", "peer", "other", "member"


def config(**options):
    return Box(**dict({"peer_bot_weight_enabled": True, "peer_bot_ids": (PEER, OTHER)}, **options))


def row(sender, text, *mentions, mid="m", at=100, reply=None, **meta):
    return ConversationNode(mid, sender, text, at, reply, list(mentions),
                            metadata={"actual_mentions": list(mentions), "platform_message_id": True, **meta})


def evaluate(*nodes, history=(), cfg=None, **options):
    return policy.assess(cfg or config(), SESSION, BOT, nodes, history, names=("助手",), **options)


@pytest.mark.parametrize("message,scene,factor", [
    (row(HUMAN, "你怎么看？", PEER), "human_asks", .75),
    (row(PEER, "晚上八点", HUMAN), "answers_human", .70),
    (row(PEER, "你什么时候来？", HUMAN), "asks_human", .80),
    (row(PEER, "大家帮忙看一下"), "broadcast", .80),
    (row(PEER, "公告", "all"), "broadcast", .80),
    (row(PEER, "收到", OTHER), "pair", .50),
    (row(PEER, "你好", BOT), "direct", .90),
    (row(PEER, "助手，你怎么看？"), "direct", .90),
])
def test_scenarios_and_independent_overrides(message, scene, factor):
    weight = evaluate(message)
    assert (weight.scene, weight.factor) == (scene, factor)
    override = config(**{"peer_bot_" + scene: .21})
    assert evaluate(message, cfg=override).factor == .21
    assert not evaluate(message, cfg=config(peer_bot_weight_enabled=False))
    assert not evaluate(message, cfg=config(peer_bot_ids=()))


@pytest.mark.parametrize("message", [
    row(HUMAN, "问个问题，你怎么看？", BOT),
    row(HUMAN, "你还在吗？", "second_human"),
    row(HUMAN, "你们觉得呢？", PEER, BOT),
    row(HUMAN, "助手，你怎么看？", PEER),
    row(HUMAN, "只是打个招呼", PEER),
    row(HUMAN, "我是机器人。大家好！"),
    row("peer_lookalike", "大家好，我是一个 AI"),
    row(PEER, "普通独白"),
    row(PEER, "谁知道？", HUMAN, OTHER),
    row(PEER, "你还在吗？", PEER),
    row(PEER, "几点开会？", "0"),
    row(PEER, "你在吗？", BOT, platform_message_id=False),
    row("", "几点？", PEER),
    row(PEER, "撤回这条", BOT, recalled=True),
    row(HUMAN, "怎么看？", reply="x", quoted_author_id=PEER),
    row(PEER, "只是转发", reply="x", quoted_author_id=HUMAN),
    row(PEER, "引用一下", reply="x", quoted_author_id=BOT, is_wake=True),
    row(PEER, "转述助手的发言", is_wake=True),
    row(BOT, "大家好", OTHER),
])
def test_abstention_has_no_draw(message, monkeypatch):
    monkeypatch.setattr(policy, "_sample", Mock(side_effect=AssertionError("unexpected draw")))
    assert evaluate(message) is None


def test_actual_recipient_outranks_quote_and_prediction():
    human = row(HUMAN, "请问几点？", BOT, reply="quoted", quoted_author_id=PEER)
    assert evaluate(human) is None
    human = row(HUMAN, "请问几点？", PEER, reply="quoted", quoted_author_id=BOT, is_wake=True)
    assert evaluate(human).scene == "human_asks"
    peer = row(PEER, "几点？", HUMAN, reply="quoted", quoted_author_id=OTHER)
    assert evaluate(peer).scene == "asks_human"
    peer = row(PEER, "助手，请帮忙", reply="quoted", quoted_author_id=OTHER)
    assert evaluate(peer).scene == "direct"
    quote = row(HUMAN, "几点？", PEER, mid="quoted", at=88)
    answer = row(PEER, "八点", reply="quoted", quoted_author_id=HUMAN)
    assert evaluate(answer, history=[quote]).scene == "answers_human"
    answer.metadata["quoted_author_id"] = OTHER
    assert evaluate(answer, history=[quote]) is None
    quote.text = "想法是什么？"
    assert evaluate(row(PEER, "只转发一下", reply="quoted"), history=[quote]) is None
    assert evaluate(row(PEER, "你能说清楚吗？", reply="quoted"), history=[quote]).scene == "asks_human"
    fake = row(PEER, "你在哪？", routing={"addressee_ids": [BOT], "evidence": ["peer_estimate"]})
    fake.mentioned_users = [BOT]  # accumulated routing view, actual_mentions is empty
    assert evaluate(fake) is None


def exchanges(count):
    history = []
    for i in range(count):
        history.append(row(PEER, "你在吗？", BOT, mid=f"q{i}", at=i*3))
        for j in (1, 2):
            history.append(row(BOT, "在", mid=f"a{i}-{j}", at=i*3+j, reply=f"q{i}",
                               dialogue_delivered=True, trigger_user_id=PEER))
    return history


@pytest.mark.parametrize("prior,depth,factor", [(0, 1, .95), (1, 2, .80), (2, 3, .65), (3, 4, .50), (5, 4, .50)])
def test_chain_uses_completed_rounds_once_and_minimum(prior, depth, factor, monkeypatch):
    history = exchanges(prior)
    message = row(PEER, "你在吗？", BOT)
    sample = Mock(return_value=factor - .001)
    monkeypatch.setattr(policy, "_sample", sample)
    weight = evaluate(message, cfg=config(peer_bot_direct=1.), history=history)
    assert (weight.depth, weight.factor, weight.withheld) == (depth, factor, False)
    sample.assert_called_once()
    assert evaluate(message, history=history).factor == min(.9, factor)
    assert evaluate(row(PEER, "你好", OTHER), history=history).factor == .50
    assert evaluate(row(PEER, "新话题"), history=history) is None


def test_human_idle_peer_switch_and_failed_delivery_end_the_soft_chain():
    prior = exchanges(2)
    message = row(PEER, "嗨", BOT)
    for uid in (HUMAN, OTHER):
        assert evaluate(message, history=prior + [row(uid, "嗯", mid="h", at=7)]).depth == 1
    assert evaluate(message, history=prior, cfg=config(peer_bot_reset_seconds=95)).depth == 1
    assert evaluate(message, history=prior, cfg=config(peer_bot_reset_seconds=96)).depth == 3
    prior[-1].metadata["dialogue_delivered"] = False
    prior[-2].metadata["dialogue_delivered"] = False
    assert evaluate(message, history=prior).depth == 2
    assert evaluate(row(HUMAN, "你好吗？", PEER), history=prior).factor == .75
    prior.append(row(BOT, "上一轮的尾句", mid="tail", at=8, reply="q0",
                     dialogue_delivered=True, trigger_user_id=PEER))
    assert evaluate(message, history=prior).depth == 2


def test_deterministic_turn_sampling_and_conservative_config(monkeypatch):
    first = row(HUMAN, "请问", PEER, mid="first")
    last = row(HUMAN, "能帮忙吗？", mid="last")
    assert evaluate(first, last) == evaluate(first, last)
    assert evaluate(first, row(HUMAN, "几点？", BOT, mid="second")) is None
    assert evaluate(first, row(PEER, "几点？", BOT, mid="second")) is None
    assert evaluate(first, cfg=Box(peer_bot_ids=[PEER])) is None
    assert evaluate(first, cfg=config(peer_bot_ids="peer")) is None
    for bad in (True, "1", -1, 1.01, float("nan")):
        assert evaluate(first, cfg=config(peer_bot_human_asks=bad)) is None
    samples = [policy._sample(SESSION, HUMAN, [str(i)]) for i in range(4000)]
    assert all(0 <= sample < 1 for sample in samples)
    assert .72 < sum(sample < .75 for sample in samples) / len(samples) < .78
    assert samples[0] != policy._sample("different", HUMAN, ["0"])
    sample = Mock(return_value=.75)
    monkeypatch.setattr(policy, "_sample", sample)
    assert evaluate(first, last).withheld
    sample.assert_called_once_with(SESSION, HUMAN, ["first", "last"])


def test_side_sessions_scope_and_causal_history(monkeypatch):
    runtime = SessionRuntime(SESSION, "room", SESSION, BOT, dag=ConversationDAG())
    runtime.peer_bot_rounds[PEER] = {"sources": ["a", "b"], "last_activity": 8}
    host = Box(_runtime_config=config(peer_relation_mode="shadow"), bot_names=(),
               shadow_mode=False, is_session_shadow_mode=lambda *a, **k: False,
               is_runtime_scope_enabled=lambda _: True,
               sovereign=Box(cfg={"mode": "takeover", "self_name": "助手"}, _permitted=lambda _: True))
    monkeypatch.setattr(member_boundary, "dispatch_targets_current", lambda *_: True)
    draw = Mock(return_value=.85)
    monkeypatch.setattr(policy, "_sample", draw)
    events = [Box()]
    at_all = type("AtAll", (), {})()
    notice = runtime.dag.add_message("info", PEER, "通知", -1, metadata={"platform_message_id": True})
    assert policy.withhold(host, runtime, [notice], [Box(get_messages=lambda: [at_all])])
    assert not policy.withhold(host, runtime, [notice], [Box(unified_msg_origin="other")])
    draw.reset_mock()
    for r in exchanges(2):
        runtime.dag.add_message(r.msg_id, r.user_id, r.text, r.timestamp, metadata=r.metadata)
    node = runtime.dag.add_message("new", PEER, "助手，你好", 7, metadata={"platform_message_id": True})
    runtime.dag.add_message("later", HUMAN, "未来的发言", 7)
    assert policy.withhold(host, runtime, [node], events)
    draw.assert_called_once()
    host._runtime_config.peer_shadow_sessions = [SESSION]
    for mode in ("shadow", "active"):
        host._runtime_config.peer_relation_mode = mode
        assert not policy.withhold(host, runtime, [node], events)
    host._runtime_config.peer_shadow_sessions = ["elsewhere:GroupMessage:room"]
    host.shadow_mode = True
    assert not policy.withhold(host, runtime, [node], events)
    host.shadow_mode = False
    host.sovereign.cfg["dry_run"] = True
    assert not policy.withhold(host, runtime, [node], events)
    host.sovereign.cfg["dry_run"] = False
    host.sovereign._permitted = lambda _: False
    assert not policy.withhold(host, runtime, [node], events)
    host.sovereign._permitted = lambda _: True
    runtime.scope_kind = "private"
    assert not policy.withhold(host, runtime, [node], events)
    runtime.scope_kind = "group"
    draw.assert_called_once()
    assert policy.withhold(host, runtime, [node], events)
    monkeypatch.setattr(member_boundary, "dispatch_targets_current", lambda *_: False)
    assert not policy.withhold(host, runtime, [node], events)
    monkeypatch.setattr(member_boundary, "dispatch_targets_current", lambda *_: True)
    next_node = runtime.dag.add_message("after", PEER, "助手，你好", 8, metadata={"platform_message_id": True})
    assert not policy.withhold(host, runtime, [next_node], events)
    assert runtime.peer_bot_rounds[PEER] == {"sources": ["a", "b"], "last_activity": 8}
