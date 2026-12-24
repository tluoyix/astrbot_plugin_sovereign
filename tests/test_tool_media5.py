"""Offline checks using AstrBot's own provider, permission manager, tools and event types."""
import asyncio
import base64
import copy
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_sovereign.core.sovereign import budget, tool_media as tm
from astrbot_plugin_sovereign.core.native_delivery import NativeDeliveryGuard
from .test_sovereign_budget import core as core, sdk as sdk, _enter, _finish, BRIEF, TOOL

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg==")
WAV = b"RIFF" + b"\0" * 4 + b"WAVEfmt " + b"\0" * 20 + b"data" + b"\0" * 4


def result_event():
    from astrbot.core.message.components import Plain
    return NS(chain=[Plain("最终台词")])


async def prepare(core, sdk, answer, handler, *, turns=1, extra=2, deny=False, voice=False):
    from astrbot.core.provider.entities import LLMResponse
    core.cfg.update(tool_followups=extra, veto_enabled=True)
    event = sdk.event()
    umo = event.unified_msg_origin
    manager = core.context.provider_manager.llm_tools
    if deny:
        manager._check_tool_permission.return_value = "denied"
    if voice:
        core.context.get_config = lambda umo: {"provider_tts_settings": {"enable": True}}
        core.context.get_using_tts_provider_async = AsyncMock(return_value=voice)
    sdk.tool.side_effect = handler
    sdk.script = ["tool"] * turns + [BRIEF + answer]
    await _enter(core, event)
    assert not (await core.participation_veto(event, umo, time.time()))[0]
    await core.prepare_for_turn(event, umo, time.time())
    req = await _finish(core, event)
    assert "交付：" not in req.prompt
    assert core.record_language(event, LLMResponse(role="assistant", completion_text="最终台词")) == "ok"
    core.context.send_message.assert_not_awaited()
    return event


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["direct", "yield", "standard_image", "standard_audio"])
async def test_unknown_registered_tool_uses_real_permissions(core, sdk, kind):
    from astrbot.core.message.components import Image, Record
    from mcp.types import CallToolResult, ImageContent, AudioContent

    async def plugin(local):
        if kind == "direct":
            await local.send(local.chain_result([Image.fromBytes(PNG)]))
            return "done"
        if kind == "yield":
            return local.chain_result([Image.fromBytes(PNG)])
        payload = (AudioContent(type="audio", data=base64.b64encode(WAV).decode(), mimeType="audio/wav")
                   if kind == "standard_audio" else
                   ImageContent(type="image", data=base64.b64encode(PNG).decode(), mimeType="image/png"))
        return CallToolResult(content=[payload])

    event = await prepare(core, sdk, "\n交付：附加 M1", plugin)
    assert core.context.provider_manager.llm_tools._check_tool_permission.await_count == 1
    assert sdk.tool.await_count == 1
    assert sdk.tool.await_args.args[0] is not event
    turn = budget.attached(event)
    assert turn.media and turn.media.asset.tool == TOOL and turn.tool_slots == 1
    assert "M1" in str(sdk.requests[-2]["contexts"])
    result = result_event()
    event.get_result = lambda: result
    saved = await tm.decorate(core, event, result, "最终台词", lambda: True)
    assert saved
    if kind == "standard_audio":
        assert len(result.chain) == 1 and isinstance(result.chain[0], Record)
    else:
        assert len(result.chain) == 2 and isinstance(result.chain[1], Image)
    assert not await tm.decorate(core, copy.copy(event), result, "重复", lambda: True)
    assert turn.media.asset is None


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", ["", "\n交付：文字", "\n交付：仅发 M4"])
async def test_no_selection_never_forwards_previews(core, sdk, answer):
    from astrbot.core.message.components import Image

    async def preview(local):
        return local.chain_result([Image.fromBytes(PNG)])

    event = await prepare(core, sdk, answer, preview)
    assert budget.attached(event).media is None


@pytest.mark.asyncio
async def test_permission_denial_cannot_produce_attachment(core, sdk):
    event = await prepare(core, sdk, "\n交付：仅发 M1", AsyncMock(), deny=True)
    sdk.tool.assert_not_called()
    assert budget.attached(event).media is None


