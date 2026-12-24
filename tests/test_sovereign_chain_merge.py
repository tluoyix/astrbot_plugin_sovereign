"""合并态由本地门控决定是否发言，统御可否决，旧 verdict 只用于诊断。

覆盖影子模式、沙盘、隐私、冷却、原生请求抑制及发言许可的逐轮隔离。
"""

from __future__ import annotations

import json
import time
import types

import pytest

from astrbot_plugin_sovereign.core.arbiter import ArbitrationResult
from astrbot_plugin_sovereign.core.sovereign import runtime as rt

UMO = "助手:GroupMessage:200000002"


class _Context:
    def get_using_provider(self, *_a, **_kw):
        return None


class _Event:
    def __init__(self, text, components=()):
        self._text = text
        self._components = list(components)
        self.unified_msg_origin = UMO
        self._extras: dict = {}
        self._stopped = False
        self.call_llm = False
        self._result = None

    def get_message_str(self):
        return self._text

    def get_messages(self):
        return list(self._components)

    def get_sender_id(self):
        return "user_1"

    def get_sender_name(self):
        return "阿岚"

    def get_self_id(self):
        return "bot_42"

    def set_extra(self, key, value):
        self._extras[key] = value

    def get_extra(self, key, default=None):
        return self._extras.get(key, default)

    def stop_event(self):
        self._stopped = True

    def is_stopped(self):
        return self._stopped

    def should_call_llm(self, value):
        self.call_llm = bool(value)

    def plain_result(self, text):
        return text

    def set_result(self, result):
        self._result = result

    def get_result(self):
        return self._result

    def clear_result(self):
        self._result = None


@pytest.fixture
def build(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "STATE_PATH", tmp_path / "sovereign_state.json")
    monkeypatch.setattr(rt, "ADJ_LOG", tmp_path / "adj.log")

    def _build(**cfg):
        conf = {f"sovereign_{k}": v for k, v in cfg.items()}
        return rt.SovereignCore(_Context(), conf)

    return _build


def _arb(speak=True, reason="arbiter_would_speak"):
    return ArbitrationResult(
        should_speak=speak, willingness_score=0.9, threshold=0.5, reason=reason
    )


def _result():
    return types.SimpleNamespace(metadata={})


def _quiet_planner(core, monkeypatch):
    from astrbot_plugin_sovereign.core.sovereign import logic

    async def brief(*args):
        return "回谁：阿岚\n工具事实：无\n要表达：回应\n语气方向：轻松"

    monkeypatch.setattr(logic, "run", brief)

    async def _no(*_a, **_kw):
        return None

    async def _persona():
        return "你是助手。"

    monkeypatch.setattr(core, "_ask_planner", _no)
    monkeypatch.setattr(core, "_persona_text", _persona)


def test_merge_off_by_default_and_bypassed_when_mode_off(build):
    assert build().merge_enabled() is False, "默认不改写旧链 shadow 语义"
    assert build(chain_merge=True, mode="shadow").merge_enabled() is True
    assert build(chain_merge=False, mode="shadow").merge_enabled() is False
    assert build(chain_merge=False, mode="takeover").merge_enabled() is True, "takeover 恒合并"
    assert build(chain_merge=True, mode="off").merge_enabled() is False


def test_override_shadow_is_silent(build):
    core = build(chain_merge=True, mode="shadow")
    event = _Event("在干嘛")
    event.set_extra("sovereign_verdict", {"speak": True, "reason": "addressed"})
    out = core.merge_override(event, types.SimpleNamespace(), _arb(), None, _result(), shadow=True)
    assert out.should_speak is False
    assert out.reason == "sovereign_shadow_silent"


def test_override_dry_run_is_silent(build):
    core = build(chain_merge=True, mode="takeover", dry_run=True)
    event = _Event("在干嘛")
    event.set_extra("sovereign_verdict", {"speak": True, "reason": "addressed"})
    out = core.merge_override(event, types.SimpleNamespace(), _arb(), None, _result(), shadow=False)
    assert out.should_speak is False
    assert out.reason == "sovereign_dry_run"


def test_override_sovereign_shadow_records_cd_gate_without_send_prep(build):
    """B0：shadow 的静默靠「不准备发送物 + suppress 默认分支」，总闸只记录统御核心判决。"""
    core = build(chain_merge=True, mode="shadow", dry_run=False)
    event = _Event("在干嘛")
    result = _result()
    out = core.merge_override(event, types.SimpleNamespace(), _arb(speak=True), None, result, shadow=False)
    assert out.should_speak is True, "彩排要记录本地门控本来会说什么"
    assert result.metadata["merge_speak"] is True
    assert core.cfg.get("mode") == "shadow"
    # 静默由 on_turn_flushed 的 takeover 门 + suppress 默认分支保证（main，活体验证）


