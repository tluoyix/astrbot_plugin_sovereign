"""Only local evidence can change group atmosphere."""

from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.config import parse_runtime_config
from astrbot_plugin_sovereign.core.dashboard import snapshot_session
from astrbot_plugin_sovereign.core.vibe_analyzer import GroupChatMode, VibeAnalyzer
from .test_plugin_lifecycle import _plugin


@pytest.mark.parametrize("backend", ["jev", "llm"])
@pytest.mark.parametrize("retired", ["llm", "laya", "ouija", "", None])
def test_retired_mood_settings_cannot_select_a_provider(backend, retired):
    cfg, _ = parse_runtime_config({
        "participation_backend": backend, "decision_backend": "model",
        "vibe_llm_enabled": True, "vibe_backend": retired, "vibe_min_confidence": 0.01,
    })
    assert cfg.decision_backend == backend
    assert not cfg.vibe_llm_enabled and not hasattr(cfg, "vibe_backend")
    assert not hasattr(cfg, "vibe_min_confidence")


def test_one_room_read_drives_mode_and_tags_without_cross_session_changes():
    analyzer = VibeAnalyzer()
    analyzer.get_mode("a", current_time=0)
    transition = Mock()
    analyzer.on_mode_transition = transition
    for idx in range(12):
        analyzer.record_message("a", "哈哈", timestamp=1 + idx / 10, user_id=str(idx % 3))
    read = Mock(wraps=analyzer.tracker.get_telemetrics)
    analyzer.tracker.get_telemetrics = read
    seen = analyzer.get_atmosphere("a", current_time=3)
    assert seen.mode is GroupChatMode.FAST_BANTER
    read.assert_called_once()
    transition.assert_not_called()
    assert analyzer._current_modes["a"] is GroupChatMode.CHILL_FADE
    read.reset_mock()
    used = analyzer.get_atmosphere("a", current_time=3, commit=True)
    read.assert_called_once()
    assert used.mode == seen.mode and used.unique_speakers == 3
    assert used.scene_tags == tuple(used.energy.scene_tags)
    assert used.emotion_tags == tuple(used.energy.emotion_tags)
    transition.assert_called_once_with("a", "chill_fade", "fast_banter")
    assert analyzer.get_mode("a", current_time=3) == seen.mode
    assert analyzer.peek_mode("b", current_time=3) is GroupChatMode.CHILL_FADE
    transition.assert_called_once()


@pytest.mark.asyncio
async def test_dashboard_read_is_local_and_does_not_advance_session():
    plugin = _plugin({"vibe_backend": "laya", "vibe_llm_enabled": True})
    key = "mock:GroupMessage:room"
    try:
        runtime = plugin._get_or_create_runtime(key, group_id="room", umo=key, bot_id="bot")
        runtime.vibe_message_count = 7
        plugin.context.llm_generate = AsyncMock()
        plugin.jev.evaluate = AsyncMock()
        analyzer = plugin.vibe_analyzer
        read = Mock(wraps=analyzer.tracker.get_telemetrics)
        analyzer.tracker.get_telemetrics = read
        analyzer.set_mode(key, GroupChatMode.CHILL_FADE, source="manual")
        row = snapshot_session(plugin, key)
        read.assert_called_once()
        assert row["turn_count"] == 7 and row["mode_source"] == "manual"
        assert row["vibe_llm_snapshot_count"] == 0
        assert row["vibe_llm_snapshot_age"] is None and not row["vibe_llm_in_flight"]
        assert not hasattr(plugin, "_vibe_msg_counts")
        plugin.context.llm_generate.assert_not_awaited()
        plugin.jev.evaluate.assert_not_awaited()
    finally:
        await plugin.terminate()