@pytest.mark.asyncio
async def test_two_tool_steps_then_final_choice(core, sdk):
    from astrbot.core.message.components import Image

    async def lookup(local):
        if not local.get_extra("seen"):
            local.set_extra("seen", True)
            return "candidate 1"
        return local.chain_result([Image.fromBytes(PNG)])

    event = await prepare(core, sdk, "\n交付：仅发 M1", lookup, turns=2)
    turn = budget.attached(event)
    assert turn.media.mode == "only" and turn.tool_slots == 2
    assert turn.panel.view(4)["limit"] == len(turn.calls) == 6
    assert not sdk.requests[-2]["func_tool"]
    assert not event.get_extra("seen")


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["ok", "failed", "cancelled", "no_provider"])
async def test_voice_renders_language_text_only(core, sdk, tmp_path, mode):
    path = tmp_path / "voice.wav"
    path.write_bytes(WAV)
    tts = NS(get_audio=AsyncMock(return_value=str(path)))
    if mode == "failed":
        tts.get_audio.side_effect = ValueError()
    event = await prepare(core, sdk, "\n交付：语音", None, turns=0,
                          voice=tts if mode != "no_provider" else False)
    msg = result_event()
    event.get_result = lambda: msg
    ok = iter([True, True, mode != "cancelled"])
    result = await tm.decorate(core, event, msg, "最终台词", lambda: next(ok))
    if mode == "no_provider":
        tts.get_audio.assert_not_called()
    else:
        tts.get_audio.assert_awaited_once_with("最终台词")
    if mode == "ok":
        assert result and len(msg.chain) == 1 and msg.chain[0].file.startswith("base64://")
    else:
        assert not result and msg.chain[0].text == "最终台词"


@pytest.mark.asyncio
@pytest.mark.parametrize("allowed", [False, True])
async def test_duplicate_or_revoked_media_dispatch(allowed):
    from astrbot.core.message.components import Image
    media = Image.fromBytes(PNG)
    msg = NS(chain=[media])
    send = AsyncMock(return_value={"message_id": "1"})
    event = NS(get_result=lambda: msg, send=send)
    guard = NativeDeliveryGuard(event, msg, lambda: allowed, lambda: False)
    guard.media_component = media
    assert guard.install()
    try:
        await asyncio.gather(event.send(msg), event.send(msg))
        assert send.await_count == int(allowed)
    finally:
        guard.restore()


@pytest.mark.parametrize("value", ["hello", "base64://%%", "base64://Zm9v", "https://invalid/", "file://remote/pic"])
def test_untrusted_reference_is_not_a_delivery(value):
    assert tm._snapshot("image", value, TOOL) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["membership", "disabled", "trace", "auth", "discard"])
async def test_recheck_before_attachment(core, sdk, invalid):
    from astrbot.core.message.components import Image

    async def image(local):
        return local.chain_result([Image.fromBytes(PNG)])

    event = await prepare(core, sdk, "\n交付：仅发 M1", image)
    assert event.get_extra("enable_streaming") is False
    assert budget.attached(event).media is not None
    msg = result_event()
    event.get_result = lambda: msg
    if invalid == "membership":
        sdk.persona["tools"] = []
    if invalid == "disabled":
        core.context.provider_manager.llm_tools.get_func(TOOL).active = False
    if invalid == "trace":
        event.set_extra("sovereign_trace", "different-trace")
    if invalid == "auth":
        core.cfg.update(inject_guard_enabled=True, inject_deny_tools=[TOOL])
    if invalid == "discard":
        core.discard_exit_request(event)
    assert not await tm.decorate(core, event, msg, "台词", lambda: True)
    assert msg.chain[0].text == "最终台词"


@pytest.mark.asyncio
async def test_failed_tool_and_cross_turn_inputs_cannot_leak():
    from mcp.types import CallToolResult, ImageContent
    from astrbot.core.agent.tool import FunctionTool

    async def failed(event):
        return CallToolResult(isError=True, content=[
            ImageContent(type="image", data=base64.b64encode(PNG).decode(), mimeType="image/png")])

    local = NS(clear_result=lambda: None)
    ctx = NS(context=NS(event=local, send_to_user=False), tool_call_timeout=10)
    media = tm.ToolTurn()
    tool = FunctionTool(name="any_generator", parameters={"type": "object"},
                        description="offline", handler=failed)
    response = await media.execute(tool, ctx, {})
    assert response.isError and not media.assets
    assert not media.select(BRIEF + "\n交付：仅发 M1", "another")[1]
    with pytest.raises(RuntimeError):
        await media.capture_send(local)


@pytest.mark.asyncio
async def test_media_timeout_cancellation_never_publishes():
    from astrbot.core.agent.tool import FunctionTool
    from astrbot.core.message.components import Image

    published = asyncio.Event()
    turn = tm.ToolTurn()
    event = NS(clear_result=lambda: None, send=turn.capture_send)
    ctx = NS(context=NS(event=event, send_to_user=False), tool_call_timeout=10)

    async def waits(ev):
        await ev.send(NS(chain=[Image.fromBytes(PNG)]))
        published.set()
        await asyncio.Event().wait()

    tool = FunctionTool(name="unknown", parameters={"type": "object"},
                        description="offline", handler=waits)
    task = asyncio.create_task(turn.execute(tool, ctx, {}))
    await asyncio.wait_for(published.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not turn.assets
