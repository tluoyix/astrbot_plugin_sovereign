"""Exercise real turn preparation/commit with controllable model barriers."""
import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import DEFAULT, AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.arbiter import ArbitrationResult
from astrbot_plugin_sovereign.core.platform_bridge import parse_group_event
from astrbot_plugin_sovereign.core.time_service import VirtualClock
from .test_peer_precheck import SELF, event, setup as setup


class Barrier:
    def __init__(self):
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()

    async def wait(self, *_args, **_kwargs):
        self.entered.set()
        try:
            await self.release.wait()
            return DEFAULT
        except asyncio.CancelledError:
            self.cancelled.set()
            raise


def turn(message_id, *, wake=False):
    item = event('GPU cooling?' if not wake else 'Please help with GPU cooling',
                 *([SELF] if wake else []), mid=message_id, sender=message_id)
    item.is_at_or_wake_command = wake
    return item


def configure(setup, monkeypatch, stage='rerank'):
    plugin, runtime, _ = setup
    plugin.time_service = VirtualClock(runtime.last_activity + 10)
    plugin._runtime_config = replace(
        plugin._runtime_config, routing_neural_timeout=2,
        rule_topic_routing_enabled=stage != 'neural',
        discussion_judgment_mode='llm' if stage == 'rerank' else 'rerank',
    )
    plugin.thread_router.rule_enabled = plugin._runtime_config.rule_topic_routing_enabled
    plugin.thread_router.judgment_mode = plugin._runtime_config.discussion_judgment_mode
    # The non-semantic path waits for embeddings before the gate. A semantic
    # flush can warm them in the background instead.
    if stage == 'neural':
        plugin.debounce.semantic = False
    monkeypatch.setattr(plugin, '_schedule_neural_embed', lambda *_: None)
    ranking = AsyncMock(return_value=SimpleNamespace(reason='offline', scores=[]))
    display = AsyncMock(return_value=SimpleNamespace(titles={}))
    provider = (SimpleNamespace(judge_scoped=ranking) if stage == 'rerank'
                else SimpleNamespace(rank=ranking))
    monkeypatch.setattr(plugin, '_topic_reranker',
                        lambda *, for_display=False: SimpleNamespace(enrich_batch=display)
                        if for_display else provider)
    monkeypatch.setattr(plugin.arbiter, 'evaluate', Mock(return_value=ArbitrationResult(True, .92, .6, 'ok')))
    monkeypatch.setattr(plugin.persona_engine, 'submit', AsyncMock())

    # A confirmed four-message topic is eligible for both ranking and naming.
    for i in range(4):
        node = runtime.dag.add_message(
            f'gpu-{i}', f'user-{i}', f'GPU cooling fan temperature advice {i}',
            timestamp=plugin.time_service.time() - 4 + i, reply_to_id='gpu-0' if i else None,
        )
        plugin._route_message(runtime, node)
    if stage != 'neural':
        assert runtime.routing_state.topics['gpu-0'].label_requested

    def flush(item):
        return plugin._flush_single_event(parse_group_event(item), item, runtime, native_pipeline=True)

    return plugin, runtime, flush, ranking, display


async def assert_lock_available(runtime):
    await asyncio.wait_for(runtime.state_lock.acquire(), timeout=0.5)
    runtime.state_lock.release()


@pytest.mark.asyncio
@pytest.mark.parametrize('slow_stage', ['rerank', 'neural'])
async def test_model_wait_releases_lock_and_explicit_wake_finishes(setup, monkeypatch, slow_stage):
    plugin, runtime, flush, ranking, _ = configure(setup, monkeypatch, slow_stage)
    barrier = Barrier()
    if slow_stage == 'rerank':
        ranking.side_effect = barrier.wait
    else:
        monkeypatch.setattr(plugin, '_schedule_neural_embed',
                            lambda *_: SimpleNamespace(routing_ready=barrier))
    task = asyncio.create_task(flush(turn('ambient')))
    try:
        await asyncio.wait_for(barrier.entered.wait(), timeout=1)
        await assert_lock_available(runtime)
        wake = turn('wake', wake=True)

        async def verify_source(item, *_args, **_kwargs):
            context = plugin._native_context_by_event[(runtime.session_key, id(item))]
            assert context.trigger_node is runtime.dag.nodes[item.message_id]
            assert context.source_ids == (item.message_id,)

        plugin.sovereign.prepare_for_turn.side_effect = verify_source
        await asyncio.wait_for(flush(wake), timeout=0.5)
        assert not task.done()
        plugin.persona_engine.submit.assert_not_awaited()
        submit = plugin.sovereign.prepare_for_turn
        submit.assert_awaited_once()
        assert submit.await_args.args[0] is wake
        node = runtime.dag.nodes['wake']
        assert node.metadata['is_wake']
        assert node.metadata['decision_trace']['decision_branch'].startswith('explicit_platform:')
        barrier.release.set()
        await asyncio.wait_for(task, timeout=1)
        assert [call.args[0].message_id for call in submit.await_args_list] == ['wake', 'ambient']
    finally:
        barrier.release.set()
        await asyncio.gather(task, return_exceptions=True)
        await plugin.terminate()


