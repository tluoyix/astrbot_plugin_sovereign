"""Time-of-use regressions for delayed Logic and SDK execution (no network)."""

import asyncio
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.integrations import dynamics_learning
from astrbot_plugin_sovereign.core.arbiter import ArbitrationResult
from astrbot_plugin_sovereign.core.platform_bridge import parse_group_event
from astrbot_plugin_sovereign.core.sovereign import budget
from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore
from .test_sovereign_budget import core, sdk, _enter, BRIEF, TOOL  # noqa: F401 -- pytest fixtures
from .test_peer_precheck import setup, UMO, SELF, OTHER, ACTOR  # noqa: F401 -- pytest fixtures
from .test_member_stop import _stop_event

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    "mutation",
    [
        "discard",
        "deny",
        "active",
        "persona",
        "none",
        "same_name",
        "replace_handler",
        "permission_wait",
        "after_action",
        "identity",
        "policy",
        "shutdown",
        "queue_wait",
    ],
)
async def test_tool_during_wait(core, sdk, mutation, monkeypatch):  # noqa: F811 -- pytest fixtures
    event = sdk.event()
    umo = event.unified_msg_origin
    core.cfg.update(tool_followups=2, veto_enabled=False)
    await _enter(core, event)
    m = core.context.provider_manager.llm_tools
    sdk.script = ["tool", BRIEF]
    started, release = asyncio.Event(), asyncio.Event()
    orig = sdk.provider.text_chat

    async def delay(**kw):
        ret = await orig(**kw)
        if ret.tools_call_name:
            started.set()
            await release.wait()
        return ret

    sdk.provider.text_chat = delay
    if mutation in ("permission_wait", "after_action", "queue_wait"):
        sdk.provider.text_chat = orig

        async def suspend(*args, **kwargs):
            started.set()
            await release.wait()

        if mutation == "permission_wait":
            m._check_tool_permission.side_effect = suspend
        elif mutation == "after_action":
            sdk.tool.side_effect = suspend
        else:
            from astrbot_plugin_sovereign.core.sovereign import logic

            async def queued(provider, lane, invoke, **kwargs):
                await suspend()
                return await invoke()

            monkeypatch.setattr(logic, "context_budget", lambda _: NS(run=queued))
    task = asyncio.create_task(core.prepare_for_turn(event, umo, time.time()))
    await asyncio.wait_for(started.wait(), 3)
    if mutation == "discard":
        core.discard_exit_request(event)
    if mutation == "deny":
        core.cfg.update(inject_guard_enabled=True, inject_deny_tools=[TOOL])
    if mutation == "active":
        m.get_func(TOOL).active = False
    if mutation == "persona":
        sdk.persona["tools"] = []
    if mutation == "same_name":
        m.remove_func(TOOL)
        m.add_func(TOOL, [], TOOL, sdk.tool)
    if mutation == "replace_handler":
        m.get_func(TOOL).handler = AsyncMock()
    if mutation == "identity":
        core.context.persona_manager.resolve_selected_persona.return_value = ("changed", sdk.persona, False)
    if mutation == "policy":
        core.context.get_config = lambda **kw: {"provider_settings": {"enable": False}}
    if mutation == "shutdown":
        core._closing = True
    if mutation in ("after_action", "queue_wait", "permission_wait"):
        core.discard_exit_request(event)
    release.set()
    await task
    assert sdk.tool.await_count == int(mutation in ("none", "after_action"))
    if mutation == "replace_handler":
        m.get_func(TOOL).handler.assert_not_called()
    assert sdk.calls.count("logic") == ({"none": 2, "queue_wait": 0}.get(mutation, 1))
    assert bool(core.take_exit_request(event)) == (mutation == "none")


@pytest.mark.parametrize(
    "case",
    [
        "stop",
        "recall",
        "control",
        "host_deny",
        "persona",
        "stop_other",
        "disable",
        "unregister",
        "switch",
        "after_tool",
    ],
)
async def test_full_flush(setup, core, sdk, case, monkeypatch):  # noqa: F811 -- pytest fixtures
    host, rt, _ = setup
    owner = host.sovereign
    owner.context = core.context
    owner.cfg.update(veto_enabled=False, planner_enabled=False, tool_followups=2, logic_provider_id="same")
    owner.prepare_for_turn = SovereignCore.prepare_for_turn.__get__(owner)
    source = sdk.event(body="帮忙看看？", mid="source", session="group_100")
    from astrbot.core.message.components import At, Plain

    source.group_id = "group_100"
    source.message_obj.group_id = "group_100"
    source.message_obj.message = [At(qq=SELF), Plain("帮忙看看？")]
    source.get_sender_id = lambda: ACTOR
    source.get_group_id = lambda: "group_100"
    source.get_self_id = lambda: SELF
    source.get_platform_name = lambda: "mock"
    source.get_platform_id = lambda: "mock"
    source.unified_msg_origin = UMO
    source.set_extra("sovereign_trace", "12345")
    source.is_at_or_wake_command = True
    source.send = AsyncMock(side_effect=AssertionError("no transport"))
    parsed = parse_group_event(source)
    monkeypatch.setattr(host.arbiter, "evaluate", Mock(return_value=ArbitrationResult(True, 0.92, 0.6, "ok")))
    monkeypatch.setattr(host, "_reply_owned_text", AsyncMock())
    monkeypatch.setattr(dynamics_learning, "begin_merge", Mock(return_value=None))
    sdk.script = ["tool", BRIEF]
    called, done = asyncio.Event(), asyncio.Event()
    original = sdk.provider.text_chat

    async def wait(**kw):
        ret = await original(**kw)
        if ret.tools_call_name:
            called.set()
            await done.wait()
        return ret

    if case == "after_tool":

        async def hold_tool(event):
            called.set()
            await done.wait()
            return "done"

        sdk.tool.side_effect = hold_tool
    else:
        sdk.provider.text_chat = wait
    task = asyncio.create_task(host._flush_single_event(parsed, source, rt, native_pipeline=True))
    try:
        await asyncio.wait_for(called.wait(), 5)
        if case in ("stop", "after_tool"):
            await host.cmd_stop_reply(_stop_event(source, ACTOR))
            assert rt.user_revisions[ACTOR] == 1
        if case == "stop_other":
            await host.cmd_stop_reply(_stop_event(source, OTHER))
        if case == "disable":
            host.enabled = False
        if case == "switch":
            owner.cfg["mode"] = "off"
        if case == "unregister":
            owner.context.provider_manager.llm_tools.remove_func(TOOL)
        if case == "recall":
            await host.on_platform_recall_notice(
                NS(
                    unified_msg_origin=UMO,
                    message_obj=NS(
                        raw_message={"notice_type": "group_recall", "message_id": "source", "group_id": "group_100"}
                    ),
                )
            )
            assert rt.is_recalled("source")
        if case == "host_deny":
            owner.context.provider_manager.llm_tools._check_tool_permission.return_value = "denied"
        if case == "persona":
            sdk.persona["tools"] = []
        done.set()
        await task
        valid = case in ("control", "stop_other", "host_deny")
        assert sdk.tool.await_count == int(case in ("control", "stop_other", "after_tool"))
        assert sdk.calls.count("logic") == (2 if valid else 1)
        assert bool(source.get_extra("sovereign_exit_request")) == valid
        assert not source.send.await_count
        assert budget.attached(source).preparation_current is None
    finally:
        done.set()
        await asyncio.gather(task, return_exceptions=True)
        await host.terminate()
