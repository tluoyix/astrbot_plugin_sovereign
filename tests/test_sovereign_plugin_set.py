"""真开关联动（plugin_set）。

``inject_scope`` 只改本事件的内存字段，这一轮过去就没了。``sync_plugin_set``
写的是宿主会话绑定，持久化、下一轮 WakingCheckStage 直接按它筛插件——
它是整套东西里唯一会留下跨重启副作用的地方，所以自律要钉死：

* 默认关，不开一个字都不写；
* 只认带归属标记的那条为自己写的，用户自设的白名单不碰；
* 非接管态精确删掉自己那条；卸载时也要撤，否则统御没了别家还被关着。
"""

from __future__ import annotations

import pytest

from astrbot_plugin_sovereign.core.sovereign import runtime as rt

UMO = "助手:GroupMessage:200000002"
OTHER = "astrbot_plugin_livingmemory"


class _Context:
    def get_using_provider(self, *_args, **_kwargs):
        return None


@pytest.fixture
def host(tmp_path, monkeypatch):
    """离线宿主：一个 dict 当会话库，读写都记下来。"""
    monkeypatch.setattr(rt, "STATE_PATH", tmp_path / "sovereign_state.json")
    monkeypatch.setattr(rt, "ADJ_LOG", tmp_path / "adj.log")

    store: dict = {}
    writes: list = []

    async def _read(umo):
        return dict(store.get(umo, {}))

    async def _write(umo, changes):
        writes.append((umo, dict(changes)))
        current = dict(store.get(umo, {}))
        for path, value in changes.items():
            if value is None:
                current.pop(path, None)
            else:
                current[path] = value
        store[umo] = current
        return current

    monkeypatch.setattr(rt, "_read_overrides", _read)
    monkeypatch.setattr(rt, "_write_overrides", _write)

    def _build(**cfg):
        conf = {f"sovereign_{k}": v for k, v in cfg.items()}
        return rt.SovereignCore(_Context(), conf)

    return _build, store, writes


@pytest.mark.asyncio
async def test_disabled_writes_nothing(host):
    build, store, writes = host
    core = build(mode="takeover", dry_run=False, inject_plugin_allow=[OTHER])
    assert await core.sync_plugin_set(UMO) == "off"
    assert writes == [] and store == {}


@pytest.mark.asyncio
async def test_takeover_writes_marked_list(host):
    build, store, writes = host
    core = build(
        mode="takeover", dry_run=False, plugin_set_enabled=True, inject_plugin_allow=[OTHER]
    )
    assert await core.sync_plugin_set(UMO) == "written"
    written = store[UMO]["plugin_set"]
    assert rt.PLUGIN_SET_MARK in written
    assert rt.PLUGIN_NAME in written, "把自己筛掉了，统御就再也不说话了"
    assert OTHER in written


@pytest.mark.asyncio
async def test_second_call_is_cached(host):
    build, store, writes = host
    core = build(mode="takeover", dry_run=False, plugin_set_enabled=True)
    await core.sync_plugin_set(UMO)
    assert await core.sync_plugin_set(UMO) == "skip"
    assert len(writes) == 1, "每条消息都写一遍宿主库就成了打点器"


@pytest.mark.asyncio
async def test_shadow_does_not_narrow(host):
    build, store, writes = host
    core = build(mode="shadow", dry_run=False, plugin_set_enabled=True)
    assert await core.sync_plugin_set(UMO) == "skip"
    assert writes == []


@pytest.mark.asyncio
async def test_switching_to_off_clears_own_entry(host):
    build, store, writes = host
    core = build(mode="takeover", dry_run=False, plugin_set_enabled=True)
    await core.sync_plugin_set(UMO)
    core.cfg["mode"] = "off"
    assert await core.sync_plugin_set(UMO) == "cleared"
    assert writes[-1] == (UMO, {"plugin_set": None})
    assert "plugin_set" not in store[UMO]


@pytest.mark.asyncio
async def test_switching_to_shadow_clears_own_entry(host):
    build, store, writes = host
    core = build(mode="takeover", dry_run=False, plugin_set_enabled=True)
    await core.sync_plugin_set(UMO)
    core.cfg["mode"] = "shadow"
    assert await core.sync_plugin_set(UMO) == "cleared"


@pytest.mark.asyncio
async def test_foreign_plugin_set_is_not_clobbered(host):
    build, store, writes = host
    store[UMO] = {"plugin_set": ["someone_elses_choice"]}
    core = build(mode="takeover", dry_run=False, plugin_set_enabled=True)
    assert await core.sync_plugin_set(UMO) == "skip"
    assert writes == []
    assert store[UMO]["plugin_set"] == ["someone_elses_choice"]


@pytest.mark.asyncio
async def test_foreign_plugin_set_is_not_cleared_either(host):
    build, store, writes = host
    store[UMO] = {"plugin_set": ["someone_elses_choice"]}
    core = build(mode="off", plugin_set_enabled=True)
    assert await core.sync_plugin_set(UMO) == "skip"
    assert writes == []
    assert store[UMO]["plugin_set"] == ["someone_elses_choice"]