@pytest.mark.asyncio
async def test_title_wait_is_background_and_terminate_cancels_it(setup, monkeypatch):
    plugin, runtime, flush, _, display = configure(setup, monkeypatch, 'batch')
    barrier = Barrier()
    display.side_effect = barrier.wait
    try:
        await asyncio.wait_for(flush(turn('first', wake=True)), timeout=0.5)
        display.assert_not_awaited()
        await plugin.time_service.advance(plugin._runtime_config.topic_batch_interval)
        await asyncio.wait_for(barrier.entered.wait(), timeout=1)
        await assert_lock_available(runtime)
        await asyncio.wait_for(flush(turn('second')), timeout=0.5)
        assert plugin.sovereign.prepare_for_turn.await_count == 2
        assert not barrier.release.is_set()
        topic = runtime.routing_state.topics['gpu-0']
        assert topic.title_in_flight
        await asyncio.wait_for(plugin.terminate(), timeout=1)
        assert barrier.cancelled.is_set()
        assert not topic.title_in_flight
        assert not plugin._background_tasks
    finally:
        barrier.release.set()
        await plugin.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize('invalidate', ['reset', 'epoch', 'revision', 'user_revision', 'recall'])
async def test_invalidated_preparation_cannot_request_generation(setup, monkeypatch, invalidate):
    plugin, runtime, flush, ranking, display = configure(setup, monkeypatch)
    barrier = Barrier()
    ranking.side_effect = barrier.wait
    first = turn('old')
    task = asyncio.create_task(flush(first))
    try:
        await asyncio.wait_for(barrier.entered.wait(), timeout=1)
        async with runtime.state_lock:
            node = runtime.dag.nodes['old']
            if invalidate == 'reset':
                plugin._reset_session_state(runtime.session_key)
            elif invalidate == 'user_revision':
                runtime.user_revisions[first.sender_id] = 1
            elif invalidate == 'recall':
                runtime.mark_recalled(first.message_id)
            else:
                setattr(runtime, invalidate, getattr(runtime, invalidate) + 1)
        barrier.release.set()
        await asyncio.wait_for(task, timeout=1)
        await plugin.time_service.advance(plugin._runtime_config.topic_batch_interval)
        assert 'discussion_rank_reason' not in node.metadata['routing']
        plugin.arbiter.evaluate.assert_not_called()
        plugin.sovereign.prepare_for_turn.assert_not_awaited()
        plugin.persona_engine.submit.assert_not_awaited()
        display.assert_not_awaited()
        assert not runtime.topic_batch_pending
    finally:
        barrier.release.set()
        await asyncio.gather(task, return_exceptions=True)
        await plugin.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['epoch', 'config'])
async def test_background_rerank_does_not_start_title_after_epoch_change(setup, monkeypatch, change):
    plugin, runtime, flush, ranking, display = configure(setup, monkeypatch, 'batch')
    barrier = Barrier()
    ranking.side_effect = barrier.wait
    try:
        await asyncio.wait_for(flush(turn('wake', wake=True)), timeout=0.5)
        await plugin.time_service.advance(plugin._runtime_config.topic_batch_interval)
        await asyncio.wait_for(barrier.entered.wait(), timeout=1)
        async with runtime.state_lock:
            if change == 'epoch':
                runtime.epoch += 1
            else:
                plugin._runtime_config = replace(plugin._runtime_config, topic_reranker_provider='other')
        job = runtime.topic_batch_task
        barrier.release.set()
        await asyncio.wait_for(job, timeout=1)
        display.assert_not_awaited()
        assert not runtime.topic_batch_task
    finally:
        barrier.release.set()
        await plugin.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['pending', 'ranking', 'source', 'quote'])
async def test_recalled_batch_drops_pending_work_and_late_title(setup, monkeypatch, phase):
    plugin, runtime, flush, ranking, display = configure(setup, monkeypatch, 'batch')
    barrier = Barrier()
    if phase == 'ranking':
        ranking.side_effect = barrier.wait
    else:
        display.side_effect = barrier.wait
        display.return_value = SimpleNamespace(titles={'gpu-0': 'stale title'})
    try:
        await flush(turn('wake', wake=True))
        await plugin.time_service.advance(0)
        job = runtime.topic_batch_task
        assert job and not job.done()
        if phase == 'pending':
            runtime.mark_recalled('wake')
        await plugin.time_service.advance(plugin._runtime_config.topic_batch_interval)
        if phase == 'pending':
            ranking.assert_not_awaited()
        else:
            await asyncio.wait_for(barrier.entered.wait(), timeout=1)
            async with runtime.state_lock:
                if phase == 'ranking':
                    runtime.mark_recalled('wake')
                elif phase == 'quote':
                    runtime.dag.nodes['gpu-0'].metadata['recalled'] = True
                else:
                    runtime.mark_recalled('gpu-3')
            barrier.release.set()
        await asyncio.wait_for(job, timeout=1)
        if phase in {'pending', 'ranking'}:
            display.assert_not_awaited()
            assert 'discussion_rank_reason' not in runtime.dag.nodes['wake'].metadata['routing']
        else:
            display.assert_awaited_once()
        topic = runtime.routing_state.topics['gpu-0']
        assert not topic.title_in_flight and not topic.generated_title
        assert not any(node.metadata.get('topic_title') for node in runtime.dag.nodes.values())
    finally:
        barrier.release.set()
        await plugin.terminate()


@pytest.mark.asyncio
async def test_recall_in_mixed_batch_preserves_unrelated_work(setup, monkeypatch):
    plugin, runtime, flush, ranking, display = configure(setup, monkeypatch, 'batch')
    try:
        await flush(turn('recalled', wake=True))
        await flush(turn('live', wake=True))
        await plugin.time_service.advance(0)
        runtime.mark_recalled('recalled')
        await plugin.time_service.advance(plugin._runtime_config.topic_batch_interval)
        ranking.assert_awaited_once()
        assert 'discussion_rank_reason' not in runtime.dag.nodes['recalled'].metadata['routing']
        assert runtime.dag.nodes['live'].metadata['routing']['discussion_rank_reason'] == 'offline'
        display.assert_awaited_once()
    finally:
        await plugin.terminate()
