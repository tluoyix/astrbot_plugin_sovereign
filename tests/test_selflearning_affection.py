"""Jev scores are scoped to the current speaker and come from internal learning."""
import json
from types import SimpleNamespace as NS

import pytest

from astrbot_plugin_sovereign.core.integrations.affection import (
    AFFECTION_INSTRUCTIONS, normalize_affection,
)
from astrbot_plugin_sovereign.core.integrations.registry import IntegrationRegistry
from astrbot_plugin_sovereign.core.jev_decision import build_state
from astrbot_plugin_sovereign.core.turn_decision import MessageSnapshot, TurnContext
from .test_jev_decision_layer import jev_plugin as _jev_plugin
from .test_persona_model import drain, flush
from .test_plugin_lifecycle import At, MockEvent

jev_plugin = _jev_plugin


def registry_for(getter, *, name="astrbot_plugin_self_learning", config=None):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("affection reads must not invoke hooks, updates or legacy context")

    plugin = NS(db_manager=NS(get_user_affection=getter, update_user_affection=forbidden),
                plugin_config=config, inject_diversity_to_llm_request=forbidden,
                _hook_handler=object(), get_relationship_hints=forbidden)
    metadata = NS(name=name, star_cls=plugin, activated=True)
    return IntegrationRegistry(NS(get_all_stars=lambda: [metadata])), plugin


def score(group_id="group", user_id="user", level=80, maximum=100):
    return {"group_id": group_id, "user_id": user_id,
            "affection_level": level, "max_affection": maximum}


@pytest.mark.parametrize("level,maximum", [(0, 100), (-40, 100), (80, 100), (120, 200)])
def test_zero_negative_and_custom_scale_scores_are_preserved(level, maximum):
    result = normalize_affection(score(level=level, maximum=maximum), group_id="group", user_id="user")
    assert result["affection_level"] == level and result["max_affection"] == maximum


@pytest.mark.parametrize("change", [
    {"user_id": "other"}, {"group_id": "other"}, {"user_id": None}, {"group_id": None},
    {"affection_level": True}, {"affection_level": "80"}, {"affection_level": float("nan")},
    {"affection_level": float("inf")}, {"max_affection": 0}, {"max_affection": False},
    {"max_affection": float("inf")}, {"max_affection": 10 ** 1000},
    {"affection_level": 101}, {"affection_level": -101},
])
def test_invalid_or_foreign_score_is_unknown(change):
    assert normalize_affection({**score(), **change}, group_id="group", user_id="user") is None


def test_jev_validates_the_current_speaker_and_preserves_request_budget():
    turn = TurnContext("room", "user", "当前问题必须保留", (MessageSnapshot("m1", "user", ""),),
                       (), 0, 0, 0, False)
    state = build_state(turn, affection=score())
    assert state["affection"] == {"source": "self_learning", **score()}
    assert state["affection_policy"] == AFFECTION_INSTRUCTIONS
    assert "affection" not in build_state(turn, affection=score(user_id="other"))
    baseline = build_state(turn)
    bounded = build_state(turn, affection=score(), max_chars=len(json.dumps(baseline, ensure_ascii=False)))
    assert "affection" not in bounded and "affection_policy" not in bounded
    assert bounded["conversation"]["text"] == turn.text


@pytest.mark.parametrize("level", [80, 0, -40, None])
@pytest.mark.asyncio
async def test_internal_score_reaches_jev_without_external_reads(jev_plugin, level, monkeypatch):
    p, bridge = jev_plugin
    calls = []

    async def getter(group_id, user_id):
        calls.append((group_id, user_id))
        return score(group_id, user_id, level) if level is not None else None

    registry, _ = registry_for(getter)
    from astrbot_plugin_sovereign.core.integrations import dynamics_learning
    original = p.integrations
    monkeypatch.setattr(dynamics_learning, "affection", lambda *a: None if level is None else score("group", a[-1].context.author, level))
    p.integrations = registry
    try:
        event = MockEvent("帮我看看这个报错", message_id="affection", is_at_or_wake_command=True)
        await p.on_group_message(event)
        await flush(p, event)
        await drain(p)
        assert not calls
        state = p.jev.calls[-1]["state"]
        if level is None:
            assert "affection" not in state and "affection_policy" not in state
        else:
            assert state["affection"]["affection_level"] == level and state["affection"]["user_id"] == event.sender_id
        assert state["persona"] == bridge.persona.prompt
        assert "affection" not in bridge.requests[-1][0]
    finally:
        p.integrations = original
        await p.terminate()


@pytest.mark.asyncio
async def test_real_at_keeps_mandatory_reply_without_reading_affection(jev_plugin):
    p, bridge = jev_plugin
    calls = []

    async def getter(*args):
        calls.append(args)
        return score(level=-100)

    registry, _ = registry_for(getter)
    original = p.integrations
    p.integrations = registry
    try:
        event = MockEvent("帮我看看这个报错", message_id="mandatory-affection", components=[At("bot_42")])
        await p.on_group_message(event)
        await flush(p, event)
        await drain(p)
        assert bridge.requests and event.replies_sent
        assert not p.jev.calls and not calls
    finally:
        p.integrations = original
        await p.terminate()
