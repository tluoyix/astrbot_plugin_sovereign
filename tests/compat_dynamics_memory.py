"""Run explicitly with a checkout of astrbot_plugin_dynamics_memory next to the plugin.

This historical contract requires the external plugin and fails if its API is missing.
The regular suite exercises Sovereign's own request and projection boundaries.
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from astrbot_plugin_sovereign.core.narrative import MANAGED_KEY
from .test_private_narrative_and_action_history import _private_friend_event


@pytest.mark.asyncio
async def test_external_managed_private_hook():
    from astrbot_plugin_dynamics_memory.core.narrative_api import is_managed_event
    from astrbot_plugin_dynamics_memory.core.event_handler import EventHandler

    ev = _private_friend_event("还记得昨晚吗", sender="1001", message_id="dm-mem-1")
    ev._sovereign_owned_request = True
    ev._cd_owned_original_input_v1 = True
    ev._extras[MANAGED_KEY] = {
        "scope": {
            "platform": "aiocqhttp",
            "umo": "aiocqhttp:FriendMessage:1001",
            "persona_id": "persona_v1",
            "instance_id": "persona_v1",
        },
        "turn_id": "t1",
        "bundle_id": "b1",
    }
    assert is_managed_event(ev) is True
    # Even an event whose get_extra is missing (dict-only _extras) is recognized
    bare_managed = SimpleNamespace(_extras={MANAGED_KEY: {"scope": {"umo": "aiocqhttp:FriendMessage:1001"}}})
    assert is_managed_event(bare_managed) is True
    # Dynamic MagicMock without explicit marker must remain False
    assert is_managed_event(MagicMock()) is False

    handler = EventHandler.__new__(EventHandler)
    handler.config_manager = MagicMock()
    handler._memory_recall = SimpleNamespace(handle_memory_recall=AsyncMock())
    handler._memory_reflection = SimpleNamespace(handle_memory_reflection=AsyncMock())

    req_managed = SimpleNamespace()
    await handler.handle_memory_recall(ev, req_managed)
    assert getattr(req_managed, "_lm_private_hook_outcome_v1", None) == "skipped_managed"
    handler._memory_recall.handle_memory_recall.assert_not_awaited()

    await handler.handle_memory_reflection(ev, SimpleNamespace())
    handler._memory_reflection.handle_memory_reflection.assert_not_awaited()
