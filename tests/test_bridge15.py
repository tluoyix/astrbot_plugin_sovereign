"""Real config and registry adapters, with the previous deferred builder contract."""
import json
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from astrbot_plugin_sovereign.core.agent_bridge import AstrBotAgentBridge, AgentBridgeUnavailable
from astrbot_plugin_sovereign.core.bridge_tools import BridgeTools
from .deferred_agent_fixture import deferred_builder
from .test_poke_optimization import _run_bridge_generate


@pytest.mark.parametrize("scope,enabled,expected", [
    ("GroupMessage", True, "skills_like"), ("GroupMessage", False, "full"),
    ("GroupMessage", "false", "full"), ("FriendMessage", True, "full"),
    ("unknown", True, "full"), ("internal", True, "full"),
])
def test_native_settings_are_request_local(monkeypatch, scope, enabled, expected):
    deferred_builder(monkeypatch, Mock())
    settings = {"tool_schema_mode": "full", "proactive_capability": {"add_cron_tools": True}}
    if scope == "internal":
        settings["tool_schema_mode"] = "skills_like"
    original = json.dumps(settings)
    context = NS(get_config=lambda **kwargs: dict(provider_settings=settings))
    event = NS(unified_msg_origin="p:" + scope + ":42", _extras={"_narrative_internal_v1": scope == "internal"},
               message_obj=NS(message=[NS(text='{"turn_signals":{"intent":"support"}}')]))
    config = AstrBotAgentBridge(context).build_config(event, strip_tools=enabled)
    assert config.tool_schema_mode == expected
    assert config.add_cron_tools == (scope != "internal")
    assert not config.streaming_response and json.dumps(settings) == original


@pytest.mark.parametrize("text,expected", [
    ("[]", False), ("bad", False), ('{"response_plan":{"action":[]}}', False),
    ('{"interaction_understanding":{"communication_intent":{"choice":{}}}}', False),
    ('{"interaction_understanding":{"communication_intent":{"choice":"banter"}}}', True),
    ('{"response_plan":{"action":"close"}}', True),
])
def test_schema_fallback(text, expected):
    event = NS(message_obj=NS(message=[NS(text=text)]))
    values = {}
    BridgeTools(False, True).configure(event, values, {"tool_schema_mode"})
    assert (values.get("tool_schema_mode") == "skills_like") is expected


@pytest.mark.parametrize("late", ["tool", "hidden", "meme", "modes", "execution_log", "captured"])
def test_recheck_after_stream_start(late):
    policy = BridgeTools.for_turn(internal=False, private=False, enabled=True)
    request, runner, event = NS(func_tool=NS(tools=[])), NS(_skill_like_raw_tool_set=None), NS()
    conditions = dict(partial=Mock(), plain=True, media=False, execution_log=[], captured=[])
    assert policy.begin_stream(request, runner, event, **conditions) and runner.streaming
    if late == "tool":
        request.func_tool = NS(tools=["new"])
    elif late == "hidden":
        runner._skill_like_raw_tool_set = NS(tools=["new"])
    elif late == "meme":
        conditions["media"] = True
    elif late == "modes":
        event._cd_reply_modes_v1 = True
    else:
        conditions[late].append("new")
    assert not policy.stream_allowed(request, runner, event, **conditions)


def test_reject_alias_instead_of_mutating_shared_registry():
    class Shared:
        tools = [NS(name="stop_conversation")]

        def __copy__(self):
            return self
    original = Shared()
    with pytest.raises(AgentBridgeUnavailable):
        BridgeTools(False, True).apply(NS(func_tool=original), NS())
    assert original.tools[0].name == "stop_conversation"


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,poke", [(True, False), (True, True), (False, True)])
async def test_generate_only_filters_opted_in_pokes(monkeypatch, enabled, poke):
    _, names, _ = await _run_bridge_generate(
        monkeypatch, json.dumps(dict(reply_mode="text", text="收到", meme_id=None, narration="")),
        poke_only=poke, strip_tools=enabled,
    )
    assert "alpha" in names and "stop_conversation" not in names
    for name in ("get_dynamics_world_state", "capture_cabin_postcard"):
        assert (name in names) == (not (poke and enabled))
