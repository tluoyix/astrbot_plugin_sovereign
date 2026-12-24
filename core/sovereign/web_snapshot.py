"""统御核心 · 可视化快照。

仪表盘要的东西全在这里现算，前端只负责画。这么切有三个好处：

* 页面不可用时，数据照样能被 ``/统御状态`` 和日账复用；
* 纯函数、输入输出都是基础类型，能单测，不依赖 astrbot；
* 以后搬进统御核心，换个调用方就行，逻辑一行不用改。

快照只管「现在是什么样」，不管「怎么变成这样」。历史留给 ``adj.log``，
趋势留给日账，别把三件事塞进一个接口。
"""

from __future__ import annotations

import re
import time

MAX_SESSIONS = 12
MAX_SAID = 12


def _kw(umo: str) -> str:
    """会话的短名。完整 umo 太长，列表里放不下。"""
    parts = str(umo or "").split(":")
    if len(parts) >= 3:
        return f"{parts[-1]}@{parts[1]}"[:28]
    return str(umo or "?")[:28]


def build_snapshot(
    runtime,
    ledger,
    *,
    config: dict | None = None,
    counters: dict | None = None,
    now: float | None = None,
) -> dict:
    """把运行时拍成一张图。runtime / ledger 只读，不改任何状态。"""
    now = time.time() if now is None else float(now)
    config = config or {}
    counters = counters or {}

    sessions = []
    gap = float(config.get("min_gap_seconds") or 0.0)
    th = float(config.get("th_interject") or 45.0)
    emax = float(config.get("energy_max") or 100.0)
    lo = float(config.get("interject_probability_floor", 0.05))
    hi = float(config.get("interject_probability_cap", 0.85))
    efloor = float(config.get("energy_floor", 20.0))
    for umo in list(getattr(runtime, "sessions", lambda: [])())[:MAX_SESSIONS]:
        state = runtime.state(umo, now) if hasattr(runtime, "state") else None
        if state is None:
            continue
        energy = state.energy.peek(now)
        last_at = ledger.last_at(umo) if ledger is not None else 0.0
        spoke_ago = (now - float(state.last_spoke_ts)) if state.last_spoke_ts else None
        # 冷却倒计时与「下一轮基础插话概率」：概率墙公式的同款算术，
        # 不含问卷权重（那要等本轮 jev 判完才知道），面板要标明是基础值。
        if energy < efloor or energy < th:
            base = 0.0
        else:
            ratio = min(1.0, max(0.0, (energy - th) / max(1e-6, emax - th)))
            base = lo + (hi - lo) * ratio
        sessions.append(
            {
                "umo": umo,
                "short": _kw(umo),
                "energy": round(energy, 1),
                "energy_raw": round(float(state.energy.value), 1),
                "affect": {
                    "warmth": round(float(state.affect.warmth), 3),
                    "volatility": round(float(state.affect.volatility), 3),
                    "focus": round(float(state.affect.focus), 3),
                },
                "baseline": state.baseline.label_or_empty(now),
                "spoken": int(state.spoken_count),
                "last_spoke_ago": (
                    round(now - float(state.last_spoke_ts), 1)
                    if state.last_spoke_ts
                    else -1.0
                ),
                "cooldown_left": round(max(0.0, gap - spoke_ago), 1)
                if spoke_ago is not None
                else 0.0,
                "interject_base": round(base * 100.0, 1),
                "lines": int(ledger.count(umo)) if ledger is not None else 0,
                "last_msg_ago": round(now - last_at, 1) if last_at else -1.0,
            }
        )
    sessions.sort(key=lambda item: item["energy"], reverse=True)

    return {
        "now": round(now, 3),
        "mode": str(config.get("mode") or "off"),
        "dry_run": bool(config.get("dry_run")),
        "tick": {
            "enabled": bool(config.get("tick_enabled")),
            "interval": float(config.get("tick_interval") or 0.0),
            "idle": float(config.get("tick_idle_seconds") or 0.0),
            "alive": float(config.get("tick_alive_seconds") or 0.0),
        },
        "persona": str(config.get("persona_id") or ""),
        "sessions": sessions,
        "totals": {
            "seen": int(counters.get("seen") or 0),
            "said": int(counters.get("said") or 0),
            "planned": int(counters.get("planned") or 0),
            "degraded": int(counters.get("degraded") or 0),
            "sent": int(counters.get("sent") or 0),
            "jev_model": int(counters.get("jev_model") or 0),
            "jev_fallback": int(counters.get("jev_fallback") or 0),
        },
    }


