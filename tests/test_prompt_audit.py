"""Offline lifecycle and ordering contracts for optional prompt diagnostics."""
from __future__ import annotations

import asyncio
import json
import threading
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from astrbot_plugin_sovereign.core.sovereign import prompt_audit as audit, runtime, settings
from .test_sovereign_chain_merge import _Context, _Event


@pytest.fixture
def make_core(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "PLUGIN_DIR", tmp_path)
    for key in ("_LEGACY_ADJ", "_LEGACY_STATE"):
        monkeypatch.setattr(runtime, key, tmp_path / key)
    for key in ("_build_internal_learning", "_build_internal_horizons", "_build_internal_world"):
        monkeypatch.setattr(runtime.SovereignCore, key, lambda self: None)

    def make(keep=20):
        return runtime.SovereignCore(_Context(), {
            "sovereign_prompt_snapshot": True, "sovereign_prompt_snapshot_keep": keep,
        })

    return make


def _event(trace, scope="test:room", token=None):
    event = _Event("private-input")
    event.unified_msg_origin = scope
    event.set_extra("sovereign_trace", trace)
    event.set_extra("sovereign_snapshot_token", token)
    return event


def _prepare(core, trace, scope="test:room"):
    event = _event(trace, scope)
    zones = NS(system_prompt="private-logic", scene="private-scene", idea="private-idea", prompt="private-draft")
    core._save_prompt_snapshot(event, scope, zones, "private-persona")
    return event


def _dispatch(core, event):
    request = NS(system_prompt="private-system", prompt="private-final", arguments=["private-tool"])
    core._advance_prompt_snapshot(event, "dispatched", request)
    request.prompt = "changed-after-submit"


@pytest.fixture
def blocked_write(monkeypatch):
    """Synchronize on real I/O entry instead of guessing how fast a machine is."""
    entered, release = threading.Event(), threading.Event()
    writes = []
    original = audit._write

    def slow(path, row):
        writes.append((path.stem, row["status"], threading.get_ident()))
        entered.set()
        if not release.wait(5):
            raise TimeoutError
        original(path, row)

    monkeypatch.setattr(audit, "_write", slow)
    yield NS(entered=entered, release=release, writes=writes)
    release.set()


@pytest.mark.asyncio
async def test_slow_io_is_off_loop_and_concurrent_updates_coalesce(make_core, blocked_write, tmp_path, monkeypatch):
    core = make_core()
    active = _prepare(core, "first")
    assert await asyncio.to_thread(blocked_write.entered.wait, 2)
    assert len(blocked_write.writes) == 1 and blocked_write.writes[0][:2] == ("first", "prepared")
    assert blocked_write.writes[0][2] != threading.get_ident()
    cold_reads = []
    load = audit._load

    def observed(path):
        cold_reads.append(threading.get_ident())
        return load(path)

    monkeypatch.setattr(audit, "_load", observed)

    async def turn(index):
        event = _prepare(core, f"t{index}", f"test:{index}")
        await asyncio.sleep(0)
        _dispatch(core, event)
        core._advance_prompt_snapshot(event, "delivered")

    try:
        await asyncio.gather(*(turn(i) for i in range(12)))
        _dispatch(core, active)
        core._advance_prompt_snapshot(active, "delivered")
        view = (await core._web_trace())["data"]["snapshots"]
        assert len(view) == 13 and {row["status"] for row in view.values()} == {"delivered"}
        assert "private-" not in repr(core._snapshot_writer._pending)
        assert "token" not in repr(view)
        view["first"]["logic"]["chars"] = -1
        assert core._snapshot_view()["first"]["logic"]["chars"] > 0
        assert len(blocked_write.writes) == 1
    finally:
        blocked_write.release.set()
        counts = await core.flush_prompt_snapshots()
    assert not cold_reads
    assert counts == {"written": 14, "coalesced": 25, "dropped": 0, "failed": 0}
    assert [status for name, status, _ in blocked_write.writes if name == "first"] == ["prepared", "delivered"]
    assert len({thread for _, _, thread in blocked_write.writes}) == 1
    rows = audit.read(tmp_path, core.cfg)
    assert len(rows) == 13 and all(r["status"] == "delivered" for r in rows.values())
    assert all(r["dispatched"]["prompt"] == audit._summary("private-final") for r in rows.values())
    assert all("private-" not in f.read_text(encoding="utf8") for f in (tmp_path / "prompt_snapshots").glob("*"))


