"""行为修正：K5 foreign 硬否决、K4 能量重标定。

K5：两人一对一聊得正好时插一句就是打扰。旧行为只把 jev 权重压到 0.2，
可概率墙是乘法——能量顶满时 0.85 × 0.2 还剩 0.17，六七条里照样插一条。
现在直接否决，且 tick 主动起话头也一并否决。

K4：能量原来线性累加，热闹群里 +40/分钟 对 -1/分钟 衰减，常驻 100。
概率墙的 ratio 恒等于 1，「刚说完」和「歇了半天」算出来一模一样。
改成按剩余空间缩放后，发言扣的坑要几条消息才填得回来。
"""

from __future__ import annotations

import time
import types

import pytest

from astrbot_plugin_sovereign.core.sovereign import runtime as rt
from astrbot_plugin_sovereign.core.sovereign import state_machine as sm

UMO = "助手:GroupMessage:200000002"


class _Context:
    def get_using_provider(self, *_args, **_kwargs):
        return None


class _Event:
    def __init__(self, text, components=()):
        self._text = text
        self._components = list(components)
        self.unified_msg_origin = UMO
        self._extras: dict = {}
        self._stopped = False
        self.call_llm = False

    def should_call_llm(self, value):
        self.call_llm = bool(value)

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

    def plain_result(self, text):
        return text


@pytest.fixture
def build(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "STATE_PATH", tmp_path / "sovereign_state.json")
    monkeypatch.setattr(rt, "ADJ_LOG", tmp_path / "adj.log")

    def _build(**cfg):
        conf = {f"sovereign_{k}": v for k, v in cfg.items()}
        return rt.SovereignCore(_Context(), conf)

    return _build


def _duel(core):
    """造一条两人转：阿岚和小夏交替三轮，我一句没说过。"""
    now = time.time()
    for i, name in enumerate(("阿岚", "小夏", "阿岚", "小夏")):
        core._ledger.add(
            UMO, text=f"第{i}句", sender_id=("user_1", "user_2")[i % 2], sender_name=name, ts=now - 40 + i
        )


def _at_me():
    obj = type("At", (), {})()
    obj.qq = "bot_42"
    obj.name = "助手"
    return obj


async def _run(core, event):
    async for _ in core.adjudicate(event):
        pass


def _spy_exit(core, monkeypatch):
    """B0：判决权威在本地门控；单测里统御 verdict 是输入。记录放行轮的 intent。"""
    seen: list = []
    orig = core.adjudicate

    async def _wrap(event):
        async for item in orig(event):
            yield item
        verdict = event.get_extra("sovereign_verdict") or {}
        if verdict.get("speak"):
            seen.append(event.get_extra("sovereign_intent"))

    monkeypatch.setattr(core, "adjudicate", _wrap)
    return seen


def _full_energy(core):
    """adjudicate 用真实时钟，时间戳必须跟着它，否则衰减一秒就把能量清底。"""
    now = time.time()
    state = core.rt.state(UMO, now)
    state.energy.value = sm.ENERGY_MAX
    state.energy.last_ts = now
    state.last_spoke_ts = 0.0


# ---------------------------------------------------------------- K5
@pytest.mark.asyncio
async def test_foreign_thread_blocks_speaking(build, monkeypatch):
    core = build(mode="takeover", dry_run=False)
    _duel(core)
    _full_energy(core)
    monkeypatch.setattr(core.rt, "_rng", lambda: 0.0)
    delivered = _spy_exit(core, monkeypatch)
    event = _Event("那这件事到底该怎么办才好")
    await _run(core, event)
    assert delivered == [], "两人转私聊线还是插进去了"
    assert event.get_extra("sovereign_merge_turn") is None, "否决轮不该进合并发送"
    assert event.get_extra("sovereign_verdict") is None, "硬否决在裁决前早退"
    assert not event.is_stopped(), "否决轮别家生命周期要活着"


@pytest.mark.asyncio
async def test_without_veto_the_old_leak_returns(build, monkeypatch):
    """对照：关掉硬否决，同样条件下旧行为确实会插话——证明否决真在起作用。"""
    core = build(mode="takeover", dry_run=False, foreign_hard_veto=False)
    _duel(core)
    _full_energy(core)
    monkeypatch.setattr(core.rt, "_rng", lambda: 0.0)
    delivered = _spy_exit(core, monkeypatch)
    await _run(core, _Event("那这件事到底该怎么办才好"))
    assert len(delivered) == 1, "对照组没说话，说明上面那条测试是空跑"


@pytest.mark.asyncio
async def test_addressed_overrides_veto(build, monkeypatch):
    core = build(mode="takeover", dry_run=False)
    _duel(core)
    _full_energy(core)
    delivered = _spy_exit(core, monkeypatch)
    await _run(core, _Event("助手你觉得该怎么办", components=[_at_me()]))
    assert len(delivered) == 1, "人家主动点名把你拉进来，不该被否决"


def test_veto_helper_semantics(build):
    core = build()
    route = core.lib["route"]
    foreign = route.Thread(kind=route.THREAD_FOREIGN)
    open_thread = route.Thread(kind=route.THREAD_OPEN)
    assert core._foreign_veto(foreign, addressed=False) is True
    assert core._foreign_veto(foreign, addressed=True) is False
    assert core._foreign_veto(open_thread, addressed=False) is False
    assert core._foreign_veto(None, addressed=False) is False
    core.cfg["foreign_hard_veto"] = False
    assert core._foreign_veto(foreign, addressed=False) is False


