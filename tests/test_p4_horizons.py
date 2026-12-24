"""Offline receipt checks using B3 synthetic scopes and real projection/tool code."""
import copy
import json
import time
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from astrbot_plugin_sovereign.core.sovereign import horizons_receipt as receipts
from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore
from astrbot_plugin_sovereign.tests.test_p3_injection import Event, IDENT, UMO, env  # noqa: F401
from astrbot_plugin_sovereign.tests import test_sovereign_budget as offline
from astrbot_plugin_sovereign.tests.test_sovereign_budget import core, sdk  # noqa: F401
from astrbot_plugin_sovereign.tests.test_p4_receipt import rig, bind  # noqa: F401


@pytest.fixture
def turn(env):
    evt = Event("最近在看什么书？")
    evt._sovereign_epoch = 3
    evt.extra = {"sovereign_merge_turn": True, "sovereign_exit_umo": UMO}
    evt.get_extra = lambda k: evt.trace if k == "sovereign_trace" else evt.extra.get(k)
    rt = NS(umo=UMO, group_id="100", scope_kind="group", epoch=3, bot_id="self", is_recalled=lambda _: False)
    env.core.cfg = {"mode": "takeover", "dry_run": False}
    env.core._permitted = lambda key: key == UMO
    env.plugin.shadow_mode = False
    env.plugin.is_session_shadow_mode = lambda *a, **kw: False
    env.plugin.is_runtime_scope_enabled = lambda runtime: runtime is rt
    env.plugin._sessions = {UMO: rt}
    env.plugin._event_user_revision_is_current = lambda *_: True
    env.sub.ingest_dynamics_event = Mock()
    env.rt, env.event = rt, evt
    return env


def prepare(turn):
    scene = SovereignCore._horizons_context_for(turn.core, turn.event, UMO)
    assert scene
    return "【本轮参考资料】" + scene


def tool_messages(wire, name="query_horizons_topics", key="a"):
    return [{"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": name}}]},
            {"role": "tool", "tool_call_id": key, "content": wire}]


def test_only_unclipped_and_spoken_topics_once(turn):
    scene = prepare(turn)
    assert "古建筑" in scene and "三体" in scene
    receipts.visible(turn.event, scene.split("· 话题：三体")[0])
    copied = copy.copy(turn.event)
    receipts.delivered(turn.plugin, turn.rt, turn.event, "聊聊古建筑和三体吧", message_id="s", message_ids=["s", "s2"])
    receipts.delivered(turn.plugin, turn.rt, copied, "三体")
    turn.sub.ingest_dynamics_event.assert_called_once()
    row = turn.sub.ingest_dynamics_event.call_args.args[0]
    assert row["kind"] == "delivery.success" and row["identity"] == IDENT
    assert row["source_message_id"] == "1" and row["reply_message_ids"] == ["s", "s2"]
    assert row["topics"] == ["古建筑"] and row["umo"] == UMO
    assert row["reply_text"] == "聊聊古建筑和三体吧"
    turn.cache.query.assert_called_once()
    turn.cache.query_for_tool.assert_not_called()


