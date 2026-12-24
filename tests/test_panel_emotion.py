"""Offline B2 panel contracts. No provider, network, production data or external plugin."""
from __future__ import annotations

import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.session_runtime import SessionRegistry
from astrbot_plugin_sovereign.core.sovereign import baseline, fish_heart_bridge as bridge, logic
from astrbot_plugin_sovereign.core.sovereign import panel_emotion as panel
from .test_fish_heart_bridge import A, B, SECRET, turn  # noqa: F401


@pytest.fixture
def case(turn, monkeypatch):
    core, event, fish, now = turn
    registry = SessionRegistry(None, max_nodes=200)
    host = core.expression_host
    host._sessions = registry.runtimes
    core._allow = set()
    host.is_group_takeover_enabled = lambda _: True
    c = NS(core=core, host=host, event=event, fish=fish, registry=registry, now=now)
    clock = NS(time=lambda: c.now)
    monkeypatch.setattr(panel, "time", clock)
    monkeypatch.setattr(baseline, "time", clock)
    return c


def prepare(c, trace="101", *, umo=A, mid=None, count=1, parent=None):
    group = umo.rsplit(":", 1)[-1]
    event = c.event
    event.unified_msg_origin = umo
    event.get_group_id = lambda: group
    event.set_extra("sovereign_trace", trace)
    rt = c.registry.get_or_create(umo, group_id=group, umo=umo, bot_id=event.get_self_id())
    event._sovereign_epoch = rt.epoch
    for i in range(count):
        msg_id = (mid or f"m-{trace}") if i == count - 1 else f"part-{i}"
        rt.dag.add_message(msg_id, event.get_sender_id(), SECRET, c.now, reply_to_id=parent,
                           metadata={"platform_message_id": True, "turn_id": f"turn-{trace}",
                                     "turn_index": i, "message_count": count})
    event.message_obj = NS(message_id=msg_id)
    return rt


def capture(c, *args, **kwargs):
    rt = prepare(c, *args, **kwargs)
    c.lines = baseline.logic_lines(c.core, c.event, rt.umo, c.now)
    return rt


def read(c, trace=None, umo=A):
    result = panel.snapshot(c.core, umo=umo, trace=trace)
    assert result.keys() == {"available", "reason", "data"}
    assert result["available"] is (result["reason"] is None)
    assert isinstance(result["data"], dict)
    raw = json.dumps(result, ensure_ascii=False, allow_nan=False)
    for bad in (SECRET, "boot:4", "attachment", "intimacy", "identity", "system_prompt", "user_1"):
        assert bad not in raw
    return result


def test_passive_read_even_on_cache_miss_and_isolated_output(case, monkeypatch):
    c = case
    assert not read(c)["available"] and not c.host._sessions
    assert not hasattr(c.core, "_panel_emotion")
    assert not c.fish.calls
    rt = capture(c)
    assert c.fish.calls == [(kind, "P", A) for kind in ("tick", "sleep", "emotion", "tick")]
    assert "稍显轻快" in c.lines[-1]
    assert "86" not in str(c.lines)
    c.core.context.get_registered_star.reset_mock()
    c.core.context.get_config.reset_mock()
    forbidden = Mock(side_effect=AssertionError("panel must not dispatch or create state"))
    for name in ("read", "_service", "_call"):
        monkeypatch.setattr(bridge, name, forbidden)
    monkeypatch.setattr(c.core.rt, "state", forbidden)
    monkeypatch.setattr(baseline.member_boundary, "dispatch_targets_current", forbidden)
    before = c.core._panel_emotion[A]
    d = read(c)["data"]
    assert d["source"] == bridge.PLUGIN and d["scope"] == "persona" and d["rechecked"]
    assert d["tick_source"] == "natural"
    assert d["observed_at"] == c.now and d["tick_ts"] == c.now - 120
    assert d["expires_at"] == d["tick_ts"] + bridge.MAX_TICK_AGE
    assert d["emotion"] == dict(mode="calm", mood="稍显轻快", fatigue=20, should_be_quiet=False,
                                dimensions=dict(joy=86, stress=12, fatigue=20), ts=c.now, reason=None)
    assert d["sleep"] == dict(state="awake", asleep=False, delayed=False, ts=c.now, reason=None)
    assert len(d["trend"]) == 1 and d["fallback_reason"] is None
    c.fish.mood["drives"]["joy"] = 1
    d["emotion"]["dimensions"].clear()
    d["trend"][0]["dimensions"]["joy"] = 2
    d["sleep"]["state"] = "fake"
    for _ in range(3):
        current = read(c)["data"]
        assert current["emotion"]["dimensions"]["joy"] == current["trend"][0]["dimensions"]["joy"] == 86
        assert current["sleep"]["state"] == "awake"
        assert read(c, "101")["data"] == {k: v for k, v in current.items() if k != "trend"}
    assert c.core._panel_emotion[A] is before and rt.epoch == 0 and len(c.fish.calls) == 4
    forbidden.assert_not_called()
    c.core.context.get_registered_star.assert_not_called()
    c.core.context.get_config.assert_not_called()
    c.core.context.send_message.assert_not_called()


