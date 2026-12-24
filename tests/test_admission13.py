"""No offline model, timer or platform can turn a stale opening into a send."""
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_sovereign.core.admission import Admission, anchor, opportunity_current
from astrbot_plugin_sovereign.core.daily_rhythm import DailyRhythmGate, STATE_BRIEF_WAKE
from astrbot_plugin_sovereign.core.dry_run import simulate_decision_dry_run
from astrbot_plugin_sovereign.core.runtime_persistence import export_runtime_state, restore_runtime_state
from .test_admin11_control import host, KEY
from .test_daily_rhythm import _cfg
from .test_p4_topic import _question, _NativeEventContext, NativeEvent, build_plain_chain, _plugin


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "new", "recalled", "quota", "failed"])
async def test_recheck_gap_at_host_send(change):
    p = _plugin({"daily_rhythm_enabled": False, "gap_fill_proactive_enabled": True,
                 "proactive_quota_enabled": True, "proactive_quota_per_topic": 1})
    ev = NativeEvent("嗯", sender_id="u", group_id="room", message_id="tip")
    key = ev.unified_msg_origin
    rt = p._get_or_create_runtime(key, group_id="room", umo=key, bot_id="bot_42")
    try:
        q = rt.dag.add_message("question", "u", "谁能帮忙？", timestamp=1)
        tip = rt.dag.add_message("tip", "u", "嗯", timestamp=70)
        decision = _question(p.decision_gate, q.text, "topic", session_id=key)
        anchor(rt, tip, decision, [q, tip])
        assert opportunity_current(p, rt, tip, decision)
        seed = _NativeEventContext(event=ev, epoch=rt.epoch, owner_user_id="u", gate=decision, trigger_node=tip)
        p._set_native_context((key, id(ev)), seed, overwrite=True)
        send = ev.send = AsyncMock(return_value=False if change == "failed" else "receipt")
        ev.set_result(build_plain_chain("我来帮忙"))
        await p.on_decorating_result(ev)
        if change == "new":
            await p.on_group_message(NativeEvent("已经处理好了", sender_id="v", group_id="room", message_id="answer"))
        elif change == "recalled":
            rt.mark_recalled("question")
        elif change == "quota":
            p.decision_gate.useful.note_proactive(key, gap_fingerprint="else", quota_topic="topic",
                                                  now=p.time_service.wall_time())
        await ev.send(ev.get_result())
        await p.after_message_sent(ev)
        assert send.await_count == int(change in {"none", "failed"})
        assert p.decision_gate.useful.quota_status(key, now=p.time_service.wall_time())["proactive_used"] == int(
            change in {"none", "quota"})
    finally:
        await p.terminate()


@pytest.mark.parametrize("block", ["cooling", "energy_block", "private", "none"])
def test_replay_uses_frozen_local_rule_without_side_effects(block):
    p = host()
    rt = p._get_or_create_runtime(KEY, group_id="42", umo=KEY, bot_id="bot")
    node = rt.dag.add_message("m", "user", "不可输出", timestamp=1)
    data = vars(Admission(False, False, False, False, True, False, True, False)).copy()
    if block != "none":
        data[block] = True
    node.metadata["local_admission"] = data
    before = deepcopy(node.metadata), deepcopy(p.sovereign.rt.snapshot_all())
    result = simulate_decision_dry_run(p, {"session_key": KEY, "msg_id": "m"})
    assert result["local_admission"]["allowed"] == (block == "none")
    assert result["baseline"]["should_speak"] is None
    assert "不可输出" not in str(result)
    assert (node.metadata, p.sovereign.rt.snapshot_all()) == before
    data["gate"] = 1
    assert simulate_decision_dry_run(p, {"session_key": KEY, "msg_id": "m"})["local_admission"] is None


def test_skip_and_successful_quota_survive_restart_and_expire(monkeypatch):
    options = dict(daily_rhythm_enabled=True, rhythm_timezone="Asia/Shanghai", rhythm_day_share_slots=1,
                   rhythm_skip_morning_hi_tonight=True)
    now = datetime(2026, 12, 31, 0, tzinfo=timezone.utc).timestamp()
    p, restored = host(**options), host(**options)
    for h in (p, restored):
        monkeypatch.setattr(h.time_service, "wall_time", lambda: now)
    p._get_or_create_runtime(KEY, group_id="42", umo=KEY, bot_id="bot")
    gate = p.decision_gate.rhythm
    args = dict(session_id=KEY, now=now, text="你好", cfg=p._runtime_config, gap_fill_candidate=True)
    share = gate.evaluate(**args)
    assert share.day_share
    assert gate.still_available(KEY, share, p._runtime_config, now)
    gate.note_spoke(KEY, verdict=share, now=now)
    restore_runtime_state(restored, export_runtime_state(p))
    gate = restored.decision_gate.rhythm
    assert not gate.evaluate(**args).day_share
    assert not gate.evaluate(session_id=KEY, now=now, text="早安", cfg=p._runtime_config).morning_hi
    assert gate.evaluate(session_id=KEY, now=now+86400, text="早安", cfg=p._runtime_config).morning_hi


def test_force_sleep_during_brief_wake_and_cross_room_isolation():
    now = datetime(2026, 12, 31, 1, tzinfo=timezone.utc).timestamp()
    gate = DailyRhythmGate()
    for key in ("a", "b"):
        sess = gate._ensure(key, now, timezone="UTC")
        sess.state = STATE_BRIEF_WAKE
        sess.brief_wake_until = now + 600
    forced = _cfg(rhythm_timezone="UTC", rhythm_force_sleep=True)
    normal = _cfg(rhythm_timezone="UTC")
    assert not gate.evaluate(session_id="a", now=now+1, text="帮我看看", explicit=True, cfg=forced).allow
    assert gate.evaluate(session_id="b", now=now+1, text="帮我看看", explicit=True, cfg=normal).allow
    assert gate._sessions["b"].brief_wake_until == now + 600
    assert not gate.evaluate(session_id="b", now=now+601, text="嗯", cfg=normal).allow
