"""Embedded imports must not pin a historical copy of the panel registry."""
import importlib
from types import SimpleNamespace

from .. import series_panels as panels
from ..core.sovereign.horizons_derive import host_main, series_panels


def test_embedded_panel_import_observes_owner_replacement(monkeypatch):
    assert not hasattr(host_main, "_SERIES_PANELS_INITIAL_HASH")
    assert not hasattr(series_panels, "_horizons_loaded_source_hash")
    original = panels.inherit_umos
    replacement = SimpleNamespace()
    with monkeypatch.context() as scoped:
        scoped.setattr(panels, "inherit_umos", replacement)
        assert series_panels.inherit_umos is replacement
        assert importlib.reload(series_panels).inherit_umos is replacement
    assert series_panels.inherit_umos is original
    assert not hasattr(series_panels, "_horizons_loaded_source_hash")
