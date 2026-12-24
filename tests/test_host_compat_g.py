"""Offline boundaries between the host, the private reply bridge and optional peers."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core import agent_bridge
from astrbot_plugin_sovereign.core.integrations.catalog import companion_snapshot, find_companion
from .deferred_agent_fixture import DeferredConfig
from .test_persona_model import drain, flush
from .test_plugin_lifecycle import _plugin
from .test_private_chat_chain import private_event, private_plugin as private_plugin


def test_installed_host_deferred_builder_is_probed_without_running_it():
    import astrbot
    from importlib.util import find_spec

    context = NS(conversation_manager=object(), persona_manager=object(), get_config=Mock(return_value={}),
                 get_llm_tool_manager=Mock())
    bridge = agent_bridge.AstrBotAgentBridge(context)
    supported = find_spec("astrbot.core.astr_main_agent") is not None
    assert bridge.check() is supported
    if supported:
        assert bridge.diagnostic == "ready"
        config = bridge.build_config(private_event())
        assert config.streaming_response is False
        assert isinstance(config.provider_settings, dict)
    else:
        assert bridge.diagnostic == "CD_AGENT_BRIDGE_UNAVAILABLE:deferred_builder_unavailable"
        with pytest.raises(agent_bridge.AgentBridgeUnavailable, match="deferred_builder_unavailable"):
            bridge.build_config(private_event())
        context.get_config.assert_not_called()
    context.get_llm_tool_manager.assert_not_called()
    if astrbot.__version__ in ("4.29.4", "4.30.3"):
        assert supported is (astrbot.__version__ == "4.29.4")


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["disabled", "position_only", "extra_required", "unknown_config"])
async def test_private_does_not_claim_an_event_without_a_usable_builder(case, monkeypatch):
    import astrbot.core

    async def positional(event, /, plugin_context, config, provider, apply_reset):
        pytest.fail("discovery ran a positional-only builder")

    async def extra(*, event, plugin_context, config, provider, apply_reset, new_required):
        pytest.fail("discovery ran a builder missing a required parameter")

    async def normal(*, event, plugin_context, config, provider, apply_reset):
        pytest.fail("discovery ran a builder")

    api = NS(build_main_agent={"position_only": positional, "extra_required": extra}.get(case, normal),
             MainAgentBuildConfig=object if case == "unknown_config" else DeferredConfig)
    monkeypatch.setattr(astrbot.core, "astr_main_agent", api, raising=False)
    options = {"decision_mode": "persona_model"}
    if case != "disabled":
        options["private_chat_enabled"] = True
    plugin = _plugin(options)
    try:
        event = private_event()
        if case == "disabled":
            assert plugin.private_chat_enabled is False
        else:
            expected = "unsupported_builder_config" if case == "unknown_config" else "unsupported_builder_signature"
            assert plugin.persona_engine.bridge.diagnostic == "CD_AGENT_BRIDGE_UNAVAILABLE:" + expected
        await plugin.on_private_message(event)
        assert not getattr(event, "_sovereign_blocks_native", False)
        assert not event.is_stopped and not event.call_llm
        assert not plugin.context.llm_prompts and not event.replies_sent
        assert event.unified_msg_origin not in plugin._sessions
        assert plugin._metrics.get("private_persona_unavailable", 0) == int(case != "disabled")
    finally:
        await plugin.terminate()


@pytest.mark.asyncio
async def test_two_private_accounts_do_not_share_a_duplicate_or_reply(private_plugin):
    plugin, bridge = private_plugin
    try:
        originals = []
        for account in ("bot_1", "bot_2"):
            origin = f"mock_{account}:FriendMessage:1001"
            for attempt in range(2):
                event = private_event(account, umo=origin, sender="1001", message_id="m1")
                event.self_id = account
                await plugin.on_private_message(event)
                if not attempt:
                    originals.append(event)
                    await flush(plugin, event)
                    await drain(plugin)
                else:
                    assert event.replies_sent == []
        assert len(bridge.requests) == len(bridge.commits) == 2
        for event in originals:
            rt = plugin._sessions[event.unified_msg_origin]
            assert rt.bot_id == event.self_id and rt.scope_kind == "private"
            assert rt.dag.get_node("m1").text == event.self_id
            assert len(event.replies_sent) == 1 and event._sovereign_blocks_native
        plugin.persona_engine.decide.assert_not_awaited()
    finally:
        await plugin.terminate()


@pytest.mark.parametrize("key", ["fish_heart", "livingmemory", "visual_media"])
@pytest.mark.asyncio
async def test_optional_companion_lifecycle_keeps_private_dialogue_available(private_plugin, key):
    plugin, bridge = private_plugin
    rows = []
    plugin.context.get_all_stars = lambda: rows

    def peer():
        return NS(emotion_snapshot=Mock(), sleep_snapshot=Mock(), handle_memory_recall=AsyncMock(),
                  handle_memory_reflection=AsyncMock(), start_joint_reply_prefetch=Mock())

    def verify(status, owner=None):
        report = companion_snapshot(plugin.context)
        assert report["blocking"] == []
        row = next(item for item in report["companions"] if item["id"] == key)
        assert row["state"] == status and row["required"] is False
        assert find_companion(plugin.context, key) is owner
        if key == "livingmemory":
            assert plugin.integrations.narrative_provider(key) is owner
        return row

    try:
        verify("missing")
        old, fresh = peer(), peer()
        row = NS(name="astrbot_plugin_" + key, activated=True, enabled=True, star_cls=old, version="1")
        rows.append(row)
        assert verify("ready", old)["version"] == "1"
        for flag in ("activated", "enabled"):
            setattr(row, flag, False)
            verify("disabled")
            setattr(row, flag, True)
        row.star_cls, row.version = fresh, "2"
        assert verify("ready", fresh)["version"] == "2"
        fresh._terminating = True
        verify("loading")
        rows.clear()
        verify("missing")
        plugin.context.get_all_stars = Mock(side_effect=RuntimeError("unavailable"))
        verify("error")
        event = private_event(message_id=key)
        await plugin.on_private_message(event)
        await flush(plugin, event)
        await drain(plugin)
        assert len(bridge.requests) == len(bridge.commits) == len(event.replies_sent) == 1
        for service in (old, fresh):
            for callback in vars(service).values():
                if isinstance(callback, Mock):
                    callback.assert_not_called()
    finally:
        await plugin.terminate()



@pytest.mark.parametrize("enabled", [True, False, None])
def test_host_safety_uses_the_installed_sdk_prompt(enabled):
    from importlib.util import find_spec
    from astrbot.core.provider.entities import ProviderRequest
    from astrbot_plugin_sovereign.core.sovereign.host_safety import apply_plain_safety, safety_prompt

    if find_spec("astrbot.core.astr_agent_runtime") is None:
        from astrbot.core.astr_main_agent_resources import LLM_SAFETY_MODE_SYSTEM_PROMPT
        key = "agent_runner"
    else:
        from astrbot.core.astr_agent_runtime.main_agent.persona import LLM_SAFETY_MODE_SYSTEM_PROMPT
        key = "agent"
    persona = {} if enabled is None else {"safety_mode": enabled}
    settings = {"provider_settings": {}, key: {"config": {"persona": persona}}}
    request = ProviderRequest(system_prompt="body")
    assert safety_prompt() == LLM_SAFETY_MODE_SYSTEM_PROMPT
    apply_plain_safety(settings, request)
    expected = "body" if enabled is False else LLM_SAFETY_MODE_SYSTEM_PROMPT + "\n\nbody"
    assert request.system_prompt == expected
    assert request.func_tool is None
