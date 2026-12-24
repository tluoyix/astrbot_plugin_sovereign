"""The outer group gate must precede any shadow evaluation."""
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from astrbot_plugin_sovereign import main
from .test_plugin_lifecycle import _plugin, MockEvent


@pytest.mark.asyncio
@pytest.mark.parametrize("merged", [False, True])
@pytest.mark.parametrize("config", [
    {"enable": False}, {"exclude_groups": ["group_test"]},
    {"takeover_all": False, "takeover_groups": ["elsewhere"]},
    {"takeover_all": False, "takeover_groups": []},
])
async def test_no_shadow_outside_scope(monkeypatch, merged, config):
    plugin = _plugin(config)
    parse = Mock(side_effect=AssertionError("unexpected parsing"))
    monkeypatch.setattr(main, "parse_group_event", parse)
    commands = []
    adjudications = []

    async def command(event):
        commands.append(event.message_str)
        event.stop_event()
        yield None

    async def adjudicate(event):
        adjudications.append(event.message_str)
        yield None

    plugin.sovereign = NS(merge_enabled=lambda: merged, adjudicate=adjudicate,
                          command_only=command)
    for text in ("普通聊天", "提到了 /统御", "/other"):
        event = MockEvent(text, group_id="group_test")
        await plugin.on_group_message(event)
        assert not event.is_stopped
    assert not commands
    event = MockEvent(" /统御 状态", group_id="group_test")
    await plugin.on_group_message(event)
    assert commands == [event.message_str] and event.is_stopped
    assert not adjudications and not plugin._sessions
    parse.assert_not_called()


@pytest.mark.asyncio
async def test_in_scope_shadow_rechecks_after_await():
    plugin = _plugin({"takeover_all": False, "takeover_groups": ["group_test"]})
    seen = []

    async def adjudicate(event):
        seen.append(event.message_str)
        plugin.enabled = False
        yield None

    plugin.sovereign = NS(merge_enabled=lambda: False, adjudicate=adjudicate)
    await plugin.on_group_message(MockEvent("进入", group_id="group_test"))
    assert seen == ["进入"] and not plugin._sessions
    plugin._shutting_down = True
    await plugin.on_group_message(MockEvent("停止", group_id="group_test"))
    assert seen == ["进入"]
