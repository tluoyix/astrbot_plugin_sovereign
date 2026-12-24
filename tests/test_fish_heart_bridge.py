"""Offline contract checks. All events and plugin instances are synthetic."""
from __future__ import annotations

import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.sovereign import (
    baseline, fish_heart_bridge as bridge, logic, runtime, state_machine,
)
from astrbot_plugin_sovereign.main import SovereignPlugin
from astrbot_plugin_sovereign.tests.test_sovereign_chain_merge import _Event

A = "one:GroupMessage:42"
B = "two:GroupMessage:42"
SECRET = "PRIVATE_PAYLOAD"
T = 1_800_000_000.0


class Fish:
    def __init__(self, now=T):
        self.caps = dict(enabled=True, multi_persona=True, sleep=True, emotion=True)
        self.tick = dict(enabled=True, state="completed", tick_id="boot:4",
                         tick_ts=now - 120, persona_id="P", ts=now, source="natural")
        self.sleep = dict(enabled=True, state="awake", asleep=False, delayed=False, ts=now)
        self.mood = dict(enabled=True, ts=now, mode="calm", mode_cn=SECRET,
                         identity={"name": SECRET}, should_be_quiet=False,
                         drives=dict(joy=86, stress=12, fatigue=20, attachment=100, intimacy=100),
                         extra_future_field=SECRET)
        self.calls = []

    def fish_heart_capabilities(self):
        return self.caps.copy()

    def heartbeat_snapshot(self, persona_id=None, umo=""):
        self.calls.append(("tick", persona_id, umo))
        return self.tick.copy()

    def emotion_snapshot(self, persona_id=None, umo=""):
        self.calls.append(("emotion", persona_id, umo))
        return self.mood.copy()

    def sleep_snapshot(self, persona_id=None, umo=""):
        self.calls.append(("sleep", persona_id, umo))
        return self.sleep.copy()


def env(now=T):
    fish = Fish(now)
    meta = NS(activated=True, star_cls=fish, name=bridge.PLUGIN, version="0.6.1")
    event = _Event("今天如何")
    event.unified_msg_origin = A
    ctx = NS(get_registered_star=Mock(return_value=meta), get_config=Mock(return_value={}),
             send_message=AsyncMock(side_effect=AssertionError))
    return ctx, event, meta, fish


def read(ctx, event, umo=A, pid="P"):
    return bridge.read(ctx, event, umo=umo, persona_id=pid, now=T)


def test_protocol_no_import_no_version_pin_no_side_effect():
    ctx, ev, meta, fish = env()
    for version in ("0.6.1", "0.6.2", "2.0-dev", None):
        meta.version = version
        assert read(ctx, ev) == bridge.Tone("稍显轻快")
        assert fish.calls[-4:] == [(kind, "P", A) for kind in ("tick", "sleep", "emotion", "tick")]
    ctx.get_registered_star.assert_called_with(bridge.PLUGIN)
    ctx.get_config.assert_called_with(umo=A)
    assert not ev._extras and not ev.is_stopped()
    ctx.send_message.assert_not_called()


@pytest.mark.parametrize("bad", [
    {"enabled": False}, {"enabled": "true"}, {"tick_id": ""}, {"state": "idle"},
    {"state": "running"}, {"state": "error"}, {"tick_ts": 0}, {"tick_ts": True},
    {"tick_ts": T - bridge.MAX_TICK_AGE - 1}, {"tick_ts": T + 60},
    {"tick_ts": float("inf")}, {"ts": T - 35}, {"ts": float("nan")},
    {"persona_id": "other"}, {"persona_id": ""}, {"umo": B},
])
def test_invalid_heartbeat_never_reads_emotions(bad):
    ctx, ev, _, fish = env()
    fish.tick.update(bad)
    assert read(ctx, ev) == bridge.Tone()
    assert fish.calls == [("tick", "P", A)]


