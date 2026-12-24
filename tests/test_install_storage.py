"""The SDK may replace or remove the entire plugin directory on an upgrade."""
from types import SimpleNamespace as NS

import pytest

from ..core.sovereign import runtime


def isolated(tmp_path, monkeypatch):
    code = tmp_path / "plugins" / "sovereign"
    code.mkdir(parents=True)
    monkeypatch.setattr(runtime, "PLUGIN_DIR", code)
    monkeypatch.setattr(runtime, "STATE_PATH", code / "sovereign_state.json")
    monkeypatch.setattr(runtime, "ADJ_LOG", code / "adj.log")
    monkeypatch.setattr(runtime, "_LEGACY_STATE", code.parent / "old.json")
    monkeypatch.setattr(runtime, "_LEGACY_ADJ", code.parent / "old.log")
    for method in ("_build_internal_learning", "_build_internal_world", "_build_internal_horizons"):
        monkeypatch.setattr(runtime.SovereignCore, method, lambda self: None)
    return code, tmp_path / "plugin_data" / "astrbot_plugin_sovereign"


def test_runtime_state_survives_source_replacement(tmp_path, monkeypatch):
    code, data = isolated(tmp_path, monkeypatch)
    first = runtime.SovereignCore(NS(), {}, data_root=data)
    first.rt.state("test:GroupMessage:7").spoken_count = 17
    first.rt.save()
    first._write("offline probe")
    assert first.rt.store_path.is_relative_to(data)
    assert not list(code.iterdir())
    code.rename(tmp_path / "replaced")
    code.mkdir()
    new = runtime.SovereignCore(NS(), {}, data_root=data)
    assert new.rt.state("test:GroupMessage:7").spoken_count == 17
    assert new.rt.state("test:GroupMessage:8").spoken_count == 0
    assert new._adj_log.read_text(encoding="utf-8").strip() == "offline probe"


def test_existing_data_wins_over_legacy_copy(tmp_path, monkeypatch):
    code, data = isolated(tmp_path, monkeypatch)
    old = runtime.SovereignCore(NS(), {})
    old.rt.state("test:GroupMessage:42").spoken_count = 8
    old.rt.save()
    legacy = (code / "sovereign_state.json").read_bytes()
    current = runtime.SovereignCore(NS(), {}, data_root=data)
    assert current.rt.state("test:GroupMessage:42").spoken_count == 8
    current.rt.state("test:GroupMessage:42").spoken_count = 9
    current.rt.save()
    assert (code / "sovereign_state.json").read_bytes() == legacy
    later = runtime.SovereignCore(NS(), {}, data_root=data)
    assert later.rt.state("test:GroupMessage:42").spoken_count == 9


def test_never_follow_symlink_for_state_import(tmp_path, monkeypatch):
    code, data = isolated(tmp_path, monkeypatch)
    source = tmp_path / "foreign.json"
    source.write_text('{"test:GroupMessage:7":{"spoken_count":91}}', encoding="utf-8")
    try:
        (code / "sovereign_state.json").symlink_to(source)
    except OSError:
        pytest.skip("This system does not allow creating a test symlink")
    new = runtime.SovereignCore(NS(), {}, data_root=data)
    assert new.rt.state("test:GroupMessage:7").spoken_count == 0


def test_prepare_before_overwrite_is_idempotent_and_private(tmp_path):
    from ..core.sovereign.prepare_state_upgrade import PLUGIN, STATE, prepare

    old = tmp_path / "data" / "plugins" / PLUGIN
    root = old / "core" / "sovereign"
    root.mkdir(parents=True)
    (old / "metadata.yaml").write_text("name: " + PLUGIN, encoding="utf-8")
    (root / STATE).write_bytes(b'{"example:GroupMessage:42":{"spoken_count":17}}')
    (root / "adj.log").write_text("private test data", encoding="utf-8")
    (old / STATE).write_text('{"example:GroupMessage:42":{"spoken_count":2}}', encoding="utf-8")
    target = tmp_path / "data" / "plugin_data" / PLUGIN / "sovereign" / STATE
    prepare(tmp_path)
    assert not target.exists()
    prepare(tmp_path, apply=True)
    assert target.read_bytes() == (root / STATE).read_bytes()
    assert list(target.parent.iterdir()) == [target]
    target.write_bytes(b"{}")
    prepare(tmp_path, apply=True)
    assert target.read_bytes() == b"{}"
    target.write_bytes(b"broken")
    with pytest.raises(ValueError):
        prepare(tmp_path, apply=True)
    assert target.read_bytes() == b"broken"


def test_corrupt_state_is_preserved_and_reported(tmp_path, monkeypatch):
    _, data = isolated(tmp_path, monkeypatch)
    destination = data / "sovereign" / "sovereign_state.json"
    destination.parent.mkdir(parents=True)
    destination.write_bytes(b"bad state")
    new = runtime.SovereignCore(NS(), {}, data_root=data)
    assert new.rt.storage_error
    new.rt.state("sample:GroupMessage:42").spoken_count = 1
    new.rt.save()
    assert destination.read_bytes() == b"bad state"


def test_failed_save_retains_previous_snapshot_and_can_retry(tmp_path, monkeypatch):
    from ..core.sovereign import gate

    path = tmp_path / "snapshot.json"
    rt = gate.SovereignRuntime(store_path=path)
    state = rt.state("mock:GroupMessage:42")
    state.spoken_count = 5
    rt.save()
    original = path.read_bytes()
    state.spoken_count = 7

    def disk_full(*args):
        raise OSError("no space")

    with monkeypatch.context() as patch:
        patch.setattr(gate.os, "replace", disk_full)
        rt.save()
    assert rt.storage_error
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]
    rt.save()
    assert not rt.storage_error
    assert gate.SovereignRuntime(store_path=path).state("mock:GroupMessage:42").spoken_count == 7


@pytest.mark.parametrize("fragment", [
    '"spoken_count":"broken"', '"spoken_count":-1', '"spoken_count":1.2',
    '"energy":"invalid"', '"energy":NaN', '"tick_ts":1e999',
    '"affect":{"warmth":null}', '"spoken_count":9,"spoken_count":0',
])
def test_partial_corruption_never_replaces_valid_sessions(tmp_path, fragment):
    from ..core.sovereign import gate
    from ..core.sovereign.prepare_state_upgrade import PLUGIN, STATE, prepare

    plugin = tmp_path / "data" / "plugins" / PLUGIN
    old = plugin / "core" / "sovereign" / STATE
    old.parent.mkdir(parents=True)
    (plugin / "metadata.yaml").write_text("name: " + PLUGIN, encoding="utf-8")
    raw = ('{"valid":{"spoken_count":17},"bad":{' + fragment + '}}').encode()
    old.write_bytes(raw)
    with pytest.raises(ValueError):
        prepare(tmp_path, apply=True)
    assert not (tmp_path / "data" / "plugin_data").exists()
    rt = gate.SovereignRuntime(store_path=old)
    assert rt.storage_error == "read"
    rt.state("valid").spoken_count = 1
    rt.save()
    assert old.read_bytes() == raw
    old.write_bytes(b'{"valid":{"spoken_count":17}}')
    assert gate.SovereignRuntime(store_path=old).state("valid").spoken_count == 17