@pytest.mark.asyncio
async def test_marked_entry_survives_restart_and_gets_cleared(host):
    """重启后内存缓存空了，靠标记仍认得出是自己写的。"""
    build, store, writes = host
    first = build(mode="takeover", dry_run=False, plugin_set_enabled=True)
    await first.sync_plugin_set(UMO)
    reborn = build(mode="off", plugin_set_enabled=True)
    assert await reborn.sync_plugin_set(UMO) == "cleared"
    assert "plugin_set" not in store[UMO]


@pytest.mark.asyncio
async def test_allowlist_change_rewrites(host):
    build, store, writes = host
    core = build(mode="takeover", dry_run=False, plugin_set_enabled=True)
    await core.sync_plugin_set(UMO)
    core.cfg["inject_plugin_allow"] = [OTHER]
    assert await core.sync_plugin_set(UMO) == "written"
    assert OTHER in store[UMO]["plugin_set"]


@pytest.mark.asyncio
async def test_group_allow_gates_the_switch(host):
    build, store, writes = host
    core = build(
        mode="takeover",
        dry_run=False,
        plugin_set_enabled=True,
        group_allow=["1000000001"],
    )
    assert await core.sync_plugin_set(UMO) == "skip"
    assert writes == []


@pytest.mark.asyncio
async def test_empty_umo_is_ignored(host):
    build, store, writes = host
    core = build(mode="takeover", dry_run=False, plugin_set_enabled=True)
    assert await core.sync_plugin_set("") == "off"
    assert writes == []


@pytest.mark.asyncio
async def test_terminate_revokes_written_entries(host):
    build, store, writes = host
    core = build(mode="takeover", dry_run=False, plugin_set_enabled=True)
    await core.sync_plugin_set(UMO)
    await core.terminate()
    assert writes[-1] == (UMO, {"plugin_set": None})
    assert "plugin_set" not in store[UMO], "卸载后别家插件不该还被关着"


@pytest.mark.asyncio
async def test_host_read_failure_is_survivable(host, monkeypatch):
    build, store, writes = host

    async def _boom(umo):
        raise RuntimeError("db down")

    monkeypatch.setattr(rt, "_read_overrides", _boom)
    core = build(mode="takeover", dry_run=False, plugin_set_enabled=True)
    assert await core.sync_plugin_set(UMO) == "skip"
    assert writes == []


@pytest.mark.asyncio
async def test_host_write_failure_does_not_cache_success(host, monkeypatch):
    build, store, writes = host

    async def _boom(umo, changes):
        raise RuntimeError("db down")

    monkeypatch.setattr(rt, "_write_overrides", _boom)
    core = build(mode="takeover", dry_run=False, plugin_set_enabled=True)
    assert await core.sync_plugin_set(UMO) == "skip"
    assert core._plugin_set_done.get(UMO) is None, "写失败却记成已完成，就再也不会重试"


# ---------------------------------------------------------------- S5 卸载回归
@pytest.mark.asyncio
async def test_switching_the_real_switch_off_sweeps_own_residue(host):
    """关掉开关的语义是「以后别再收窄」，不是「把已经收窄的留着」。"""
    build, store, writes = host
    core = build(mode="takeover", dry_run=False, plugin_set_enabled=True)
    await core.sync_plugin_set(UMO)
    core.cfg["plugin_set_enabled"] = False
    assert await core.sync_plugin_set(UMO) == "cleared"
    assert "plugin_set" not in store[UMO], "开关关了，别家不该还被关在门外"


@pytest.mark.asyncio
async def test_switch_off_sweeps_residue_left_by_a_previous_process(host):
    """进程崩了没跑到 terminate：重启后开关是关的，仍要认标记撤掉残留。"""
    build, store, writes = host
    first = build(mode="takeover", dry_run=False, plugin_set_enabled=True)
    await first.sync_plugin_set(UMO)
    reborn = build(mode="off")
    assert await reborn.sync_plugin_set(UMO) == "cleared"
    assert "plugin_set" not in store[UMO]


@pytest.mark.asyncio
async def test_switch_off_never_touches_a_foreign_whitelist(host):
    build, store, writes = host
    store[UMO] = {"plugin_set": ["someone_elses_choice"]}
    core = build(mode="takeover", dry_run=False)
    assert await core.sync_plugin_set(UMO) == "off"
    assert writes == []
    assert store[UMO]["plugin_set"] == ["someone_elses_choice"]


@pytest.mark.asyncio
async def test_sweep_probes_each_session_only_once(host, monkeypatch):
    """残留探测不能变成每条消息一次宿主库 IO。"""
    build, store, writes = host
    reads: list = []
    original = rt._read_overrides

    async def _counting(umo):
        reads.append(umo)
        return await original(umo)

    monkeypatch.setattr(rt, "_read_overrides", _counting)
    core = build(mode="off")
    for _ in range(3):
        assert await core.sync_plugin_set(UMO) == "off"
    assert reads == [UMO]


@pytest.mark.asyncio
async def test_terminate_keeps_a_whitelist_the_user_replaced(host):
    """撤之前再认一次标记：用户事后在面板改过的那条已经不是我们的了。"""
    build, store, writes = host
    core = build(mode="takeover", dry_run=False, plugin_set_enabled=True)
    await core.sync_plugin_set(UMO)
    store[UMO]["plugin_set"] = ["my_own_choice"]
    writes.clear()
    await core.terminate()
    assert writes == [], "不该把用户自设的白名单删掉"
    assert store[UMO]["plugin_set"] == ["my_own_choice"]