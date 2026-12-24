"""Stage-level accounting with only synthetic providers."""
from types import SimpleNamespace as NS
from unittest.mock import Mock, AsyncMock
import time

import pytest

from .test_sovereign_budget import core as core, sdk as sdk, _enter, _finish, CONFLICT
from ..core.sovereign import budget


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["jev", "planner", "veto"])
async def test_missing_session_model_never_leaves_session(core, stage):
    scope = "synthetic:GroupMessage:42"
    foreign = AsyncMock(return_value=NS(role="assistant", completion_text="unrelated"))
    provider = NS(text_chat=foreign, meta=lambda: NS(id="global"))
    core.context.get_using_provider = Mock(side_effect=lambda umo=None: None if umo else provider)
    call = core._transport(scope, stage, "")
    if call is not None:
        await call("test", "synthetic", 8)
    assert not foreign.called
    assert core.context.get_using_provider.call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["empty", "no_provider", "failure", "valid"])
async def test_logic_unavailable_does_not_retry_forever(core, sdk, fault):
    core.cfg.update(jev_backend="rules", logic_provider_id="", planner_enabled=False)
    ev = sdk.event("你好呀")
    await _enter(core, ev)
    if fault == "empty":
        core.context.get_current_chat_provider_id = AsyncMock(return_value="")
    if fault == "no_provider":
        core.context.get_current_chat_provider_id = AsyncMock(side_effect=LookupError("test"))
    if fault == "failure":
        sdk.provider.text_chat = AsyncMock(side_effect=RuntimeError("offline"))
    await core.prepare_for_turn(ev, ev.unified_msg_origin, time.time())
    handoff = core.take_exit_request(ev)
    assert bool(handoff) is (fault == "valid")
    if fault in {"empty", "no_provider"}:
        assert not sdk.calls
    if fault == "failure":
        assert sdk.provider.text_chat.await_count == 1
    if fault == "valid":
        assert sdk.calls == ["logic"]


@pytest.mark.asyncio
@pytest.mark.parametrize("body,tools,script", [("你好呀", True, []), ("查查今天的安排", True, ["tool"]),
                                                 (CONFLICT, False, []), (CONFLICT, True, ["tool"])])
async def test_stage_control(core, sdk, body, tools, script):
    core.cfg.update(jev_backend="model", veto_enabled=False)
    sdk.script = list(script)
    if not tools:
        sdk.persona["tools"] = []
    event = sdk.event(body)
    await _enter(core, event)
    await core.prepare_for_turn(event, event.unified_msg_origin, time.time())
    await _finish(core, event)
    expected = ["jev"]
    if body == CONFLICT and not tools:
        expected.append("planner")
    expected.extend(["logic"] * (1 + len(script)) + ["language"])
    assert sdk.calls == budget.attached(event).calls == expected
