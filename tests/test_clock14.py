"""World civil time, independent group wake windows and delayed schedule work."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace as NS

import pytest

from astrbot_plugin_sovereign.core.daily_rhythm import DailyRhythmGate
from astrbot_plugin_sovereign.core.sovereign.world_derive.services.schedule_rollover import enrich_daily_plan_with_llm
from astrbot_plugin_sovereign.core.sovereign.world_derive.services.persona_clock import PersonaClockService
from astrbot_plugin_sovereign.core.sovereign.world_derive.store import WorldSQLiteStore
from .test_daily_rhythm import _cfg
from .test_sovereign_world import _stub, _init_sub

NIGHT = datetime(2027, 1, 1, 23, 55, tzinfo=timezone.utc).timestamp()


@pytest.mark.asyncio
async def test_owned_world_and_two_rooms_share_time_not_sleep_state(tmp_path):
    stub = _stub()
    now = [NIGHT]
    from .test_bc_session import host_sessions
    stub._takeover_groups = ["1"]
    stub.cfg["persona_id"] = "test"
    stub.expression_host = host_sessions(["qq:GroupMessage:1"])
    stub.expression_host.time_service = NS(wall_time=lambda: now[0], time=lambda: 14.0)
    _, sub = await _init_sub(tmp_path, stub)
    try:
        service = sub.world.clock
        pid = "test"
        scope = {"platform": "qq", "umo": "qq:GroupMessage:1", "persona_id": pid, "instance_id": pid}
        gate = DailyRhythmGate()
        service.transition(pid, timezone="UTC", quiet_hours="23:50-06:00")
        service.advance_tick(pid)
        before = service.get_state(pid)
        assert before.updated_at == NIGHT and before.state == "sleep"
        assert sub.get_snapshot(scope)["availability"] == "asleep"
        assert sub.get_snapshot(dict(scope, umo="qq:GroupMessage:2"))["availability"] == "unknown"
        assert gate.evaluate(session_id="off", now=NIGHT, cfg=_cfg(daily_rhythm_enabled=False)).allow
        assert "off" not in gate._sessions
        for room in ("A", "B"):
            result = gate.evaluate(session_id=room, now=NIGHT, text="晚安",
                                   cfg=_cfg(rhythm_timezone="UTC", rhythm_force_sleep=True))
            assert not result.allow
        now[0] += 360
        args = dict(now=now[0], cfg=_cfg(rhythm_timezone="UTC"), text="能帮忙看看吗", quoted_bot=True)
        answer = gate.evaluate(session_id="A", **args)
        assert answer.action == "wake_reply"
        gate.note_spoke("A", verdict=answer, now=now[0])
        assert gate._sessions["A"].brief_wake_until == now[0] + 600
        assert gate._sessions["B"].brief_wake_until == 0
        assert service.get_state(pid).to_dict() == before.to_dict()
        now[0] += 601
        assert not gate.evaluate(session_id="A", now=now[0], text="嗯", cfg=args["cfg"]).allow
        assert gate._sessions["A"].brief_wake_until == 0
        service.advance_tick(pid)
        assert service.get_state(pid).plan_date == "2027-01-02"
        now[0] += 8 * 3600
        service.advance_tick(pid)
        assert sub.get_snapshot(scope)["availability"] == "available"
        assert service.note_interaction(pid).last_interaction_at == now[0]
        assert service.get_state(pid).updated_at == now[0]
    finally:
        await sub.terminate()


def test_fresh_clock_honors_config_and_explicit_event_timestamp(tmp_path):
    store = WorldSQLiteStore(tmp_path / "clock.db", wall_now=lambda: NIGHT)
    clock = PersonaClockService(store, default_tz="UTC", default_quiet_hours="off", wall_now=lambda: NIGHT)
    state = clock.get_state("p")
    assert (state.timezone, state.quiet_hours, state.updated_at) == ("UTC", "off", NIGHT)
    clock.transition("p", timezone="Asia/Tokyo", quiet_hours="00:00-08:00", now=0.0)
    assert clock.get_state("p").updated_at == 0.0
    clock.note_interaction("p", now=NIGHT-120)
    assert clock.get_state("p").updated_at == NIGHT-120
    assert clock.get_state("p").timezone == "Asia/Tokyo"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "rollover", "manual", "timezone"])
async def test_late_schedule_cannot_overwrite_newer_state(tmp_path, change):
    now = [NIGHT]
    store = WorldSQLiteStore(tmp_path / "clock.db", wall_now=lambda: now[0])
    clock = PersonaClockService(store, default_tz="UTC", wall_now=lambda: now[0])
    clock.transition("p", mood="calm")

    async def chat(*args, **kwargs):
        if change == "rollover":
            now[0] += 600
        if change == "manual":
            clock.transition("p", mood="edited")
        if change == "timezone":
            clock.transition("p", timezone="Asia/Tokyo")
        return json.dumps({"items": [{"start": f"0{i}:00", "end": f"0{i+1}:00", "activity": "读书"}
                                    for i in range(4)]})

    applied = await enrich_daily_plan_with_llm(NS(llm=NS(chat=chat)), clock, "p", now=NIGHT)
    assert applied is (change == "none")
    assert bool(clock.get_state("p").daily_plan) is applied
