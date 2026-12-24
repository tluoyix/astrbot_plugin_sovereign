"""Shared admission and optional context reviews must not duplicate intent calls."""
import asyncio
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_sovereign.core import setup_wizard
from astrbot_plugin_sovereign.core.admission import persona_floor
from astrbot_plugin_sovereign.core.jev_decision import decision_from_answers
from .test_budget12_transport import shared
from .test_setup_wizard_api import _MinimalContext, _FakeChatProvider
from .test_jev_decision_layer import jev_plugin, answers, flush, drain
from .test_context_completion import option
from .test_plugin_lifecycle import MockEvent, At
from .test_jev_decision import turn, answers as sample


@pytest.mark.asyncio
async def test_no_intent_retry_after_empty_lookup(jev_plugin):
    p, bridge = jev_plugin
    try:
        await p.save_config_values({"context_completion_enabled": True})
        p.jev.payload = answers(context_need=option("topic"))
        ev = MockEvent("你记得刚才说的事吗", message_id="no-history", components=[At("bot_42")])
        await p.on_group_message(ev)
        await flush(p, ev)
        await drain(p)
        assert len(p.jev.calls) == 1
        assert p._metrics["context_completion_attempted"] == 1
        assert len(bridge.requests) == 1 and bridge.requests[0][0]["response_plan"]["action"] == "clarify"
    finally:
        await p.terminate()


@pytest.mark.asyncio
async def test_probe_yields_to_other_room_and_records_once(monkeypatch):
    ctx = _MinimalContext()
    budget, rows = shared(ctx)
    provider = _FakeChatProvider(pid="shared")
    record = []
    monkeypatch.setattr(setup_wizard, "_record_probe_telemetry", lambda *a, **kw: record.append(kw))
    async with budget.slot("shared", "reply"):
        async with budget.slot("shared", "routing"):
            result = await setup_wizard._probe_chat_provider(ctx, "", provider, using_default=True, timeout=.05)
            assert result["status"] == "error" and not provider.calls
    result = await setup_wizard._probe_chat_provider(ctx, "", provider, using_default=True, timeout=1)
    assert result["status"] == "ok" and provider.calls == 1
    assert len(record) == 2 and not rows


@pytest.mark.parametrize("profile,learned,expect,source", [
    (25, None, True, "profile"), (90, None, False, "profile"),
    (90, 0, True, "learning"), (25, 95, False, "learning"), (90, float("nan"), False, "profile"),
])
def test_persona_floor_changes_only_legacy_questionnaire(profile, learned, expect, source):
    floor, origin = persona_floor({"reply_probability_threshold": profile}, learned)
    assert origin == source
    ctx = turn("m", explicit=False)
    state = sample(join={"type": "noul", "noul": .6})
    assert (decision_from_answers(ctx, state, join_floor=floor).action == "reply") is expect
    assert decision_from_answers(ctx, state, join_floor=.7).action == "ignore"