def test_override_privacy_hard_veto(build):
    core = build(chain_merge=True, mode="takeover", dry_run=False)
    event = _Event("在干嘛")
    event.set_extra("sovereign_verdict", {"speak": True, "reason": "addressed"})
    runtime = types.SimpleNamespace(last_media_gate={"privacy_hit": True})
    out = core.merge_override(event, runtime, _arb(), None, _result(), shadow=False)
    assert out.should_speak is False
    assert out.reason == "sovereign_privacy_hit"


def test_override_takeover_follows_cd_gate_and_forces_native(build):
    """B0：本地门控是唯一判决者；统御能量/冷却只做否决输入。"""
    core = build(chain_merge=True, mode="takeover", dry_run=False)
    now = time.time()
    state = core.rt.state(UMO, now)
    state.energy.value = 100.0
    state.energy.last_ts = now
    state.last_spoke_ts = 0.0
    event = _Event("在干嘛")
    result = _result()
    out = core.merge_override(event, types.SimpleNamespace(), _arb(speak=True), None, result, shadow=False)
    assert out.should_speak is True
    assert result.metadata["native_pipeline"] is True
    assert result.metadata["merge_speak"] is True
    # 统御核心否决时，即使统御 verdict 想说也不说
    event.set_extra("sovereign_verdict", {"speak": True, "reason": "addressed"})
    out2 = core.merge_override(event, types.SimpleNamespace(), _arb(speak=False), None, _result(), shadow=False)
    assert out2.should_speak is False


def test_override_sovereign_energy_vetoes_cd_gate(build):
    core = build(chain_merge=True, mode="takeover", dry_run=False)
    now = time.time()
    state = core.rt.state(UMO, now)
    state.energy.value = 5.0
    state.energy.last_ts = now
    event = _Event("在干嘛")
    out = core.merge_override(event, types.SimpleNamespace(), _arb(speak=True), None, _result(), shadow=False)
    assert out.should_speak is False
    assert out.reason.startswith("sovereign_")


def test_merge_apply_prompt_rewrites_only_own_turn(build):
    core = build(chain_merge=True, mode="takeover", dry_run=False)
    req = types.SimpleNamespace(system_prompt="宿主人设", prompt="宿主提示")
    assert core.merge_apply_prompt(_Event("x"), req) is False
    assert req.system_prompt == "宿主人设"

    event = _Event("x")
    event.set_extra("sovereign_merge_turn", True)
    event.set_extra("sovereign_merge_zones", {"system_prompt": "逻辑区", "prompt": "语言区"})
    assert core.merge_apply_prompt(event, req) is True
    assert req.system_prompt == "逻辑区" and req.prompt == "语言区"


@pytest.mark.asyncio
async def test_takeover_adjudicate_only_inputs_prep_at_flush(build, monkeypatch):
    """B0：锚点只留输入；发送物在本地门控放行后（prepare_for_turn）才准备。"""
    core = build(chain_merge=True, mode="takeover", dry_run=False, jev_backend="rules")
    _quiet_planner(core, monkeypatch)
    now = time.time()
    state = core.rt.state(UMO, now)
    state.energy.value = 100.0
    state.energy.last_ts = now
    state.last_spoke_ts = 0.0
    core.rt._rng = lambda: 0.0

    event = _Event("助手你觉得该怎么办", components=[types.SimpleNamespace(qq="bot_42", name="助手")])
    async for _ in core.adjudicate(event):
        pass
    assert event.get_extra("sovereign_verdict")["speak"] is True
    assert event.get_extra("sovereign_exit_request") is None, "锚点不再准备发送物"
    assert event.get_extra("sovereign_merge_turn") is None
    await core.prepare_for_turn(event, UMO, now)
    assert event.get_extra("sovereign_merge_turn") is True
    assert not getattr(event, "_sovereign_owned_request", False)
    assert event.get_extra("sovereign_exit_request")._sovereign_trace == event.get_extra("sovereign_trace")
    assert event.get_extra("sovereign_merge_zones")["language_only"]
    assert "【逻辑区" not in event.get_extra("sovereign_merge_zones")["system_prompt"]
    assert "语气方向：轻松" in event.get_extra("sovereign_merge_zones")["prompt"]
    assert event.get_extra("sovereign_exit_request") is not None
    assert event.get_extra("sovereign_exit_request")._sovereign_exit_request is True


@pytest.mark.asyncio
async def test_merge_boundary_silence_vetoes_before_ledger(build):
    core = build(chain_merge=True, mode="takeover", dry_run=False)
    event = _Event("在干嘛")
    event._sovereign_boundary_silence = True
    async for _ in core.adjudicate(event):
        pass
    assert core._ledger.count(UMO) == 0, "屏蔽轮不该入账也不该裁决"
    assert event.get_extra("sovereign_verdict") is None