@pytest.mark.asyncio
async def test_trace_reuse_inflight_isolates_generation_scope_and_terminal_states(make_core, blocked_write, tmp_path):
    core = make_core()
    stale = _prepare(core, "same")
    assert await asyncio.to_thread(blocked_write.entered.wait, 2)
    current = _prepare(core, "same")
    other = _event("same", "other:room", current.get_extra("sovereign_snapshot_token"))
    core._advance_prompt_snapshot(stale, "cancelled")
    core._advance_prompt_snapshot(other, "cancelled")
    core._advance_prompt_snapshot(current, "delivered")
    assert core._snapshot_view()["same"]["status"] == "prepared"
    _dispatch(core, current)
    core._advance_prompt_snapshot(current, "cancelled")
    core._advance_prompt_snapshot(stale, "delivered")
    assert core._snapshot_view()["same"]["status"] == "dispatched"
    core._advance_prompt_snapshot(current, "delivered")
    _dispatch(core, current)
    core._advance_prompt_snapshot(current, "cancelled")
    cancelled = _prepare(core, "cancel")
    core._advance_prompt_snapshot(cancelled, "cancelled")
    _dispatch(core, cancelled)
    blocked_write.release.set()
    await core.flush_prompt_snapshots()
    rows = audit.read(tmp_path, core.cfg)
    assert rows["same"]["status"] == "delivered" and rows["same"]["changed"]
    assert rows["cancel"]["status"] == "cancelled" and "dispatched" not in rows["cancel"]


@pytest.mark.asyncio
async def test_pressure_evicts_oldest_pending_trace_without_waiting(make_core, blocked_write, tmp_path):
    core = make_core()
    writer = core._snapshot_writer = audit.SnapshotWriter(tmp_path, capacity=3)
    _prepare(core, "busy")
    assert await asyncio.to_thread(blocked_write.entered.wait, 2)
    for i in range(12):
        event = _prepare(core, f"p{i}")
        _dispatch(core, event)
        assert len(writer._pending) <= 3
    assert writer.dropped == 9
    blocked_write.release.set()
    await core.flush_prompt_snapshots()
    assert writer.written == 4 and not writer.failed
    assert set(audit.read(tmp_path, core.cfg)) == {"busy", "p9", "p10", "p11"}


@pytest.mark.asyncio
async def test_atomic_replace_failure_preserves_previous_and_next_writes(make_core, tmp_path, monkeypatch):
    core = make_core()
    event = _prepare(core, "safe")
    await core.flush_prompt_snapshots()
    directory = tmp_path / "prompt_snapshots"
    path = directory / "safe.json"
    before = path.read_bytes()
    replace = Path.replace

    def fail_one(src, target):
        if target == path:
            raise PermissionError("private-disk-error")
        return replace(src, target)

    monkeypatch.setattr(Path, "replace", fail_one)
    _dispatch(core, event)
    _prepare(core, "next")
    await core.flush_prompt_snapshots()
    assert path.read_bytes() == before
    assert not list(directory.glob("*.tmp"))
    assert core._snapshot_writer.failed == 1 and (directory / "next.json").exists()
    monkeypatch.setattr(Path, "replace", replace)
    core._advance_prompt_snapshot(event, "delivered")
    await core.flush_prompt_snapshots()
    assert audit.read(tmp_path, core.cfg)["safe"]["status"] == "delivered"


@pytest.mark.asyncio
async def test_cold_receipts_and_web_restore_validate_disk_off_loop(make_core, tmp_path, monkeypatch):
    core = make_core()
    event = _prepare(core, "restore")
    await core.terminate()
    directory = tmp_path / "prompt_snapshots"
    file = directory / "restore.json"
    raw = json.loads(file.read_text(encoding="utf8"))
    raw["logic"]["text"] = raw["tool_arguments"] = "private-extra"
    file.write_text(json.dumps(raw), encoding="utf8")
    (directory / "bad.json").write_text("[", encoding="utf8")
    (directory / "wrong.json").write_text(json.dumps(raw), encoding="utf8")
    reboot = make_core()
    read_threads = []
    original = audit._load

    def load(path):
        read_threads.append(threading.get_ident())
        return original(path)

    monkeypatch.setattr(audit, "_load", load)
    restored = (await reboot._web_trace())["data"]["snapshots"]
    assert list(restored) == ["restore"] and restored["restore"]["status"] == "prepared"
    assert "token" not in repr(restored) and "private-" not in repr(restored)
    reboot._advance_prompt_snapshot(_event("restore", token="wrong"), "cancelled")
    reboot._advance_prompt_snapshot(_event("restore", "different", raw["token"]), "cancelled")
    _dispatch(reboot, event)
    reboot._advance_prompt_snapshot(event, "delivered")
    await reboot.flush_prompt_snapshots()
    assert reboot._snapshot_view()["restore"]["status"] == "delivered"
    assert (await reboot._web_trace())["data"]["snapshots"]["restore"]["status"] == "delivered"
    assert read_threads and threading.get_ident() not in read_threads
    assert "private-" not in file.read_text(encoding="utf8")