def test_trace_and_trend_are_independent_and_deduplicated(case):
    c = case
    capture(c)
    c.fish.mood["drives"]["fatigue"] = 78
    capture(c, "102")
    assert len(read(c)["data"]["trend"]) == 1
    assert read(c, "101")["data"]["emotion"]["fatigue"] == 20
    assert read(c, "102")["data"]["emotion"]["mood"] == "略显疲倦"
    assert read(c, "103") == {"available": False, "reason": "trace_unavailable", "data": {}}
    c.fish.tick.update(tick_id="next", tick_ts=c.now - 5)
    c.fish.sleep.update(state="asleep", asleep=True)
    capture(c, None)
    d = read(c)["data"]
    assert [p["sleep_state"] for p in d["trend"]] == ["awake", "asleep"]
    assert "带点困意" in c.lines[-1] and "略显疲倦" not in c.lines[-1]
    assert all(read(c, v)["reason"] == "invalid_trace" for v in ("", " ", " 101", "-", 101, "x" * 129))
    assert read(c, "101")["data"]["sleep"]["state"] == "awake"


def test_no_extra_heartbeat_for_neutral_or_local_override(case):
    c = case
    c.fish.mood["drives"]["joy"] = 45
    capture(c)
    d = read(c)["data"]
    assert d["emotion"]["mood"] is None and d["emotion"]["mode"] == "calm"
    assert not d["rechecked"] and d["fallback_reason"] == "no_tone_cue"
    assert [call[0] for call in c.fish.calls] == ["tick", "sleep", "emotion"]
    state = c.core.rt.state(A, c.now)
    state.affect.bump(c.now, warmth=-0.7)
    c.fish.mood["drives"]["joy"] = 86
    capture(c, "102")
    assert read(c)["data"]["fallback_reason"] == "local_affect"
    assert c.lines == state.hint_lines(c.now) and state.snapshot()["baseline"] == {}


@pytest.mark.parametrize("bad", [True, "0", -1, 101, None, float("nan"), float("inf")])
def test_partial_drives_and_unknown_text_never_escape(case, bad):
    c = case
    c.fish.tick.update(source=SECRET)
    c.fish.mood.update(mode=SECRET, should_be_quiet=SECRET, drives={"stress": 0, "joy": bad, "fatigue": bad, SECRET: 100})
    c.fish.sleep.update(state=SECRET, delayed=SECRET)
    capture(c)
    d = read(c)["data"]
    assert d["emotion"]["dimensions"] == {"stress": 0}
    assert d["emotion"]["fatigue"] is None and d["emotion"]["mode"] is None
    assert d["tick_source"] is None and d["emotion"]["should_be_quiet"] is None
    assert d["emotion"]["reason"] == "partial_drives"
    assert d["sleep"] == {"reason": "invalid_sleep"}


