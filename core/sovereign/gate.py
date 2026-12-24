"""统御核心 · 裁决闸。

这一层只回答一个问题：**这一条消息，允不允许我们张嘴。**
「说什么」不归它管——那是 planner 和表达层的事。

三种模式：

    off        完全不出声（默认，等于没装）
    shadow     只裁决、只记账、不拦任何人（观察用）
    takeover   裁决通过才放行，否则 stop_event 封死下游一切发言路径

裁决是三段串联，任何一段拒绝，整轮就不说：

    1. 硬门槛   —— 被点名直通；否则看能量墙
    2. 冷却     —— 距上次开口不足 min_gap 秒，不说
    3. 概率墙   —— 能量归一化后作为插话概率，掷骰子

前两段（连同模式闸）另外暴露成 ``precheck``，不掷骰子、不花钱。调用方可以先用它
挡掉没资格的轮次，再决定要不要去买一份 jev 模型意见；``judge`` 内部也走同一段，
所以两条路径的判决永远一致。

所有阈值走 config，代码里不留魔法数。状态按 umo 隔离，落盘可恢复，
进程重启只丢时间、不丢趋势。

纯标准库，不 import astrbot，可脱离框架单测。
"""

from __future__ import annotations

import json
import os
import random
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

try:  # 作为包内模块导入
    from .prepare_state_upgrade import decode_state
    from .hint_schema import TIMING_CONTINUE, TIMING_DIRECT, TIMING_LIGHT
    from .state_machine import (
        ENERGY_MAX,
        TH_INTERJECT,
        TH_OPEN_TOPIC,
        SovereignState,
    )
except ImportError:  # 直接 python gate.py 跑自测时
    from prepare_state_upgrade import decode_state
    from hint_schema import TIMING_CONTINUE, TIMING_DIRECT, TIMING_LIGHT
    from state_machine import (
        ENERGY_MAX,
        TH_INTERJECT,
        TH_OPEN_TOPIC,
        SovereignState,
    )

# ---------------------------------------------------------------- 模式
MODE_OFF = "off"
MODE_SHADOW = "shadow"
MODE_TAKEOVER = "takeover"
MODES = (MODE_OFF, MODE_SHADOW, MODE_TAKEOVER)

# ---------------------------------------------------------------- 默认阈值
DEFAULTS: dict = {
    # 模式
    "mode": MODE_OFF,
    # 能量墙：低于它连想都别想，高于 TH_INTERJECT 才可能插话
    "energy_floor": 20.0,
    # 冷却：两条发言之间至少隔多少秒
    "min_gap_seconds": 25.0,
    # 被点名后的强制冷却，防止一次 @ 连发好几条
    "addressed_gap_seconds": 6.0,
    # 概率墙：能量在 [TH_INTERJECT, ENERGY_MAX] 上线性映射到的插话概率上界
    "interject_probability_cap": 0.85,
    # 概率墙：能量恰在 TH_INTERJECT 时的插话概率下界
    "interject_probability_floor": 0.05,
    # 落盘
    "persist": True,
    "persist_every": 5,
    "persist_min_interval": 30.0,
}

# ---------------------------------------------------------------- 裁决结果
@dataclass
class Verdict:
    """一次裁决的全部依据，够事后复盘。"""

    speak: bool
    reason: str
    timing: str = TIMING_LIGHT
    priority: float = 0.0
    energy: float = 0.0
    addressed: bool = False
    cooled: bool = False
    probability: float = 0.0
    roll: float = 0.0

    def as_dict(self) -> dict:
        return {
            "speak": self.speak,
            "reason": self.reason,
            "timing": self.timing,
            "priority": round(self.priority, 4),
            "energy": round(self.energy, 3),
            "addressed": self.addressed,
            "cooled": self.cooled,
            "probability": round(self.probability, 4),
            "roll": round(self.roll, 4),
        }

    def one_line(self) -> str:
        return (
            f"speak={self.speak} reason={self.reason} timing={self.timing} "
            f"priority={self.priority:.2f} energy={self.energy:.1f} "
            f"p={self.probability:.2f} roll={self.roll:.2f}"
        )


