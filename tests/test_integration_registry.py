"""Only installed peers can own calls. Never probe retired services."""
from types import SimpleNamespace as NS
from unittest.mock import Mock
import pytest

from astrbot_plugin_sovereign.core.integrations.registry import IntegrationRegistry
from astrbot_plugin_sovereign.core.integrations.catalog import find_companion


def memory():
    return NS(handle_memory_recall=Mock(), handle_memory_reflection=Mock(),
              initializer=NS(is_initialized=True))


def test_current_metadata_is_the_only_owner_and_duplicates_fail_closed():
    old = memory()
    current = memory()
    stale = NS(name="astrbot_plugin_dynamics_memory", star_cls=old)
    live = NS(name="astrbot_plugin_livingmemory", star_cls=current)
    stars = [stale, live, live]
    ctx = NS(get_all_stars=lambda: stars, loaded_plugins=[stale, live])
    registry = IntegrationRegistry(ctx)
    assert registry.narrative_provider("livingmemory") is current
    current.initializer.is_initialized = False
    assert registry.narrative_provider("livingmemory") is None
    current.initializer.is_initialized = True
    live.star_cls = memory()
    assert registry.narrative_provider("livingmemory") is live.star_cls
    stars.append(NS(name=live.name, star_cls=memory()))
    assert registry.narrative_provider("livingmemory") is None
    stars.pop()
    live.activated = False
    assert registry.narrative_provider("livingmemory") is None
    stars.clear()
    assert registry.narrative_provider("livingmemory") is None
    old.handle_memory_recall.assert_not_called()
    current.handle_memory_recall.assert_not_called()


def test_diagnostics_read_metadata_without_activating_the_plugins():
    external = NS(get_dynamics_capabilities=Mock(side_effect=AssertionError))
    fish = NS(emotion_snapshot=Mock(), sleep_snapshot=Mock())
    ctx = NS(get_all_stars=lambda: {
        "astrbot_plugin_self_learning": NS(star_cls=external),
        "astrbot_plugin_fish_heart": {"star_cls": fish},
        "astrbot_plugin_livingmemory": NS(star_cls=memory())})
    core = NS(internal_learning=NS(ready=True), internal_world=NS(ready=True, closed=True))
    result = IntegrationRegistry(ctx, owner=NS(sovereign=core)).plugin_inventory()
    assert {r["id"]: r["state"] for r in result["companions"]} == {
        "fish_heart": "ready", "livingmemory": "ready", "visual_media": "missing"}
    assert {r["id"]: r["state"] for r in result["internal"]} == {
        "learning": "ready", "world": "disabled", "horizons": "missing"}
    fish.emotion_snapshot.assert_not_called()
    fish.sleep_snapshot.assert_not_called()
    external.get_dynamics_capabilities.assert_not_called()


def test_discovery_failure_is_distinct_from_missing_and_does_not_leak_details():
    ctx = NS(get_all_stars=Mock(side_effect=RuntimeError("private diagnostic")))
    reg = IntegrationRegistry(ctx)
    assert reg.narrative_provider("livingmemory") is None
    report = reg.plugin_inventory()
    assert all(r["state"] == "error" for r in report["companions"])
    assert "private diagnostic" not in str(report)


@pytest.mark.parametrize("name", ["self_learning", "dynamics_memory", "dynamics_world", "dynamics_horizons",
                                  "dynamics_learning", "stealer", "dynamics_games", "group_chronicle"])
def test_retired_companions_are_never_discovered(name):
    ctx = NS(get_all_stars=Mock(side_effect=AssertionError("should not scan")))
    assert find_companion(ctx, name) is None
    ctx.get_all_stars.assert_not_called()


def test_helper_class_stub_does_not_mask_an_active_livingmemory_owner():
    actual = memory()
    helper = NS(star_cls=None, star_cls_type=object, module_path="plugins.astrbot_plugin_livingmemory.base")
    row = NS(name="astrbot_plugin_livingmemory", activated=True, star_cls=actual)
    context = NS(get_all_stars=lambda: [helper, row])
    assert find_companion(context, "livingmemory") is actual
    row.enabled = False
    assert find_companion(context, "livingmemory") is None


def test_visual_inventory_only_reads_host_registration():
    async def manifest():
        return {"schema_version": 1, "ready": True, "enabled": True, "capabilities": {"media": 1}}
    visual = NS(get_dynamics_capabilities=manifest, start_joint_reply_prefetch=Mock())
    ctx = NS(get_all_stars=lambda: [NS(name="astrbot_plugin_visual_media", star_cls=visual)])
    inventory = IntegrationRegistry(ctx).plugin_inventory()
    assert next(r for r in inventory["companions"] if r["id"] == "visual_media")["state"] == "ready"
    assert find_companion(ctx, "visual_media") is visual
    visual.start_joint_reply_prefetch.assert_not_called()


def test_learning_listens_only_to_events_published_by_current_modules():
    from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.event_bus import DynamicsEventBridge

    owner = NS(subscribe_dynamics_event=Mock(side_effect=lambda event, fn, **kw: "token-" + event),
               unsubscribe_dynamics_event=Mock(return_value=True))
    ctx = NS(get_all_stars=lambda: [NS(name="astrbot_plugin_sovereign", activated=True, star_cls=owner)])
    bridge = DynamicsEventBridge(NS(closed=False), ctx)
    assert bridge.attach() == ["topic_archived", "vibe_transition"]
    assert set(bridge.status()["received_counts"]) == {"topic_archived", "vibe_transition"}
    assert bridge.attach() == ["topic_archived", "vibe_transition"]
    assert owner.subscribe_dynamics_event.call_count == 2
    assert bridge.detach() == 2
    assert bridge.detach() == 0
