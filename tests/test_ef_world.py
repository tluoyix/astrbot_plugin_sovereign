"""Purely local character, clock, storage and extension tests."""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_sovereign.core.sovereign.world_derive.sdk.store import SQLiteStore
from astrbot_plugin_sovereign.core.sovereign.world_derive.sdk.hub import DynamicsHub
from astrbot_plugin_sovereign.core.sovereign.world_derive.store import WorldSQLiteStore
from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.world_bridge import WorldBridge
from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.contract import make_identity
from .test_sovereign_world import _init_sub, _stub


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["matched", "mismatch", "no_id", "close", "disabled",
                                  "switch", "epoch", "session", "account", "platform", "version"])
async def test_f14_recheck(tmp_path, mode):
    owner = _stub()
    owner.cfg["persona_id"] = "A"
    owner, sub = await _init_sub(tmp_path, owner)
    try:
        umo = sub.config["narrative_sessions"][0]
        runtime = owner.expression_host._sessions[umo]
        scope = {"persona_id": "B" if mode == "mismatch" else "A", "umo": umo}
        event = NS(unified_msg_origin=umo, get_self_id=lambda: runtime.bot_id)
        original = sub._persona_fallback

        async def fallback():
            if mode == "close":
                sub.closed = True
            if mode == "disabled":
                sub.config["enabled"] = False
            if mode == "switch":
                sub.config["persona_id"] = "B"
            if mode == "epoch":
                sub._epoch += 1
            if mode == "session":
                scope["umo"] = sub.config["narrative_sessions"][1]
            if mode == "account":
                event.get_self_id = lambda: "other"
            if mode == "version":
                sub.world._generation += 1
            return ("" if mode == "no_id" else "A", "only A")

        if mode == "platform":
            scope["platform"] = "other"
        sub._persona_fallback = fallback
        answer = await sub.get_character_context(scope, event)
        assert answer["available"] is (mode == "matched")
        assert answer["core_prompt"] == ("only A" if mode == "matched" else "")
        sub._persona_fallback = original
    finally:
        await sub.terminate()


@pytest.mark.asyncio
async def test_world_start_stop_reload(tmp_path):
    owner, sub = await _init_sub(tmp_path)
    world = sub.world
    task = world._heartbeat_task
    started = asyncio.Event()

    async def job(current):
        assert current()
        started.set()
        await asyncio.Event().wait()

    assert world._submit(job, name="offline", timeout=30)
    await started.wait()
    await asyncio.gather(sub.initialize(), sub.initialize())
    assert sub.world is world and world._heartbeat_task is task
    await asyncio.gather(sub.terminate(), sub.terminate())
    assert task.done() and not world._jobs and world.handle.disposed
    assert not world.start_heartbeat()
    with pytest.raises(RuntimeError):
        world.store.list_personas()
    _, replacement = await _init_sub(tmp_path)
    try:
        assert replacement.ready and not replacement.world.handle.disposed
        assert replacement.world is not world
    finally:
        await replacement.terminate()


@pytest.mark.asyncio
async def test_world_replaced_while_reading():
    bridge = WorldBridge(NS())
    world = NS(config={})
    state = [world]

    async def read(scope):
        state.clear()
        return {"available": True, "scope": scope, "core_prompt": "stale"}

    bridge.find_world_plugin = lambda: state[0] if state else None
    world.get_character_context = read
    world.get_snapshot = lambda scope: {"managed": True, "availability": "available", "scope": scope}
    result = await bridge.inspect_wake_and_profile(make_identity("A", "A"))
    assert not result["awake"] and not result["world_connected"] and not result["character_prompt"]


@pytest.mark.asyncio
async def test_sdk_reregister_preserves_new_owner():
    hub = DynamicsHub()
    a = hub.register_extension("test", "1")
    first, second = AsyncMock(), AsyncMock()
    a.on("on_idle_tick", first)
    b = hub.register_extension("test", "2")
    b.on("on_idle_tick", second)
    a.dispose()
    await hub.bus.emit("on_idle_tick", "offline")
    assert a.disposed and second.await_count == 1 and first.await_count == 0
    with pytest.raises(ValueError):
        hub.register_extension("test", "3", sdk_version="999.0")
    assert not b.disposed
    b.dispose()


def test_nested_sdk_savepoints_and_reopen(tmp_path):
    db = SQLiteStore(tmp_path/"world.sqlite3")
    db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY)")
    with pytest.raises(asyncio.CancelledError):
        with db.transaction(immediate=True):
            db.execute("INSERT INTO items VALUES (1)")
            raise asyncio.CancelledError()
    assert not db.fetchall("SELECT * FROM items")
    with db.transaction():
        db.execute("INSERT INTO items VALUES (2)")
        with pytest.raises(ValueError):
            with db.transaction():
                db.execute("INSERT INTO items VALUES (3)")
                raise ValueError()
    db.close()
    db.init()
    assert db.fetchall("SELECT * FROM items") == [{"id": 2}]
    db.close()


def test_old_world_schema_and_settings(tmp_path):
    path = tmp_path/"world.sqlite3"
    from astrbot_plugin_sovereign.core.sovereign.world_derive.store.schema import SCHEMA_SQL
    class Old(SQLiteStore):
        def _apply_schema(self, conn, current_version):
            conn.executescript(SCHEMA_SQL)
    old = Old(path)
    old.init()
    old.close()
    current = WorldSQLiteStore(path)
    current.save_config_overrides({"persona_id": "A", "enabled": False})
    current.close()
    again = WorldSQLiteStore(path)
    try:
        assert again.get_config_overrides() == {"persona_id": "A", "enabled": False}
        assert again.fetchall("SELECT * FROM horizon_receipts") == []
    finally:
        again.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["newer", "closed", "ok"])
async def test_weather_does_not_overwrite_manual_edit(tmp_path, mode):
    _, sub = await _init_sub(tmp_path)
    try:
        rt = sub.world
        rt.store.save_weather_record("A", {"mode": "open_meteo", "latitude": 1, "longitude": 1}, {"version": 1})
        token = rt.generation()

        async def fetch(*args):
            if mode == "newer":
                rt.store.save_weather_record("A", {"mode": "simulated"}, {"version": 2})
            if mode == "closed":
                rt._generation += 1
            return {"version": 3}

        rt.geo_weather._fetch_open_meteo = fetch
        await rt.geo_weather.get_weather("A", force_refresh=True, current=lambda: token == rt.generation())
        assert rt.store.get_weather_record("A")[1]["version"] == {"newer": 2, "closed": 1, "ok": 3}[mode]
    finally:
        await sub.terminate()