def _clip01(value: float) -> float:
    return 0.0 if value < 0.0 else (1.0 if value > 1.0 else value)


class SovereignRuntime:
    """按 umo 隔离的会话运行时。

    gate 只碰它，不直接碰 SovereignState，免得调用方各自维护一份状态。
    """

    def __init__(
        self,
        store_path: str | os.PathLike | None = None,
        cfg: dict | None = None,
        rng: Callable[[], float] | None = None,
    ) -> None:
        self.cfg = dict(DEFAULTS)
        if cfg:
            for key, value in cfg.items():
                if key in self.cfg and value is not None:
                    self.cfg[key] = value
        if self.cfg["mode"] not in MODES:
            self.cfg["mode"] = MODE_OFF

        self._states: dict[str, SovereignState] = {}
        self._dirty = 0
        self._last_persist = 0.0
        self._rng = rng or random.random

        self.storage_error: str | None = None
        self.store_path: Path | None = None
        if store_path and self.cfg.get("persist"):
            self.store_path = Path(store_path)
            self._load()

    # ------------------------------------------------------------ 状态存取
    def state(self, umo: str, now: float | None = None) -> SovereignState:
        now = time.time() if now is None else now
        state = self._states.get(umo)
        if state is None:
            state = SovereignState()
            state.tick(now)
            self._states[umo] = state
        return state

    def _mark_dirty(self, now: float) -> None:
        self._dirty += 1
        if not self.store_path:
            return
        every = max(1, int(self.cfg.get("persist_every", 5)))
        gap = float(self.cfg.get("persist_min_interval", 30.0))
        if self._dirty >= every or (now - self._last_persist) >= gap:
            self.save(now)

    # ------------------------------------------------------------ 入口
    def on_message(
        self,
        umo: str,
        now: float,
        *,
        addressed: bool = False,
        continuation: bool = False,
        affection: bool = False,
    ) -> SovereignState:
        state = self.state(umo, now)
        state.on_message(
            now,
            addressed=addressed,
            continuation=continuation,
            affection=affection,
        )
        self._mark_dirty(now)
        return state

    def on_spoke(self, umo: str, now: float, chars: int) -> float:
        state = self.state(umo, now)
        spent = state.on_spoke(now, chars)
        self._mark_dirty(now)
        return spent

    def sessions(self) -> list[str]:
        """当前有状态的会话。tick 需要知道往哪儿看，没有这个只能干等消息。"""
        return list(self._states.keys())

    # ------------------------------------------------------------ 裁决
    def precheck(
        self,
        umo: str,
        now: float,
        *,
        addressed: bool = False,
        wants_new_topic: bool = False,
    ) -> Verdict | None:
        """只跑不花钱的那几堵墙：模式、冷却、能量。拒绝返回判决，放行返回 None。

        概率墙不在这里——它要掷骰子，而且要等外部先验到位才有意义。拆出来是为了让
        调用方先确认「这一轮有没有资格说话」，再决定要不要去买一份模型意见：
        冷却挡掉的轮次不该花一次 LLM 调用。被点名绕过硬门槛，这里同样放行。
        """
        state = self.state(umo, now)
        energy = state.energy.peek(now)
        gap_limit = (
            float(self.cfg["addressed_gap_seconds"])
            if addressed
            else float(self.cfg["min_gap_seconds"])
        )
        idle = now - state.last_spoke_ts if state.last_spoke_ts > 0 else 1e18
        cooled = idle < gap_limit

        if self.cfg["mode"] == MODE_OFF:
            return Verdict(False, "mode_off", TIMING_LIGHT, 0.0, energy, addressed)

        if cooled:
            return Verdict(
                False,
                "cooldown",
                TIMING_DIRECT if addressed else TIMING_LIGHT,
                _clip01(energy / ENERGY_MAX) * 100.0,
                energy,
                addressed,
                cooled=True,
            )

        if addressed:
            return None

        floor = float(self.cfg["energy_floor"])
        if energy < floor:
            return Verdict(
                False, "energy_floor", TIMING_LIGHT, 0.0, energy, addressed=False
            )

        needs = TH_OPEN_TOPIC if wants_new_topic else TH_INTERJECT
        if energy < needs:
            return Verdict(
                False,
                "energy_too_low_for_open_topic" if wants_new_topic else "energy_below_interject",
                TIMING_LIGHT,
                _clip01(energy / ENERGY_MAX) * 100.0,
                energy,
                addressed=False,
            )
        return None

    def judge(
        self,
        umo: str,
        now: float,
        *,
        addressed: bool = False,
        wants_new_topic: bool = False,
        prior: float = 1.0,
    ) -> Verdict:
        """三段串联裁决。被点名绕过硬门槛和概率墙，但绕不过强制冷却。

        ``prior`` 是外部先验，来自 jev 的入场判定（该不该接）。它只缩放概率墙，
        不改硬门槛——「值不值得接」和「有没有劲」是两件事，前者不该把后者推翻。
        """
        refused = self.precheck(
            umo, now, addressed=addressed, wants_new_topic=wants_new_topic
        )
        if refused is not None:
            return refused

        state = self.state(umo, now)
        energy = state.energy.peek(now)

        # 1. 点名直通
        if addressed:
            return Verdict(
                True,
                "addressed",
                TIMING_DIRECT,
                100.0,
                energy,
                True,
                probability=1.0,
                roll=0.0,
            )

        # 2. 概率墙
        span = max(1e-6, ENERGY_MAX - TH_INTERJECT)
        ratio = _clip01((energy - TH_INTERJECT) / span)
        lo = float(self.cfg["interject_probability_floor"])
        hi = float(self.cfg["interject_probability_cap"])
        base = lo + (hi - lo) * ratio
        probability = _clip01(base * max(0.0, float(prior)))
        roll = self._rng()
        speak = roll < probability
        return Verdict(
            speak=speak,
            reason="interject" if speak else "interject_missed",
            timing=TIMING_CONTINUE if wants_new_topic is False and state.spoken_count else TIMING_LIGHT,
            priority=_clip01(energy / ENERGY_MAX) * 100.0,
            energy=energy,
            addressed=False,
            probability=probability,
            roll=roll,
        )

    # ------------------------------------------------------------ 持久化
    def snapshot_all(self) -> dict:
        return {umo: state.snapshot() for umo, state in self._states.items()}

    def save(self, now: float | None = None) -> None:
        if not self.store_path or not self._states or self.storage_error == "read":
            return
        now = time.time() if now is None else now
        tmp = None
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.store_path.parent, delete=False,
            ) as handle:
                tmp = Path(handle.name)
                json.dump(self.snapshot_all(), handle, ensure_ascii=False, allow_nan=False)
            os.replace(tmp, self.store_path)
            tmp = None
            self.storage_error = None
            self._dirty = 0
            self._last_persist = now
        except (OSError, ValueError):
            self.storage_error = "write"
        finally:
            if tmp is not None:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass

    def _load(self) -> None:
        if not self.store_path:
            return
        try:
            if self.store_path.is_symlink():
                raise ValueError("state path is a symlink")
            payload = decode_state(self.store_path.read_bytes())
            now = time.time()
            restored = {umo: SovereignState.restore(raw, now=now) for umo, raw in payload.items()}
        except FileNotFoundError:
            return
        except (OSError, ValueError, OverflowError, RecursionError):
            # Leave unreadable originals intact until they are repaired and reloaded.
            self.storage_error = "read"
            return
        self.storage_error = None
        self._states.update(restored)
