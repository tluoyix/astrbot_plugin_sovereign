"""Run with AstrBot 4.29.x. No plugin hooks, service, model, or delivery network."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from .test_persona_agent import host_fixture as host_fixture, PrivateEvent
from astrbot.core.pipeline import context_utils
from astrbot.core.provider.entities import LLMResponse
from astrbot_plugin_sovereign.core.agent_bridge import AstrBotAgentBridge


def options(enabled):
    return NS(_runtime_config=NS(stream_safe_strip_tools=enabled))


@pytest.mark.asyncio
@pytest.mark.parametrize("social", [False, True])
async def test_real_tool_free_first_sentence(host_fixture, monkeypatch, social):
    ctx, event, calls = host_fixture
    bridge = AstrBotAgentBridge(ctx)
    partial = AsyncMock()
    text = "明天出发。记得带相机。"

    async def hook(incoming, kind, req):
        incoming._cd_reply_modes_v1 = False
        req.func_tool = None
        return False

    async def stream(**payload):
        calls.append(payload)
        yield LLMResponse(role="assistant", completion_text="明天出发。", is_chunk=True)
        yield LLMResponse(role="assistant", completion_text=text)

    monkeypatch.setattr(context_utils, "call_event_hook", hook)
    ctx.provider.text_chat_stream = stream
    prompt = '{"response_plan":{"action":"acknowledge"}}' if social else "明天呢"
    output = await bridge.generate(event, (event,), prompt, await bridge.snapshot(event), "provider",
                                   on_partial_text=partial, boundary_host=options(True))
    assert len(calls) == 1 and calls[0]["func_tool"] is None
    partial.assert_awaited_once()
    assert output is partial.await_args.args[0] and output.text == text and output.stream_prefix == "明天出发。"
    assert not event.sent and not ctx.saved
    assert await output.native_sources_current(event)
    assert await bridge.commit(event, output, output.stream_prefix)
    assert ctx.saved[-1][-1]["content"] == output.stream_prefix


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["group", "internal", "private"])
async def test_real_poke_then_ordinary_request_share_no_filtered_tools(host_fixture, scope):
    ctx, group, calls = host_fixture
    from astrbot.core.agent.tool import FunctionTool

    for name in ("capture_cabin_postcard", "get_dynamics_world_state", "stop_conversation"):
        ctx.tools[name] = FunctionTool(name=name, description=name, parameters={"type": "object", "properties": {}})
        ctx.persona_manager.personas_v3[0]["tools"].append(name)
    event = PrivateEvent() if scope == "private" else group
    if scope == "internal":
        event._extras["_horizons_internal_v1"] = True
    bridge = AstrBotAgentBridge(ctx)
    partial = AsyncMock()
    poke = '{"conversation":{"poke_only":true},"response_plan":{"action":"acknowledge"}}'
    await bridge.generate(event, (event,), poke, await bridge.snapshot(event), "provider",
                          boundary_host=options(True), on_partial_text=partial)
    event._extras.pop("_horizons_internal_v1", None)
    await bridge.generate(group, (group,), "普通群消息", await bridge.snapshot(group), "provider",
                          boundary_host=options(False), on_partial_text=partial)
    all_names = ["allowed", "capture_cabin_postcard", "get_dynamics_world_state"]
    assert len(calls) == 2 and sorted(calls[1]["func_tool"].names()) == all_names
    if scope == "internal":
        assert calls[0]["func_tool"] is None
    else:
        assert sorted(calls[0]["func_tool"].names()) == (all_names if scope == "private" else ["allowed"])
    assert "stop_conversation" in ctx.tools and not event.sent and not ctx.saved
    partial.assert_not_awaited()


@pytest.mark.asyncio
async def test_real_opt_in_tool_result_and_delivered_history(host_fixture):
    from collections import deque
    from astrbot.core.agent.tool import FunctionTool
    from astrbot.core.message.message_event_result import MessageChain

    ctx, event, calls = host_fixture
    partial = AsyncMock()

    class Allowed(FunctionTool):
        async def call(self, context, **kwargs):
            await context.context.event.send(MessageChain().message("已执行查询"))
            return "本地测试"

    ctx.tools["allowed"] = Allowed(name="allowed", description="test", parameters={"type": "object", "properties": {}})

    async def chat(**payload):
        calls.append(payload)
        if len(calls) == 1:
            return LLMResponse(role="assistant", completion_text="", tools_call_name=["allowed"],
                               tools_call_args=[{}], tools_call_ids=["t1"])
        return LLMResponse(role="assistant", completion_text="未发送的草稿。")

    ctx.provider.text_chat = chat
    bridge = AstrBotAgentBridge(ctx)
    journal = deque(maxlen=32)
    out = await bridge.generate(event, (event,), '{"response_plan":{"action":"acknowledge"}}',
                                await bridge.snapshot(event), "provider", execution_log=journal,
                                on_partial_text=partial, boundary_host=options(True))
    partial.assert_not_awaited()
    assert len(calls) == 2 and [r["status"] for r in journal] == ["started", "completed"]
    assert not event.sent and not ctx.saved and out.chains
    assert await bridge.commit(event, out, "已执行查询")
    assert any(m.get("role") == "tool" for m in ctx.saved[-1])
    assert "未发送的草稿" not in str(ctx.saved[-1])


@pytest.mark.asyncio
async def test_real_hook_cannot_move_filter_to_another_room(host_fixture, monkeypatch):
    from astrbot_plugin_sovereign.core.agent_bridge import AgentBridgeUnavailable

    ctx, event, calls = host_fixture

    async def hook(incoming, kind, req):
        incoming.unified_msg_origin = "test:GroupMessage:other"
        return False

    monkeypatch.setattr(context_utils, "call_event_hook", hook)
    bridge = AstrBotAgentBridge(ctx)
    with pytest.raises(AgentBridgeUnavailable, match="reply_scope_changed"):
        await bridge.generate(event, (event,), "hi", await bridge.snapshot(event), "provider",
                              boundary_host=options(True))
    assert not calls and not event.sent and not ctx.saved
