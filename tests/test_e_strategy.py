"""Real entry + Logic tool admission with synthetic providers."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from ..core.integrations import dynamics_learning
from ..core.sovereign import budget, runtime, strategy
from ..core.sovereign.ledger import Ledger
from ..core.sovereign.turn_reads import TurnReads
from .test_peer_precheck import setup as setup, UMO, SELF, ACTOR
from .test_sovereign_budget import core as core, sdk as sdk


@pytest.mark.parametrize("remaining,available,separate,expected", [
    (2, False, False, "integrated"), (3, True, True, "integrated"),
    (4, True, False, "integrated"), (4, True, True, "separate"),
    (3, False, False, "separate"),
])
def test_strategy_reserve(remaining, available, separate, expected):
    assert strategy.select(enabled=True, sensitive=True, available=available,
                           remaining=remaining, separate=separate).mode == expected
    assert strategy.select(enabled=False, sensitive=True, available=available, remaining=remaining).mode == "none"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,expected", [("simple", "none"), ("conflict", "integrated"),
                                             ("custom", "separate"), ("no_tool", "separate")])
async def test_strategy_at_actual_tool_set(setup, core, sdk, kind, expected):
    from astrbot.core.message.components import At, Plain

    host, rt, _ = setup
    owner = host.sovereign
    owner.context = core.context
    owner.cfg.update(planner_enabled=True, veto_enabled=False, logic_provider_id="same", tool_followups=2,
                     planner_provider_id="same" if kind in ("custom", "no_tool") else "")
    owner.prepare_for_turn = runtime.SovereignCore.prepare_for_turn.__get__(owner)
    if kind == "no_tool":
        sdk.persona["tools"] = []
    message = "你好" if kind == "simple" else "他们吵架了，都让我站队，怎么安慰他们？"
    ev = sdk.event(body=message, mid="stable", session="group_100")
    ev.group_id = ev.message_obj.group_id = "group_100"
    ev.message_obj.message = [At(qq=SELF), Plain(message)]
    ev.get_sender_id = lambda: ACTOR
    ev.get_group_id = lambda: "group_100"
    ev.get_self_id = lambda: SELF
    ev.get_platform_name = lambda: "mock"
    ev.get_platform_id = lambda: "mock"
    ev.unified_msg_origin = UMO
    ev.is_at_or_wake_command = True
    ev.send = AsyncMock(side_effect=AssertionError("transport"))
    from unittest.mock import patch
    try:
        with patch.object(dynamics_learning, "begin_merge", Mock(return_value=None)):
            await host.on_group_message(ev)
        turn = budget.attached(ev)
        assert turn.panel.strategy == expected
        assert sdk.calls.count("planner") == int(expected == "separate")
        assert sdk.calls.count("jev") == 0 and sdk.calls.count("logic") == 1
        assert owner.take_exit_request(ev) is not None
        assert owner.take_exit_request(ev) is None
        assert not ev.send.await_count
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_recalled_non_tail_never_reuses_read():
    ledger = Ledger()
    ledger.add("u", text="旧资料", message_id="past")
    ledger.add("u", text="最新消息", message_id="now")
    reads = TurnReads()

    async def lookup(*args, **kwargs):
        ledger.forget("u", "past")
        return NS(ok=True, text="旧资料")

    toolbox = NS(call=lookup)
    assert not await reads.recall(ledger, "u", toolbox, "旧")
    assert "旧资料" not in str(reads.recent(ledger, "u", drop_last=0))