@pytest.mark.parametrize("change,reason", [
    ({"ts": -40}, "query_expired"), ({"ts": -15}, "before_heartbeat"),
    ({"ts": 5}, "invalid_snapshot"), ({"umo": B}, "invalid_snapshot"),
    ({"persona_id": "Q"}, "invalid_snapshot"), ({"enabled": False}, "invalid_snapshot"),
])
def test_channel_validation_preserves_independent_sleep(case, change, reason):
    c = case
    c.fish.tick.update(tick_ts=c.now - 2)
    c.fish.mood.update(change)
    if "ts" in change:
        c.fish.mood["ts"] += c.now
    c.fish.sleep.update(delayed=True)
    capture(c)
    d = read(c)["data"]
    assert d["emotion"] == {"reason": reason}
    assert d["sleep"]["delayed"] is True and "语气放缓" in c.lines[-1]
    assert d["trend"][0]["dimensions"] == {}


@pytest.mark.parametrize("failure,reason", [
    ("gone", "service_unavailable"), ("disabled", "capabilities_unavailable"),
    ("stale", "heartbeat_expired"), ("running", "heartbeat_unavailable"),
    ("stale_query", "heartbeat_query_expired"),
    ("wrong", "heartbeat_unavailable"), ("changed", "snapshot_changed"),
    ("both_off", "no_valid_channels"), ("error", "no_valid_channels"),
])
def test_failed_lookup_never_reuses_a_previous_emotion(case, failure, reason):
    c = case
    capture(c)
    if failure == "gone":
        c.core.context.get_registered_star.return_value = None
    elif failure == "disabled":
        c.fish.caps["enabled"] = False
    elif failure == "stale":
        c.fish.tick["tick_ts"] = c.now - bridge.MAX_TICK_AGE - 1
    elif failure == "stale_query":
        c.fish.tick["ts"] = c.now - bridge.MAX_QUERY_AGE - 1
    elif failure == "running":
        c.fish.tick["state"] = "running"
    elif failure == "wrong":
        c.fish.tick["persona_id"] = "Q"
    elif failure == "changed":
        def changed(**kwargs):
            c.fish.tick["tick_id"] = "new"
            return c.fish.mood
        c.fish.emotion_snapshot = changed
    elif failure == "both_off":
        c.fish.caps.update(emotion=False, sleep=False)
    elif failure == "error":
        c.fish.emotion_snapshot = c.fish.sleep_snapshot = Mock(side_effect=ValueError(SECRET))
    capture(c, "102")
    failed = read(c)
    assert not failed["available"] and failed["reason"] == reason
    assert failed == read(c, "102") and "dimensions" not in str(failed)
    assert read(c, "101")["available"]


def test_default_persona_and_backward_clock(case):
    c = case
    c.core.cfg["persona_id"] = ""
    c.core.context.persona_manager = NS(default_persona="P")
    capture(c)
    assert read(c, "101")["available"]
    c.core.context.persona_manager.default_persona = "Q"
    assert not read(c, "101")["available"]
    c.core.context.persona_manager.default_persona = "P"
    c.now -= bridge.CLOCK_SKEW + 1
    assert read(c) == {"available": False, "reason": "clock_changed", "data": {}}


def test_heartbeat_deadline_and_trend_expiry(case):
    c = case
    c.fish.tick["tick_ts"] = c.now - bridge.MAX_TICK_AGE + 1
    capture(c)
    assert read(c)["data"]["expires_at"] == c.now + 1
    c.fish.tick.update(tick_ts=c.now, tick_id="later")
    capture(c, "102")
    assert len(read(c)["data"]["trend"]) == 2
    c.now += 2
    assert len(read(c)["data"]["trend"]) == 1
    assert read(c, "101")["reason"] == "heartbeat_expired"
    c.now += bridge.MAX_TICK_AGE
    expired = read(c)
    assert expired["reason"] == "heartbeat_expired" and "dimensions" not in str(expired)
    assert expired["data"]["expires_at"] == c.now - 2 and expired["data"]["source"] == bridge.PLUGIN
    c.host._sessions[A].mark_recalled("m-102")
    assert read(c, "102")["data"] == {}
    assert len(c.fish.calls) == 8


