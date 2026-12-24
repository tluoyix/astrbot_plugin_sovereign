"""Synthetic public API registration and scoped, durable notification tests."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from ..core.integrations.registry import IntegrationRegistry
from .test_narrative_coordination import coordinator, envelope, SCOPE

NAME = "astrbot_plugin_livingmemory"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["active", "missing", "global_off", "session_off", "not_listed", "config_error",
                                  "shadow", "unbound", "wrong_account", "retired"])
async def test_plugin_access_per_session(tmp_path, case):
    partner = NS(handle_memory_recall=Mock(), handle_memory_reflection=Mock(),
                 ingest_events=AsyncMock(return_value={"accepted": 1}), closed=case == "retired")
    meta = NS(name=NAME, activated=case != "global_off", star_cls=partner)
    group = SCOPE["umo"]
    def config(umo):
        if case == "config_error":
            raise RuntimeError("offline")
        return {"plugin_set": ["astrbot_plugin_sovereign"] if case == "not_listed" else ["*"],
                "disabled_plugins": [NAME] if case == "session_off" else []}
    ctx = NS(get_all_stars=lambda: [] if case == "missing" else [meta], get_config=config)
    owner = coordinator(tmp_path)
    host = owner.plugin
    host.context = ctx
    host.integrations = IntegrationRegistry(ctx, owner=host)
    host.is_session_shadow_mode = lambda *args, **kwargs: case == "shadow"
    host._sessions = {} if case == "unbound" else {group: NS(
        umo=group, session_key=group, bot_id="other" if case == "wrong_account" else "owner",
        is_recalled=lambda mid: False, group_id="1")}
    row = envelope()
    row["data"]["account_id"] = "owner"
    try:
        owner.journal.enqueue(row, ("livingmemory",), 1)
        await owner.dispatch()
        assert partner.ingest_events.await_count == int(case == "active")
    finally:
        await owner.close_io()


def connected(tmp_path, cfg, sink):
    meta = NS(name=NAME, activated=True, star_cls=sink)
    ctx = NS(get_all_stars=lambda: [meta], get_config=lambda umo: cfg.get(umo, {}))
    coordinator_ = coordinator(tmp_path)
    owner = coordinator_.plugin
    owner.integrations = IntegrationRegistry(ctx, owner=owner)
    owner.context = ctx
    owner._sessions = {}
    owner._runtime_config.narrative_all_groups = True
    return coordinator_


def memory():
    return NS(handle_memory_recall=Mock(), handle_memory_reflection=Mock(),
              recall_context=AsyncMock(return_value={"available": True}),
              ingest_events=AsyncMock(return_value={"accepted": 1}))


@pytest.mark.asyncio
async def test_recall_uses_exact_session_and_rechecks_permission(tmp_path):
    sink = memory()
    scope = dict(SCOPE, umo="second:GroupMessage:1", platform="second")
    cfg = {SCOPE["umo"]: {"disabled_plugins": [NAME]}}
    manager = connected(tmp_path, cfg, sink)
    try:
        assert await manager.call("livingmemory", "recall_context", SCOPE) is None
        assert (await manager.call("livingmemory", "recall_context", scope))["available"]
        assert sink.recall_context.await_count == 1

        async def revoke(current):
            cfg[current["umo"]] = {"plugin_set": ["astrbot_plugin_sovereign"]}
            return {"available": True}

        sink.recall_context.side_effect = revoke
        assert await manager.call("livingmemory", "recall_context", scope) is None
        assert sink.recall_context.await_count == 2
        assert await manager.call("livingmemory", "recall_context", scope) is None
        assert sink.recall_context.await_count == 2
    finally:
        await manager.close_io()


@pytest.mark.asyncio
async def test_account_binding_after_restart_does_not_lose_or_duplicate(tmp_path):
    sink = memory()
    manager = connected(tmp_path, {}, sink)
    row = envelope()
    row["data"]["account_id"] = "one"
    manager.journal.enqueue(row, ("livingmemory",), 1)
    await manager.dispatch()
    assert manager.journal.pending() and not sink.ingest_events.called
    await manager.close_io()
    manager = connected(tmp_path, {}, sink)
    try:
        manager.plugin._sessions[SCOPE["umo"]] = NS(bot_id="one", is_recalled=lambda _: False)
        await manager.dispatch()
        await manager.dispatch()
        assert sink.ingest_events.await_count == 1 and not manager.journal.pending()
    finally:
        await manager.close_io()


@pytest.mark.asyncio
async def test_suspended_closure_does_not_replay_unconfirmed_effect(tmp_path):
    sink = memory()
    sink.ingest_events.side_effect = TimeoutError("synthetic")
    manager = connected(tmp_path, {}, sink)
    manager.journal.enqueue(envelope(), ("livingmemory",), 1)
    await manager.dispatch()
    assert manager.journal.pending() and sink.ingest_events.await_count == 1
    await manager.close_io()
    manager = connected(tmp_path, {}, sink)
    try:
        await manager.dispatch()
        assert sink.ingest_events.await_count == 1 and manager.journal.pending()
    finally:
        await manager.close_io()


@pytest.mark.asyncio
async def test_disabled_session_cannot_block_another_or_resurrect_old_message(tmp_path):
    sink = memory()
    cfg = {SCOPE["umo"]: {"disabled_plugins": [NAME]}}
    manager = connected(tmp_path, cfg, sink)
    try:
        row_a = envelope("denied")
        row_b = envelope("other")
        row_b["scope"] = dict(SCOPE, platform="another", umo="another:GroupMessage:1")
        manager.journal.enqueue(row_a, ("livingmemory",), 1)
        manager.journal.enqueue(row_b, ("livingmemory",), 2)
        await manager.dispatch()
        assert sink.ingest_events.await_count == 1
        assert sink.ingest_events.await_args.args[0][0]["event_id"] == "other"
        cfg.clear()
        await manager.dispatch()
        assert not manager.journal.pending() and sink.ingest_events.await_count == 1
    finally:
        await manager.close_io()
