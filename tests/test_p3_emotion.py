"""Turn-scoped handoff using the offline Fish Heart and real session fixtures."""
from __future__ import annotations

from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.sovereign import baseline, fish_heart_bridge as bridge, logic
from astrbot_plugin_sovereign.core.sovereign import panel_emotion as panel
from .test_fish_heart_bridge import A, B, SECRET, Fish, turn  # noqa: F401
from .test_panel_emotion import case, capture, prepare, read  # noqa: F401


def handoff(c, umo=A):
    return panel.turn_snapshot(c.core, c.event, umo=umo)


def again(c, umo=A):
    return baseline.logic_lines(c.core, c.event, umo, c.now)


def test_passive_handoff_and_same_turn_local_reaction(case, monkeypatch):
    c = case
    state = c.core.rt.state(A, c.now)
    labels = Mock(wraps=state.affect.labels)
    monkeypatch.setattr(state.affect, "labels", labels)
    capture(c)
    labels.assert_called_once_with(c.now)
    initial = read(c, "101")
    assert initial["data"]["decision"] == dict(local_affect_count=0, external_source="emotion",
                                               external_cue="稍显轻快", reason="tone_cue", reused=False)
    with monkeypatch.context() as m:
        forbidden = Mock(side_effect=AssertionError("passive read"))
        for target, name in ((bridge, "_call"), (bridge, "_service"), (c.core.rt, "state"),
                             (baseline.member_boundary, "dispatch_targets_current")):
            m.setattr(target, name, forbidden)
        copy = handoff(c)
        assert copy == initial
        copy["data"]["emotion"]["dimensions"].clear()
        copy["data"]["decision"]["external_cue"] = SECRET
        assert handoff(c) == initial
        forbidden.assert_not_called()
    state.affect.bump(c.now, warmth=-0.7)
    c.fish.sleep.update(delayed=True)
    c.now += 1
    assert again(c) == state.hint_lines(c.now)
    d = handoff(c)["data"]
    assert d["observed_at"] == initial["data"]["observed_at"]
    assert d["decision"] == dict(local_affect_count=1, external_source=None, external_cue=None,
                                  reason="local_affect", reused=True)
    assert d["fallback_reason"] == "local_affect" and not d["sleep"]["delayed"]
    assert len(c.core._panel_emotion[A]) == 1 and len(read(c)["data"]["trend"]) == 1
    assert [x[0] for x in c.fish.calls] == ["tick", "sleep", "emotion", "tick"]
    assert state.snapshot()["baseline"] == {}


@pytest.mark.parametrize("sleep,cue", [({"state": "asleep", "asleep": True}, "带点困意"),
                                       ({"delayed": True}, "语气放缓")])
def test_sleep_wins_but_local_lines_and_both_channels_survive(case, sleep, cue):
    c = case
    state = c.core.rt.state(A, c.now)
    state.affect.bump(c.now, warmth=-0.7)
    c.fish.sleep.update(sleep)
    capture(c)
    assert c.lines == again(c) == state.hint_lines(c.now) + [
        f"仅供语气方向参考：{cue}，以本轮反应为准，不推断事实或对象"]
    d = read(c, "101")["data"]
    assert d["decision"] == dict(local_affect_count=1, external_source="sleep", external_cue=cue,
                                  reason="sleep_priority", reused=True)
    assert d["emotion"]["mood"] == "稍显轻快" and d["fallback_reason"] is None
    assert len(c.fish.calls) == 4


