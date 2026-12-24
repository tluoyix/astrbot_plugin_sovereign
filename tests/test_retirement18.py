"""Retired learning registrations and files must stay out of active releases."""
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock
import zipfile

import pytest

from astrbot_plugin_sovereign.core.sovereign.world_derive.sdk.slots import SlotRegistry
from astrbot_plugin_sovereign.scripts import (
    check_release, check_series_ci, series_layout as layout, series_release_tool as release,
    verify_series_integration as verify,
)


@pytest.mark.parametrize("key", ["memory.retriever", "memory.reranker"])
def test_no_retired_memory_slot_or_implicit_replacement(key):
    slots = SlotRegistry()
    assert key not in {row["slot_id"] for row in slots.snapshot()["slots"]}
    with pytest.raises(KeyError):
        slots.register(key, "builtin", "dynamics_memory", Mock())
    with pytest.raises(KeyError):
        slots.set_active(key, "livingmemory")
    slots.register("world.horizon_source", "builtin", "dynamics_world", Mock())
    assert slots.get_active("world.horizon_source") == ["builtin"]
    assert not slots.slots_for_plugin("dynamics_memory")


def test_only_managed_repositories_are_automatic_package_targets(tmp_path, monkeypatch):
    assert layout.SERIES_PLUGINS == ("astrbot_plugin_sovereign", "astrbot_plugin_visual_media")
    for tool in (verify, release, check_series_ci):
        assert tool.SERIES_PLUGINS == layout.SERIES_PLUGINS
    for name in (*layout.INTEGRATIONS, "astrbot_plugin_dynamics_memory", "astrbot_plugin_dynamics_learning"):
        (tmp_path / name).mkdir()
    package = Mock(return_value={"version": "v1", "install_size_bytes": 1, "install_sha256": "test"})
    monkeypatch.setattr(release, "package_plugin", package)
    release.cmd_package(NS(workspace=tmp_path, output=tmp_path / "out", plugins=[], no_determinism=True))
    assert [call.args[0].name for call in package.call_args_list] == list(layout.SERIES_PLUGINS)


@pytest.mark.parametrize("plugin", layout.INTEGRATIONS)
def test_boot_checks_cover_current_integrations(tmp_path, plugin):
    log = tmp_path / "synthetic.log"
    log.write_text(f"[ERRO] {plugin} test error", encoding="utf8")
    assert verify.check_boot_log_health(log)


@pytest.mark.parametrize("name", ["learning.db", "DYNAMICS_MEMORY.DB-WAL", "learning.sqlite3-shm",
                                   "renamed.db.bak", "old.SQLite-journal", "sample.db3", "memory.db~"])
def test_no_store_or_sidecar_in_source_install_or_ci(tmp_path, name):
    repo = tmp_path / layout.CORE
    folder = repo / "pages" / "app"
    folder.mkdir(parents=True)
    (folder / "app.js").write_text("ok", encoding="utf8")
    (folder / name).write_text("never ship", encoding="utf8")
    assert list(check_release.iter_release_files(repo)) == [folder / "app.js"]
    archive = release._build_source_zip(repo, tmp_path / "source.zip")
    with zipfile.ZipFile(archive) as z:
        assert z.namelist() == [f"{repo.name}/pages/app/app.js"]
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr(f"{repo.name}/{name}", b"fixture")
    assert check_series_ci.check_archive_hygiene(bad, repo.name)


def test_checkout_and_package_gate_target_same_plugin():
    wf = Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml"
    text = wf.read_text("utf-8")
    assert f"working-directory: plugins/{layout.CORE}" in text
    assert text.count("--plugin " + layout.CORE) == 2