_TS = re.compile(r"^(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}:\d{2})")
_TRACE = re.compile(r"trace=(\d+)")
_TEXT = re.compile(r"text='(.*?)'")
_SAY = re.compile(r"would_say=(.*)$")
_REASON = re.compile(r"reason=(\w+)")


def parse_rehearsal(raw_text: str, day: str, limit: int = MAX_SAID) -> dict:
    """从账本里抠出当天的彩排：它本来会在什么消息下、说什么话。"""
    rows = []
    triggers: dict = {}
    reasons: dict = {}

    for line in str(raw_text or "").splitlines():
        hit_ts = _TS.match(line)
        if not hit_ts or hit_ts.group(1) != day:
            continue
        trace = _TRACE.search(line)
        key = trace.group(1) if trace else ""
        text = _TEXT.search(line)
        if key and text:
            triggers[key] = text.group(1)
        reason = _REASON.search(line)
        if reason and "verdict" in line or (reason and "speak=" in line):
            reasons[reason.group(1)] = reasons.get(reason.group(1), 0) + 1
        said = _SAY.search(line)
        if said:
            rows.append(
                {
                    "ts": hit_ts.group(2),
                    "trace": key,
                    "trigger": triggers.get(key, ""),
                    "say": said.group(1).replace(" ⏎ ", " / ").strip(),
                }
            )

    return {
        "day": day,
        "count": len(rows),
        "items": rows[-max(1, int(limit)) :][::-1],
        "reasons": dict(sorted(reasons.items(), key=lambda kv: kv[1], reverse=True)),
    }


# ---------------------------------------------------------------- 逻辑链
# 账本里一轮会散成多行（裁决 / planner / zones / 注入 / 工具面 / 出口），
# 靠 trace 串起来。这里只读摘要，不读两区全文——全文没落账（见施工图 S3 限制）。
_MODE = re.compile(r"mode=(\w+)")
_UMO = re.compile(r"umo=([^ |]+)")
_THREAD = re.compile(r"thread=([^|]+)")
_JEVSEG = re.compile(r"jev=([^|]+)")
_MODELSEG = re.compile(r"model=([^|]+)")
_WALL = re.compile(
    r"speak=(True|False) reason=(\w+) timing=(\w+) priority=([\d.]+) "
    r"energy=([\d.]+) p=([\d.]+) roll=([\d.]+)"
)
_VERDICT = re.compile(r"verdict=(\w+)")
_PLANNER = re.compile(r"planner=(\w+) timing=(\w+) target='([^']*)'")
_HINT = re.compile(r"hint=(.*)$")
_ZONES = re.compile(r"zones logic=(\d+) lang=(\d+) \| leaks=(.*)$")
_INJECT = re.compile(
    r"inject=(\w+) \| kept=(\d+) \| dropped=(\d+) \| cut=(\d+) \| incoming=(\d+) \| items=(.*)$"
)
_LOGIC_STAGE = re.compile(
    r" \| logic_stage=(\w+) \| ms=(\d+) \| available=(\d+) \| calls=(\d+) \| names=([^|]*)$"
)
_LANGUAGE_STAGE = re.compile(r" \| language_stage=(\w+) \| ms=(\d+)$")
_TOOLS = re.compile(r"tool_face=(\d+) \| names=(.*)$")
_EXIT = re.compile(r"exit=host \| chars=(\d+) \| said='(.*)'$")
_DRYRUN = re.compile(r"dryrun bubbles=(\d+) chars=(\d+) \| would_say=(.*)$")


def _hms_secs(hms: str) -> int:
    h, m, s = (int(x) for x in hms.split(":"))
    return h * 3600 + m * 60 + s


