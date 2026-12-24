"""阶段2b：吸收的活 v0.3.0 见闻引擎挂载（库收归完全自有）。"""

from __future__ import annotations

import asyncio

import pytest

from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore
from astrbot_plugin_sovereign.core.sovereign.horizons_derive.host_main import HorizonsSubsystem


class _Ctx:
    def get_provider_by_id(self, pid):
        return None

    def get_using_provider(self, *a):
        return None

    def get_all_stars(self):
        return []

    def register_web_api(self, *a, **k):
        pass

    def subscribe_event(self, *a, **k):
        pass


def _stub():
    stub = SovereignCore.__new__(SovereignCore)
    stub.cfg = {"self_name": "助手"}
    stub._takeover_groups = ["200000002", "1000000001"]
    from .test_bc_session import host_sessions
    stub.expression_host = host_sessions([f"助手:GroupMessage:{g}" for g in stub._takeover_groups])
    stub.context = _Ctx()
    return stub


def test_horizons_config_full_umos():
    cfg = _stub()._horizons_config()
    assert cfg["sessions"] == ["助手:GroupMessage:200000002", "助手:GroupMessage:1000000001"]
    assert cfg["enabled"] is True


def test_build_internal_horizons_is_absorbed_engine():
    sub = _stub()._build_internal_horizons()
    assert isinstance(sub, HorizonsSubsystem)
    assert sub.ready is False


@pytest.mark.asyncio
async def test_absorbed_horizons_initialize_and_terminate():
    sub = _stub()._build_internal_horizons()
    await asyncio.wait_for(sub.initialize(), timeout=40)
    try:
        assert sub.ready is True and sub.engine is not None
        assert sub.engine.is_session_allowed("助手:GroupMessage:200000002") is True
        assert sub.horizons_capabilities().get("ready") is True
    finally:
        await sub.terminate()
    assert sub.closed is True


@pytest.mark.asyncio
async def test_horizons_provider_prefers_internal_and_read_injection():
    from astrbot_plugin_sovereign.core.integrations import dynamics_horizons as dh
    stub = _stub()
    sub = stub._build_internal_horizons()
    await asyncio.wait_for(sub.initialize(), timeout=40)
    stub.internal_horizons = sub
    try:
        # provider 重定向内部引擎（非注册插件，经 host.sovereign.internal_horizons）。
        class _Host:
            sovereign = stub
            context = stub.context

        assert dh.provider(_Host()) is sub
        # 无见闻数据 matched=False → 读注入空串，不影响本轮。
        class Ev:
            def get_sender_id(self):
                return "u1"

            def get_message_str(self):
                return "最近有什么有趣的话题"

        assert stub._horizons_context_for(Ev(), "助手:GroupMessage:200000002") == ""
        stub.internal_horizons = None
        assert stub._horizons_context_for(Ev(), "助手:GroupMessage:200000002") == ""
    finally:
        await sub.terminate()


@pytest.mark.parametrize("state", ["missing", "disabled", "starting", "closed"])
def test_horizons_never_discovers_a_standalone_fallback(state):
    from types import SimpleNamespace as NS
    from unittest.mock import Mock
    from astrbot_plugin_sovereign.core.integrations import dynamics_horizons as dh

    core = _stub()
    reader = core._build_internal_horizons()
    reader.engine = NS(proactive_scope="disabled")
    reader.config["enabled"] = state != "disabled"
    reader.ready = state != "starting"
    reader.closed = state == "closed"
    core.internal_horizons = None if state == "missing" else reader
    context = NS(get_all_stars=Mock(side_effect=AssertionError))
    assert dh.provider(NS(sovereign=core, context=context)) is None
    context.get_all_stars.assert_not_called()


@pytest.mark.asyncio
async def test_world_bridge_accepts_only_the_current_registered_owner():
    from types import SimpleNamespace as NS
    from unittest.mock import Mock
    from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.world_bridge import WorldBridge

    world = NS(ready=True, closed=False, world=object(), config={"enabled": True},
               get_character_context=Mock(), get_snapshot=Mock(),
               record_horizon_reading=Mock(return_value={"ok": False}))
    learner = NS(ready=True, closed=False, engine=NS(closed=False), config={"enabled": True},
                 get_learning_context=Mock(), get_horizons_social_hints=Mock(),
                 ingest_horizons_reflection=Mock(return_value={"accepted": False}))
    old = Mock()
    owner = NS(activated=True, name="astrbot_plugin_sovereign",
               star_cls=NS(sovereign=NS(internal_world=world, internal_learning=learner)))
    rows = [NS(activated=True, name="astrbot_plugin_" + name, star_cls=old)
            for name in ("dynamics_learning", "dynamics_world", "self_learning", "worldbook")]
    rows.append(owner)
    bridge = WorldBridge(NS(get_all_stars=lambda: rows))
    assert bridge.find_world_plugin() is world
    assert bridge.find_learning_plugin() is learner
    result = await bridge.notify_learning_reflection(umo="qq:GroupMessage:42", member_id="11",
                                                     topic="电影", summary="喜欢轻喜剧")
    assert result["synced"] is False
    learner.ingest_horizons_reflection.assert_called_once()
    result = await bridge.sync_reading_receipt("p", {"log_id": "log1"})
    assert not result["synced"]
    world.record_horizon_reading.assert_called_once()
    world.config["enabled"] = False
    learner.closed = True
    assert bridge.find_world_plugin() is None
    assert bridge.find_learning_plugin() is None
    world.config["enabled"] = True
    learner.closed = False
    owner.activated = False
    assert bridge.find_world_plugin() is None and bridge.find_learning_plugin() is None
    rows.pop()
    assert bridge.find_world_plugin() is None and bridge.find_learning_plugin() is None
    assert not old.mock_calls


@pytest.mark.asyncio
async def test_horizons_does_not_open_or_forward_games():
    from types import SimpleNamespace as NS
    from unittest.mock import Mock
    from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.engine import HorizonsEngine

    engine = NS(is_session_allowed=lambda _: True, world_bridge=Mock())
    result = await HorizonsEngine.launch_group_co_reading(engine, umo="qq:GroupMessage:42", title="三体")
    assert not result["ok"] and result["reason"] == "games_offline"
    assert "共读进度" in result["message"] and not engine.world_bridge.mock_calls
