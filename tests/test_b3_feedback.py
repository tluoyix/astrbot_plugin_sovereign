"""Owner-level configuration changes, real feedback store, fake model only."""

import asyncio
import pytest
from .test_p3_injection import env  # noqa: F401 -- pytest fixtures
from astrbot_plugin_sovereign.core.sovereign.horizons_derive import host_main as hh
from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.feedback import enqueue
from unittest.mock import AsyncMock, Mock
from astrbot_plugin_sovereign.tests.test_plugin_lifecycle import _plugin
from astrbot_plugin_sovereign.tests.test_p3_injection import UMO, IDENT
from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.engine import HorizonsEngine
from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.store import HorizonsStore
from astrbot_plugin_sovereign.core.config_panel import ConfigPanel
from astrbot_plugin_sovereign.core.sovereign import runtime


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["keep", "master_off", "move", "deny"])
async def test_actual_config_feedback(tmp_path, monkeypatch, mode):
    monkeypatch.setattr(runtime, "STATE_PATH", tmp_path / "fake.json")
    monkeypatch.setattr(runtime, "ADJ_LOG", tmp_path / "fake.log")
    host = _plugin(
        dict(
            enable=True,
            takeover_all=False,
            takeover_groups=["100"],
            sovereign_self_name="demo",
            sovereign_mode="takeover",
            sovereign_dry_run=False,
        )
    )

    class MemoryConfig(dict):
        def save_config(self):
            self.saved = dict(self)

    host.config = MemoryConfig(host.config)
    host._get_or_create_runtime(UMO, group_id='100', umo=UMO, bot_id='bot')
    owner = host.sovereign
    sub = owner.internal_horizons
    model = AsyncMock(return_value={"questions": [], "topics": [], "openings": []})
    store = HorizonsStore(tmp_path / "review.sqlite3")
    engine = HorizonsEngine(store, sub.config, model, context=host.context, clock=lambda: 1700000000.0)
    engine.config["review_provider"] = "offline"
    engine._last_heavy_maintenance_at = engine.clock()
    engine.schedule_projection_refresh = lambda: None
    sub.engine = engine
    sub.ready = True
    sub.closed = False
    try:
        assert engine.is_session_allowed(UMO)
        pre = sub.ingest_dynamics_event(
            dict(
                umo=UMO,
                identity=IDENT,
                member="demo",
                kind="delivery.success",
                turn_id="T2",
                delivered=True,
                text="看看古建筑",
                reply_text="古建筑入门",
                topics=["古建筑"],
                question_ids=[],
            )
        )
        assert pre["accepted"]
        await engine.flush_pending_ingests()
        assert store.db.execute("select count(*) from feedback_jobs").fetchone()[0] == 1
        if mode != "keep":
            patch = {
                "master_off": {"enable": False},
                "move": {"takeover_groups": ["200"]},
                "deny": {"exclude_groups": ["100"]},
            }[mode]
            data = await ConfigPanel(host).save_config_values(patch)
            assert set(patch) <= set(data["applied_keys"])
            assert all(host.config.saved[k] == host.config[k] for k in patch)
        await engine.process_maintenance()
        status = store.db.execute("select status from feedback_jobs").fetchone()[0]
        print(
            "OWNER",
            mode,
            host.is_group_takeover_enabled("100"),
            engine.is_session_allowed(UMO),
            engine.config.get("enabled"),
            model.await_count,
            status,
        )
        assert engine.is_session_allowed(UMO) == (mode == "keep")
        assert model.await_count == int(mode == "keep")
        assert status == ("done" if mode == "keep" else "revoked")
        if mode != "keep":
            await ConfigPanel(host).save_config_values(dict(enable=True, takeover_groups=["100"], exclude_groups=[]))
            assert engine.is_session_allowed(UMO)
            await engine.process_maintenance()
            assert model.await_count == 0
    finally:
        sub.engine = None
        store.close()
        await host.terminate()


pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("later", ["no_change", "sessions_clear", "scope_move", "off", "disabled_sessions"])
async def test_late_feedback_consumption(tmp_path, later):
    store = HorizonsStore(tmp_path / "horizons-probe.sqlite3")
    model = AsyncMock(return_value={"topics": [], "questions": [], "openings": []})
    engine = HorizonsEngine(
        store,
        dict(enabled=True, sessions=[UMO], review_mode="human", review_provider="fake"),
        model,
        clock=lambda: 1700000000.0,
    )
    payload = dict(
        umo=UMO,
        identity=IDENT,
        member="demo",
        kind="delivery.success",
        turn_id="T2",
        delivered=True,
        text="聊聊古建筑",
        reply_text="了解古建筑",
        topics=["古建筑"],
        question_ids=[],
    )
    try:
        assert engine.is_session_allowed(UMO)
        assert enqueue(engine, payload)["queued"]
        if later == "off":
            engine.config.update(enabled=False)
        if later == "sessions_clear":
            engine.config.update(sessions=[], sessions_allowlist_empty=True)
        if later == "disabled_sessions":
            engine.config.update(disabled_sessions=[UMO])
        if later == "scope_move":
            engine.config.update(sessions=["demo:GroupMessage:other"])
        assert engine.is_session_allowed(UMO) == (later == "no_change")
        engine._last_heavy_maintenance_at = engine.clock()
        await engine.process_maintenance()
        print(
            "CONSUME",
            later,
            engine.is_session_allowed(UMO),
            model.await_count,
            [r[0] for r in store.db.execute("select status from feedback_jobs")],
            bool(model.await_args and model.await_args.args[2].get("member_text") == payload["text"]),
        )
        assert model.await_count == int(later == "no_change")
        assert store.db.execute("SELECT status FROM feedback_jobs").fetchone()[0] == (
            "done" if later == "no_change" else "pending" if later == "off" else "revoked"
        )
        engine.config.update(sessions=[UMO], enabled=True, disabled_sessions=[], sessions_allowlist_empty=False)
        await engine.process_maintenance()
        assert model.await_count == int(later in ("no_change", "off"))
    finally:
        store.close()


@pytest.mark.parametrize("case", ["admitted", "off_before", "cleared", "disabled", "excluded_all"])
async def test_feedback_window(env, tmp_path, monkeypatch, case):  # noqa: F811 -- pytest fixtures
    engine = object.__new__(HorizonsEngine)
    engine.config = {"enabled": True, "sessions": [UMO], "sessions_allowlist_empty": False}
    engine.context = None
    engine.store = HorizonsStore(tmp_path / "synthetic.sqlite3")
    engine.projection = env.cache
    engine.clock = lambda: 100.0
    engine.closed = False
    engine.schedule_projection_refresh = Mock()
    tasks = []
    engine.track_ingest_task = tasks.append
    sub = env.sub
    sub.engine = engine
    sub.config = engine.config
    row = dict(
        umo=UMO,
        identity=IDENT,
        member="demo",
        kind="delivery.success",
        turn_id="T1",
        delivered=True,
        text="看看古建筑",
        reply_text="古建筑",
        topics=["古建筑"],
        question_ids=["q1"],
    )
    if case == "off_before":
        engine.config.update(sessions=[], sessions_allowlist_empty=True)
    start, release = asyncio.Event(), asyncio.Event()
    outcome = []

    async def fake_io(fn, *args):
        start.set()
        await release.wait()
        ret = fn(*args)
        outcome.append(ret)
        return ret

    monkeypatch.setattr(hh, "run_io", fake_io)
    try:
        pre = sub.ingest_dynamics_event(row)
        if tasks:
            await asyncio.wait_for(start.wait(), 1)
            if case == "cleared":
                engine.config.update(sessions=[], sessions_allowlist_empty=True)
            if case == "disabled":
                engine.config["enabled"] = False
            if case == "excluded_all":
                engine.config["disabled_sessions"] = [UMO]
            release.set()
            await asyncio.gather(*tasks)
        written = {
            name: engine.store.db.execute("SELECT COUNT(*) FROM " + name).fetchone()[0]
            for (name,) in engine.store.db.execute("SELECT name FROM sqlite_master WHERE type='table'")
            if "feedback" in name
        }
        print(
            "FEEDBACK",
            case,
            "pre",
            pre["accepted"],
            "current",
            engine.is_session_allowed(UMO),
            "outcome",
            outcome,
            "rows",
            written,
        )
        if case == "off_before":
            assert not pre["accepted"] and not tasks
        elif case == "admitted":
            assert outcome and outcome[0]["accepted"] and any(written.values())
        else:
            assert not any(written.values())
    finally:
        release.set()
        engine.store.close()