def parse_logic_chains(raw_text: str, day: str, limit: int = 40) -> dict:
    """按 trace 把一轮的逻辑层各段聚合成一条链，供面板钻取。"""
    chains: dict = {}
    for line in str(raw_text or "").splitlines():
        hit_ts = _TS.match(line)
        if not hit_ts:
            continue
        # Old flushes formatted monotonic seconds as dates in 1970. Only recover
        # planner rows anchored to an existing same-session nanosecond trace.
        if hit_ts.group(1) != day:
            if not line.startswith("1970-"):
                continue
            legacy = re.match(r"^.{19} \| umo=([^ |]+) \| trace=(\d{19}) \| planner=", line)
            if not legacy or chains.get(legacy[2], {}).get("umo") != legacy[1]:
                continue
        hit_trace = _TRACE.search(line)
        if not hit_trace:
            continue
        key = hit_trace.group(1)
        chain = chains.setdefault(
            key, {"trace": key, "ts": hit_ts.group(2), "_t0": _hms_secs(hit_ts.group(2))}
        )
        for field, pattern in (("mode", _MODE), ("umo", _UMO), ("text", _TEXT)):
            hit = pattern.search(line)
            if hit and field not in chain:
                chain[field] = hit.group(1).strip()
        hit = _THREAD.search(line)
        if hit:
            chain["thread"] = hit.group(1).strip()
        hit = _JEVSEG.search(line)
        if hit:
            chain["jev"] = hit.group(1).strip()
        hit = _MODELSEG.search(line)
        if hit:
            chain["model"] = hit.group(1).strip()
        hit = _WALL.search(line)
        if hit:
            chain["wall"] = {
                "speak": hit.group(1) == "True",
                "reason": hit.group(2),
                "timing": hit.group(3),
                "energy": float(hit.group(5)),
                "p": float(hit.group(6)),
                "roll": float(hit.group(7)),
            }
        hit = _VERDICT.search(line)
        if hit:
            chain["verdict"] = hit.group(1)
        hit = _PLANNER.search(line)
        if hit:
            chain["planner"] = {
                "status": hit.group(1),
                "timing": hit.group(2),
                "target": hit.group(3),
            }
            hint = _HINT.search(line)
            if hint:
                chain["planner"]["hint"] = hint.group(1).replace(" ⏎ ", "\n").strip()
        hit = _ZONES.search(line)
        if hit:
            chain["zones"] = {
                "logic": int(hit.group(1)),
                "lang": int(hit.group(2)),
                "leaks": hit.group(3).strip(),
            }
        hit = _INJECT.search(line)
        if hit:
            chain["inject"] = {
                "mode": hit.group(1),
                "kept": int(hit.group(2)),
                "dropped": int(hit.group(3)),
                "cut": int(hit.group(4)),
                "incoming": int(hit.group(5)),
                "items": [x.strip() for x in hit.group(6).split(" ; ") if x.strip()],
            }
        hit = _LOGIC_STAGE.search(line)
        if hit:
            chain["logic_stage"] = {
                "status": hit.group(1),
                "ms": int(hit.group(2)),
                "available": int(hit.group(3)),
                "calls": int(hit.group(4)),
                "names": hit.group(5).strip(),
            }
        hit = _LANGUAGE_STAGE.search(line)
        if hit:
            chain["language_stage"] = {"status": hit.group(1), "ms": int(hit.group(2))}
        hit = _TOOLS.search(line)
        if hit:
            chain["tools"] = {"count": int(hit.group(1)), "names": hit.group(2).strip()}
        hit = _EXIT.search(line)
        if hit:
            chain["exit"] = {
                "chars": int(hit.group(1)),
                "said": hit.group(2).replace(" ⏎ ", "\n"),
                "secs": _hms_secs(hit_ts.group(2)) - chain["_t0"],
            }
        hit = _DRYRUN.search(line)
        if hit:
            chain["rehearsal"] = {
                "bubbles": int(hit.group(1)),
                "chars": int(hit.group(2)),
                "say": hit.group(3).replace(" ⏎ ", "\n").strip(),
            }
    items = sorted(chains.values(), key=lambda c: c["ts"], reverse=True)
    for chain in items:
        chain.pop("_t0", None)
    return {"day": day, "count": len(items), "items": items[: max(1, int(limit))]}