def test_full_scope_instance_persona_and_single_heart_isolation(case):
    c = case
    capture(c)
    for umo in ("42", ":GroupMessage:42", "one::42", A + ":more", A + " ", "one:FriendMessage:42",
                B, "one:GroupMessage:43", None):
        assert not read(c, "101", umo)["available"]
    assert set(c.host._sessions) == {A}
    c.fish.mood["drives"].update(joy=11)
    capture(c, umo=B)
    assert read(c, "101", B)["data"]["emotion"]["dimensions"]["joy"] == 11
    assert read(c, "101", A)["data"]["emotion"]["dimensions"]["joy"] == 86
    c.fish.caps["multi_persona"] = False
    c.fish.tick.update(persona_id="", tick_ts=c.now - 1)
    capture(c, "102")
    assert read(c)["data"]["scope"] == "character"
    assert len(read(c)["data"]["trend"]) == 1
    c.core.cfg["persona_id"] = "Q"
    assert not read(c)["available"] and not read(c, "101")["available"]
    capture(c, "103")
    assert read(c, "103")["available"] and not read(c, "102")["available"]
    assert len(read(c)["data"]["trend"]) == 1
    c.core.cfg["persona_text"] = SECRET
    assert not read(c)["available"]
    c.core.cfg["persona_text"] = ""
    other = NS(expression_host=c.host, context=c.core.context, cfg=c.core.cfg, _permitted=lambda _: True)
    c.host.sovereign = other
    assert not panel.snapshot(other, umo=A)["available"]
    assert not read(c)["available"]


@pytest.mark.parametrize("change", ["off", "shadow", "session", "allow", "owner", "bot", "group", "private"])
def test_local_scope_rechecked_on_view(case, change):
    c = case
    rt = capture(c)
    if change == "off":
        c.core.cfg["baseline_enabled"] = False
    elif change == "shadow":
        c.host.shadow_mode = True
    elif change == "session":
        c.host._runtime_config.peer_shadow_sessions = (A,)
    elif change == "allow":
        c.core._allow = {B}
    elif change == "owner":
        c.host.sovereign = None
    elif change == "bot":
        rt.bot_id = "another"
    elif change == "group":
        rt.group_id = "402"
    elif change == "private":
        rt.scope_kind = "private"
    assert not read(c)["available"] and not read(c, "101")["available"]
    assert len(c.fish.calls) == 4


@pytest.mark.parametrize("source", ["m-101", "part-0", "quote", "metadata"])
def test_recall_any_fragment_or_quote_hides_current_history_and_trend(case, source):
    c = case
    rt = capture(c, count=2, parent="quote")
    assert read(c, "101")["available"]
    if source == "metadata":
        rt.dag.get_node("part-0").metadata["recalled"] = True
    else:
        rt.mark_recalled(source)
    assert read(c) == read(c, "101") == {"available": False, "reason": "recalled", "data": {}}
    c.fish.tick["tick_ts"] += 1
    capture(c, "102")
    assert len(read(c)["data"]["trend"]) == 1
    assert not read(c, "101")["available"]
    rt.mark_recalled("m-102")
    assert not read(c)["available"]


@pytest.mark.parametrize("action", ["epoch", "reset", "drop", "evict"])
def test_reset_and_message_id_reuse_never_resurrect_evidence(case, action):
    c = case
    rt = capture(c)
    if action == "epoch":
        rt.invalidate()
    elif action == "reset":
        rt.reset_conversation_state()
    elif action == "drop":
        c.registry.drop(A)
    else:
        rt.dag.nodes.pop("m-101")
    prepare(c)
    assert not read(c)["available"] and not read(c, "101")["available"]
    capture(c, "102")
    assert len(read(c)["data"]["trend"]) == 1 and not read(c, "101")["available"]


@pytest.mark.parametrize("bad", ["missing", "author", "synthetic", "old_epoch", "incomplete", "recalled"])
def test_refuse_unattributed_evidence_without_changing_reply(case, bad):
    c = case
    rt = prepare(c)
    node = rt.dag.get_node("m-101")
    if bad == "missing":
        c.event.message_obj = None
    elif bad == "author":
        node.user_id = "someone_else"
    elif bad == "synthetic":
        node.metadata["platform_message_id"] = False
    elif bad == "old_epoch":
        rt.invalidate()
    elif bad == "incomplete":
        node.metadata.update(turn_index=1, message_count=2)
    elif bad == "recalled":
        rt.mark_recalled("m-101")
    assert "稍显轻快" in baseline.logic_lines(c.core, c.event, A, c.now)[-1]
    assert not read(c)["available"] and not read(c, "101")["available"]


