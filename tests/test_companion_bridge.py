"""Legacy plugins must never receive turn data or delivery notifications."""

import asyncio
from types import SimpleNamespace as NS

import pytest

from astrbot_plugin_sovereign.core.mood_memory import MoodMemoryStore


def context(*plugins):
    return NS(get_all_stars=lambda: list(plugins))


def metadata(plugin, name="astrbot_plugin_self_learning", activated=True):
    return NS(name=name, star_cls=plugin, activated=activated)


class API:
    def get_approved_memories(self, *, umo, user_id, limit):
        return [{"tag": "calm", "umo": umo, "user_id": user_id}]


@pytest.mark.asyncio
async def test_relationship_hints_are_not_duplicated_in_main_request():
    from astrbot_plugin_sovereign.tests.test_plugin_lifecycle import _plugin, MockEvent

    class Relationships:
        async def get_relationship_hints(self, *, umo, user_id, limit):
            return [{"hint": "熟悉的技术讨论伙伴"}]

    plugin = _plugin()
    companion = Relationships()
    plugin.context.get_all_stars = lambda: [metadata(companion)]
    request = NS(prompt="original", extra_user_content_parts=[])
    await plugin.on_llm_request(MockEvent("hello"), request)
    assert "熟悉的技术讨论伙伴" not in str(request.prompt) + str(request.extra_user_content_parts)
    await plugin.terminate()


@pytest.mark.asyncio
async def test_owned_sends_never_notify_retired_hooks_or_mutate_event(monkeypatch):
    import astrbot_plugin_sovereign.main as main_module
    from astrbot_plugin_sovereign.core.platform_bridge import SendResult, chain_plain_text
    from astrbot_plugin_sovereign.tests.test_plugin_lifecycle import _plugin, MockEvent, _session_key

    captured = []

    class Capture:
        async def on_bot_message_sent(self, event):
            captured.append((event.unified_msg_origin, chain_plain_text(event.get_result())))

    plugin = _plugin()
    companion = Capture()
    plugin.context.get_all_stars = lambda: [metadata(companion)]
    key = _session_key("delivery")
    runtime = plugin._get_or_create_runtime(key, group_id="delivery", umo=key, bot_id="bot")
    event = MockEvent("request", group_id="delivery")
    event.set_result("original draft")
    original = event.get_result()

    async def failure(*args, **kwargs):
        return SendResult(False)

    monkeypatch.setattr(main_module, "send_plain", failure)
    assert not (await plugin._send_owned(runtime, event, "failed")).success
    assert not captured

    async def success(*args, **kwargs):
        return SendResult(True, "sent-id")

    monkeypatch.setattr(main_module, "send_plain", success)
    assert (await plugin._send_owned(runtime, event, "delivered")).success
    await asyncio.sleep(0)
    assert not captured
    assert event.get_result() is original
    await plugin.terminate()


@pytest.mark.asyncio
async def test_request_preserves_other_injection_without_direct_legacy_recall(tmp_path):
    from astrbot_plugin_sovereign.tests.test_plugin_lifecycle import (
        _plugin,
        MockEvent,
    )

    plugin = _plugin({"mood_memory_enabled": True})
    companion = metadata(API())
    plugin.context.get_all_stars = lambda: [companion]
    plugin.mood_memory = MoodMemoryStore(tmp_path)
    plugin.mood_memory.configure(enabled=True)
    request = NS(
        prompt="original memory from another plugin", extra_user_content_parts=[]
    )
    await plugin.on_llm_request(MockEvent("hello"), request)
    text = str(request.prompt) + str(request.extra_user_content_parts)
    assert "calm" not in text
    assert "original memory from another plugin" in text
    await plugin.terminate()


@pytest.mark.asyncio
async def test_normal_request_never_starts_direct_recall(tmp_path):
    from astrbot_plugin_sovereign.tests.test_plugin_lifecycle import (
        _plugin,
        MockEvent,
    )

    started = asyncio.Event()

    class Slow:
        async def get_approved_memories(self, **kwargs):
            started.set()
            await asyncio.Event().wait()

    plugin = _plugin({"mood_memory_enabled": True})
    companion = metadata(Slow())
    plugin.context.get_all_stars = lambda: [companion]
    plugin.mood_memory = MoodMemoryStore(tmp_path)
    plugin.mood_memory.configure(enabled=True)
    event = MockEvent("hello", group_id="reset-memory")
    key = event.unified_msg_origin
    plugin._get_or_create_runtime(key, group_id="reset-memory", umo=key, bot_id="bot")
    request = NS(prompt="original", extra_user_content_parts=[])
    await asyncio.wait_for(plugin.on_llm_request(event, request), 1)
    assert not started.is_set()
    await plugin._reset_session_state_async(key)
    # The per-turn vibe hint goes to extra parts with the real SDK and falls back
    # to the prompt under the offline SDK double. Direct recall must add nothing
    # in either environment, so assert on content instead of exact length.
    text = str(request.prompt) + str(request.extra_user_content_parts)
    assert "original" in text
    assert "以下是可选情绪短标签" not in text
    await plugin.terminate()
