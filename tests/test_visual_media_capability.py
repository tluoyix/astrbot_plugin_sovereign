from types import SimpleNamespace as NS
import pytest

from astrbot_plugin_sovereign.core.integrations.catalog import companion_snapshot, find_companion


def entries():
    declaration = {
        "schema_version": 1,
        "enabled": True,
        "ready": True,
        "display_name": "视觉工坊",
        "capabilities": {"media": 1},
    }
    visual = NS(
        name="astrbot_plugin_visual_media",
        activated=True,
        version="0.2.0",
        star_cls=NS(get_dynamics_capabilities=lambda: declaration, start_joint_reply_prefetch=lambda event: None),
    )
    old = NS(
        name="astrbot_plugin_stealer",
        activated=False,
        version="3.1",
        star_cls=NS(start_joint_reply_prefetch=lambda event: None),
    )
    return [old, visual], declaration


def test_catalog_and_resolver_select_visual_media_instead_of_disabled_legacy():
    stars, _ = entries()
    context = NS(get_all_stars=lambda: stars)
    row = next(row for row in companion_snapshot(context)["companions"] if row["id"] == "visual_media")
    assert row["state"] == "ready"
    assert row["plugin"] == "astrbot_plugin_visual_media"
    assert row["name"] == "视觉工坊"
    assert "生图" in row["role"]
    assert find_companion(context, "visual_media") is stars[1].star_cls


def test_retired_visual_plugin_is_ignored_and_two_current_owners_conflict():
    stars, _ = entries()
    context = NS(get_all_stars=lambda: stars)
    stars[0].activated = True
    assert find_companion(context, "visual_media") is stars[1].star_cls
    stars[1].activated = False
    assert find_companion(context, "visual_media") is None
    stars[1].activated = True
    stars.append(entries()[0][1])
    assert find_companion(context, "visual_media") is None
    row = next(r for r in companion_snapshot(context)["companions"] if r["id"] == "visual_media")
    assert row["state"] == "conflict"


@pytest.mark.parametrize(
    "change", [{"ready": False}, {"enabled": False}, {"schema_version": True}, {"capabilities": {"media": True}}]
)
def test_invalid_or_stopping_media_provider_is_not_resolved(change):
    stars, declaration = entries()
    declaration.update(change)
    # A private manifest cannot grant or withdraw any host tool permission.
    context = NS(get_all_stars=lambda: stars)
    assert find_companion(context, "visual_media") is stars[1].star_cls
    stars[1].star_cls._shutting_down = True
    assert find_companion(context, "visual_media") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,internal", [(True, False), (False, False), (True, True), ("true", False)])
async def test_media_authorization_is_scoped_to_admitted_policy_turns(enabled, internal):
    from astrbot_plugin_sovereign.core.sovereign.media_access import allowed
    from astrbot_plugin_sovereign.core.sovereign.tool_media import Asset, ToolTurn

    flags = {"visual_media_policy_v1": enabled, "_narrative_internal_v1": internal}
    event = NS(_extras=flags, get_extra=flags.get)
    turn = ToolTurn()
    turn.assets.append(Asset("image", "synthetic", "unregistered"))
    _, choice = turn.select("a\nb\nc\nd\n交付：附加 M1", "synthetic")
    assert choice is not None and choice.permit is None
    assert await allowed(NS(), event, NS(media=choice), choice) is False
    _, voice = turn.select("a\nb\nc\nd\n交付：语音", "synthetic")
    assert voice is None


@pytest.mark.asyncio
async def test_unrelated_events_do_not_gain_media_tool_permission():
    from astrbot_plugin_sovereign.core.sovereign.media_access import allowed
    from astrbot_plugin_sovereign.core.sovereign.tool_media import Choice

    assert await allowed(None, object(), None, Choice("voice")) is False