def test_ambiguous_trace_is_not_latest_turn(case):
    c = case
    capture(c)
    capture(c, mid="other-message")
    assert read(c, "101")["reason"] == "ambiguous_trace"
    capture(c, mid="other-message")
    assert read(c, "101")["reason"] == "ambiguous_trace"
    c.host._sessions[A].reset_conversation_state()
    c.fish.mood["drives"]["joy"] = 33
    capture(c)
    assert read(c, "101")["data"]["emotion"]["dimensions"]["joy"] == 33


@pytest.mark.parametrize("change", ["epoch", "persona", "trace", "scope", "silence", "recall"])
def test_changed_source_during_bridge_is_not_published(case, change):
    c = case
    rt = prepare(c)
    original = c.fish.emotion_snapshot

    def mutate(**query):
        if change == "epoch":
            rt.invalidate()
        elif change == "persona":
            c.core.cfg["persona_id"] = "Q"
        elif change == "trace":
            c.event.set_extra("sovereign_trace", "102")
        elif change == "scope":
            c.core.cfg["baseline_enabled"] = False
        elif change == "silence":
            c.event._sovereign_boundary_silence = True
        else:
            rt.mark_recalled("m-101")
        return original(**query)

    c.fish.mood["drives"]["joy"] = 20
    c.fish.emotion_snapshot = mutate
    baseline.logic_lines(c.core, c.event, A, c.now)
    c.core.cfg.update(persona_id="P", baseline_enabled=True)
    assert not read(c)["available"] and not read(c, "101")["available"] and not read(c, "102")["available"]
    assert len(c.fish.calls) == 3


def test_bounded_session_and_turn_eviction(case):
    c = case
    for i in range(panel.MAX_TURNS + 3):
        c.fish.tick.update(tick_ts=c.now - 200 + i, tick_id=f"tick-{i}")
        capture(c, str(i))
    assert len(read(c)["data"]["trend"]) == panel.MAX_TURNS
    assert not read(c, "2")["available"] and read(c, "3")["available"]
    for i in range(panel.MAX_SESSIONS):
        capture(c, umo=f"platform-{i}:GroupMessage:42")
    assert not read(c)["available"] and len(c.core._panel_emotion) == panel.MAX_SESSIONS


@pytest.mark.parametrize("target", ["bind", "record", "_project"])
def test_panel_failure_cannot_change_the_tone_or_call_budget(case, monkeypatch, target):
    c = case
    monkeypatch.setattr(bridge if target == "_project" else panel, target, Mock(side_effect=ValueError(SECRET)))
    capture(c)
    assert "稍显轻快" in c.lines[-1] and len(c.fish.calls) == 4
    assert not read(c)["available"]


@pytest.mark.asyncio
async def test_real_sdk_event_uses_generated_trace_and_never_adds_model_calls(case, monkeypatch):
    from astrbot.core.platform.astr_message_event import AstrMessageEvent, MessageType

    c = case
    msg = NS(type=MessageType.GROUP_MESSAGE, message=[], message_id="origin", self_id="bot", group_id="42",
             sender=NS(nickname="甲", user_id="a"))
    event = AstrMessageEvent("早呀", msg, NS(id="one", name="one", support_proactive_message=True), "42")
    rt = c.registry.get_or_create(A, group_id="42", umo=A, bot_id="bot")
    rt.dag.add_message("origin", "a", SECRET, c.now, metadata={"platform_message_id": True})
    invoke = AsyncMock(return_value="回谁：甲\n工具事实：无\n要表达：问好\n语气方向：轻松")
    monkeypatch.setattr(logic, "run", invoke)
    await c.core.prepare_for_turn(event, A, c.now)
    trace = event.get_extra("sovereign_trace")
    assert trace and read(c, trace)["available"] and read(c)["available"]
    invoke.assert_awaited_once()
    stage = invoke.await_args.args[3]
    assert stage.scene.count("稍显轻快") == 1 and "joy" not in stage.scene and SECRET not in stage.scene
    assert len(c.fish.calls) == 4
    c.core.context.send_message.assert_not_called()