@pytest.mark.parametrize("channel", ["tick", "sleep", "mood", "recheck", "heartbeat"])
def test_earliest_deadline_inclusive_no_renewal(case, channel):
    c = case
    start = c.now
    almost_old = start - bridge.MAX_QUERY_AGE + 1
    if channel == "heartbeat":
        c.fish.tick["tick_ts"] = start - bridge.MAX_TICK_AGE + 1
    elif channel == "recheck":
        original = c.fish.heartbeat_snapshot

        def heartbeat(**query):
            data = original(**query)
            if len(c.fish.calls) == 4:
                data["ts"] = almost_old
            return data

        c.fish.heartbeat_snapshot = heartbeat
    else:
        getattr(c.fish, channel)["ts"] = almost_old
    capture(c)
    d = handoff(c)["data"]
    assert min(d["query_expires_at"], d["expires_at"]) == start + 1
    c.now += 1
    assert "稍显轻快" in again(c)[-1] and handoff(c)["data"]["observed_at"] == start
    c.now += .01
    reason = "heartbeat_expired" if channel == "heartbeat" else "query_expired"
    assert handoff(c) == dict(available=False, reason=reason, data={})
    assert again(c) == c.core.rt.state(A, c.now).hint_lines(c.now)
    history = read(c)
    assert history["available"] is (channel != "heartbeat")
    assert history["data"]["fallback_reason"] == reason and len(c.fish.calls) == 4


@pytest.mark.parametrize("failure,reason,count", [("neutral", "no_tone_cue", 3),
                                                  ("heartbeat", "heartbeat_unavailable", 1),
                                                  ("missing", "service_unavailable", 0)])
def test_no_retries_for_neutral_or_unavailable_results(case, failure, reason, count):
    c = case
    if failure == "neutral":
        c.fish.mood["drives"]["joy"] = 2
    elif failure == "heartbeat":
        c.fish.tick["state"] = "idle"
    else:
        c.core.context.get_registered_star.return_value = None
    capture(c)
    assert c.lines == again(c) == c.core.rt.state(A, c.now).hint_lines(c.now)
    d = read(c, "101")["data"]
    assert d["decision"]["external_source"] is None and d["decision"]["reason"] == reason
    assert len(c.fish.calls) == count


@pytest.mark.parametrize("change", ["origin", "persona", "override", "trace", "message", "recall",
                                    "epoch", "shadow", "silence", "bot", "clock"])
def test_handoff_never_uses_unrelated_or_disallowed_evidence(case, change):
    c = case
    rt = capture(c, count=2)
    if change == "origin":
        c.event.unified_msg_origin = B
    elif change == "persona":
        c.core.cfg["persona_id"] = "Q"
    elif change == "override":
        c.core.cfg["persona_text"] = SECRET
    elif change == "trace":
        c.event.set_extra("sovereign_trace", "102")
    elif change == "message":
        prepare(c, mid="other")
    elif change == "recall":
        rt.mark_recalled("part-0")
    elif change == "epoch":
        rt.invalidate()
    elif change == "shadow":
        c.host.shadow_mode = True
    elif change == "silence":
        c.event._sovereign_boundary_silence = True
    elif change == "bot":
        rt.bot_id = "different"
    else:
        c.now -= bridge.CLOCK_SKEW + 1
    assert not handoff(c)["available"] and not handoff(c)["data"]
    assert len(c.fish.calls) == 4


def test_new_turn_and_full_umo_never_share_cues(case):
    c = case
    capture(c)
    c.fish.sleep.update(delayed=True)
    capture(c, umo=B)
    assert "语气放缓" in again(c, B)[-1] and not handoff(c)["available"]
    c.fish.sleep.update(delayed=False)
    c.fish.mood["drives"]["fatigue"] = 90
    capture(c, "102")
    assert "略显疲倦" in again(c)[-1]
    assert read(c, "101")["data"]["decision"]["external_cue"] == "稍显轻快"
    assert len(c.fish.calls) == 12


@pytest.mark.parametrize("change", ["reload", "disabled", "caps"])
def test_recheck_service_identity_and_permissions_without_snapshot_retry(case, change):
    c = case
    capture(c)
    if change == "reload":
        c.core.context.get_registered_star.return_value.star_cls = Fish(c.now)
    elif change == "disabled":
        c.event.plugins_name = []
    else:
        c.fish.caps["multi_persona"] = False
    assert again(c) == c.core.rt.state(A, c.now).hint_lines(c.now)
    reason = "snapshot_changed" if change == "caps" else "service_changed"
    assert read(c)["data"]["fallback_reason"] == reason and len(c.fish.calls) == 4
    assert handoff(c) == dict(available=False, reason=reason, data={})