@pytest.mark.parametrize("field", ["fish_heart_capabilities", "heartbeat_snapshot", "emotion_snapshot"])
@pytest.mark.parametrize("failure", ["missing", "bad", "error", "async", "old_signature"])
def test_optional_protocol_fails_locally(field, failure):
    ctx, ev, _, fish = env()
    target = {"missing": None, "bad": Mock(return_value=[SECRET]),
              "error": Mock(side_effect=ValueError(SECRET)), "async": AsyncMock(),
              "old_signature": lambda required: {}}[failure]
    setattr(fish, field, target)
    assert read(ctx, ev) == bridge.Tone()
    if failure == "async":
        target.assert_not_called()
    if field == "emotion_snapshot":
        fish.sleep.update(state="asleep", asleep=True)
        assert read(ctx, ev) == bridge.Tone(rest="带点困意")


def test_no_unscoped_retry_or_global_default_for_unknown_persona():
    ctx, ev, _, fish = env()
    fish.emotion_snapshot = Mock(side_effect=TypeError("changed kwargs"))
    assert read(ctx, ev) == bridge.Tone()
    fish.emotion_snapshot.assert_called_once_with(persona_id="P", umo=A)
    fish.calls.clear()
    for pid in ("", "[%None]", " "):
        assert read(ctx, ev, pid=pid) == bridge.Tone()
    assert not fish.calls
    fish.caps.pop("multi_persona")
    assert read(ctx, ev) == bridge.Tone()


@pytest.mark.parametrize("who", ["ctx", "meta", "caps", "blocked", "profile", "event", "scope", "private"])
def test_scope_and_host_disables(who):
    ctx, ev, meta, fish = env()
    if who == "ctx":
        ctx.get_registered_star.side_effect = RuntimeError(SECRET)
    if who == "meta":
        meta.activated = False
    if who == "caps":
        fish.caps["enabled"] = False
    if who == "blocked":
        ctx.get_config.return_value = {"disabled_plugins": [bridge.PLUGIN]}
    if who == "profile":
        ctx.get_config.return_value = {"plugin_set": ["unrelated"]}
    if who == "event":
        ev.plugins_name = []
    if who == "scope":
        ev.unified_msg_origin = B
    if who == "private":
        ev.unified_msg_origin = "one:FriendMessage:42"
    assert read(ctx, ev, ev.unified_msg_origin if who == "private" else A) == bridge.Tone()
    assert not fish.calls


def test_disabled_then_reloaded_even_with_same_version_and_tick():
    ctx, ev, meta, old = env()
    assert read(ctx, ev).mood
    meta.activated = False
    assert read(ctx, ev) == bridge.Tone()
    meta.activated = True
    meta.star_cls = None
    assert read(ctx, ev) == bridge.Tone()
    new = meta.star_cls = Fish()
    new.mood["drives"]["fatigue"] = 83
    assert read(ctx, ev).mood == "略显疲倦"
    assert len(old.calls) == len(new.calls) == 4
    ctx.get_registered_star.return_value = None
    assert read(ctx, ev) == bridge.Tone()


@pytest.mark.parametrize("race", ["reload", "disable", "heartbeat", "permission", "caps"])
def test_change_during_snapshot_discards_result(race):
    ctx, ev, meta, fish = env()

    def change(**_):
        if race == "reload":
            meta.star_cls = Fish()
        elif race == "disable":
            meta.activated = False
        elif race == "heartbeat":
            fish.tick["tick_id"] = "new:5"
        elif race == "caps":
            fish.caps["emotion"] = False
        else:
            ev.plugins_name = ["other"]
        return fish.mood

    fish.emotion_snapshot = change
    assert read(ctx, ev) == bridge.Tone()


def test_no_stale_cross_session_or_cross_persona_cache():
    ctx, ev, _, fish = env()
    fish.mood.update(umo=A, persona_id="P")
    assert read(ctx, ev).mood
    ev.unified_msg_origin = B
    assert read(ctx, ev, B) == bridge.Tone()
    fish.mood.update(umo=B)
    fish.tick["persona_id"] = "Q"
    assert read(ctx, ev, B, "Q") == bridge.Tone()
    fish.mood.update(persona_id="Q")
    fish.mood["drives"].update(joy=5, stress=80)
    assert read(ctx, ev, B, "Q").mood == "语气收敛"
    assert fish.calls[-1] == ("tick", "Q", B)


