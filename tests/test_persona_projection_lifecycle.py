"""Projection latency must not extend session ownership or block reset."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_sovereign.core import persona_axes
from .test_persona_model import model_plugin, flush, drain  # noqa: F401
from .test_plugin_lifecycle import MockEvent

from astrbot_plugin_sovereign.core.persona_engine import PersonaEngine
from astrbot_plugin_sovereign.core.provider_budget import ProviderBudget


def test_projection_is_background_coalesced_budgeted_and_cancellable():
    async def run():
        started = asyncio.Event()
        hold = asyncio.Event()
        tasks = set()
        budget = ProviderBudget()

        async def get(key, default):
            assert key == persona_axes.CACHE_KEY
            started.set()
            await hold.wait()
            return {"fp": {"axes": {"humour": 3}}}

        def spawn(coro):
            task = asyncio.create_task(coro)
            tasks.add(task)
            return task

        plugin = SimpleNamespace(context=SimpleNamespace(llm_generate=AsyncMock()),
            llm=SimpleNamespace(provider_budget=budget), _shutting_down=False,
            _runtime_config=SimpleNamespace(decision_backend="model", decision_provider_id="provider", decision_timeout=10),
            get_kv_data=get, put_kv_data=AsyncMock(), _create_background_task=spawn)
        engine = PersonaEngine(plugin)
        persona = SimpleNamespace(fingerprint="fp", persona_id="p", prompt="card")
        turn = SimpleNamespace(session_key="s")
        state_lock = asyncio.Lock()
        async with state_lock:
            assert await engine._project_persona(persona, turn) is None
            assert await engine._project_persona(persona, turn) is None
        await asyncio.wait_for(started.wait(), 1)
        assert len(tasks) == 1
        assert engine.slots._value == 4
        assert not budget.active and not budget.waiters
        plugin.context.llm_generate.assert_not_awaited()
        # Reset can acquire the session lock while the projection is suspended.
        await asyncio.wait_for(state_lock.acquire(), 1)
        state_lock.release()
        plugin._shutting_down = True
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(0)
        assert not engine._projection_tasks
        assert not budget.active and not budget.waiters
        plugin.put_kv_data.assert_not_awaited()
        assert not engine._projection_cache

    asyncio.run(run())


def test_typed_backends_only_warm_existing_cache():
    async def run(backend):
        calls = []
        tasks = []

        async def get(*args):
            return {"fp": {"axes": {"humour": 1}}}

        async def generate(**kwargs):
            calls.append(kwargs)
            raise AssertionError("typed backend must not call teacher")

        def spawn(coro):
            task = asyncio.create_task(coro)
            tasks.append(task)
            return task

        plugin = SimpleNamespace(context=SimpleNamespace(llm_generate=generate),
            _runtime_config=SimpleNamespace(decision_backend=backend, decision_timeout=1),
            get_kv_data=get, _create_background_task=spawn)
        engine = PersonaEngine(plugin)
        persona = SimpleNamespace(fingerprint="fp", persona_id="p", prompt="card")
        turn = SimpleNamespace(session_key="s")
        assert await engine._project_persona(persona, turn) is None
        await asyncio.gather(*tasks)
        assert await engine._project_persona(persona, turn) == {"humour": 1}
        assert not calls

    for backend in ("jev", "laya"):
        asyncio.run(run(backend))


# Reuse the real plugin lifecycle fixture, with only host services doubled.


@pytest.mark.asyncio
async def test_slow_projection_does_not_delay_reply_reset_or_unload(model_plugin):  # noqa: F811
    plugin, bridge = model_plugin
    original_get = plugin.get_kv_data
    entered = asyncio.Event()
    cancelled = asyncio.Event()

    async def get(key, *args, **kwargs):
        if key == persona_axes.CACHE_KEY:
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        return await original_get(key, *args, **kwargs)

    plugin.get_kv_data = get
    event = MockEvent("帮我回答", message_id="projection", is_at_or_wake_command=True)
    await plugin.on_group_message(event)
    await flush(plugin, event)
    await asyncio.wait_for(entered.wait(), 1)
    await asyncio.wait_for(drain(plugin), 1)
    assert event.replies_sent
    await asyncio.wait_for(plugin._reset_session_state_async(event.unified_msg_origin), 1)
    # A projection belongs to the shared persona cache, so session reset need not
    # cancel it. Plugin unload must cancel and drain it.
    await asyncio.wait_for(plugin.terminate(), 1)
    assert cancelled.is_set()
    assert not plugin.persona_engine._projection_tasks


@pytest.mark.parametrize("transition", ["jev", "laya", "shutdown"])
@pytest.mark.asyncio
async def test_projection_cache_read_survives_backend_switch_but_not_shutdown(transition):
    # The fingerprint is shared across backends. No provider admission or
    # projection model may be needed, even with every provider slot occupied.
    budget = ProviderBudget(capacity=2)
    entered, release = asyncio.Event(), asyncio.Event()
    tasks = []

    async def get(key, default):
        entered.set()
        await release.wait()
        return {"fp": {"axes": {"humour": 3}}}

    def spawn(coro):
        task = asyncio.create_task(coro)
        tasks.append(task)
        return task

    config = SimpleNamespace(decision_backend="llm", decision_timeout=5)
    plugin = SimpleNamespace(context=SimpleNamespace(llm_generate=AsyncMock()),
        llm=SimpleNamespace(provider_budget=budget), _runtime_config=config,
        _shutting_down=False, get_kv_data=get, put_kv_data=AsyncMock(), _create_background_task=spawn)
    engine = PersonaEngine(plugin)
    persona = SimpleNamespace(fingerprint="fp")
    turn = SimpleNamespace(session_key="s")
    async with budget.slot("provider", "persona_projection"):
        assert await engine._project_persona(persona, turn) is None
        await asyncio.wait_for(entered.wait(), 1)
        assert not budget.waiters
        if transition == "shutdown":
            plugin._shutting_down = True
        else:
            config.decision_backend = transition
        release.set()
        await asyncio.wait_for(asyncio.gather(*tasks), 1)
        if transition == "shutdown":
            assert not engine._projection_cache
        else:
            assert await engine._project_persona(persona, turn) == {"humour": 3}
    plugin.context.llm_generate.assert_not_awaited()
    plugin.put_kv_data.assert_not_awaited()
    assert len(tasks) == 1 and not engine._projection_tasks
    assert not budget.active and not budget.waiters


@pytest.mark.asyncio
async def test_cache_read_is_bounded_and_skips_unknown_versions():
    entry = {"axes": {"humour": 2, "private": object(), "formality": True, "boundary": float("nan")}}
    plugin = SimpleNamespace(get_kv_data=AsyncMock(return_value={"fp": entry}))
    assert await persona_axes.load_cached(plugin, "fp") == {"humour": 2}
    entry["schema"] = persona_axes.SCHEMA_VERSION + 1
    assert await persona_axes.load_cached(plugin, "fp") is None
    assert not hasattr(persona_axes, "projection_prompt") and not hasattr(persona_axes, "load")


@pytest.mark.asyncio
async def test_failed_read_finishing_during_shutdown_cannot_seed_negative_cache():
    async def fail(*args):
        plugin._shutting_down = True
        raise OSError("store closed")

    plugin = SimpleNamespace(context=SimpleNamespace(), get_kv_data=fail, _shutting_down=False,
                             _runtime_config=SimpleNamespace(decision_timeout=2),
                             _create_background_task=asyncio.create_task)
    engine = PersonaEngine(plugin)
    await engine._project_persona(SimpleNamespace(fingerprint="fp"), SimpleNamespace())
    await asyncio.wait_for(asyncio.gather(*engine._projection_tasks.values()), 1)
    assert plugin._shutting_down and not engine._projection_cache
    assert not engine._projection_tasks
