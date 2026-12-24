import asyncio
import copy
from types import SimpleNamespace as NS

import pytest

from astrbot_plugin_sovereign.core.platform_bridge import build_plain_chain
from .test_jev_decision_layer import jev_plugin as jev_plugin
from .test_persona_model import drain, flush
from .test_plugin_lifecycle import MockEvent, At


async def delivered_turn(plugin, bridge, *, sender='alice', message='m1'):
    original_generate = bridge.generate
    channels = []

    async def capture(*args, **kwargs):
        channels.append(kwargs['deferred_reply_media'])
        return await original_generate(*args, **kwargs)

    bridge.generate = capture
    event = MockEvent('帮我看看', sender_id=sender, message_id=message, components=[At('bot_42')])
    await plugin.on_group_message(event)
    await flush(plugin, event)
    await drain(plugin)
    bridge.generate = original_generate
    return event, channels[0]


@pytest.mark.asyncio
async def test_delayed_media_uses_original_event_once_after_primary_send(jev_plugin):
    p, bridge = jev_plugin
    try:
        event, channel = await delivered_turn(p, bridge)
        assert event.replies_sent and await channel.wait_ready()
        assert channel.reply_text == event.replies_sent[0]
        effects = []

        async def operation(original):
            assert original is event
            assert p._owned_send_events
            effects.append('image')
            return 'qq_sticker'

        assert await channel.send(build_plain_chain('[测试表情]'), operation)
        assert not await channel.send(build_plain_chain('[重复]'), operation)
        assert effects == ['image']
    finally:
        await p.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize('reason', ['same_user', 'reset', 'new_bot_reply', 'expired'])
async def test_stale_parent_never_sends_deferred_media(jev_plugin, reason):
    p, bridge = jev_plugin
    effects = []
    try:
        event, channel = await delivered_turn(p, bridge)
        runtime = p._sessions[event.unified_msg_origin]
        if reason == 'same_user':
            runtime.user_revisions[event.sender_id] += 1
        elif reason == 'reset':
            runtime.epoch += 1
        elif reason == 'new_bot_reply':
            runtime.last_bot_node = NS(msg_id='newer-reply')
        else:
            channel._ready_at -= 46

        async def operation(original):
            effects.append(True)
            return 'sent'

        assert not await channel.send(build_plain_chain('[测试表情]'), operation)
        assert not effects
    finally:
        await p.terminate()


@pytest.mark.asyncio
async def test_primary_failure_does_not_authorize_meme_after_fallback(jev_plugin):
    p, bridge = jev_plugin
    bridge.response = ''
    try:
        event, channel = await delivered_turn(p, bridge)
        assert event.replies_sent  # mandatory failure receipt is not a normal reply
        assert not await channel.wait_ready()
    finally:
        await p.terminate()


@pytest.mark.asyncio
async def test_media_failure_is_not_counted_or_retried(jev_plugin):
    p, bridge = jev_plugin
    try:
        _, channel = await delivered_turn(p, bridge)
        called = []

        async def operation(_):
            called.append(True)
            raise OSError('send uncertain')

        assert not await channel.send(build_plain_chain('[测试表情]'), operation)
        assert not await channel.send(build_plain_chain('[测试表情]'), operation)
        assert called == [True]
        assert p._metrics.get('deferred_media_sent', 0) == 0
    finally:
        await p.terminate()


@pytest.mark.asyncio
async def test_new_message_during_source_validation_prevents_effect(jev_plugin):
    p, bridge = jev_plugin
    try:
        event, channel = await delivered_turn(p, bridge)
        runtime = p._sessions[event.unified_msg_origin]
        checks, effects = [], []

        async def validate():
            checks.append(True)
            if len(checks) == 2:
                runtime.user_revisions[event.sender_id] += 1
            return True

        async def operation(_):
            effects.append(True)
            return 'sent'

        channel._source_check = validate
        assert not await channel.send(build_plain_chain('[测试表情]'), operation)
        assert not effects
    finally:
        await p.terminate()


@pytest.mark.parametrize("name", [
    "_cd_deferred_reply_media_v1", "_stealer_joint_meme_plan_v1",
    "_cd_joint_meme_supported_v1", "_cd_visual_reply_policy_supported_v1",
    "_stealer_joint_prefetch_v1", "_cd_prefix_tag_protocol_v1",
])
def test_legacy_media_channels_are_not_published(name):
    from pathlib import Path
    core = Path(__file__).resolve().parents[1] / "core"
    for source in ("agent_input.py", "agent_bridge.py", "reply_request_prompt.py", "bridge_tools.py"):
        assert name not in (core / source).read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_member_stop_cancels_an_in_progress_media_effect(jev_plugin):
    p, bridge = jev_plugin
    entered, release = asyncio.Event(), asyncio.Event()
    effects = []
    task = None
    try:
        event, channel = await delivered_turn(p, bridge)

        async def operation(_):
            entered.set()
            await release.wait()
            effects.append(True)
            return 'sent'

        task = asyncio.create_task(channel.send(build_plain_chain('[测试表情]'), operation))
        await asyncio.wait_for(entered.wait(), 2)
        await p.cmd_stop_reply(MockEvent('/停止回复', sender_id=event.sender_id, message_id='stop'))
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        assert not effects and task.cancelled()
    finally:
        release.set()
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await p.terminate()
