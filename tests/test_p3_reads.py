"""End-to-end checks for sharing reads without sharing authorization or delivery."""
import asyncio
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.sovereign.ledger import Ledger
from astrbot_plugin_sovereign.core.sovereign.turn_reads import TurnReads
from .test_sovereign_budget import CONFLICT, _finish, core as core, sdk as sdk
from .test_sovereign_jev_merge import (
    UMO, _Event, _ModelContext, _crowd, _full_energy, _run, _spy_exit, build as build,
)


@pytest.mark.asyncio
@pytest.mark.parametrize("crowd", [True, False])
async def test_one_history_read_for_rules_and_jev(build, monkeypatch, crowd):
    ctx = _ModelContext()
    bot = build(ctx, mode="takeover", dry_run=False)
    if crowd:
        _crowd(bot)
    _full_energy(bot)
    monkeypatch.setattr(bot.rt, "_rng", lambda: 0.)
    _spy_exit(bot, monkeypatch)
    reader = Mock(wraps=bot._ledger.lines)
    bridge = bot.lib["jev_bridge"]
    build_turn = Mock(wraps=bridge.build_turn)
    monkeypatch.setattr(bot._ledger, "lines", reader)
    monkeypatch.setattr(bridge, "build_turn", build_turn)
    current = "那这件事到底该怎么办才好"
    await _run(bot, _Event(current))
    assert build_turn.call_count == len(ctx.calls) == reader.call_count == 1
    history = build_turn.call_args.args[0]
    assert len(history) == (3 if crowd else 0)
    assert all(row.text != current for row in history)


@pytest.mark.asyncio
async def test_veto_planner_logic_share_only_unchanged_local_reads(core, sdk, monkeypatch):
    core.cfg.update(veto_enabled=True, planner_enabled=True)
    sdk.persona["tools"] = []
    ev = sdk.event(CONFLICT)
    u = ev.unified_msg_origin
    ev.set_extra("sovereign_trace", "123456789")
    core._ledger.add(u, text=CONFLICT[:12]+"的线索", sender_name="小夏", message_id="original")
    core._ledger.add(u, text=CONFLICT, sender_name="小夏", message_id=ev.message_obj.message_id)
    reader = Mock(wraps=core._ledger.recent)
    lookup = AsyncMock(wraps=core._toolbox.call)
    monkeypatch.setattr(core._ledger, "recent", reader)
    monkeypatch.setattr(core._toolbox, "call", lookup)
    reads = TurnReads()
    assert not (await core.participation_veto(ev, u, time.time(), reads=reads))[0]
    await core.prepare_for_turn(ev, u, time.time(), reads=reads)
    req = await _finish(core, ev)
    assert sdk.calls == ["veto", "planner", "logic", "language"]
    assert reader.call_count == lookup.await_count == 1
    assert "的线索" not in req.prompt and not req.func_tool and not req.contexts
    for args in sdk.requests[:2]:
        assert "的线索" in args["prompt"]
    assert all(not isinstance(v, TurnReads) for v in vars(ev).values())


def test_reads_are_isolated_bounded_and_invalidated():
    a, b = UMO, "other:GroupMessage:" + UMO.split(":")[-1]
    ledger = Ledger(max_lines=2)
    reader = TurnReads()
    for scope, value in [(a, "old"), (b, "other"), (a, "new")]:
        ledger.add(scope, text=value, ts=1.)
    values = reader.recent(ledger, a, drop_last=1)
    values.clear()
    assert reader.recent(ledger, a, drop_last=1) == ["某人: old"]
    assert reader.recent(ledger, a, drop_last=0) == ["某人: old", "某人: new"]
    ledger.add(a, text="rotated", ts=1.)
    assert reader.recent(ledger, a, drop_last=0) == ["某人: new", "某人: rotated"]
    assert reader.recent(ledger, b, drop_last=0) == ["某人: other"]
    ledger.clear(b)
    assert not reader.recent(ledger, b, drop_last=0)
    assert ledger.chats() == 1


@pytest.mark.asyncio
async def test_recall_scope_key_cancel_and_invalidation():
    ledger = Ledger()
    reader = TurnReads()
    ok = NS(ok=True, text="有效来源")
    tool = NS(call=AsyncMock(side_effect=[ok, ok, ok, asyncio.CancelledError()]))
    assert await reader.recall(ledger, UMO, tool, "短句？") == "翻到之前提过：有效来源"
    assert await reader.recall(ledger, UMO, tool, "短句？")
    assert await reader.recall(ledger, UMO, tool, "短句")
    ledger.add(UMO, text="新入站")
    assert await reader.recall(ledger, UMO, tool, "短句")
    with pytest.raises(asyncio.CancelledError):
        await reader.recall(ledger, "other:GroupMessage:9", tool, "短句")
    assert tool.call.await_count == 4

    async def revoked(*args, **kwargs):
        ledger.clear(UMO)
        return ok

    assert not await reader.recall(ledger, UMO, NS(call=revoked), "短句")
