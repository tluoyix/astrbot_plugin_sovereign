"""Exercise takeover itself on AstrBot 4.29.4, not only the unrelated native runner."""
from importlib.util import find_spec
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock
import time

import pytest

from .test_sovereign_budget import core as core, _enter, BRIEF
from ..core.sovereign import budget


@pytest.mark.asyncio
@pytest.mark.skipif(find_spec("astrbot.core.astr_agent_runtime") is not None, reason="legacy SDK path")
@pytest.mark.parametrize("case", ["ok", "disabled", "no_provider", "stopped", "wrong_account", "unexpected_tool"])
async def test_takeover_can_prepare_text_on_legacy_sdk(core, case):
    from ..integration.test_persona_agent import Event
    from astrbot.core.provider.entities import LLMResponse
    ev = Event()
    ev.unified_msg_origin = "test:GroupMessage:42"
    core.cfg.update(jev_backend="rules", veto_enabled=False, planner_enabled=False)
    async def reply(**kwargs):
        if case == "stopped":
            ev.stop_event()
        if case == "wrong_account":
            ev.message_obj.self_id = "another"
        if case == "unexpected_tool":
            return NS(role="assistant", completion_text=BRIEF, tools_call_name=["unknown"])
        return LLMResponse(role="assistant", completion_text=BRIEF)

    generate = AsyncMock(side_effect=reply)
    core.cfg["logic_provider_id"] = ""
    core.context = NS(
        llm_generate=generate, get_config=lambda umo: {"provider_settings": {"enable": case != "disabled"}},
        get_current_chat_provider_id=AsyncMock(return_value="" if case == "no_provider" else "same"))

    await _enter(core, ev)
    await core.prepare_for_turn(ev, ev.unified_msg_origin, time.time())
    assert generate.await_count == int(case not in {"disabled", "no_provider"})
    if case != "ok":
        assert core.take_exit_request(ev) is None
        return
    assert not generate.call_args.kwargs.get("func_tool")
    assert budget.attached(ev).calls == ["logic"]
    req = core.take_exit_request(ev)
    assert req is not None and req._sovereign_language
    from ..main import SovereignPlugin
    req.func_tool = NS(tools=["not-authorized"])
    await SovereignPlugin.sovereign_inject_finish(NS(sovereign=core, _shutting_down=False), ev, req)
    assert not ev.is_stopped() and not req.func_tool
    assert budget.attached(ev).calls == ["logic", "language"]
