"""Regression gates for admission, metering and interrupted changes (offline)."""

import asyncio
import json
import time
from functools import wraps
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core import member_boundary as boundaries
from astrbot_plugin_sovereign.core.config_panel import ConfigPanel
from astrbot_plugin_sovereign.core.sovereign import budget, runtime
from .test_peer_precheck import event, UMO, SELF
from .test_plugin_lifecycle import _plugin
from .test_sovereign_jev_merge import _ModelContext
from .test_budget12_transport import shared

pytestmark = pytest.mark.asyncio


@pytest.fixture
def factory(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "PLUGIN_DIR", tmp_path)
    monkeypatch.setattr(runtime, "ADJ_LOG", tmp_path / "trace.log")
    monkeypatch.setattr(runtime, "STATE_PATH", tmp_path / "state.json")

    def make(mode="shadow", merged=False, **changes):
        cfg = dict(
            sovereign_mode=mode,
            sovereign_chain_merge=merged,
            sovereign_group_allow=["group_100"],
            sovereign_planner_enabled=False,
            sovereign_jev_provider_id="test",
            sovereign_persona_text="小霜",
            sovereign_dry_run=mode != "takeover",
            bot_names=["助手"],
            daily_rhythm_enabled=False,
            natural_reply_rhythm_enabled=False,
        )
        cfg.update(changes)
        host = _plugin(cfg)
        core = host.sovereign
        session = host._get_or_create_runtime(UMO, group_id="group_100", umo=UMO, bot_id=SELF)
        core.context = _ModelContext()
        core.prepare_for_turn = AsyncMock()
        core.participation_veto = AsyncMock(return_value=(False, ""))
        core.rt._rng = lambda: 0.0
        core.rt.state(UMO, time.time()).energy.value = 100
        return host, core, session

    return make


@pytest.mark.parametrize("branch", [("shadow", False), ("shadow", True), ("takeover", True)])
@pytest.mark.parametrize("kind", ["shield", "silence", "missing", "command", "recalled", "duplicate", "ok"])
async def test_authority_before_observation(factory, branch, kind, monkeypatch):
    host, core, session = factory(*branch)
    secret = "synthetic_73_must_not_enter"
    item = event(("/help " if kind == "command" else "") + "助手，" + secret + " 有些犹豫", mid="a")
    if kind in ("shield", "silence"):
        svc = NS(
            enabled=True,
            resolve_context=lambda **kw: dict(ready=True, owner=dict(self_id=SELF)),
            peek_policy=lambda *_: dict(active=True, mode=kind),
            policy_snapshot=lambda *_: {},
        )
        monkeypatch.setattr(
            host.integrations, "narrative_provider", lambda name: svc if name == boundaries.PLUGIN_NAME else None
        )
    if kind == "missing":
        object.__setattr__(host._runtime_config, "autonomous_blocking_required", True)
        monkeypatch.setattr(host.integrations, "narrative_provider", lambda *_: None)
    if kind == "duplicate":
        session.remember_seen("a")
    if kind == "recalled":
        session.recalled_id_set.add("a")
    try:
        await host.on_group_message(item)
        assert len(core.context.calls) == int(kind == "ok")
        assert core._ledger.count(UMO) == int(kind == "ok")
        if kind != "ok":
            assert not runtime.ADJ_LOG.exists() or secret not in runtime.ADJ_LOG.read_text("utf8")
        assert not item.replies_sent
    finally:
        await host.terminate()


@pytest.mark.parametrize("case", ["unknown", "no", "error", "yes"])
async def test_admin_required(factory, case):
    host, core, _ = factory()
    e = event("/统御模式 takeover")
    e.plain_result = lambda x: x
    e.is_admin = dict(unknown=None, no=lambda: False, error=Mock(side_effect=RuntimeError), yes=lambda: True)[case]
    try:
        replies = [x async for x in core.command_only(e)]
        assert replies
        want = "takeover" if case == "yes" else "shadow"
        assert core.rt.cfg["mode"] == core.cfg["mode"] == want
        assert not core.context.calls
    finally:
        await host.terminate()


async def test_outside_scope_paid_preview_denied(factory):
    host, core, _ = factory()
    e = event("/统御试话 一次", group="another")
    e.plain_result = lambda x: x
    e.is_admin = lambda: True
    try:
        assert [x async for x in core.command_only(e)]
        assert not core.context.calls
    finally:
        await host.terminate()


async def test_rehearsal_drained_on_unload(factory, monkeypatch):
    host, c, _ = factory(sovereign_planner_enabled=True)
    ready = asyncio.Event()

    async def speech(*a, **kw):
        ready.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return NS(ok=True, chars=3, bubbles=["未发出"])

    monkeypatch.setattr(c, "_standalone_speech", speech)
    async for _ in c.adjudicate(event("你现在在干嘛？")):
        pytest.fail("unexpected output")
    try:
        await asyncio.wait_for(ready.wait(), 2)
    finally:
        await asyncio.wait_for(host.terminate(), 4)
    assert not c._inflight and not c._ledger.lines(UMO)
    assert not c._jev_state and not c._advice_keys


