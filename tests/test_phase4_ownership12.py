"""Queue ownership across reset, replacement, failure and a suspended send."""
import asyncio
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.debounce import DebounceResult
from astrbot_plugin_sovereign.core.platform_bridge import SendResult
from astrbot_plugin_sovereign.core.session_runtime import PendingTurn
from astrbot_plugin_sovereign.core.vibe_analyzer import GroupChatMode
from .test_plugin_lifecycle import _plugin, MockEvent


def session():
    host = _plugin({"sovereign_mode": "off"})
    ev = MockEvent("帮忙看一下", message_id="source")
    key = ev.unified_msg_origin
    rt = host._get_or_create_runtime(key, group_id=ev.group_id, umo=key, bot_id=ev.self_id)
    node = rt.dag.add_message("source", ev.sender_id, ev.message_str, reply_to_id="parent")
    return host, rt, ev, node


@pytest.mark.asyncio
@pytest.mark.parametrize("switch", ["merge", "reset", "quote", "source", "uncertain", "shadow"])
async def test_authority_after_wait(monkeypatch, switch):
    host, rt, ev, node = session()
    other = rt.dag.add_message("other", ev.sender_id, "补发")
    send = AsyncMock(return_value=SendResult(True, "maybe", delivery_uncertain=True))

    async def wait(seconds):
        assert not rt.send_lock.locked()
        if switch == "merge":
            from types import SimpleNamespace
            host.sovereign = SimpleNamespace(cfg={"mode": "takeover"}, merge_enabled=lambda: True,
                                             _permitted=lambda _: True)
        elif switch == "reset":
            rt.invalidate()
        elif switch == "quote":
            rt.mark_recalled("parent")
        elif switch == "source":
            rt.mark_recalled("other")
        elif switch == "shadow":
            monkeypatch.setattr(host, "is_session_shadow_mode", lambda *a, **kw: True)

    original = host.sovereign
    monkeypatch.setattr(host, "_run_native_reply", AsyncMock(return_value="回复"))
    monkeypatch.setattr(host.time_service, "sleep", wait)
    monkeypatch.setattr(host, "_send_owned", send)
    try:
        await host._dispatch_bot_response(rt, node, GroupChatMode.CHILL_FADE, ev, rt.revision,
                                          sources=(node, other))
        assert send.await_count == int(switch == "uncertain")
        assert rt.last_bot_node is None and rt.session_key not in host.arbiter._bot_speak_history
    finally:
        host.sovereign = original
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel", [True, False])
async def test_replaced_media_and_newer_work_survive_provider_error(monkeypatch, cancel):
    host, rt, ev, node = session()
    releases = Mock()
    jobs = [PendingTurn(DebounceResult(rt.session_key, ev.sender_id, str(i), [], []), i,
                        node=rt.dag.add_message(str(i), ev.sender_id, str(i)), epoch=rt.epoch,
                        release_media=releases) for i in (1, 2, 3)]
    calls = []

    async def dispatch(runtime, source, *args, **kwargs):
        calls.append(source.msg_id)
        if len(calls) == 1:
            runtime.replace_pending(jobs[1])
            runtime.replace_pending(jobs[2])
            if cancel:
                raise asyncio.CancelledError()
            raise RuntimeError("old provider failed")

    monkeypatch.setattr(host, "_dispatch_bot_response", dispatch)
    try:
        worker = rt.generation_task = asyncio.create_task(host._run_generation_loop(rt, jobs[0]))
        if cancel:
            with pytest.raises(asyncio.CancelledError):
                await worker
        else:
            await worker
        assert calls == (["1"] if cancel else ["1", "3"])
        assert sorted(c.args[0].consolidated_text for c in releases.call_args_list) == ["1", "2", "3"]
        assert rt.latest_pending is rt.generation_task is None
        assert rt.session_key not in host._in_flight
    finally:
        await host.terminate()