@pytest.mark.asyncio
async def test_live_disable_drains_then_reenable_and_shrink_prunes(make_core, blocked_write, tmp_path):
    core = make_core()
    event = _prepare(core, "before")
    assert await asyncio.to_thread(blocked_write.entered.wait, 2)
    _dispatch(core, event)
    host = NS(sovereign=core)
    on = {"sovereign_prompt_snapshot": True}
    off = {"sovereign_prompt_snapshot": False}
    settings.apply_live(host, on, off)
    assert not core.cfg["prompt_snapshot"]
    core._advance_prompt_snapshot(event, "delivered")
    ignored = _prepare(core, "off")
    assert not ignored.get_extra("sovereign_snapshot_token")
    assert "snapshots" not in (await core._web_trace())["data"]
    assert not core._snapshot_view()
    blocked_write.release.set()
    await core.flush_prompt_snapshots()
    rows = audit.read(tmp_path, core.cfg)
    assert list(rows) == ["before"] and rows["before"]["status"] == "dispatched"
    settings.apply_live(host, off, on)
    _prepare(core, "after")
    await core.flush_prompt_snapshots()
    assert set(audit.read(tmp_path, core.cfg)) == {"before", "after"}
    settings.apply_live(host, on, dict(on, sovereign_prompt_snapshot_keep=1))
    await core.flush_prompt_snapshots()
    assert list((tmp_path / "prompt_snapshots").glob("*.json")) == [tmp_path / "prompt_snapshots/after.json"]
    assert list(core._snapshot_view()) == ["after"]


@pytest.mark.asyncio
async def test_cancelled_flush_and_unload_wait_for_admitted_rows_only(make_core, blocked_write, tmp_path):
    core = make_core()
    _prepare(core, "first")
    assert await asyncio.to_thread(blocked_write.entered.wait, 2)
    event = _prepare(core, "last")
    waiter = asyncio.create_task(core.flush_prompt_snapshots())
    await asyncio.sleep(0)
    assert not waiter.done()
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    unload = asyncio.create_task(core.terminate())
    try:
        await asyncio.sleep(0)
        assert core._closing and not unload.done()
        assert not _prepare(core, "late").get_extra("sovereign_snapshot_token")
        core._advance_prompt_snapshot(event, "cancelled")
    finally:
        blocked_write.release.set()
        await unload
    await core.flush_prompt_snapshots()
    assert not core._snapshot_writer._pending and not core._snapshot_writer._recent
    rows = audit.read(tmp_path, core.cfg)
    assert set(rows) == {"first", "last"} and rows["last"]["status"] == "prepared"
    assert not core._snapshot_view()


def test_flush_in_independent_loops_never_reuses_loop_futures(make_core, tmp_path):
    core = make_core()

    async def turn(trace):
        event = _prepare(core, trace)
        _dispatch(core, event)
        await core.flush_prompt_snapshots()

    for trace in ("a", "b", "c"):
        asyncio.run(turn(trace))
        assert audit.read(tmp_path, core.cfg)[trace]["status"] == "dispatched"
    asyncio.run(core.terminate())
    assert not core._snapshot_writer.failed


@pytest.mark.asyncio
async def test_bad_trace_failed_prune_and_corrupt_recovery_do_not_stop_queue(make_core, tmp_path, monkeypatch):
    core = make_core(keep=1)
    for trace in ("-", "../invalid", "a" * 97):
        assert not _prepare(core, trace).get_extra("sovereign_snapshot_token")
    assert core._snapshot_writer._pool is None
    directory = tmp_path / "prompt_snapshots"
    directory.mkdir()
    (directory / "broken.json").write_text("[]", encoding="utf8")
    original = audit._prune

    def fail(*args):
        raise OSError("private-prune-error")

    monkeypatch.setattr(audit, "_prune", fail)
    core._advance_prompt_snapshot(_event("broken", token="fake"), "cancelled")
    _prepare(core, "ok")
    await core.flush_prompt_snapshots()
    assert core._snapshot_writer.failed == 2 and (directory / "ok.json").exists()
    monkeypatch.setattr(audit, "_prune", original)
    _prepare(core, "latest")
    await core.flush_prompt_snapshots()
    assert list(directory.glob("*.json")) == [directory / "latest.json"]
