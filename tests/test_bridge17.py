"""Request isolation and runtime visibility for the pre-reset SDK only."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from astrbot_plugin_sovereign.core.agent_bridge import AstrBotAgentBridge
from astrbot_plugin_sovereign.core.bridge_tools import BridgeTools, group_scope
from .test_plugin_lifecycle import _plugin


@pytest.mark.parametrize("bad", ["", None, "1", "p:GroupMessage:", ":GroupMessage:42",
                                 "p:FriendMessage:user:GroupMessage:42", "p:GroupMessage:42:other",
                                 "p:GroupMessage:1:GroupMessage:2", "p:GroupMessage:a b",
                                 "p:PrivateMessage:42", "p:GroupMessage:42\n"])
def test_exact_session_required(bad):
    assert not group_scope(bad)
    policy = BridgeTools.for_request(NS(unified_msg_origin=bad), internal=False, private=False, enabled=True)
    assert not policy.strip


@pytest.mark.parametrize("private,internal,enabled", [(False, False, False), (True, False, True),
                                                        (False, True, True), (False, False, "true")])
def test_default_path_cannot_start_legacy_stream(private, internal, enabled):
    ev = NS(unified_msg_origin="test:GroupMessage:42")
    policy = BridgeTools.for_request(ev, internal=internal, private=private, enabled=enabled)
    assert not policy.strip and policy.start(NS(), NS(), ev, ev) is None


def test_three_sdk_registries_are_isolated_and_participate_in_the_guard():
    event = NS(unified_msg_origin="test:GroupMessage:42")
    policy = BridgeTools.for_request(event, internal=False, private=False, enabled=True)
    original = NS(tools=[NS(name=name) for name in ("stop_conversation", "get_dynamics_world_state", "ok")])
    req = NS(func_tool=original)
    runner = NS(_skill_like_raw_tool_set=original, _tool_schema_param_set=original)
    policy.apply(req, runner, poke_only=True)
    assert req.func_tool is runner._skill_like_raw_tool_set is runner._tool_schema_param_set
    assert [t.name for t in req.func_tool.tools] == ["ok"] and len(original.tools) == 3
    runner._skill_like_raw_tool_set = req.func_tool = None
    assert not policy.can_stream(req, runner)
    BridgeTools(True, False).apply(req, runner)
    assert runner._tool_schema_param_set is None and len(original.tools) == 3


@pytest.mark.asyncio
async def test_dashboard_locks_unavailable_opt_in_and_keeps_rollback_value(monkeypatch):
    def missing(bridge):
        bridge.diagnostic = "CD_AGENT_BRIDGE_UNAVAILABLE:deferred_builder_unavailable"
        return False

    monkeypatch.setattr(AstrBotAgentBridge, "check", missing)
    key = "stream_safe_strip_tools"
    plugin = _plugin({key: True})
    plugin.save_config = Mock(return_value=True)
    try:
        view = plugin.get_config_panel()
        assert view["schema"][key]["read_only"] is True
        assert view["stored"][key] is True and view["effective"][key] is False
        assert key not in view["mismatches"]
        with pytest.raises(ValueError, match="旧人格桥"):
            await plugin.save_config_values({key: False})
        await plugin.save_config_values({"shadow_mode": True})
        assert plugin.config[key] is True
        plugin.persona_engine.bridge.check = Mock(return_value=True)
        view = await plugin.save_config_values({"shadow_mode": False})
        assert key in view["schema"] and view["stored"][key] is view["effective"][key] is True
    finally:
        await plugin.terminate()