async def test_newer_advice_owns_state(factory):
    host, core, _ = factory("takeover", True)
    ready, allow = asyncio.Event(), asyncio.Event()
    original = core.context.llm_generate
    n = 0

    @wraps(original)
    async def call(**kw):
        nonlocal n
        n += 1
        first = n == 1
        if first:
            ready.set()
            await allow.wait()
        core.context.answer_kwargs = dict(state="focused" if first else "supportive")
        return await original(**kw)

    core.context.llm_generate = call
    pending = asyncio.create_task(host.on_group_message(event("助手，之前这件事我还拿不准", mid="q1")))
    try:
        await asyncio.wait_for(ready.wait(), 3)
        await host.on_group_message(event("助手，现在我也没想好", mid="q2"))
        assert core._jev_state[UMO] == "supportive"
        allow.set()
        await pending
        assert core._jev_state[UMO] == "supportive"
        await host._reset_session_state_async(UMO)
        assert UMO not in core._jev_state and UMO not in core._advice_keys
    finally:
        allow.set()
        await asyncio.gather(pending, return_exceptions=True)
        await host.terminate()


async def test_recall_during_jev_discards_advice(factory):
    host, core, session = factory("takeover", True)
    original = core.context.llm_generate

    @wraps(original)
    async def revoke(**kw):
        session.recalled_id_set.add("rx")
        return await original(**kw)

    core.context.llm_generate = revoke
    try:
        await host.on_group_message(event("助手，我不太确定怎么做", mid="rx"))
        assert len(core.context.calls) == 1
        assert UMO not in core._jev_state
        core.prepare_for_turn.assert_not_awaited()
    finally:
        await host.terminate()


async def test_budget_observation_and_unsent_filter(factory):
    host, c, _ = factory("takeover", True)
    c._ledger.add_self(UMO, "do-not-send-draft", unsent=True)
    original = c.context.llm_generate
    visited = []
    scheduler, rows = shared(c.context)

    @wraps(original)
    async def inspect_request(**kw):
        visited.append(kw["prompt"])
        await asyncio.sleep(0.002)
        return await original(**kw)

    c.context.llm_generate = inspect_request
    message = event("助手，今天有什么新消息我还不知道")
    try:
        await host.on_group_message(message)
        assert len(visited) == 1 and "do-not-send-draft" not in visited[0]
        obj = budget.attached(message)
        view = obj.panel.view(4)
        assert view["stages"]["question"] == "valid"
        assert view["stages"]["gate"] in ("withhold", "allow")
        assert len(rows) == 1 and rows[0]["generation_seconds"] > 0 and rows[0]["ok"]
        step = view["events"][0]
        assert step["provider_ms"] > 0 and step["queue_ms"] >= 0
        assert not any(key.startswith("_") for key in step)
        assert "今天有什么" not in json.dumps(view, ensure_ascii=False)
        assert not scheduler.active
    finally:
        await host.terminate()


async def test_no_saver_and_cancel_after_write(factory):
    host, _, _ = factory()
    committed = asyncio.Event()

    class Config(dict):
        async def save_config(self):
            self.disk = self["enable"]
            if self.disk is False:
                committed.set()
                await asyncio.Event().wait()

    try:
        page = ConfigPanel(host)
        host.config = Config(host.config)
        saving = asyncio.create_task(page.save_config_values({"enable": False}))
        await asyncio.wait_for(committed.wait(), 3)
        saving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(saving, 3)
        assert host.enabled and host.config["enable"] and host.config.disk
        assert not host._config_lock.locked()
        host.config = dict(host.config)
        host.save_config = None
        result = await page.save_config_values({"enable": False})
        assert result["persisted"] is False and result["saved"] is False
        assert not host.enabled and host._metrics["config_runtime_only"] == 1
        assert not host._metrics.get("config_saved")
    finally:
        await host.terminate()


@pytest.mark.parametrize("task", ["scope", "recalled", "stop", "allow"])
async def test_before_queued_provider_dispatch(factory, task):
    host, c, session = factory("takeover", True)
    from astrbot_plugin_sovereign.core.sovereign import ingress
    from astrbot_plugin_sovereign.core.platform_bridge import parse_group_event

    item = event("发生了什么？", mid="in-queue")
    scheduler, rows = shared(c.context)
    try:
        async with scheduler.slot("test", "title"), scheduler.slot("test", "reply"):
            with ingress.bind(host, session, parse_group_event(item), item, None, session.epoch, 0):
                c.context.llm_generate = AsyncMock(return_value=NS(completion_text="ok"))
                call = c._transport(UMO, "jev", "test")
                work = asyncio.create_task(call("system", "question", 10))
            for _ in range(10):
                if scheduler.waiters:
                    break
                await asyncio.sleep(0)
            assert scheduler.waiters
            if task == "scope":
                host.enabled = False
            if task == "stop":
                session.topic_stop_revisions["user_1"] = 1
            if task == "recalled":
                session.recalled_id_set.add("in-queue")
        if task == "allow":
            assert await work == "ok"
        else:
            with pytest.raises(RuntimeError, match="stale_admission"):
                await work
        assert c.context.llm_generate.await_count == len(rows) == int(task == "allow")
    finally:
        await host.terminate()


@pytest.mark.parametrize("which", ["group", "no_admin", "unknown"])
async def test_scope_cannot_toggle_mode(factory, which):
    host, c, _ = factory()
    item = event("/统御模式 takeover", group="other" if which == "group" else "group_100")
    item.is_admin = lambda: which == "group"
    if which == "unknown":
        item.is_admin = None
    item.plain_result = lambda t: t
    try:
        await host.on_group_message(item)
        assert c.cfg["mode"] == c.rt.cfg["mode"] == "shadow"
        assert not c.context.calls
    finally:
        await host.terminate()
