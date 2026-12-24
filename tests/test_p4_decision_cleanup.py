"""Check the retired online paths against the existing turn pipeline."""

import pytest

from astrbot_plugin_sovereign.core import sovereign
from astrbot_plugin_sovereign.core.reply_diversity import resolve_diversity_mode
from .test_persona_model import model_plugin as model_plugin, flush, drain
from .test_plugin_lifecycle import MockEvent


def test_speech_helpers_have_no_single_call_generation_path():
    assert "compose" not in sovereign.__all__
    assert not hasattr(sovereign.composer, "compose_prompt")
    assert not hasattr(sovereign, "compose")
    assert sovereign.composer.PROMPT_SYSTEM
    parts = sovereign.split_bubbles("**重点**是 " + "甲" * 200, max_bubbles=3, max_chars=32)
    speech = sovereign.Speech(bubbles=parts)
    assert speech.ok and len(parts) == 3 and speech.chars == 204
    assert "".join(parts) == "重点是 " + "甲" * 200
    assert all(len(x) <= 32 for x in parts[:-1])
    assert sovereign.split_bubbles("  ") == []
    assert sovereign.split_bubbles("ab", max_chars=0) == []
    assert sovereign.split_bubbles("ab", max_bubbles=0) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("per_room", [False, True])
async def test_old_selection_cannot_schedule_an_extra_draft_or_judge(model_plugin, per_room):
    plugin, bridge = model_plugin
    event = MockEvent("今天有什么趣事", message_id="casual")
    plugin.config.update(
        diversity_mode="guarded_retry" if per_room else "multi_candidate",
        diversity_group_overrides=[event.unified_msg_origin + "=multi_candidate"] if per_room else [],
        multi_candidate_count=3, multi_candidate_judge_provider="unused-judge",
    )
    plugin._sync_runtime_from_config()
    resolved = []
    lookup = plugin.context.get_provider_by_id

    def record(provider):
        resolved.append(provider)
        return lookup(provider)

    plugin.context.get_provider_by_id = record
    try:
        assert resolve_diversity_mode(plugin._runtime_config, event.unified_msg_origin) == "cache_strict"
        assert not any(k.startswith("multi_candidate") for k in plugin.get_config_panel()["effective"])
        await plugin.on_group_message(event)
        await flush(plugin, event)
        await drain(plugin)
        assert len(bridge.requests) == len(event.replies_sent) == 1
        assert bridge.commits == [bridge.response]
        assert "unused-judge" not in resolved
    finally:
        await plugin.terminate()


@pytest.mark.asyncio
async def test_guarded_collision_never_schedules_a_second_model(model_plugin, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock
    from astrbot_plugin_sovereign.core.reply_diversity import ReplyDiversityTracker

    plugin, bridge = model_plugin
    from astrbot_plugin_sovereign.core import reply_diversity
    # The shared fixture normally chooses a focused task. Feed a casual turn
    # here so the collision detector runs rather than exercising task bypass.
    monkeypatch.setattr(reply_diversity, "extract_diversity_context",
                        lambda *args, **kw: reply_diversity.DiversityContext(
                            session_key=kw["session_key"], intent="banter", state="casual"))
    plugin.diversity_tracker = ReplyDiversityTracker()
    detector = Mock(return_value=SimpleNamespace(collided=True, retry_hint="must never retry"))
    monkeypatch.setattr(plugin.diversity_tracker, "check_collision", detector)
    event = MockEvent("今天有什么趣事", message_id="collision")
    plugin.config.update(diversity_mode="guarded_retry")
    plugin._sync_runtime_from_config()
    try:
        await plugin.on_group_message(event)
        await flush(plugin, event)
        await drain(plugin)
        assert len(bridge.requests) == len(event.replies_sent) == 1
        assert bridge.commits == [bridge.response]
        assert detector.call_count == 1
        assert len(plugin.diversity_tracker.get_window(event.unified_msg_origin).replies) == 1
    finally:
        await plugin.terminate()
