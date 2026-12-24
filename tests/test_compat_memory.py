"""Owned runners validate memory without changing AstrBot's builder or other events."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from astrbot.core.astr_agent_runtime.main_agent import builder

from astrbot_plugin_sovereign.core import native_memory_bridge as memory
from astrbot_plugin_sovereign.core.agent_bridge import _require_native_source_guard
from astrbot_plugin_sovereign.core.member_boundary import BoundaryCancelled


def _turn():
    event = NS(_sovereign_owned_request=True, send=AsyncMock())
    request = NS(_lm_private_summary_sources_v1={"row": 1},
                 _lm_private_summary_validate_v1=AsyncMock(return_value=True))
    # AsyncMock invents arbitrary attributes by default. This callback has no
    # deferred summary finalizer, as for a regular async validation function.
    request._lm_private_summary_validate_v1._lm_summary_deferred_final_owner_v1 = None

    async def persona():
        return True

    persona._cd_private_persona_owner_v1 = (request, event)
    request._cd_private_persona_current_v1 = persona
    provider = NS(text_chat=AsyncMock(return_value="local"))
    runner = NS(req=request, run_context=NS(context=NS(event=event)), provider=provider)
    return runner, request, event


@pytest.mark.asyncio
async def test_plugin_lifecycle_does_not_wrap_host_builder():
    from .test_plugin_lifecycle import _plugin

    original = builder.build_main_agent
    host = _plugin()
    try:
        assert builder.build_main_agent is original
        assert not hasattr(host, "_native_request_bridge")
    finally:
        await host.terminate()
    assert builder.build_main_agent is original


@pytest.mark.parametrize("mismatch", ["host", "request", "event", "persona", "missing"])
def test_rejects_non_owned_or_mismatched_runner_before_wrapping(mismatch):
    runner, request, event = _turn()
    provider, send = runner.provider, event.send
    if mismatch == "host":
        event._sovereign_owned_request = False
    elif mismatch == "request":
        runner.req = NS()
    elif mismatch == "event":
        runner.run_context.context.event = NS()
    elif mismatch == "persona":
        request._cd_private_persona_current_v1._cd_private_persona_owner_v1 = (request, NS())
    else:
        del runner.run_context
    assert not memory.install_owned_memory_guard(runner, request, event)
    assert runner.provider is provider and event.send is send
    assert not hasattr(event, "_cd_owned_memory_sources_validate_v1")


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["event", "request", "summary", "persona", "revoked"])
async def test_local_guard_revocation_and_idempotent_install(change):
    runner, request, event = _turn()
    provider, send = runner.provider, event.send
    other = NS(provider=provider)
    assert memory.install_owned_memory_guard(runner, request, event)
    guarded, guarded_send = runner.provider, event.send
    assert memory.install_owned_memory_guard(runner, request, event)
    assert runner.provider is guarded and event.send is guarded_send
    assert other.provider is provider
    assert await runner.provider.text_chat() == "local"
    if change == "event":
        runner.run_context.context.event = NS()
    elif change == "request":
        runner.req = NS()
    elif change == "summary":
        request._lm_private_summary_sources_v1["row"] = 2
    elif change == "persona":
        request._cd_private_persona_current_v1 = None
    else:
        request._lm_private_summary_validate_v1.return_value = False
    with pytest.raises(BoundaryCancelled):
        await event.send("blocked")
    with pytest.raises(BoundaryCancelled):
        await runner.provider.text_chat()
    send.assert_not_awaited()
    provider.text_chat.assert_awaited_once()


@pytest.mark.asyncio
async def test_injection_without_sources_is_never_proof():
    runner, request, event = _turn()
    del request._lm_private_summary_sources_v1
    del request._lm_private_summary_validate_v1
    request._lm_private_injection_v1 = lambda *_: {"schema_version": 1, "segments": ["claim"]}
    provider = runner.provider
    validator, installed = _require_native_source_guard(runner, request, event)
    assert installed and callable(validator)
    with pytest.raises(BoundaryCancelled):
        await runner.provider.text_chat()
    provider.text_chat.assert_not_awaited()
    assert event._cd_native_memory_failure_reason_v1 == "injection_not_proven"


@pytest.mark.asyncio
async def test_copied_flags_cannot_exempt_send_tool_or_fallback_from_revocation():
    runner, request, event = _turn()
    event._cd_native_send_guard_v1 = True
    event._cd_native_memory_send_guard_v1 = True
    runner._cd_native_tool_guard_v1 = True
    runner._cd_native_memory_tool_guard_v1 = True
    send = event.send
    fallback = NS(text_chat=AsyncMock())
    runner.fallback_providers = [fallback]
    tool_calls = []

    async def execute(tool, context):
        tool_calls.append(tool)
        yield "invoked"

    runner.tool_executor = NS(execute=execute)
    assert memory.install_owned_memory_guard(runner, request, event)
    assert await runner._cd_native_memory_validator_v1()
    request._lm_private_summary_validate_v1.return_value = False
    with pytest.raises(BoundaryCancelled):
        await event.send("blocked")
    with pytest.raises(BoundaryCancelled):
        await runner.fallback_providers[0].text_chat()
    with pytest.raises(BoundaryCancelled):
        await anext(runner.tool_executor.execute(NS(name="example"), runner.run_context))
    send.assert_not_awaited()
    fallback.text_chat.assert_not_awaited()
    assert not tool_calls