def test_platform_group_mismatch_and_pre_heartbeat_data_are_rejected():
    ctx, ev, _, fish = env()
    ev.get_group_id = lambda: "142"
    assert read(ctx, ev) == bridge.Tone()
    assert not fish.calls
    ev.get_group_id = lambda: "42"
    fish.tick["tick_ts"] = T - 1
    fish.mood["ts"] = T - 15
    assert read(ctx, ev) == bridge.Tone()


@pytest.mark.parametrize("bad", [True, None, -1, 101, "85", float("inf"), float("nan")])
def test_never_render_untrusted_numbers_or_text(bad):
    ctx, ev, _, fish = env()
    fish.mood["drives"]["joy"] = bad
    assert read(ctx, ev) == bridge.Tone()


def test_optional_capabilities_and_query_age():
    ctx, ev, _, fish = env()
    fish.caps.update(sleep=False)
    fish.sleep_snapshot = Mock(side_effect=AssertionError)
    fish.mood["ts"] = T - 45
    assert read(ctx, ev) == bridge.Tone()
    fish.sleep_snapshot.assert_not_called()
    fish.caps.update(emotion=False, sleep=True)
    fish.emotion_snapshot = Mock(side_effect=AssertionError)
    fish.sleep_snapshot = Mock(return_value=dict(fish.sleep, delayed=True))
    assert read(ctx, ev).rest == "语气放缓"
    fish.emotion_snapshot.assert_not_called()
    fish.sleep_snapshot.return_value.update(umo=B)
    assert read(ctx, ev) == bridge.Tone()


def test_single_heart_has_only_general_tone():
    ctx, ev, _, fish = env()
    fish.caps.update(multi_persona=False)
    fish.tick["persona_id"] = ""
    fish.mood.update(expectation=100, blame=100, mode_cn=SECRET)
    assert read(ctx, ev) == bridge.Tone("稍显轻快")
    assert all(pid == "" and scope == A for _, pid, scope in fish.calls)
    fish.mood["drives"].update(joy=40)
    assert read(ctx, ev) == bridge.Tone()
    fish.tick["persona_id"] = "P"
    assert read(ctx, ev) == bridge.Tone()


def test_no_old_file_or_persisted_tone_even_with_unexpired_six_hour_cache():
    old = dict(baseline=dict(label=SECRET, axes={"joy": 70}, ttl_seconds=21600, fetched_ts=T),
               energy=76, energy_ts=T, affect={"warmth": 0.4}, affect_ts=T)
    state = state_machine.SovereignState.restore(old, T)
    assert state.energy.value == 76 and state.affect.warmth == 0.4
    assert not state.baseline.label_or_empty(T)
    state.baseline.set(SECRET, {"joy": 79}, T)
    assert SECRET not in str(state.hint_lines(T)) + str(state.snapshot())
    assert not hasattr(runtime.SovereignCore, "_fish_path")


