"""LLM adapter chooses exactly one companion enrichment owner per request."""

from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_sovereign.core import llm_adapter, native_request
from astrbot_plugin_sovereign.tests.test_plugin_lifecycle import MockEvent


def adapter(monkeypatch, prepared=None):
    monkeypatch.setattr(native_request, "prepare_request", AsyncMock(return_value=prepared))
    monkeypatch.setattr(llm_adapter, "collect_media_urls", AsyncMock(return_value=([], [])))
    loop = AsyncMock(return_value=NS(completion_text="reply"))
    result = llm_adapter.LLMAdapter(NS(tool_loop_agent=loop))
    result.resolve_provider_id = AsyncMock(return_value="provider")
    return result, loop


@pytest.mark.asyncio
async def test_prepared_native_request_never_queries_hub(monkeypatch):
    request = NS(prompt="native prompt", system_prompt="native hints", contexts=[], func_tool=None, image_urls=[])
    client, loop = adapter(monkeypatch, request)
    assert await client.run_native_agent(MockEvent("hello"), "raw query") == "reply"
    assert loop.call_args.kwargs["prompt"] == "native prompt"
    assert loop.call_args.kwargs["system_prompt"] == "native hints"


@pytest.mark.asyncio
async def test_blank_native_request_uses_the_caller_reply_instruction(monkeypatch):
    request = NS(prompt='{"current_turn":"hello"}', system_prompt="", contexts=[], func_tool=None, image_urls=[])
    client, loop = adapter(monkeypatch, prepared=request)
    assert await client.run_native_agent(
        MockEvent("hello"), "raw query", system_prompt="可见回复就是要发到群里的那句话。",
    ) == "reply"
    assert loop.call_args.kwargs["system_prompt"] == "可见回复就是要发到群里的那句话。"
    assert loop.call_args.kwargs["prompt"] == '{"current_turn":"hello"}'


@pytest.mark.asyncio
async def test_missing_native_request_does_not_send_query_to_a_remote_adapter(monkeypatch):
    client, loop = adapter(monkeypatch)
    assert await client.run_native_agent(MockEvent("hello"), "raw query", vibe_hint="vibe") == "reply"
    assert loop.await_count == 1
    assert loop.call_args.kwargs["prompt"] == "raw query\n\n(vibe)"
    assert "system_prompt" not in loop.call_args.kwargs
