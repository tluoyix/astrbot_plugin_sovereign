"""Do not transfer an admitted turn to a different bot account."""
import asyncio
import time

import pytest

from .test_sovereign_budget import core as core, sdk as sdk, _enter, BRIEF


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["same", "account", "sdk_account", "sender", "session"])
async def test_tool_rechecks_account_at_permission_return(core, sdk, case):
    ev = sdk.event()
    umo = ev.unified_msg_origin
    core.cfg.update(tool_followups=2, veto_enabled=False)
    await _enter(core, ev)
    sdk.script = ["tool", BRIEF]
    started = asyncio.Event()
    release = asyncio.Event()

    async def permission(*args, **kwargs):
        started.set()
        await release.wait()

    core.context.provider_manager.llm_tools._check_tool_permission.side_effect = permission
    task = asyncio.create_task(core.prepare_for_turn(ev, umo, time.time()))
    await asyncio.wait_for(started.wait(), 3)
    if case == "account":
        ev.message_obj.self_id = "different"
    if case == "sdk_account":
        ev.get_self_id = lambda: "other"
    if case == "sender":
        ev.message_obj.sender.user_id = "different"
    if case == "session":
        ev.unified_msg_origin = "test:GroupMessage:other"
    release.set()
    await task
    assert sdk.tool.await_count == int(case == "same")
    assert sdk.calls.count("logic") == (2 if case == "same" else 1)
    assert bool(core.take_exit_request(ev)) is (case == "same")