# ---------------------------------------------------------------- 自测
if __name__ == "__main__":
    from collections import namedtuple

    # --- 快照 ---
    class FakeEnergy:
        def __init__(self, v):
            self.value = v

        def peek(self, now=None):
            return self.value

    class FakeAffect:
        warmth = 0.12
        volatility = 0.2
        focus = 0.5

    class FakeBaseline:
        def label_or_empty(self, now=None):
            return "想黏人·正等着谁来找"

    class FakeState:
        def __init__(self, energy=60.0, spoken=2, spoke_ts=0.0):
            self.energy = FakeEnergy(energy)
            self.affect = FakeAffect()
            self.baseline = FakeBaseline()
            self.spoken_count = spoken
            self.last_spoke_ts = spoke_ts

    class FakeRuntime:
        def __init__(self, states):
            self._states = states

        def sessions(self):
            return list(self._states.keys())

        def state(self, umo, now=None):
            return self._states[umo]

    class FakeLedger:
        def __init__(self, meta):
            self._meta = meta

        def last_at(self, umo):
            return self._meta.get(umo, (0, 0))[0]

        def count(self, umo):
            return self._meta.get(umo, (0, 0))[1]

    T = 1_800_000_000.0
    rt = FakeRuntime({
        "助手:GroupMessage:1000000001": FakeState(82.5, 3, T - 400),
        "助手:GroupMessage:200000002": FakeState(41.0, 0, 0.0),
    })
    led = FakeLedger({
        "助手:GroupMessage:1000000001": (T - 60, 14),
        "助手:GroupMessage:200000002": (0, 0),
    })
    snap = build_snapshot(
        rt, led, now=T,
        config={"mode": "shadow", "dry_run": True, "tick_enabled": True,
                "tick_interval": 60.0, "tick_idle_seconds": 300.0,
                "tick_alive_seconds": 1200.0, "persona_id": "助手"},
        counters={"seen": 30, "said": 4, "planned": 3, "degraded": 1, "sent": 0},
    )
    assert snap["mode"] == "shadow" and snap["dry_run"] is True
    assert snap["totals"]["planned"] == 3 and snap["totals"]["degraded"] == 1
    assert len(snap["sessions"]) == 2
    # 能量高的排前面
    assert snap["sessions"][0]["energy"] == 82.5
    assert snap["sessions"][0]["short"].endswith("@GroupMessage")
    assert snap["sessions"][0]["last_msg_ago"] == 60.0
    assert snap["sessions"][1]["last_spoke_ago"] == -1.0
    assert snap["sessions"][0]["baseline"].startswith("想黏人")
    assert snap["tick"]["interval"] == 60.0

    # 空运行时
    empty = build_snapshot(FakeRuntime({}), None, now=T)
    assert empty["sessions"] == [] and empty["totals"]["seen"] == 0
    assert empty["mode"] == "off"

    # --- 彩排解析 ---
    DAY = "2026-11-29"
    raw = "\n".join([
        f"{DAY} 04:30:01 | mode=takeover | trace=123456 | text='还不睡？' | speak=True reason=interject",
        f"{DAY} 04:30:03 | trace=123456 | dryrun bubbles=2 | would_say=两点半了 ⏎ 明天有事",
        f"{DAY} 04:31:10 | mode=takeover | trace=123457 | text='什么' | speak=False reason=cooldown",
        "2026-11-28 23:00:00 | trace=999 | text='旧账' | speak=True reason=addressed",
        f"{DAY} 05:00:00 | trace=123458 | dryrun bubbles=1 | would_say=嗯",
    ])
    got = parse_rehearsal(raw, DAY)
    assert got["count"] == 2, got["count"]
    assert got["items"][0]["say"] == "嗯"          # 倒序，最新在前
    assert got["items"][1]["say"] == "两点半了 / 明天有事"
    assert got["items"][1]["trigger"] == "还不睡？"
    assert got["reasons"].get("interject") == 1

    # 当天没数据
    assert parse_rehearsal(raw, "2026-01-01")["count"] == 0
    assert parse_rehearsal("", DAY)["items"] == []

    # limit 生效
    many = "\n".join(
        f"{DAY} 04:30:{i:02d} | trace={i} | would_say=第{i}句" for i in range(30)
    )
    assert len(parse_rehearsal(many, DAY, limit=5)["items"]) == 5

    print("web_snapshot: all assertions passed")