@pytest.mark.asyncio
async def test_sdk_copy_shares_only_used_question_and_reading(turn):
    turn.cache.update_snapshot({"by_identity": {IDENT: {
        "questions": [{"question_id": "q1", "topic": "古建筑", "question": "斗拱该怎么修？",
                       "log_id": "log_1", "expires_at": 1e10},
                      {"question_id": "q2", "topic": "太空", "question": "银河有多远？",
                       "log_id": "log_2", "expires_at": 1e10}],
        "logs": [{"log_id": "log_" + n, "source_kind": "ebook", "citation": {"title": title},
                  "digest": "private notes", "reflection": "not for the receipt"}
                 for n, title in (("1", "古建筑图鉴"), ("2", "太空探险"))]
    }}})
    prepare(turn)  # deliberately no visible projection; this tests the tool alone
    local = copy.copy(turn.event)
    wire = await turn.sub.query_horizons_topics(local, kind="topics")
    data = json.loads(wire)
    receipts.tool_dispatch(turn.event, tool_messages(wire))
    assert data["available"] and "_offer" not in data
    assert "_horizons_tool_context_v1" not in vars(turn.event)
    assert "_horizons_tool_context_v1" not in vars(local)
    assert not turn.sub.ingest_dynamics_event.called
    receipts.delivered(turn.plugin, turn.rt, turn.event, "我在看《古建筑图鉴》，斗拱该怎么修？", message_id="s1")
    row = turn.sub.ingest_dynamics_event.call_args.args[0]
    assert row["log_ids"] == ["log_1"] and row["question_ids"] == ["q1"]
    assert "太空" not in row["topics"] and "private notes" not in str(row)
    assert "not for the receipt" not in str(row)
    turn.cache.query_for_tool.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["ignored", "wrong_tool", "wrong_id", "clipped", "unrelated"])
async def test_undispatched_tool_cannot_authorize_delivery(turn, change):
    prepare(turn)
    wire = await turn.sub.query_horizons_topics(copy.copy(turn.event), kind="topics")
    assert "古建筑" in wire
    if change != "ignored":
        messages = tool_messages(wire[:-1] if change == "clipped" else wire,
                                 name="other" if change == "wrong_tool" else "query_horizons_topics",
                                 key="wrong" if change == "wrong_id" else "a")
        receipts.tool_dispatch(turn.event, messages)
    text = "我吃过饭啦" if change == "unrelated" else "聊聊古建筑吧"
    receipts.delivered(turn.plugin, turn.rt, turn.event, text, message_id="s1")
    turn.sub.ingest_dynamics_event.assert_not_called()


@pytest.fixture
def tool_name(monkeypatch):
    monkeypatch.setattr(offline, "TOOL", "query_horizons_topics")


@pytest.mark.asyncio
async def test_sdk_loop_reuses_original_tool_offer(tool_name, core, sdk, turn, monkeypatch):
    ev = sdk.event("最近在看什么书？")
    umo = ev.unified_msg_origin
    turn.rt.umo = umo
    ev._sovereign_epoch = turn.rt.epoch
    turn.plugin.sovereign = core
    turn.plugin._sessions = {umo: turn.rt}
    core.cfg.update(persona_id="p", jev_backend="rules", veto_enabled=False, planner_enabled=False)
    core.internal_horizons = turn.sub
    turn.sub.engine.sessions = [umo]
    turn.sub.engine.is_session_allowed = lambda key: key == umo
    # No automatic projection for this turn. Only the tool can grant feedback.
    monkeypatch.setattr(turn.sub, "get_horizons_context", lambda **_: {"schema_version": 1, "matched": False})
    sdk.tool.side_effect = turn.sub.query_horizons_topics
    sdk.script = ["tool"]
    await offline._enter(core, ev)
    await core.prepare_for_turn(ev, umo, time.time())
    await offline._finish(core, ev)
    assert sdk.calls == ["logic", "logic", "language"]
    assert "古建筑" in str(sdk.requests[1]["contexts"])
    receipts.delivered(turn.plugin, turn.rt, ev, "一起看看古建筑吧", message_id="s1")
    turn.sub.ingest_dynamics_event.assert_called_once()
    assert turn.sub.ingest_dynamics_event.call_args.args[0]["topics"] == ["古建筑"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcomes,topic,recalled", [
    ([False, False], "", False), (["a", False], "古建筑", False),
    ([False, "b"], "三体", False), (["a", False], "", True),
])
async def test_native_receipt_uses_only_the_delivered_segment(rig, turn, outcomes, topic, recalled):
    host, rt, owner, ev = rig
    old = owner.internal_horizons
    try:
        owner.internal_horizons = turn.sub
        owner.cfg["persona_id"] = "p"
        turn.sub.engine.sessions = [rt.umo]
        turn.sub.engine.is_session_allowed = lambda key: key == rt.umo
        ev._sovereign_epoch = rt.epoch
        ev.set_extra("sovereign_trace", "9876")
        ev.message_str = "你在看什么书？"
        scene = owner._horizons_context_for(ev, rt.umo)
        assert "古建筑" in scene and "三体" in scene
        receipts.visible(ev, "【本轮参考资料】" + scene)
        result = await bind(host, ev, outcomes, ("说说古建筑吧", "我也喜欢三体"))
        for component in result.chain:
            await ev.send(result.derive([component]))
        if recalled:
            ctx = host._native_context_by_event[(rt.umo, id(ev))]
            ctx.source_ids += ("earlier",)
            rt.mark_recalled("earlier")
        await host.after_message_sent(ev)
        await host.after_message_sent(ev)
        if topic:
            turn.sub.ingest_dynamics_event.assert_called_once()
            payload = turn.sub.ingest_dynamics_event.call_args.args[0]
            assert payload["topics"] == [topic]
            assert payload["reply_message_ids"] == [x for x in outcomes if x]
        else:
            turn.sub.ingest_dynamics_event.assert_not_called()
    finally:
        owner.internal_horizons = old
        await host.terminate()


