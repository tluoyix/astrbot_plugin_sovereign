"""统御核心 · 状态机。

三个正交时间尺度：

    秒级    energy     —— 说话冲动（决定频率：插不插话）
    小时级  affect     —— 当轮情绪三轴（决定色彩：软还是硬、稳还是燥、聚还是散）
    外部    baseline   —— 只在当前回复中读取，旧存档中的底色不再恢复

设计约束：

* 所有衰减按时间戳计算，不依赖 tick 频率；进程重启不丢时间。
* 对表达层只输出自然语言标签，数值不出这个模块（模型看到数字会说出来）。
* 纯标准库，无 IO，可单测。
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

# ---------------------------------------------------------------- energy 常量
ENERGY_MIN = 0.0
ENERGY_MAX = 100.0
ENERGY_INIT = 60.0
ENERGY_RESTORE_FLOOR = 0.8   # 长时间停机后恢复的下限比例

# 涨落
EV_MESSAGE = 4.0          # 群里有人说话
EV_ADDRESSED = 15.0       # 被点名 / @ / 被引用
EV_CONTINUATION = 8.0     # 别人接了自己的话
EV_AFFECTION = 6.0        # 被夸、被哄

# 消耗
COST_BASE = 6.0           # 每次发言的基础消耗。给 12 时说一句就掉回插话线下，等于每说一句哑一轮
COST_PER_CHAR = 0.15      # 每字符追加消耗

# 衰减与阈值
DECAY_PER_MINUTE = 1.0    # 无人说话时每分钟恢复掉的冲动
TH_INTERJECT = 30.0       # 高于此值才准插话。给 45 时低流量群长期落在 energy_floor~45 的硬静默区
TH_OPEN_TOPIC = 75.0      # 高于此值才准主动开新话题

# ---------------------------------------------------------------- affect 常量
AXES = ("warmth", "volatility", "focus")
AXIS_BASE = {"warmth": 0.0, "volatility": 0.2, "focus": 0.5}
AXIS_MIN = {"warmth": -1.0, "volatility": 0.0, "focus": 0.0}
AXIS_MAX = {"warmth": 1.0, "volatility": 1.0, "focus": 1.0}
AXIS_HOURLY_PULL = 0.35   # 每小时向基线靠拢的比例


def _clamp(value: float, low: float, high: float) -> float:
    if value < low:
        return low
    if value > high:
        return high
    return value


@dataclass
class EnergyMachine:
    """说话冲动。按时间戳衰减，重启不丢时间。"""

    value: float = ENERGY_INIT
    last_ts: float = field(default_factory=time.time)

    def _settle(self, now: float) -> None:
        """把從 last_ts 到 now 的空闲衰减结算掉。"""
        if now <= self.last_ts:
            self.last_ts = max(self.last_ts, now)
            return
        idle_minutes = (now - self.last_ts) / 60.0
        self.value = _clamp(
            self.value - idle_minutes * DECAY_PER_MINUTE, ENERGY_MIN, ENERGY_MAX
        )
        self.last_ts = now

    def peek(self, now: float | None = None) -> float:
        """只看不结算，避免查询扰动状态。"""
        now = time.time() if now is None else now
        if now <= self.last_ts:
            return self.value
        idle_minutes = (now - self.last_ts) / 60.0
        return _clamp(self.value - idle_minutes * DECAY_PER_MINUTE, ENERGY_MIN, ENERGY_MAX)

    def gain(self, now: float, amount: float) -> None:
        """饱和增益：越接近满值，同一条消息带来的冲动越小（K4）。

        原来是线性累加。热闹群里 10 条/分钟就是 +40 对 -1 衰减，能量常驻 100，
        概率墙的 ratio 恒等于 1、base 恒等于 cap——「有没有劲」这一维彻底失去
        分辨力，刚说完和歇了半天算出来一模一样。改成按剩余空间缩放后，
        发言扣掉的坑要几条消息才填得回来，能量才重新携带信息。
        """
        self._settle(now)
        if amount > 0:
            amount *= max(0.0, 1.0 - self.value / ENERGY_MAX)
        self.value = _clamp(self.value + amount, ENERGY_MIN, ENERGY_MAX)

    def spend(self, now: float, chars: int) -> float:
        """发言扣能，返回本次实际扣掉的量。"""
        self._settle(now)
        cost = COST_BASE + max(0, int(chars)) * COST_PER_CHAR
        before = self.value
        self.value = _clamp(self.value - cost, ENERGY_MIN, ENERGY_MAX)
        return before - self.value

    def can_interject(self, now: float | None = None) -> bool:
        return self.peek(now) >= TH_INTERJECT

    def can_open_topic(self, now: float | None = None) -> bool:
        return self.peek(now) >= TH_OPEN_TOPIC


@dataclass
class AffectAxes:
    """当轮情绪三轴。每小时向基线指数逼近。"""

    warmth: float = AXIS_BASE["warmth"]
    volatility: float = AXIS_BASE["volatility"]
    focus: float = AXIS_BASE["focus"]
    last_ts: float = field(default_factory=time.time)

    def _settle(self, now: float) -> None:
        if now <= self.last_ts:
            self.last_ts = max(self.last_ts, now)
            return
        hours = (now - self.last_ts) / 3600.0
        if hours > 0:
            keep = math.pow(1.0 - AXIS_HOURLY_PULL, hours)
            for axis in AXES:
                base = AXIS_BASE[axis]
                current = getattr(self, axis)
                setattr(self, axis, base + (current - base) * keep)
        self.last_ts = now

    def bump(self, now: float, **deltas: float) -> None:
        self._settle(now)
        for axis, delta in deltas.items():
            if axis not in AXES:
                raise KeyError(f"unknown affect axis: {axis}")
            current = getattr(self, axis) + float(delta)
            setattr(self, axis, _clamp(current, AXIS_MIN[axis], AXIS_MAX[axis]))

    def labels(self, now: float | None = None) -> list[str]:
        """给表达层的倾向句。只出自然语言，不出数值。"""
        now = time.time() if now is None else now
        hours = max(0.0, (now - self.last_ts) / 3600.0)
        keep = math.pow(1.0 - AXIS_HOURLY_PULL, hours)
        warmth = AXIS_BASE["warmth"] + (self.warmth - AXIS_BASE["warmth"]) * keep
        volatility = AXIS_BASE["volatility"] + (self.volatility - AXIS_BASE["volatility"]) * keep
        focus = AXIS_BASE["focus"] + (self.focus - AXIS_BASE["focus"]) * keep

        out: list[str] = []
        if warmth >= 0.3:
            out.append("这会儿想温和一点，可以多说半句软的")
        elif warmth <= -0.3:
            out.append("这会儿带着点凉，话收着说，别热络")
        if volatility >= 0.6:
            out.append("有点燥，句子短，别绕")
        if focus <= 0.3:
            out.append("有点散，别硬撑长篇，说一句是一句")
        elif focus >= 0.8:
            out.append("注意力在这件事上，可以顺着往深处说")
        return out


@dataclass
class BaselineCache:
    """保留旧面板的字段接口。外置快照不进入会话缓存。"""

    label: str = ""
    axes: dict = field(default_factory=dict)
    fetched_ts: float = 0.0
    ttl_seconds: float = 6 * 3600.0

    def usable(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        if not self.label:
            return False
        return (now - self.fetched_ts) <= self.ttl_seconds

    def set(self, label: str, axes: dict | None, now: float) -> None:
        self.label = str(label or "")
        self.axes = dict(axes or {})
        self.fetched_ts = now

    def label_or_empty(self, now: float | None = None) -> str:
        return self.label if self.usable(now) else ""


@dataclass
class SovereignState:
    """一个会话的完整状态。"""

    energy: EnergyMachine = field(default_factory=EnergyMachine)
    affect: AffectAxes = field(default_factory=AffectAxes)
    baseline: BaselineCache = field(default_factory=BaselineCache)
    # 记账，用于观测与回放
    last_spoke_ts: float = 0.0
    spoken_count: int = 0
    tick_ts: float = field(default_factory=time.time)

    # ------------------------------------------------------------ 事件入口
    def on_message(
        self,
        now: float,
        *,
        addressed: bool = False,
        continuation: bool = False,
        affection: bool = False,
    ) -> None:
        amount = EV_MESSAGE
        if addressed:
            amount += EV_ADDRESSED
        if continuation:
            amount += EV_CONTINUATION
        if affection:
            amount += EV_AFFECTION
            self.affect.bump(now, warmth=0.15)
        self.energy.gain(now, amount)

    def on_spoke(self, now: float, chars: int) -> float:
        spent = self.energy.spend(now, chars)
        self.last_spoke_ts = now
        self.spoken_count += 1
        return spent

    def on_rebuff(self, now: float) -> None:
        self.affect.bump(now, warmth=-0.2, volatility=0.15)

    def on_topic_switch(self, now: float) -> None:
        self.affect.bump(now, focus=-0.1)

    def on_long_read(self, now: float) -> None:
        self.affect.bump(now, focus=0.15)

    def tick(self, now: float | None = None) -> None:
        """推进所有时间尺度。空闲时也要调，让状态自己走。"""
        now = time.time() if now is None else now
        self.energy._settle(now)
        self.affect._settle(now)
        self.tick_ts = now

    # ------------------------------------------------------------ 对外读
    def might_speak(self, now: float | None = None) -> bool:
        return self.energy.can_interject(now)

    def hint_lines(self, now: float | None = None) -> list[str]:
        """表达层能看到的全部状态文本。数值一个都不出现。"""
        now = time.time() if now is None else now
        lines: list[str] = []
        energy = self.energy.peek(now)
        if energy < TH_INTERJECT * 0.4:
            lines.append("这会儿不太想开口，除非有人直接找你")
        elif energy < TH_INTERJECT:
            lines.append("兴致一般，别人说得热闹你听着就好")
        elif energy < TH_OPEN_TOPIC:
            # 45~75 这段原来是个空洞，三档都不命中，一句话都不出。
            # 可这恰恰是最该说话的区间——接得住话，只是还不到自己挑事。
            lines.append("有点兴致，接得上话")
        else:
            lines.append("这会儿兴致高，可以自己挑起话题")
        lines.extend(self.affect.labels(now))
        return lines

    # ------------------------------------------------------------ 持久化
    def snapshot(self) -> dict:
        return {
            "energy": self.energy.value,
            "energy_ts": self.energy.last_ts,
            "affect": {axis: getattr(self.affect, axis) for axis in AXES},
            "affect_ts": self.affect.last_ts,
            "baseline": {},  # 兼容旧格式，不持久化外部情绪
            "last_spoke_ts": self.last_spoke_ts,
            "spoken_count": self.spoken_count,
            "tick_ts": self.tick_ts,
        }

    @classmethod
    def restore(cls, payload: dict, now: float | None = None) -> "SovereignState":
        """按写入时刻恢复，并结算停机期间应当发生的衰减。"""
        now = time.time() if now is None else now
        if not isinstance(payload, dict):
            return cls()
        state = cls()
        try:
            state.energy.value = _clamp(
                float(payload.get("energy", ENERGY_INIT)), ENERGY_MIN, ENERGY_MAX
            )
            state.energy.last_ts = float(payload.get("energy_ts", now))

            affect = payload.get("affect") or {}
            for axis in AXES:
                raw = affect.get(axis, AXIS_BASE[axis])
                setattr(
                    state.affect, axis, _clamp(float(raw), AXIS_MIN[axis], AXIS_MAX[axis])
                )
            state.affect.last_ts = float(payload.get("affect_ts", now))

            # 旧快照缺少来源、人格和心跳，不能跨重载作为当前状态。
            state.last_spoke_ts = float(payload.get("last_spoke_ts", 0.0) or 0.0)
            state.spoken_count = int(payload.get("spoken_count", 0) or 0)
            state.tick_ts = float(payload.get("tick_ts", now))
        except (TypeError, ValueError):
            return cls()
        state.tick(now)
        # 停机久了会一路衰减到 0，等于「睡了八小时起来一句都不想说」，不合直觉。
        # 给一条地板线，至少回到能接话的水平。
        if state.energy.value < ENERGY_INIT * ENERGY_RESTORE_FLOOR:
            state.energy.value = ENERGY_INIT * ENERGY_RESTORE_FLOOR
            state.energy.last_ts = now
        return state


# ---------------------------------------------------------------- 自测
if __name__ == "__main__":
    t0 = 1_800_000_000.0

    s = SovereignState()
    s.energy.last_ts = t0
    s.affect.last_ts = t0
    assert abs(s.energy.peek(t0) - ENERGY_INIT) < 1e-9, s.energy.peek(t0)
    assert s.might_speak(t0) is True
    assert s.energy.can_open_topic(t0) is (ENERGY_INIT >= TH_OPEN_TOPIC)

    # 空闲 10 分钟按每分钟 DECAY_PER_MINUTE 掉
    e10 = s.energy.peek(t0 + 600)
    assert abs(e10 - (ENERGY_INIT - 10 * DECAY_PER_MINUTE)) < 1e-9, e10

    # 插话线：低一分不说，高一分说
    s.energy.value = TH_INTERJECT - 1.0
    assert s.energy.can_interject(t0) is False
    s.energy.value = TH_INTERJECT + 1.0
    assert s.energy.can_interject(t0) is True

    # 被点名：EV_MESSAGE + EV_ADDRESSED，按剩余空间缩放（K4 饱和增益）
    s.energy.value = TH_INTERJECT - 1.0
    s.energy.last_ts = t0
    s.on_message(t0, addressed=True)
    room = 1.0 - (TH_INTERJECT - 1.0) / ENERGY_MAX
    expect = TH_INTERJECT - 1.0 + (EV_MESSAGE + EV_ADDRESSED) * room
    assert abs(s.energy.value - expect) < 1e-9, s.energy.value
    assert s.energy.can_interject(t0) is True

    # 发言：COST_BASE + 字数 × COST_PER_CHAR
    s.energy.value = 95.0
    s.energy.last_ts = t0
    spent = s.on_spoke(t0, 30)
    assert abs(spent - (COST_BASE + 30 * COST_PER_CHAR)) < 1e-9, spent
    assert abs(s.energy.value - (95.0 - spent)) < 1e-9, s.energy.value

    # TH_INTERJECT~TH_OPEN_TOPIC 这段必须出话，不能是空洞
    for e in (TH_INTERJECT + 1, (TH_INTERJECT + TH_OPEN_TOPIC) / 2, TH_OPEN_TOPIC - 1):
        s.energy.value = e
        s.energy.last_ts = t0
        got = s.hint_lines(t0)
        assert any("接得上话" in x for x in got), (e, got)

    # 情绪轴：连续被怼 → warmth 掉到 -0.3 线以下、volatility 涨；标签出现
    s.on_rebuff(t0 + 600)
    s.on_rebuff(t0 + 600)
    assert s.affect.warmth < -0.3, s.affect.warmth
    assert s.affect.volatility > 0.2
    labels = s.affect.labels(t0 + 600)
    assert any("凉" in line for line in labels), labels

    # 两小时后应回落到基线附近（tick 负责结算衰减）
    far = t0 + 600 + 2 * 3600
    s.tick(far)
    assert abs(s.affect.warmth - AXIS_BASE["warmth"]) < 0.2, s.affect.warmth

    # 强度和下限
    s.energy.value = 99.0
    s.on_message(t0 + 600, addressed=True, continuation=True, affection=True)
    assert s.energy.value <= ENERGY_MAX

    s.energy.value = 5.0
    s.on_spoke(t0 + 600, 500)
    assert s.energy.value == ENERGY_MIN, s.energy.value

    # 快照 / 恢复：停机 30 分钟应结算衰减
    snap = s.snapshot()
    snap["energy"] = 80.0
    snap["energy_ts"] = t0
    restored = SovereignState.restore(snap, now=t0 + 1800)
    assert restored.energy.value <= 80.0 and restored.energy.value >= 50.0, restored.energy.value

    # 停机很久：能量不该归零，要回到地板线
    old_snap = {"energy": 3.0, "energy_ts": t0}
    revived = SovereignState.restore(old_snap, now=t0 + 8 * 3600)
    assert revived.energy.value >= ENERGY_INIT * ENERGY_RESTORE_FLOOR, revived.energy.value
    assert revived.energy.can_interject(t0 + 8 * 3600) is True

    # 坏快照必须回落到默认，不抛
    assert SovereignState.restore({"energy": "abc"}).energy.value == ENERGY_INIT
    assert SovereignState.restore(None).energy.value == ENERGY_INIT

    # 底色过期
    s.baseline.set("晴朗·元气", {"joy": 70}, t0)
    assert s.baseline.label_or_empty(t0 + 60) == "晴朗·元气"
    assert s.baseline.label_or_empty(t0 + 7 * 3600) == ""

    # K4：热闹群不该把能量顶死在 100。10 条/分钟连喂 5 分钟（50 条）
    busy = SovereignState()
    busy.energy.value = ENERGY_INIT
    busy.energy.last_ts = t0
    for i in range(50):
        busy.on_message(t0 + i * 6.0)
    assert busy.energy.value < ENERGY_MAX, busy.energy.value
    # 刚说完和没说过必须分得开——线性累加时这两者都被立刻填平回 100
    before = busy.energy.peek(t0 + 300)
    busy.on_spoke(t0 + 300, 200)
    after = busy.energy.peek(t0 + 300)
    assert before - after > 20.0, (before, after)
    for i in range(10):
        busy.on_message(t0 + 300 + i * 6.0)
    assert busy.energy.peek(t0 + 360) < before, "十条消息就把坑填平了，等于没扣"

    print("state_machine: all assertions passed")
