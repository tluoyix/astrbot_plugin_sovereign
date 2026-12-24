import pytest
from unittest.mock import AsyncMock, Mock
from types import SimpleNamespace as NS
from astrbot_plugin_sovereign.tests.test_plugin_lifecycle import _plugin
from astrbot_plugin_sovereign.tests.test_p3_injection import UMO, IDENT
from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.engine import HorizonsEngine
from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.store import HorizonsStore
from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.feedback import enqueue


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["valid", "recall", "mute", "other", "wrong_group"])
async def test_hooks(tmp_path, case, monkeypatch):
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
    host._get_or_create_runtime(UMO, group_id="100", umo=UMO, bot_id="bot")
    owner = host.sovereign
    assert owner.internal_horizons._feedback_owner() is owner
    sub = owner.internal_horizons
    model = AsyncMock(return_value={"questions": [], "topics": [], "openings": []})
    store = HorizonsStore(tmp_path / "hooks.sqlite3")
    engine = HorizonsEngine(store, sub.config, model, context=host.context, clock=lambda: 1700000000.0)
    engine._feedback_owner = sub._feedback_owner
    engine.config["review_provider"] = "fake"
    engine.schedule_projection_refresh = Mock()
    sub.engine = engine
    sub.ready = True
    sub.closed = False
    try:
        row = dict(
            umo=UMO,
            identity=IDENT,
            member="42",
            kind="delivery.success",
            turn_id="0:101",
            delivered=True,
            source_message_id="101",
            reply_message_ids=["102"],
            text="mock",
            reply_text="mock",
            topics=["test"],
        )
        assert enqueue(engine, row)["queued"]
        if case in ("recall", "other", "wrong_group"):
            ev = NS(
                unified_msg_origin=UMO,
                message_obj=NS(
                    raw_message={
                        "post_type": "notice",
                        "notice_type": "group_recall",
                        "message_id": "102" if case != "other" else "103",
                        "group_id": "100" if case != "wrong_group" else "999",
                    }
                ),
            )
            await host.on_platform_recall_notice(ev)
        if case == "mute":
            for flag in (True, False):
                await host.set_series_privacy_muted(UMO, "42", flag, scopes=["horizons"])
        await engine.process_feedback_jobs()
        print("HOOK", case, model.await_count, store.db.execute("select status from feedback_jobs").fetchone()[0])
        assert model.await_count == int(case not in ("recall", "mute"))
    finally:
        sub.engine = None
        store.close()
        await host.terminate()
