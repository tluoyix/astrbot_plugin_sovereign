"""Only synthetic fixtures enter these archives. No plugin state is read."""

import hashlib
import json
import zipfile

import pytest

from astrbot_plugin_sovereign.scripts import build_release
from astrbot_plugin_sovereign.scripts.check_release import iter_release_files


KEEP = {
    "main.py", "core/logic.py", "core/sovereign/world_derive/config_schema.json",
    "core/sovereign/learning_derive/vendor/group_relations/NOTICE.md",
    "pages/app/panel/app.js", "pages/app/shared/controls.css",
    ".astrbot-plugin/i18n/en.json", "i18n/zh.json", "metadata.yaml",
}
DROP = {
    "core/sovereign/adj.log", "core/sovereign/adj.log.1",
    "core/sovereign/adj-sample.log", "core/sovereign/adj-summary.md",
    "core/sovereign/sovereign_state.json", "core/other/state.json",
    "core/sovereign/prompt_snapshots/test.json",
    "core/sovereign/prompt_snapshots/test.py", "core/other/NOTICE.md",
    "core/__pycache__/module.py", "core/old.bak2_2026.py", "core/test.db",
    "pages/app/panel/app.js.bak2_2026", "pages/app/panel/app.js.bak",
    "pages/app/panel.bak_2026/style.css", "i18n/en.json~",
    "pages/app/panel/t.JS.ORIG", "other.py",
}


@pytest.fixture()
def synthetic(tmp_path):
    root = tmp_path / "source"
    for name in KEEP | DROP:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("private-fixture" if name in DROP else "public", encoding="utf-8")
    (root / "metadata.yaml").write_text(
        "version: v0.0.0\nrepo: https://example.invalid/plugin\n", encoding="utf-8"
    )
    return root


def test_release_selection(synthetic):
    names = [p.relative_to(synthetic).as_posix() for p in iter_release_files(synthetic)]
    assert names == sorted(KEEP)


def test_release_archive_and_manifest(synthetic, tmp_path, monkeypatch):
    # The fixture intentionally lacks the full project documents and schema.
    monkeypatch.setattr(build_release, "validate_release", lambda *a, **kw: [])
    archive, manifest, checksum = build_release.build_archive(synthetic, tmp_path / "demo.zip")
    entries = json.loads(manifest.read_text(encoding="utf-8"))["files"]
    assert [entry["path"] for entry in entries] == sorted(KEEP)
    with zipfile.ZipFile(archive) as package:
        assert package.namelist() == sorted(KEEP)
        for entry in entries:
            data = package.read(entry["path"])
            assert b"private-fixture" not in data
            assert entry["sha256"] == hashlib.sha256(data).hexdigest()
    assert checksum.read_text(encoding="ascii").split()[0] == hashlib.sha256(archive.read_bytes()).hexdigest()


def test_skip_linked_files_and_directories(synthetic, monkeypatch):
    kind = type(synthetic)
    original = kind.is_symlink
    # No elevated Windows symlink privilege is necessary for this test.
    links = {synthetic / "main.py", synthetic / "core/logic.py", synthetic / "pages/app/panel"}
    monkeypatch.setattr(kind, "is_symlink", lambda path: path in links or original(path))
    names = {p.relative_to(synthetic).as_posix() for p in iter_release_files(synthetic)}
    assert not names.intersection({"main.py", "core/logic.py", "pages/app/panel/app.js"})
