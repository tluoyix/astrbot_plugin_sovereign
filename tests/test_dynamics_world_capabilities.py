"""The old world plugin cannot take over the built-in world or replay its journal."""
from types import SimpleNamespace as NS

import pytest
from astrbot_plugin_sovereign.core.integrations.registry import IntegrationRegistry


@pytest.mark.parametrize("name", ["worldbook", "dynamic_life_state", "self_learning", "dynamics_learning", "portrayal"])
def test_unrelated_plugin_cannot_claim_an_internal_role(name):
    def probe():
        raise AssertionError("foreign capability probe")
    ctx = NS(get_all_stars=lambda: [NS(name="astrbot_plugin_" + name, star_cls=NS(get_dynamics_capabilities=probe))])
    assert IntegrationRegistry(ctx).narrative_provider(name) is None


def test_world_card_follows_current_owner_and_never_enables_legacy_writes():
    info = {"schema_version": 1, "enabled": True, "ready": True, "capabilities": {"character": 1}}
    owner = NS(sovereign=NS(internal_world=NS(get_dynamics_capabilities=lambda: info)))
    reg = IntegrationRegistry(owner=owner)
    assert reg.narrative_provider("worldbook") is owner.sovereign.internal_world
    assert reg.narrative_provider("dynamic_life_state") is None
    info["ready"] = False
    assert reg.narrative_provider("worldbook") is None
    owner.sovereign.internal_world = NS(get_dynamics_capabilities=lambda: {**info, "ready": True})
    assert reg.narrative_provider("worldbook") is owner.sovereign.internal_world
    owner._shutting_down = True
    assert reg.narrative_provider("worldbook") is None


def test_hot_reload_drops_old_catalog_even_if_parent_lost_its_fingerprint(tmp_path, monkeypatch):
    import sys
    from types import ModuleType
    from astrbot_plugin_sovereign.reload_bootstrap import ensure_current
    package="world_reload_regression"
    parent=ModuleType(package)
    registry=ModuleType(package+".core.integrations.registry")
    registry.IntegrationRegistry=type("LegacyRegistry",(),{"_ownership_catalog_v1":True})
    catalog=ModuleType(package+".core.integrations.catalog")
    monkeypatch.setitem(sys.modules,package,parent)
    monkeypatch.setitem(sys.modules,registry.__name__,registry)
    monkeypatch.setitem(sys.modules,catalog.__name__,catalog)
    entry=tmp_path/"main.py"
    entry.write_text("# replacement entrypoint\n")
    ensure_current(package,package+".main",str(entry),checks=[
        ("core.integrations.registry","IntegrationRegistry","plugin_inventory")])
    assert registry.__name__ not in sys.modules
    assert catalog.__name__ not in sys.modules
    assert sys.modules[package] is parent

