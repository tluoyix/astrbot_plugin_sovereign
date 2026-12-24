"""Regression tests for read-only attribution and the real precheck / Jev path."""
from copy import deepcopy
from unittest.mock import patch

import pytest

from astrbot_plugin_sovereign.core import peer_routing as peers, thread_context
from astrbot_plugin_sovereign.core.sovereign import jev
from .test_peer_precheck import setup as setup, mode, run, event, ACTOR, OTHER, SELF
from .test_peer_relations import msg, predict
from .test_peer_routing import replay


def interrupted():
    return [msg(1, "A", "我有那份报名表", ["D"]), msg(46, "B", "公司刚发了通知")]


def test_implicit_link_is_not_a_quote_or_a_wake():
    history, node = interrupted(), msg(50, "D", "发给我")
    before = deepcopy((history, node))
    result = predict(history, node)
    assert result["ids"] == ["A"] and result["support_ids"] == ["1"]
    assert result["reason"] == "thread_reply" and not result["quoted_author_id"]
    assert (history, node) == before


def test_actor_without_sentence_is_not_a_guessed_anchor():
    rows = [msg(1, "A", "我有那份报名表", ["D"]), msg(11, "A", "还有一份去年的"),
            msg(20, "B", "我在排队")]
    answer = predict(rows, msg(76, "D", "好"))
    assert answer["ids"] == ["A"] and answer["support_ids"] == []


def test_single_speaker_competing_amounts_dont_choose_a_sentence():
    rows = [msg(1, "A", "打印机多少钱？"), msg(2, "A", "墨盒多少钱？")]
    result = predict(rows, msg(5, "D", "三百块"))
    assert result["ids"] == ["A"] and not result["support_ids"]


@pytest.mark.parametrize("text", ["我来", "好", "我也去", "哈哈哈哈", "换个话题，我去"])
def test_public_ties_are_not_formal_targets(text):
    rows = [msg(1, "A", "去看展吗"), msg(3, "B", "一起去看电影吗")]
    assert not predict(rows, msg(7, "D", text))["ids"]


@pytest.mark.parametrize("prompt,other,answer", [
    ("谁想打游戏？", "谁去夜跑？", "我也去"),
    ("谁能发链接？", "有人有文件吗？", "我有"),
    ("哪位能代领？", "你愿意去排队吗？", "我可以"),
])
def test_short_answer_across_question_types_is_ambiguous(prompt, other, answer):
    result = predict([msg(1, "A", prompt), msg(2, "B", other)], msg(3, "D", answer))
    assert result["ambiguous"] and not result["ids"] and not result["support_ids"]


@pytest.mark.parametrize("text", ["哈哈哈哈", "😂🤣", "哈哈哈！"])
def test_pure_reaction_never_overrides_a_direct_wake(text):
    assert jev.judge([], text=text).silent
    assert not jev.judge([], text=text, addressed=True).silent
    assert not jev.judge([], text=text + "怎么了？").silent
    assert not jev.judge([type("Line", (), {"is_self": True})()], text=text).silent


def test_authoritative_fields_and_failure_fallback():
    with patch.object(thread_context, "resolve", side_effect=ValueError("unavailable")) as spy:
        assert predict(interrupted(), msg(50, "D", "发给我", ["C"]))["ids"] == ["C"]
        assert predict(interrupted(), msg(50, "D", "发给我", reply="46"))["ids"] == ["B"]
        spy.assert_not_called()
        missed = predict(interrupted(), msg(50, "D", "发给我"))
        assert missed["pointer_error"] and missed["ambiguous"] and not missed["ids"]


def test_per_room_feature_lifetime_and_reuse():
    host, turn = replay()
    rt = turn.runtime
    hist, n = interrupted(), msg(50, "D", "发给我")
    def read():
        return peers._estimate(host, hist, n, rt.bot_id, None, rt)
    first = read()
    assert first["ids"] == ["A"] and len(rt._pointer_features) == 2
    first["ids"].clear()
    assert read()["ids"] == ["A"] and host._metrics["peer_relation_reused"] == 1
    hist[0].text = "新的群公告"
    read()
    assert host._metrics["peer_relation_reused"] == 1
    rt.mark_recalled("1")
    assert not rt._pointer_features and rt._pointer_last is None
    hist.pop(0)
    assert read()["ids"] != ["A"]
    rt.reset_conversation_state()
    assert not rt._pointer_features and rt._pointer_last is None


@pytest.mark.parametrize("flag", ["deleted", "hidden", "is_private", "forwarded", "merged_into",
                                  "image_blocked", "multi_speaker_ambient", "is_forward"])
def test_excluded_sources_never_reach_resolver(flag):
    host, turn = replay()
    row = turn.runtime.dag.get_node("a")
    row.metadata[flag] = True
    snap = peers._snapshot(host, turn.runtime, turn.result.last_event, [row], turn.node)
    assert snap and not snap[0]
    turn.node.metadata[flag] = True
    assert not peers._snapshot(host, turn.runtime, turn.result.last_event, [row], turn.node)


@pytest.mark.asyncio
@pytest.mark.parametrize("switch,link,text,want", [
    ("active", "time", "八点半", 0), ("active", "price", "42元", 0),
    ("shadow", "time", "八点半", 1), ("off", "price", "42元", 1),
    ("active", "time", "八点半，你来吗", 1), ("active", "time", "42元", 1),
    ("active", "old", "八点半", 1), ("active", "removed", "八点半", 1),
    ("active", "bot", "八点半", 1), ("active", "indirect", "八点半", 1),
    ("active", "mixed", "八点半", 1), ("active", "noid", "八点半", 1),
])
async def test_direct_peer_answer_only_skips_advisory_question(setup, switch, link, text, want):
    host, rt, model = setup
    mode(host, switch, "active")
    now = host.time_service.time()
    mentions = [] if link == "indirect" else [ACTOR]
    if link == "mixed":
        mentions.append("another")
    rt.dag.add_message("prior", SELF if link == "bot" else OTHER,
                       "报名费多少钱？" if link == "price" else "你几点到？",
                       now - (40 if link == "old" else 5), mentioned_users=mentions,
                       metadata={"actual_mentions": mentions, "platform_message_id": link != "noid"})
    if link == "removed":
        rt.mark_recalled("prior")
    try:
        item = event(text)
        probe = await run(host, rt, item)
        assert len(model.calls) == want and not item.replies_sent
        if not want:
            assert probe.skipped and not item.get_extra("sovereign_verdict")["speak"]
    finally:
        await host.terminate()