@pytest.fixture
def turn(tmp_path, monkeypatch):
    now = time.time()
    ctx, ev, meta, fish = env(now)
    monkeypatch.setattr(runtime, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(runtime, "ADJ_LOG", tmp_path / "adj.log")
    monkeypatch.setattr(runtime, "PLUGIN_DIR", tmp_path)
    core = runtime.SovereignCore(ctx, {
        "sovereign_mode": "takeover", "sovereign_dry_run": False, "sovereign_persona_id": "P",
        "sovereign_group_allow": [A], "sovereign_planner_enabled": False,
        "sovereign_persona_inject_logic": "逻辑", "sovereign_persona_inject_language": "语言",
    })
    core.expression_host = NS(
        sovereign=core, _shutting_down=False, shadow_mode=False, _runtime_config=NS(peer_shadow_sessions=()),
        is_group_takeover_enabled=lambda gid: gid == "42", is_session_shadow_mode=lambda *a, **k: False,
    )
    return core, ev, fish, now


@pytest.mark.parametrize("reason", ["switch", "off", "shadow", "dry", "observer", "session",
                                    "group", "foreign", "silence", "owner", "private", "boundary"])
def test_no_queries_in_excluded_turns(turn, reason, monkeypatch):
    core, ev, fish, now = turn
    host = core.expression_host
    if reason == "switch":
        core.cfg["baseline_enabled"] = False
    if reason == "off":
        core.cfg["mode"] = "off"
    if reason == "shadow":
        host.shadow_mode = True
    if reason == "dry":
        core.cfg["dry_run"] = True
    if reason == "observer":
        host._runtime_config.peer_shadow_sessions = (A,)
    if reason == "session":
        host.is_session_shadow_mode = lambda *a, **kw: True
    if reason == "group":
        host.is_group_takeover_enabled = lambda _: False
    if reason == "foreign":
        ev.unified_msg_origin = B
    if reason == "silence":
        ev._sovereign_boundary_silence = True
    if reason == "owner":
        host.sovereign = None
    if reason == "private":
        ev.unified_msg_origin = "one:FriendMessage:42"
    if reason == "boundary":
        monkeypatch.setattr(baseline.member_boundary, "dispatch_targets_current", lambda *args: False)
    scope = ev.unified_msg_origin
    assert baseline.logic_lines(core, ev, scope, now) == core.rt.state(scope, now).hint_lines(now)
    core.context.get_registered_star.assert_not_called()
    assert not fish.calls


def test_local_reaction_survives_and_sleep_wins_over_cheerfulness(turn):
    core, ev, fish, now = turn
    state = core.rt.state(A, now)
    state.affect.bump(now, warmth=-0.7)
    local = state.hint_lines(now)
    assert baseline.logic_lines(core, ev, A, now) == local
    fish.sleep.update(asleep=True, state="asleep")
    assert baseline.logic_lines(core, ev, A, now) == local + [
        "仅供语气方向参考：带点困意，以本轮反应为准，不推断事实或对象"
    ]
    assert state.hint_lines(now) == local and state.snapshot()["baseline"] == {}


@pytest.mark.parametrize("change", [{"persona_id": "Q"}, {"baseline_enabled": False}])
def test_synchronous_config_change_during_lookup(turn, change):
    core, ev, fish, now = turn
    original = fish.emotion_snapshot

    def altered(**kwargs):
        core.cfg.update(change)
        return original(**kwargs)

    fish.emotion_snapshot = altered
    assert baseline.logic_lines(core, ev, A, now) == core.rt.state(A, now).hint_lines(now)
    assert any(kind == "emotion" for kind, *_ in fish.calls)


@pytest.mark.asyncio
async def test_one_logic_scene_and_language_brief_no_extra_calls_or_world_projection(turn, monkeypatch):
    core, ev, fish, now = turn
    SovereignPlugin._suppress_native_llm(core.expression_host, ev)
    assert ev._sovereign_blocks_native
    ev.set_extra("sovereign_peer_hint", "对象提示")
    brief = "回谁：甲\n工具事实：无\n要表达：打招呼\n语气方向：稍显轻快"
    run = AsyncMock(return_value=brief)
    monkeypatch.setattr(logic, "run", run)
    monkeypatch.setattr(core, "_ask_planner", AsyncMock(side_effect=AssertionError))
    projection = Mock(side_effect=AssertionError("unexpected eager world read"))
    monkeypatch.setattr(core, "internal_world", NS(get_reply_extra=projection))
    await core.prepare_for_turn(ev, A, now)
    await core.prepare_for_turn(ev, A, now)
    run.assert_awaited_once()
    stage = run.await_args.args[3]
    assert stage.scene.count("稍显轻快") == 1 and "对象提示" in stage.scene
    assert "稍显轻快" not in stage.system_prompt
    assert "get_dynamics_world_state" in stage.system_prompt
    req = core.take_exit_request(ev)
    assert core.merge_apply_prompt(ev, req) and req.prompt.endswith(brief)
    assert req.prompt.count("稍显轻快") == 1 and not req.func_tool and not req.contexts
    assert not req.extra_user_content_parts and "仅供语气方向参考" not in req.prompt
    for marker in (SECRET, "boot:4", "attachment", "intimacy", "86", "joy"):
        assert marker not in stage.scene + stage.system_prompt + req.prompt + req.system_prompt
    assert len(fish.calls) == 4 and not core.take_exit_request(ev)
    projection.assert_not_called()
    core.context.send_message.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [True, False])