@pytest.mark.parametrize(
    "change",
    ["restore", "move_back", "revoke_mid_model", "member", "source", "reply", "other_message", "persona", "none"],
)
async def test_queue_invalidation_survives_restart(tmp_path, monkeypatch, change):
    """A restored authorization is for new work only, including after reopening SQLite."""
    from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core import feedback_access as auth
    import weakref

    monkeypatch.setattr(runtime, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(runtime, "ADJ_LOG", tmp_path / "adj.log")
    host = _plugin(
        dict(
            enable=True,
            takeover_all=False,
            takeover_groups=["100"],
            sovereign_mode="takeover",
            sovereign_self_name="demo",
            sovereign_dry_run=False,
        )
    )
    host._get_or_create_runtime(UMO, group_id='100', umo=UMO, bot_id='bot')
    owner = host.sovereign
    sub = owner.internal_horizons
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed(*args):
        entered.set()
        await release.wait()
        return {"questions": [], "topics": [], "openings": []}

    model = AsyncMock(side_effect=delayed)
    path = tmp_path / "restore.sqlite3"

    def open_db():
        db = HorizonsStore(path)
        eng = HorizonsEngine(db, sub.config, model, context=host.context, clock=lambda: 1700000000.0)
        eng._feedback_owner = weakref.ref(owner)
        eng.config["review_provider"] = "mock"
        eng._last_heavy_maintenance_at = eng.clock()
        eng.schedule_projection_refresh = Mock()
        sub.engine, sub.ready, sub.closed = eng, True, False
        return db, eng

    store, engine = open_db()

    def status():
        return store.db.execute("SELECT status FROM feedback_jobs").fetchone()[0]

    task = None
    try:
        payload = dict(
            umo=UMO,
            identity=IDENT,
            member="d",
            kind="delivery.success",
            delivered=True,
            text="mock",
            reply_text="mock",
            topics=["topic"],
            turn_id="0:101",
            source_message_id="101",
            reply_message_ids=["102"],
        )
        assert sub.ingest_dynamics_event(payload)["accepted"]
        await engine.flush_pending_ingests()
        assert status() == "pending"
        if change == "revoke_mid_model":
            task = asyncio.create_task(engine.process_feedback_jobs())
            await asyncio.wait_for(entered.wait(), 3)
        if change in {"restore", "move_back", "revoke_mid_model", "persona"}:
            off = {"enable": False}
            on = {"enable": True}
            if change == "move_back":
                off, on = {"takeover_groups": ["200"]}, {"takeover_groups": ["100"]}
            if change == "persona":
                off, on = {"sovereign_persona_id": "alternate"}, {"sovereign_persona_id": ""}
            await ConfigPanel(host).save_config_values(off)
            await ConfigPanel(host).save_config_values(on)
        if change == "member":
            auth.revoke_for_host(host, UMO, member="d")
        if change in {"source", "reply", "other_message"}:
            auth.revoke_for_host(host, UMO, message={"source": "101", "reply": "102", "other_message": "999"}[change])
        release.set()
        if task:
            await task
        keep = change in ("none", "other_message")
        assert status() == ("pending" if keep else "revoked")
        store.close()
        store, engine = open_db()
        await engine.process_maintenance()
        assert model.await_count == int(keep or change == "revoke_mid_model")
        assert status() == ("done" if keep else "revoked")
        if not keep:
            assert store.db.execute("SELECT count(*) FROM feedback_receipts").fetchone()[0] == 0
        # A brand new receipt with a different source is still allowed.
        assert enqueue(engine, dict(payload, turn_id="0:201", source_message_id="201", reply_message_ids=["202"]))[
            "queued"
        ]
        await engine.process_feedback_jobs()
        assert model.await_count == 1 + int(keep or change == "revoke_mid_model")
    finally:
        release.set()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        sub.engine = None
        store.close()
        await host.terminate()


@pytest.mark.parametrize("window", ["queue", "reserve", "write", "late_error", "owner", "unchanged"])
async def test_feedback_at_suspensions(tmp_path, monkeypatch, window):
    from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core import feedback_access, feedback
    from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core import runtime as worker

    store = HorizonsStore(tmp_path / "timing.sqlite3")
    provider = AsyncMock(return_value={"topics": [], "questions": [], "openings": []})
    entered, release = asyncio.Event(), asyncio.Event()

    async def wait():
        entered.set()
        await release.wait()

    async def fake_model(*args):
        if window == "queue":
            await wait()
        if window == "late_error":
            await wait()
            raise ValueError("failure after revoke")
        return await feedback_access.guarded(provider, *args)

    engine = HorizonsEngine(
        store, dict(enabled=True, sessions=[UMO], review_provider="mock"), fake_model, clock=lambda: 1700000000.0
    )
    engine.schedule_projection_refresh = Mock()
    original = worker.run_io

    async def scheduling(fn, *args, **kwargs):
        if (window == "reserve" and fn == feedback_access.guarded and args[0] == store.reserve_call) or (
            window == "write" and fn == feedback._guarded_write and args[1] == store.record_turn_feedback
        ):
            await wait()
        return await original(fn, *args, **kwargs)

    monkeypatch.setattr(worker, "run_io", scheduling)
    monkeypatch.setattr(feedback, "run_io", scheduling)
    try:
        event = dict(
            umo=UMO,
            identity=IDENT,
            member="demo",
            kind="delivery.success",
            delivered=True,
            text="message",
            reply_text="mock",
            topics=["topic"],
            turn_id="1:12",
            source_message_id="12",
        )
        assert enqueue(engine, event)["queued"]
        if window == "owner":
            engine.projection.bind_umo_identity(UMO, "different")
        task = asyncio.create_task(engine.process_feedback_jobs())
        if window not in ("owner", "unchanged"):
            await asyncio.wait_for(entered.wait(), 3)
            engine.config.update(sessions=[], sessions_allowlist_empty=True)
            release.set()
        await task
        assert provider.await_count == int(window in ("write", "unchanged"))
        row = store.db.execute("SELECT status,attempts FROM feedback_jobs").fetchone()
        assert tuple(row) == ("done" if window == "unchanged" else "revoked", 0)
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        store.close()


@pytest.mark.parametrize("reason", ["scope", "source", "member", "inflight", "paired_source"])
async def test_isolation_and_no_revival(tmp_path, reason):
    from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core import feedback_access as access
    import json

    other = "demo:GroupMessage:101"
    store = HorizonsStore(tmp_path / "pairs.sqlite3")
    model = AsyncMock(return_value={"topics": [], "questions": [], "openings": []})
    engine = HorizonsEngine(
        store, dict(enabled=True, sessions=[UMO, other], review_provider="offline"), model, clock=lambda: 1700000000.0
    )
    engine.schedule_projection_refresh = Mock()
    event = dict(
        umo=UMO,
        identity=IDENT,
        member="alpha",
        kind="delivery.success",
        delivered=True,
        text="mock",
        reply_text="mock",
        topics=["test"],
        turn_id="1:4",
        source_message_id="4",
    )
    try:
        assert enqueue(engine, event)["queued"]
        assert enqueue(engine, dict(event, umo=other))["queued"]
        assert enqueue(engine, dict(event, member="beta", source_message_id="5", turn_id="1:5"))["queued"]
        grant = access.capture(engine, UMO, "alpha", IDENT, event)
        if reason == "paired_source":
            row = store.db.execute(
                "select event_id from feedback_jobs where umo=? and member_id='alpha'", (UMO,)
            ).fetchone()
            with store.lock, store.db:
                store.db.execute(
                    "INSERT INTO feedback_jobs(event_id,identity,umo,member_id,payload_json,created_at) VALUES(?,?,?,?,?,?)",
                    (
                        "child",
                        IDENT,
                        UMO,
                        "beta",
                        json.dumps(
                            dict(
                                kind="discussion_reply",
                                source_message_id="6",
                                opening_event_ids=[row[0]],
                                user_text="abc",
                            )
                        ),
                        1700000000.0,
                    ),
                )
        if reason in ("scope", "inflight"):
            engine.config["sessions"] = [other]
            access.invalidate(engine)
            engine.config["sessions"] = [UMO, other]
        elif reason == "member":
            access.invalidate(engine, umo=UMO, member="alpha")
        else:
            access.invalidate(engine, umo=UMO, message="4")
        with pytest.raises(access.Revoked):
            grant.check()
        await engine.process_feedback_jobs()
        expected = 1 if reason in ("scope", "inflight") else 2
        assert model.await_count == expected
        assert store.db.execute("select count(*) from feedback_jobs where status='done'").fetchone()[0] == expected
        assert store.db.execute("select status from feedback_jobs where umo=?", (other,)).fetchone()[0] == "done"
        if reason == "paired_source":
            assert (
                store.db.execute("select status from feedback_jobs where event_id='child'").fetchone()[0] == "revoked"
            )
    finally:
        store.close()
