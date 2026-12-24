"""Observe full legacy generate plus late changes at the SDK reset boundary."""
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from astrbot.api.event import MessageChain
from astrbot.api.message_components import Plain

from astrbot_plugin_sovereign.core.agent_bridge import AgentBridgeUnavailable, AstrBotAgentBridge
from astrbot_plugin_sovereign.core.agent_history import AgentOutput
from astrbot_plugin_sovereign.core.bridge_tools import BridgeTools
from astrbot_plugin_sovereign.core.legacy_bridge_stream import LegacyBridgeStream
from astrbot_plugin_sovereign.core.member_boundary import BoundaryCancelled
from . import deferred_agent_fixture
from .test_poke_optimization import _run_bridge_generate

ROOM = "p:GroupMessage:42"
TEXT = "明天出发。带上相机。"


def delta():
    return NS(type="streaming_delta", data={"chain": MessageChain(chain=[Plain(TEXT)])})


def session(room=ROOM, *, enabled=True):
    event = NS(unified_msg_origin=room, _extras={})
    req = NS(func_tool=None, conversation=NS(cid="c"))
    runner = NS(req=req)
    callback = AsyncMock()
    policy = BridgeTools.for_turn(internal=False, private=False, enabled=enabled)
    stream = LegacyBridgeStream.start(policy, req, runner, event, event, partial=callback, plain=True,
                                      media=False, execution_log=[], captured=[])
    guard = dict(current=AsyncMock(return_value=True), persona=NS(), native=AsyncMock(return_value=True),
                 boundary=AsyncMock(), registry=Mock(), base_history="[]", user_text="明天呢")
    return stream, guard, callback


@pytest.mark.parametrize("room,enabled", [("p:FriendMessage:42", True), ("", True), (ROOM, False)])
def test_no_session_for_private_or_disabled(room, enabled):
    assert session(room, enabled=enabled)[0] is None


@pytest.mark.parametrize("change", ["request", "media", "tool", "discovery", "unknown", "internal", "group"])
def test_reset_cannot_change_scope_or_restore_tools(change):
    stream, _, _ = session()
    if change == "request":
        stream.runner.req = NS(func_tool=None)
    elif change == "media":
        stream.request.image_urls = ["media"]
    elif change == "tool":
        stream.request.func_tool = NS(tools=[object()])
    elif change == "discovery":
        stream.runner._skill_like_raw_tool_set = NS(tools=[object()])
    elif change == "unknown":
        stream.runner._skill_like_raw_tool_set = NS(tools=None)
    elif change == "internal":
        stream.event._extras["_narrative_internal_v1"] = True
    else:
        stream.event.unified_msg_origin = "p:GroupMessage:43"
    assert not stream.after_reset() and not stream.runner.streaming


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["changed", "stopped", "withdrawal", "late_tool"])
async def test_recheck_after_await(case):
    stream, guards, callback = session()
    assert stream.after_reset()

    async def late():
        if case == "changed":
            stream.event.unified_msg_origin = "p:GroupMessage:43"
        elif case == "stopped":
            stream.event.is_stopped = True
        else:
            stream.runner._skill_like_raw_tool_set = NS(tools=["new"])

    guards["boundary"] = late
    guards["native"].return_value = case != "withdrawal"
    if case in ("stopped", "withdrawal"):
        with pytest.raises(BoundaryCancelled):
            await stream.observe(delta(), **guards)
    else:
        await stream.observe(delta(), **guards)
    callback.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["valid", "new_text", "new_tool", "new_conversation", "direct", "revoked"])
async def test_never_replace_the_sent_prefix_or_lose_a_validator(case):
    stream, guards, callback = session()
    await stream.observe(delta(), **guards)
    await stream.observe(delta(), **guards)
    callback.assert_awaited_once()
    guards["registry"].seal.assert_called_once()
    prefix = callback.await_args.args[0]
    assert prefix.stream_prefix == "明天出发。"
    guard = AsyncMock(return_value=case != "revoked")
    out = AgentOutput(TEXT, "c", "[]", [{"tool_calls": ["prior"]}, {"role": "user"}], 1,
                      turn_start=2, native_memory_validator=guard, native_memory_event=stream.source)
    if case == "new_text":
        out.text = "替换"
    elif case == "new_tool":
        out.history.append({"tool_calls": ["x"]})
    elif case == "new_conversation":
        out.conversation_id = "other"
    elif case == "direct":
        await stream.observe(NS(type="tool_direct_result"), **guards)
    if case in ("revoked", "valid"):
        assert stream.finalize(out) is prefix and prefix.text == TEXT
        assert await prefix.native_sources_current(stream.source) is (case == "valid")
        guards["native"].return_value = False
        assert not await prefix.native_sources_current(stream.source)
    else:
        with pytest.raises(AgentBridgeUnavailable, match="stream_final_changed"):
            stream.finalize(out)
        assert prefix.text == "明天出发。"


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["allowed", "default", "reset", "late", "public", "structured"])
async def test_whole_deferred_generate(monkeypatch, case):
    from astrbot.core.pipeline import context_utils

    async def text_only_hook(event, kind, request):
        # The owned adapter requests structured replies by default. Only
        # explicitly plain legacy hooks can opt in to a complete first sentence.
        if case != "structured":
            event._cd_reply_modes_v1 = False
        return False

    monkeypatch.setattr(context_utils, "call_event_hook", text_only_hook)
    install = deferred_agent_fixture.deferred_builder
    generate = AstrBotAgentBridge.generate
    callback = AsyncMock()

    def inject(mp, builder):
        async def build(**options):
            assert options["apply_reset"] is False
            result = await builder(**options)
            req, runner = result.provider_request, result.agent_runner
            if case != "public":
                req.func_tool = None
            original = result.reset_coro

            async def reset():
                await original
                if case == "reset":
                    runner._skill_like_raw_tool_set = NS(tools=["restored"])

            async def step(max_steps):
                if case == "late":
                    runner._skill_like_raw_tool_set = NS(tools=["late"])
                yield delta()

            result.reset_coro = reset()
            runner.step_until_done = step
            return result

        install(mp, build)

    async def wrapped(self, *args, **options):
        return await generate(self, *args, on_partial_text=callback, **options)

    monkeypatch.setattr(deferred_agent_fixture, "deferred_builder", inject)
    monkeypatch.setattr(AstrBotAgentBridge, "generate", wrapped)
    output, names, _ = await _run_bridge_generate(monkeypatch, TEXT, strip_tools=case != "default")
    assert output.text == TEXT
    if case == "allowed":
        callback.assert_awaited_once()
        assert callback.await_args.args[0] is output and output.stream_prefix == "明天出发。"
    else:
        callback.assert_not_awaited()
        assert not output.stream_prefix
    if case == "public":
        assert "alpha" in names