def test_reused_observation_cannot_leak_previous_channel_data(case):
    c = case
    out = bridge.Observation()
    args = dict(umo=A, persona_id="P", now=c.now, observation=out)
    assert bridge.read(c.core.context, c.event, **args).mood and out.emotion
    c.fish.tick["state"] = "idle"
    assert bridge.read(c.core.context, c.event, **args) == bridge.Tone()
    assert out.reason == "heartbeat_unavailable" and out.emotion is out.sleep is out.query_expires_at is None
    assert out.tick_ts is out.tick_source is None and not out.rechecked


@pytest.mark.parametrize("change", ["trace", "message", "persona_text", "recall", "epoch"])
def test_change_during_read_cannot_apply_or_publish_the_old_cue(case, change):
    c = case
    rt = prepare(c)
    original = c.fish.emotion_snapshot

    def changed(**query):
        if change == "trace":
            c.event.set_extra("sovereign_trace", "999")
        elif change == "message":
            prepare(c, mid="other")
        elif change == "persona_text":
            c.core.cfg["persona_text"] = SECRET
        elif change == "recall":
            rt.mark_recalled("m-101")
        else:
            rt.invalidate()
        return original(**query)

    c.fish.emotion_snapshot = changed
    assert again(c) == c.core.rt.state(A, c.now).hint_lines(c.now)
    assert not read(c)["available"] and not handoff(c)["available"]


def test_recheck_cannot_rewrite_an_already_observed_channel(case):
    c = case
    heartbeat = c.fish.heartbeat_snapshot

    def change(**query):
        data = heartbeat(**query)
        if len(c.fish.calls) == 4:
            c.fish.mood["drives"]["joy"] = 1
            c.fish.sleep.update(asleep=True, state="asleep")
        return data

    c.fish.heartbeat_snapshot = change
    c.fish.sleep_snapshot = lambda **_: c.fish.calls.append(("sleep", "P", A)) or c.fish.sleep
    capture(c)
    assert c.fish.mood["drives"]["joy"] == 1 and c.fish.sleep["asleep"]
    d = handoff(c)["data"]
    assert d["emotion"]["dimensions"]["joy"] == 86 and not d["sleep"]["asleep"]
    assert d["decision"]["external_cue"] == "稍显轻快"


def test_unattributed_or_ambiguous_trace_never_becomes_a_handoff(case):
    c = case
    capture(c, None)
    assert "稍显轻快" in c.lines[-1] and not handoff(c)["available"]
    capture(c, "101")
    capture(c, "101", mid="other")
    assert read(c)["reason"] == "ambiguous_trace" and not handoff(c)["available"]
    assert "decision" not in read(c)["data"]


@pytest.mark.asyncio
async def test_real_logic_assembly_exposes_only_the_existing_cue(case, monkeypatch):
    c = case
    prepare(c)
    c.fish.sleep.update(delayed=True)
    run = AsyncMock(return_value="回谁：甲\n工具事实：无\n要表达：问好\n语气方向：自然")
    monkeypatch.setattr(logic, "run", run)
    await c.core.prepare_for_turn(c.event, A, c.now)
    run.assert_awaited_once()
    stage = run.await_args.args[3]
    assert stage.scene.count("语气放缓") == 1 and "稍显轻快" not in stage.scene
    assert handoff(c)["data"]["decision"]["external_source"] == "sleep"
    req = c.core.take_exit_request(c.event)
    assert c.core.merge_apply_prompt(c.event, req) and "语气放缓" not in req.prompt
    for marker in (SECRET, "sleep_priority", "external_cue", "boot:4", "joy", "query_expires_at"):
        assert marker not in stage.scene + stage.system_prompt + req.prompt + req.system_prompt
    assert len(c.fish.calls) == 4
    c.core.context.send_message.assert_not_called()
