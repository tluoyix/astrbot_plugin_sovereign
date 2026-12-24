"""Lifecycle, learning and relation probes with isolated SQLite and synthetic inputs."""
import asyncio
import time
from types import SimpleNamespace as NS

import pytest

from ..core.integrations import dynamics_learning as bridge
from ..core.sovereign import derive_lifecycle
from ..core.sovereign.learning_derive.core.social import Social
from .test_expression_sources import group as group, SCOPE


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["valid", "account", "persona", "scope", "recall", "epoch", "shadow", "disabled", "empty"])
async def test_delayed_learning_receipt(group, change):
    host, runtime, engine = group
    host._sessions[SCOPE] = runtime
    node = NS(msg_id="m1", user_id="11", text="question", timestamp=time.time(), reply_to_id="", metadata={})
    runtime.dag.get_node = lambda mid: node if mid == "m1" else None
    item = bridge.begin_merge(host, runtime, node, None, SCOPE, host.sovereign.learning_persona(), addressed=True)
    assert engine.queue.get_nowait()[1]["kind"] == "observed"
    if change == "account":
        runtime.bot_id = "another"
    elif change == "persona":
        host.sovereign._persona_generation = 1
    elif change == "scope":
        host._sessions.clear()
    elif change == "recall":
        runtime.is_recalled = lambda mid: mid == "m1"
    elif change == "epoch":
        runtime.epoch += 1
    elif change == "shadow":
        host.shadow_mode = True
    elif change == "disabled":
        engine.config["enabled"] = False
    for _ in range(2):
        bridge.delivered(runtime, item, "out", "" if change == "empty" else "real")
    assert engine.queue.qsize() == int(change == "valid")


@pytest.mark.asyncio
async def test_lifecycle_concurrent_start_and_stop():
    class Service:
        ready = closed = _stopping = False
        calls = stopped = 0
        tasks = []

        @derive_lifecycle.initialize
        async def initialize(self):
            self.calls += 1
            await asyncio.sleep(0)
            self.ready = True

        @derive_lifecycle.terminate
        async def terminate(self):
            self.stopped += 1
            self.ready = False
            self.closed = True

    obj = Service()
    await asyncio.gather(obj.initialize(), obj.initialize())
    assert obj.calls == 1 and obj.ready
    await asyncio.gather(obj.terminate(), obj.terminate())
    await obj.initialize()
    assert not obj.ready and obj.stopped == obj.calls == 1


@pytest.mark.asyncio
async def test_social_storage_fences_withdrawn_source(group):
    _, _, engine = group
    social = Social(engine, None)
    engine.social = social
    store = engine.store
    row = dict(scope=SCOPE, member="11", name="same", source_id="one", text="offline", directed=[])
    assert social.observe(row)
    store.source_withdrawals.record(SCOPE, "11", "one", authorized=True, invalidated={})
    worker = asyncio.create_task(social.consume())
    try:
        await asyncio.wait_for(social.queue.join(), 4)
        with store.lock:
            assert not store.db.execute("SELECT 1 FROM messages WHERE group_id=?", (SCOPE,)).fetchone()
        assert social.observe(dict(row, member="12", source_id="two"))
        await asyncio.wait_for(social.queue.join(), 4)
        with store.lock:
            assert store.db.execute("SELECT user_id FROM messages WHERE group_id=?", (SCOPE,)).fetchone()[0] == "12"
    finally:
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        await social.drain()


@pytest.mark.parametrize("case", ["live", "stale", "unloaded", "other", "awake", "off"])
def test_only_current_sleep_can_withhold_tick(monkeypatch, case):
    from ..core.sovereign import baseline, panel_emotion
    from ..core.sovereign.fish_heart_bridge import PLUGIN
    service = NS(fish_heart_capabilities=lambda: {"enabled": True, "sleep": True})
    meta = NS(activated=case != "unloaded", name=PLUGIN, star_cls=service)
    context = NS(get_config=lambda **kw: {}, get_registered_star=lambda _: meta)
    sample = NS(rechecked=True, _service_ref=lambda: service,
                sleep={"state": "asleep", "asleep": case != "awake"})
    row = NS(source=NS(matches=lambda *args: case != "other"), sample=sample,
             reuse_error=lambda now: "expired" if case == "stale" else None)
    core = NS(context=context, cfg={"baseline_enabled": case != "off"}, _panel_emotion={SCOPE: [row]})
    monkeypatch.setattr(baseline, "_scope_allowed", lambda *args: True)
    monkeypatch.setattr(baseline, "_persona", lambda *args: "a")
    monkeypatch.setattr(panel_emotion, "_identity", lambda *args: "a")
    assert derive_lifecycle.rest_blocked(core, NS(umo=SCOPE), time.time()) is (case == "live")


@pytest.mark.asyncio
async def test_scope_revoked_during_batch_preserves_unrelated_session(group, monkeypatch):
    host, runtime, engine = group
    second = "other:GroupMessage:42"
    engine.config["sessions"] = [SCOPE, second]
    node = NS(msg_id="new", user_id="11", text="ok", timestamp=time.time(), reply_to_id="", metadata={})
    runtime.dag.get_node = lambda mid: node
    bridge.begin_merge(host, runtime, node, None, SCOPE, host.sovereign.learning_persona(), addressed=True)
    event = engine.queue.get_nowait()[1]
    other = dict(event, scope=second, id="other", turn_id="other")
    original = engine.store.transaction
    def transaction():
        engine.scope_generations[SCOPE] = 3
        return original()
    monkeypatch.setattr(engine.store, "transaction", transaction)
    await engine.consume_batch([event, other])
    assert not engine.store.events(SCOPE, event["persona"])
    assert len(engine.store.events(second, event["persona"])) == 1
