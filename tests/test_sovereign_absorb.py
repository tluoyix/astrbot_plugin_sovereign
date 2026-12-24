"""阶段2a：吸收的活 v2.1.0 学习推导引擎挂载（库收归完全自有）。"""

from __future__ import annotations

import asyncio

import pytest

from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore
from astrbot_plugin_sovereign.core.sovereign.learning_derive.host_main import LearningSubsystem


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


def test_learning_config_full_umos():
    # engine.allowed 严格成员匹配：sessions 必须是完整 umo，不是群号。
    cfg = _stub()._learning_config()
    assert cfg["sessions"] == ["助手:GroupMessage:200000002", "助手:GroupMessage:1000000001"]
    assert cfg["enabled"] is True


def test_build_internal_learning_is_absorbed_engine():
    sub = _stub()._build_internal_learning()
    assert isinstance(sub, LearningSubsystem)
    assert sub.ready is False  # 尚未 async initialize


@pytest.mark.asyncio
async def test_absorbed_engine_initialize_and_ingest():
    sub = _stub()._build_internal_learning()
    await asyncio.wait_for(sub.initialize(), timeout=30)
    try:
        assert sub.ready is True and sub.engine is not None
        scope = "助手:GroupMessage:200000002"
        assert sub.engine.allowed(scope) is True
        ok = sub.ingest_dynamics_event({
            "schema_version": 1, "kind": "observed", "scope": scope, "persona": "fp",
            "member": "u1", "baseline": "cfg", "host_version": "v1", "turn_id": "1:m1",
            "message_id": "m1", "text": "今天好累啊", "baseline_threshold": 50.0,
            "backend": "jev", "mandatory": True, "timestamp": 1000.0,
            "policy": {}, "context": {"wake_kind": "at", "message_ids": ["m1"], "reply_to_ids": [""]},
        })
        assert ok is True and sub.engine.queue.qsize() == 1
        ctx = sub.get_learning_context(scope=scope, persona="fp", member="u1",
                                       baseline="cfg", host_version="v1", query="今天好累")
        assert ctx["schema_version"] == 1 and isinstance(ctx["context"], str)
    finally:
        for t in sub.tasks:
            t.cancel()


@pytest.mark.asyncio
async def test_learning_context_for_read_injection():
    # 读注入：_learning_context_for 与同 persona 指纹的 get_learning_context 一致。
    import hashlib
    stub = SovereignCore.__new__(SovereignCore)
    stub.cfg = {"self_name": "助手", "persona_id": "p1", "persona_text": "助手人设"}
    stub._takeover_groups = ["200000002"]
    stub._persona_cache = "助手人设"
    from .test_bc_session import host_sessions
    stub.expression_host = host_sessions([f"助手:GroupMessage:{g}" for g in stub._takeover_groups])
    stub.context = _Ctx()
    sub = stub._build_internal_learning()
    await asyncio.wait_for(sub.initialize(), timeout=30)
    stub.internal_learning = sub
    try:
        class Ev:
            def get_sender_id(self):
                return "u1"

            def get_message_str(self):
                return "摸鱼"

        scope = "助手:GroupMessage:200000002"
        ctx = stub._learning_context_for(Ev(), scope)
        assert isinstance(ctx, str)
        fp = hashlib.sha256(("p1" + "\0" + "助手人设").encode()).hexdigest()
        direct = sub.get_learning_context(scope=scope, persona=fp, member="u1",
                                          baseline="", host_version="", query="摸鱼")["context"]
        assert ctx == direct
        # 无内部学习时返回空串，不影响本轮。
        stub.internal_learning = None
        assert stub._learning_context_for(Ev(), scope) == ""
    finally:
        for t in sub.tasks:
            t.cancel()