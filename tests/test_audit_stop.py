"""Exercise the real learning lifecycle with offline owners and in-memory handles."""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.sovereign.learning_derive.core import event_bus
from astrbot_plugin_sovereign.core.sovereign.learning_derive.host_main import LearningSubsystem
from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore

pytestmark = pytest.mark.asyncio


def offline_core(learner):
    core = SovereignCore.__new__(SovereignCore)
    core.internal_learning = learner
    core.internal_horizons = core.internal_world = core._tick_task = None
    core._register_web_apis = Mock()
    core._ledger, core._plugin_set_done, core._plugin_set_swept = {}, {}, set()
    core._turns = NS(panel=NS(sessions={}))
    core.rt, core.cfg = NS(save=Mock()), {"tick_enabled": False}
    return core


@pytest.mark.parametrize("partial", [False, True])
async def test_learning_cleanup_is_awaited_once_and_scoped(monkeypatch, partial):
    context = NS(registered_web_apis=[])
    old = LearningSubsystem(context, {})
    new = LearningSubsystem(context, {})
    context.registered_web_apis.extend([("review", old.review), ("review", new.review)])
    core = offline_core(old)
    old.ready = not partial
    engine = old.engine = NS(
        closed=False, generation=1, social=NS(drain=AsyncMock()),
        lock=asyncio.Lock(), store=NS(close=Mock()),
    )
    tokens = set()

    def subscribe(kind, callback, **kwargs):
        tokens.add(kind)
        return kind

    owner = NS(subscribe_dynamics_event=subscribe, unsubscribe_dynamics_event=tokens.remove)
    monkeypatch.setattr(event_bus.series_panels, "find_plugin_owner", lambda *_: owner)
    old.event_bus = event_bus.DynamicsEventBridge(engine, context)
    old.event_bus.attach()
    assert tokens == set(event_bus.SUBSCRIBED_EVENTS)
    worker = asyncio.create_task(asyncio.sleep(60))
    old.tasks = [worker]
    if partial:
        old.initialize = AsyncMock(side_effect=RuntimeError("partial start"))
        await core.initialize()
        assert worker.done() and not tokens
    await core.terminate()
    await core.terminate()
    assert worker.cancelled() and not tokens
    assert old.closed and not old.ready and engine.closed and engine.generation == 2
    assert context.registered_web_apis == [("review", new.review)]
    engine.social.drain.assert_awaited_once()
    engine.store.close.assert_called_once()


async def test_learning_failure_does_not_block_other_subsystems():
    learner = NS(ready=True, closed=False, terminate=AsyncMock(side_effect=RuntimeError()))
    learner.tasks = [Mock()]
    core = offline_core(learner)
    core.internal_world = NS(terminate=AsyncMock())
    await core.terminate()
    assert learner.closed and not learner.ready
    learner.tasks[0].cancel.assert_called_once()
    core.internal_world.terminate.assert_awaited_once()
    core.rt.save.assert_called_once()