@pytest.mark.asyncio
async def test_open_thread_still_speaks(build, monkeypatch):
    """否决只针对两人转，别把正常群聊也一起掐死。"""
    core = build(mode="takeover", dry_run=False)
    now = time.time()
    for i, name in enumerate(("阿岚", "小夏", "长舌", "阿岚")):
        core._ledger.add(UMO, text=f"第{i}句", sender_name=name, ts=now - 40 + i)
    _full_energy(core)
    monkeypatch.setattr(core.rt, "_rng", lambda: 0.0)
    delivered = _spy_exit(core, monkeypatch)
    await _run(core, _Event("那这件事到底该怎么办才好"))
    assert len(delivered) == 1


# ---------------------------------------------------------------- K4
def test_busy_group_does_not_pin_energy():
    state = sm.SovereignState()
    state.energy.value = sm.ENERGY_INIT
    state.energy.last_ts = 1000.0
    for i in range(50):
        state.on_message(1000.0 + i * 6.0)
    assert state.energy.value < sm.ENERGY_MAX, state.energy.value


def test_gain_scales_with_remaining_room():
    machine = sm.EnergyMachine(value=50.0, last_ts=1000.0)
    machine.gain(1000.0, 20.0)
    assert abs(machine.value - 60.0) < 1e-9, machine.value
    high = sm.EnergyMachine(value=90.0, last_ts=1000.0)
    high.gain(1000.0, 20.0)
    assert abs(high.value - 92.0) < 1e-9, high.value


def test_speaking_leaves_a_dent_that_survives_ten_messages():
    state = sm.SovereignState()
    state.energy.value = sm.ENERGY_INIT
    state.energy.last_ts = 1000.0
    for i in range(50):
        state.on_message(1000.0 + i * 6.0)
    before = state.energy.peek(1300.0)
    state.on_spoke(1300.0, 200)
    assert before - state.energy.peek(1300.0) > 20.0
    for i in range(10):
        state.on_message(1300.0 + i * 6.0)
    assert state.energy.peek(1360.0) < before, "十条消息就填平了，等于没扣"


def test_full_energy_gains_nothing():
    machine = sm.EnergyMachine(value=sm.ENERGY_MAX, last_ts=1000.0)
    machine.gain(1000.0, 50.0)
    assert machine.value == sm.ENERGY_MAX


def test_negative_amount_is_not_scaled():
    """饱和只作用于正向增益；扣减必须足额，否则发言成本会被悄悄打折。"""
    machine = sm.EnergyMachine(value=90.0, last_ts=1000.0)
    machine.gain(1000.0, -10.0)
    assert abs(machine.value - 80.0) < 1e-9, machine.value


def test_energy_still_clamped_at_zero():
    machine = sm.EnergyMachine(value=5.0, last_ts=1000.0)
    machine.spend(1000.0, 500)
    assert machine.value == sm.ENERGY_MIN


# ---------------------------------------------------------------- K7 模式两份 cfg
@pytest.mark.asyncio
async def test_mode_command_syncs_both_cfgs(build):
    """命令切模式必须同时写 self.cfg 与 rt.cfg。

    adjudicate 读 rt.cfg，inject_finish 的「接管态才真裁」和
    _desired_plugin_set 读 self.cfg。只写一份就会真接管发言、注入闸却只看不裁。
    """
    core = build(mode="shadow", dry_run=False, plugin_set_enabled=True,
                 inject_guard_enabled=True)
    core.expression_host = types.SimpleNamespace(is_group_takeover_enabled=lambda _: True)
    admin = _Event("/统御模式 takeover")
    admin.is_admin = lambda: True
    await _run(core, admin)
    assert core.rt.cfg["mode"] == "takeover"
    assert core.cfg["mode"] == "takeover", "注入闸的真裁条件读的是这一份"
    assert core._desired_plugin_set() is not None, "接管态该收窄 plugin_set"


@pytest.mark.asyncio
async def test_mode_command_back_to_off_syncs_both(build):
    core = build(mode="takeover", dry_run=False, plugin_set_enabled=True)
    core.expression_host = types.SimpleNamespace(is_group_takeover_enabled=lambda _: True)
    admin = _Event("/统御模式 off")
    admin.is_admin = lambda: True
    await _run(core, admin)
    assert core.rt.cfg["mode"] == "off"
    assert core.cfg["mode"] == "off"
    assert core._desired_plugin_set() is None

@pytest.mark.asyncio
async def test_foreign_veto_survives_flush_but_not_another_trace(build, monkeypatch):
    from types import SimpleNamespace
    from .test_sovereign_chain_merge import _arb, _result
    core = build(mode="takeover", dry_run=False)
    _duel(core)
    _full_energy(core)
    event = _Event("那这件事到底该怎么办才好")
    await _run(core, event)
    result = _result()
    outcome = core.merge_override(event, SimpleNamespace(), _arb(speak=True), None, result, shadow=False)
    assert not outcome.should_speak and outcome.reason == "sovereign_foreign_veto"
    assert result.metadata["merge_speak"] is False
    event.set_extra("sovereign_trace", "another")
    assert core.merge_override(event, SimpleNamespace(), _arb(speak=True), None, result, shadow=False).should_speak
    assert not core.lib["route"].classify(core._ledger.lines(UMO), text="大家怎么看？").foreign
