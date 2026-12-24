"""Checks for single-plugin registration, teardown ownership, and published command help."""
from types import SimpleNamespace as NS

import pytest
from astrbot.api.star import Star

from ..core.sovereign.horizons_derive.host_main import HorizonsSubsystem
from ..core.sovereign.learning_derive.host_main import LearningSubsystem
from ..core.sovereign.world_derive.host_main import WorldSubsystem
from ..core.sovereign.world_derive.services.commands_tools import WorldCommandService
from .test_plugin_lifecycle import _plugin


@pytest.mark.parametrize("service", [LearningSubsystem, HorizonsSubsystem, WorldSubsystem])
def test_embedded_services_are_not_discovered_as_additional_plugins(service):
    assert not issubclass(service, Star)


@pytest.mark.asyncio
async def test_unload_releases_only_this_instances_web_handlers():
    plugin = _plugin({"takeover_all": False})
    ctx = plugin.context
    ctx.registered_web_apis = ctx.web_routes
    plugin.sovereign._register_web_apis()
    routes = ctx.registered_web_apis
    exports = plugin._series_view_api
    assert exports and any(route.endswith("/sovereign/status") for route, *_ in routes)

    # A hot replacement can already own the same path before the old instance exits.
    keep = [(routes[0][0], lambda: None, routes[0][2], "replacement"),
            ("/other/status", lambda: None, ["GET"], "another plugin")]
    routes.extend(keep)
    await plugin.terminate()
    assert ctx.registered_web_apis is routes
    assert routes == keep
    assert not exports


def test_every_advertised_world_admin_option_has_a_matching_handler():
    cards = [NS(name="观察员")]
    book_store = NS(list_worldbooks=lambda: [], list_cards=lambda: cards)
    svc = WorldCommandService(
        clock=NS(get_state=lambda _: NS(state="awake", activity_label="散步")),
        worldbook=NS(store=book_store), geo_weather=None, works_schedule=None,
        subsystems=None, config_service=NS(effective=lambda: {}),
    )
    cmd = next(cmd for cmd in svc.catalog()["commands"] if cmd["name"] == "角色世界")
    assert "列表" in cmd["usage"] and "推进" in cmd["usage"]
    assert "观察员" in svc.cmd_world_admin(text="列表")
    assert "角色卡" in cmd["usage"]
    assert svc.cmd_world_admin(text="角色卡") == "角色卡（1）：观察员"
