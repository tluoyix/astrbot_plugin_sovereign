"""Actual decorator and native send hooks, without platform or model traffic."""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from astrbot.core.message.components import Image, Plain
from astrbot.core.message.message_event_result import MessageEventResult, ResultContentType

from ..core.sovereign import tool_media as tm
from .test_plugin_lifecycle import _plugin
from .test_sovereign_budget import TOOL, core, sdk  # noqa: F401
from .test_tool_media5 import PNG, WAV, prepare, result_event


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "only", "append", "during_permission", "disabled", "new_handler", "new_tool", "no_permission",
    "new_role", "new_persona", "permission_error", "guard_changed", "guard_allow", "late_permission",
    "late_persona", "late_handler", "late_tts", "stop_during_check", "copy", "concurrent", "result_changed", "discarded", "derived",
])
async def test_media_with_native_hooks(core, sdk, case, tmp_path):  # noqa: F811
    host = _plugin(dict(takeover_all=True, sovereign_mode="takeover", sovereign_dry_run=False,
                        daily_rhythm_enabled=False))
    saved = host.sovereign
    host.sovereign = core
    core.rt.on_spoke = Mock()

    async def image(ev):
        return ev.chain_result([Image.fromBytes(PNG)])

    try:
        if case == "late_tts":
            path = tmp_path / "test.wav"
            path.write_bytes(WAV)
            tts = NS(get_audio=AsyncMock(return_value=str(path)))
            ev = await prepare(core, sdk, "\n交付：语音", image, turns=0, voice=tts)
        else:
            ev = await prepare(core, sdk, "\n交付：" + ("附加" if case == "append" else "仅发") + " M1", image)
        key = ev.unified_msg_origin
        ev.get_group_id = lambda: "100"
        ev.message_obj.group_id = "100"
        ev.message_obj.message = [Plain("request")]
        transport = ev.send = AsyncMock(return_value={"message_id": "ack"})
        rt = host._get_or_create_runtime(key, group_id="100", umo=key, bot_id="bot")
        manager = core.context.provider_manager.llm_tools
        raw = manager.get_func(TOOL)
        if case == "disabled":
            raw.active = False
        if case == "new_handler":
            raw.handler = AsyncMock()
        if case == "new_tool":
            manager.remove_func(TOOL)
            manager.add_func(TOOL, [], TOOL, image)
        if case == "no_permission":
            manager._check_tool_permission.return_value = "denied"
        if case == "new_role":
            ev.role = "admin"
        if case == "new_persona":
            sdk.persona["tools"] = []
        if case == "permission_error":
            manager._check_tool_permission.side_effect = RuntimeError()
        if case == "during_permission":
            async def during(*args):
                raw.active = False
            manager._check_tool_permission.side_effect = during
        if case in {"guard_changed", "guard_allow"}:
            core.cfg.update(inject_guard_enabled=True, inject_allow_tools=[TOOL] if case == "guard_allow" else [],
                            inject_deny_tools=[TOOL] if case == "guard_changed" else [])
        result = MessageEventResult(chain=[Plain("测试台词")], result_content_type=ResultContentType.LLM_RESULT)
        ev.set_result(result)
        await host.on_decorating_result(ev)
        assert ev.get_result() is result
        if case.startswith("late_") or case == "stop_during_check":
            assert not isinstance(result.chain[0], Plain)
        if case == "late_permission":
            manager._check_tool_permission.return_value = "denied"
        if case == "late_persona":
            sdk.persona["tools"] = []
        if case == "late_handler":
            raw.handler = AsyncMock()
        if case == "late_tts":
            core.context.get_config = lambda umo: {"provider_tts_settings": {"enable": False}}
        if case == "stop_during_check":
            async def invalidate(*args):
                rt.epoch += 1
            manager._check_tool_permission.side_effect = invalidate
        if case in {"result_changed", "discarded"}:
            async def change(*args):
                if case == "result_changed":
                    ev.clear_result()
                else:
                    core.discard_exit_request(ev)
            manager._check_tool_permission.side_effect = change
        if case == "derived":
            import copy
            result = result.derive([copy.copy(result.chain[0])])
            manager._check_tool_permission.return_value = "denied"
        if case == "copy":
            import copy
            result.chain = [copy.copy(result.chain[0])]
            manager._check_tool_permission.return_value = "denied"
        if case == "concurrent":
            await asyncio.gather(ev.send(result), ev.send(result))
        else:
            await ev.send(result)
        await host.after_message_sent(ev)
        if case in {"stop_during_check", "discarded", "result_changed"}:
            assert not transport.await_count
            return
        assert transport.await_count == 1
        kinds = [type(x).__name__ for x in transport.await_args.args[0].chain]
        expected = ["Plain", "Image"] if case == "append" else (
            ["Image"] if case in ("only", "concurrent", "guard_allow") else ["Plain"])
        assert kinds == expected
        assert sdk.tool.await_count == int(case != "late_tts")
    finally:
        host.sovereign = saved
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["current", "switch_off", "provider_swap", "discard"])
async def test_while_synthesizing(core, sdk, case, tmp_path):  # noqa: F811
    audio = tmp_path / "voice.wav"
    audio.write_bytes(WAV)
    voice = NS(get_audio=AsyncMock())
    ev = await prepare(core, sdk, "\n交付：语音", None, turns=0, voice=voice)

    async def synth(text):
        if case == "switch_off":
            core.context.get_config = lambda umo: {"provider_tts_settings": {"enable": False}}
        if case == "provider_swap":
            core.context.get_using_tts_provider_async.return_value = NS(get_audio=AsyncMock())
        if case == "discard":
            core.discard_exit_request(ev)
        return str(audio)

    voice.get_audio.side_effect = synth
    result = result_event()
    ev.get_result = lambda: result
    await tm.decorate(core, ev, result, "short", lambda: True)
    assert [type(x).__name__ for x in result.chain] == (["Record"] if case == "current" else ["Plain"])