@pytest.mark.asyncio
async def test_prompt_snapshot_gate_off_writes_nothing(build, tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "PLUGIN_DIR", tmp_path)
    core = build(chain_merge=True, mode="takeover", dry_run=False)
    _quiet_planner(core, monkeypatch)
    event = _Event("x")
    await core._merge_prepare(event, UMO, time.time(), None, None)
    assert not (tmp_path / "prompt_snapshots").exists()


@pytest.mark.asyncio
async def test_prompt_snapshot_writes_and_prunes(build, tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "PLUGIN_DIR", tmp_path)
    core = build(chain_merge=True, mode="takeover", dry_run=False,
                 prompt_snapshot=True, prompt_snapshot_keep=2)
    _quiet_planner(core, monkeypatch)
    for i in range(3):
        event = _Event("x")
        event.set_extra("sovereign_trace", f"t{i}")
        await core._merge_prepare(event, UMO, time.time(), None, None)
    await core.flush_prompt_snapshots()
    files = sorted(p.name for p in (tmp_path / "prompt_snapshots").glob("*.json"))
    assert files == ["t1.json", "t2.json"], "只保留最近 N 轮"
    row = json.loads((tmp_path / "prompt_snapshots" / "t2.json").read_text(encoding="utf-8"))
    assert row["trace"] == "t2" and row["status"] == "prepared"
    assert "你是助手。" not in json.dumps(row, ensure_ascii=False)
    assert row["persona_chars"] == len("你是助手。")
    assert row["logic"]["chars"] and row["prepared"]["prompt"]["chars"]


@pytest.mark.asyncio
async def test_web_trace_carries_snapshots(build, tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "PLUGIN_DIR", tmp_path)
    monkeypatch.setattr(rt, "ADJ_LOG", tmp_path / "adj.log")
    (tmp_path / "adj.log").write_text(
        "2026-12-01 03:55:14 | mode=takeover | trace=t9 | umo=x | text='q'"
        " | speak=True reason=addressed timing=direct priority=1.00 energy=1.0 p=1.00 roll=0.00\n",
        encoding="utf-8")
    core = build(chain_merge=True, mode="takeover", dry_run=False, prompt_snapshot=True)
    _quiet_planner(core, monkeypatch)
    event = _Event("x")
    event.set_extra("sovereign_trace", "t9")
    await core._merge_prepare(event, UMO, time.time(), None, None)
    payload = await core._web_trace()
    assert payload["data"]["snapshots"]["t9"]["status"] == "prepared"
    core.discard_exit_request(event)
    assert core._snapshot_view()["t9"]["status"] == "cancelled"
    assert "dispatched" not in core._snapshot_view()["t9"]
    await core.flush_prompt_snapshots()


def test_merge_accounting_only_for_own_turn(build, tmp_path):
    core = build(chain_merge=True, mode="takeover", dry_run=False)
    other = _Event("别家的回复")
    other.set_extra("sovereign_exit_umo", UMO)
    other.set_extra("sovereign_said_snapshot", "别家说的")
    core.after_host_send(other, delivered_text="别家说的", session_key=UMO)
    assert core.rt_sent == 0, "别家发的消息不记统御账"

    mine = _Event("x")
    mine.set_extra("sovereign_merge_turn", True)
    mine.set_extra("sovereign_exit_umo", UMO)
    mine.set_extra("sovereign_said_snapshot", "好啊。走。")
    core.after_host_send(mine)
    assert core.rt_sent == 0
    core.after_host_send(mine, delivered_text="好啊。走。", session_key=UMO)
    assert core.rt_sent == 1
    log = (tmp_path / "adj.log").read_text(encoding="utf-8")
    assert "exit=host" in log and "chars=5" in log


@pytest.mark.parametrize("reason", ["shadow", "dry_run", "privacy_hit", "energy", "group_gate"])
def test_prior_approval_cannot_survive_a_veto(build, reason, monkeypatch):
    core = build(chain_merge=True, mode="takeover", dry_run=reason == "dry_run")
    event, result = _Event("在干嘛"), _result()
    event.set_extra("sovereign_verdict", {"speak": True, "reason": "addressed"})
    result.metadata.update(merge_speak=True, native_pipeline=True)
    runtime = types.SimpleNamespace(last_media_gate={"privacy_hit": reason == "privacy_hit"})
    if reason == "energy":
        monkeypatch.setattr(core.rt, "precheck", lambda *a, **kw: types.SimpleNamespace(reason="energy"))
    decision = core.merge_override(
        event, runtime, _arb(speak=reason != "group_gate"), None, result, shadow=reason == "shadow",
    )
    assert not decision.should_speak
    assert result.metadata["merge_speak"] is False
    assert result.metadata["native_pipeline"] is True