@pytest.mark.parametrize("change", [
    "no_text", "unrelated", "clipped", "member", "trace", "body", "message_id",
    "projection", "scope", "epoch", "reset", "recall", "shadow", "dry_run",
    "stopped", "disabled", "closed", "provider", "persona", "bot", "private", "engine", "split",
    "merge", "exit", "session_shadow",
])
def test_drop_unverified_or_stale_offer(turn, change):
    scene = prepare(turn)
    receipts.visible(turn.event, scene if change != "clipped" else "【本轮参考资料】古建筑")
    reply = "古建筑里的斗拱"
    ev, rt = turn.event, turn.rt
    if change == "no_text":
        reply = ""
    elif change == "unrelated":
        reply = "我吃过饭啦"
    elif change == "member":
        ev.member = "new"
    elif change == "trace":
        ev.trace = "new"
    elif change == "body":
        ev.text = "分享个有趣的话题"
    elif change == "message_id":
        ev.message_obj.message_id = "2"
    elif change == "projection":
        turn.cache.generation += 1
    elif change == "scope":
        ev.unified_msg_origin = "other:GroupMessage:100"
    elif change == "epoch":
        rt.epoch += 1
    elif change == "reset":
        turn.plugin._sessions.clear()
    elif change == "recall":
        rt.is_recalled = lambda _: True
    elif change == "shadow":
        turn.plugin.shadow_mode = True
    elif change == "session_shadow":
        turn.plugin.is_session_shadow_mode = lambda *a, **kw: True
    elif change == "merge":
        ev.extra["sovereign_merge_turn"] = False
    elif change == "exit":
        ev.extra["sovereign_exit_umo"] = "other:GroupMessage:100"
    elif change == "dry_run":
        turn.core.cfg["dry_run"] = True
    elif change == "stopped":
        turn.plugin._event_user_revision_is_current = lambda *_: False
    elif change == "disabled":
        turn.sub.config["enabled"] = False
    elif change == "closed":
        turn.sub.closed = True
    elif change == "provider":
        turn.core.internal_horizons = copy.copy(turn.sub)
    elif change == "engine":
        turn.sub.engine = copy.copy(turn.sub.engine)
    elif change == "split":
        reply = "古\n建筑"
    elif change == "persona":
        turn.core.learning_persona = lambda: NS(persona_id="new")
    elif change == "bot":
        rt.bot_id = ev.member
    elif change == "private":
        rt.scope_kind = "private"
    receipts.delivered(turn.plugin, rt, ev, reply, message_id="s")
    turn.sub.ingest_dynamics_event.assert_not_called()
