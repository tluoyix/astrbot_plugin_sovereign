"""参与否决（小模型细判）：钉住 B0 边界与失败取向。

只降级不授权：veto=True 只能把门控已放行的轮否成沉默。
fail-open：超时/异常/不合法 → 不否决（放行），安全由硬否决兜。
默认关：veto_enabled=False 时直接放行，不扰动原流程。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from astrbot_plugin_sovereign.core.sovereign import runtime as rt

UMO = "助手:GroupMessage:200000002"


class _Context:
    def get_using_provider(self, *_a, **_kw):
        return None


class _Event:
    def __init__(self, text):
        self._text = text
        self.unified_msg_origin = UMO

    def get_message_str(self):
        return self._text

    def get_sender_id(self):
        return "1"

    def get_extra(self, key, default=None):
        return default

    def set_extra(self, key, value):
        pass


def _core(monkeypatch, tmp_path, cfg):
    monkeypatch.setattr(rt, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(rt, "ADJ_LOG", tmp_path / "adj.log")
    return rt.SovereignCore(_Context(), cfg)


@pytest.mark.asyncio
async def test_veto_disabled_passes(monkeypatch, tmp_path):
    core = _core(monkeypatch, tmp_path, {"sovereign_veto_enabled": False})
    veto, reason = await core.participation_veto(_Event("你怎么看"), UMO, 1000.0)
    assert veto is False and reason == "veto_disabled"


@pytest.mark.asyncio
async def test_veto_silent_downgrades(monkeypatch, tmp_path):
    core = _core(monkeypatch, tmp_path, {"sovereign_veto_enabled": True, "sovereign_veto_timeout": 5.0})

    async def fake_call(system, user, max_tokens):
        assert "参与判断器" in system
        assert "你此刻的心情" in user  # 心情标签进了 prompt
        return json.dumps({"speak": False, "reason": "没什么可补"}, ensure_ascii=False)

    monkeypatch.setattr(core, "_make_planner_call", lambda umo: fake_call)
    veto, reason = await core.participation_veto(_Event("嗯"), UMO, 1000.0)
    assert veto is True and reason == "没什么可补"


@pytest.mark.asyncio
async def test_veto_speak_passes(monkeypatch, tmp_path):
    core = _core(monkeypatch, tmp_path, {"sovereign_veto_enabled": True, "sovereign_veto_timeout": 5.0})

    async def fake_call(system, user, max_tokens):
        return '{"speak": true, "reason": "想接这句"}'

    monkeypatch.setattr(core, "_make_planner_call", lambda umo: fake_call)
    veto, reason = await core.participation_veto(_Event("那你怎么看"), UMO, 1000.0)
    assert veto is False and reason == "想接这句"


@pytest.mark.asyncio
async def test_veto_timeout_fail_open(monkeypatch, tmp_path):
    core = _core(monkeypatch, tmp_path, {"sovereign_veto_enabled": True, "sovereign_veto_timeout": 0.05})

    async def slow(system, user, max_tokens):
        await asyncio.sleep(1.0)
        return "{}"

    monkeypatch.setattr(core, "_make_planner_call", lambda umo: slow)
    veto, reason = await core.participation_veto(_Event("你怎么看"), UMO, 1000.0)
    # fail-open：模型挂了不否决，门控判决照旧，不把助手 mute 掉
    assert veto is False and reason == "veto_timeout"


@pytest.mark.asyncio
async def test_veto_error_fail_open(monkeypatch, tmp_path):
    core = _core(monkeypatch, tmp_path, {"sovereign_veto_enabled": True, "sovereign_veto_timeout": 5.0})

    async def boom(system, user, max_tokens):
        raise RuntimeError("provider down")

    monkeypatch.setattr(core, "_make_planner_call", lambda umo: boom)
    veto, reason = await core.participation_veto(_Event("你怎么看"), UMO, 1000.0)
    assert veto is False and reason == "veto_error:RuntimeError"