async def test_real_sdk_event_with_offline_flush(turn, monkeypatch, available):
    import asyncio

    from astrbot.core.platform.astr_message_event import AstrMessageEvent, MessageType
    from astrbot_plugin_sovereign.core.turn_pipeline import _PreparedTurn

    core, _, fish, now = turn
    msg = NS(type=MessageType.GROUP_MESSAGE, message=[], self_id="bot", group_id="42",
             sender=NS(nickname="甲", user_id="a"))
    event = AstrMessageEvent("早呀", msg, NS(id="one", name="one", support_proactive_message=True), "42")
    assert event.unified_msg_origin == A
    if not available:
        fish.tick["state"] = "idle"
    session = NS(state_lock=asyncio.Lock(), touch=Mock(), generation_task=None)
    result = NS(session_id=A, last_event=event, metadata={"native_pipeline": True})
    prepared = object.__new__(_PreparedTurn)
    prepared.node = NS(metadata={})
    prepared.explicit_platform = True
    host = core.expression_host
    host._sessions = {A: session}
    host._metric = Mock()
    host.debounce = NS(is_result_current=lambda r: True, finish_result=Mock(), release_result_media=Mock())
    host.time_service = NS(time=time.monotonic, wall_time=lambda: now)
    host._persona_mode = lambda: True
    host._prepare_turn_locked = lambda r: prepared
    host._prepared_turn_current = lambda _: True
    host._finish_turn_locked = lambda _: result.metadata.update(merge_speak=True)
    host._suppress_native_llm = SovereignPlugin._suppress_native_llm.__get__(host)
    host._enrich_topic_background = Mock()
    host._create_background_task = Mock()

    async def offline_logic(_core, _event, _scope, stage, trace):
        assert event._sovereign_blocks_native and not session.state_lock.locked()
        assert ("稍显轻快" in stage.scene) is available
        tone = "轻松" if "稍显轻快" in stage.scene else "自然"
        return "回谁：甲\n工具事实：无\n要表达：问好\n语气方向：" + tone

    run = AsyncMock(side_effect=offline_logic)
    monkeypatch.setattr(logic, "run", run)
    await SovereignPlugin.on_turn_flushed(host, result)
    run.assert_awaited_once()
    req = core.take_exit_request(event)
    assert req is not None and core.merge_apply_prompt(event, req)
    assert req.prompt.endswith("语气方向：" + ("轻松" if available else "自然"))
    assert req.func_tool is None and not req.contexts and "仅供语气方向参考" not in req.prompt
    core.context.send_message.assert_not_called()


@pytest.mark.parametrize("change", ["disabled", "stopping", "missing", "replacement"])
def test_host_lifecycle_invalidates_previous_fish_sample(change):
    ctx, event, meta, fish = env()
    sample = bridge.Observation()
    tone = bridge.read(ctx, event, umo=A, persona_id="P", now=T, observation=sample)
    assert tone.mood and bridge.reuse_error(ctx, event, A, sample, tone) is None
    before = list(fish.calls)
    if change == "disabled":
        meta.enabled = False
    elif change == "stopping":
        fish._shutting_down = True
    elif change == "missing":
        ctx.get_registered_star.return_value = None
    else:
        meta.star_cls = Fish()
        meta.star_cls.emotion_snapshot = Mock(side_effect=RuntimeError("unavailable"))
    assert bridge.reuse_error(ctx, event, A, sample, tone) == "service_changed"
    assert read(ctx, event) == bridge.Tone()
    assert fish.calls == before
    ctx.send_message.assert_not_called()
