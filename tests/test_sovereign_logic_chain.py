"""逻辑链解析：把账本里散成一轮的各段按 trace 聚合成一条链。

面板钻取吃这份数据。这里钉住：聚合不漏段、按时间倒序、只认当天、
trace=- 的行（tick/命令）不混进来、注入明细里的尖括号原样保留（转义是前端的事）。
"""

from __future__ import annotations

import time

import pytest

from astrbot_plugin_sovereign.core.sovereign import runtime as rt
from astrbot_plugin_sovereign.core.sovereign import web_snapshot as ws

DAY = "2026-12-01"

RAW = "\n".join([
    "2026-12-01 03:55:14 | umo=助手:GroupMessage:200000002 | trace=514398 | planner=ok timing=direct target='示例成员' | degraded=- | hint=【本轮唯一约束】 ⏎ 时序：直答",
    "2026-12-01 03:55:14 | umo=助手:GroupMessage:200000002 | trace=514398 | zones logic=4533 lang=264 | leaks=-",
    "2026-12-01 03:55:14 | mode=takeover | trace=514398 | umo=助手:GroupMessage:200000002 | text='怎么都是门？' | addressed=True | thread=open reason=open pair=- | jev=act=reply reason=addressed w=1.00 src=rules | model=- | speak=True reason=addressed timing=direct priority=100.00 energy=57.7 p=1.00 roll=0.00 | shadow_spent=0.0 | total=1 would_speak=1",
    "2026-12-01 03:55:17 | umo=助手:GroupMessage:200000002 | trace=514398 | inject=enforce | kept=4 | dropped=0 | cut=0 | incoming=3176 | items=[留] part · 放行标识「<RAG-Faiss-Memory>」 · <RAG-Faiss-Memory> xx ; [留] system_prompt · 放行标识「[表情包能力]」 · yy",
    "2026-12-01 03:55:17 | umo=助手:GroupMessage:200000002 | trace=514398 | tool_face=12 | names=web_search_deepseek、astrbot_execute_shell",
    "2026-12-01 03:55:28 | umo=助手:GroupMessage:200000002 | trace=514398 | exit=host | chars=10 | said='门的事本王改到想吐了'",
    "2026-12-01 03:53:20 | mode=shadow | trace=400323 | umo=助手:GroupMessage:200000002 | text='理一下我嘛' | addressed=True | thread=open reason=open | jev=act=reply reason=addressed w=1.00 src=rules | model=- | speak=False reason=interject_missed timing=continue priority=45.73 energy=45.7 p=0.05 roll=0.71 | shadow_spent=0.0 | total=2 would_speak=1",
    "2026-12-01 03:53:20 | umo=助手:GroupMessage:200000002 | trace=400323 | dryrun bubbles=2 chars=21 | would_say=来啦来啦 ⏎ 刚才还在想你",
    "2026-12-01 03:50:05 | mode=shadow | trace=777001 | umo=助手:GroupMessage:200000002 | text='嗯' | addressed=False | thread=foreign reason=duel | jev=act=silent reason=empty w=0.00 | verdict=skipped | total=3 would_speak=1",
    "2026-12-01 03:49:00 | mode=shadow | umo=助手:GroupMessage:200000002 | tick=1 | thread=open reason=open | speak=False reason=tick_lucky_missed timing=continue priority=49.12 energy=49.1 p=0.07 roll=0.28",
    "2026-11-30 23:00:00 | mode=shadow | trace=999999 | umo=助手:GroupMessage:200000002 | text='昨天的' | speak=False reason=cooldown timing=light priority=1.00 energy=1.0 p=0.00 roll=0.00",
])


def test_chains_aggregate_every_stage_of_a_turn():
    data = ws.parse_logic_chains(RAW, DAY)
    assert data["count"] == 3
    top = data["items"][0]
    assert top["trace"] == "514398"
    assert top["mode"] == "takeover"
    assert top["text"] == "怎么都是门？"
    assert top["thread"].startswith("open")
    assert top["wall"] == {
        "speak": True, "reason": "addressed", "timing": "direct",
        "energy": 57.7, "p": 1.0, "roll": 0.0,
    }
    assert top["planner"]["status"] == "ok"
    assert top["planner"]["target"] == "示例成员"
    assert "\n" in top["planner"]["hint"], "⏎ 要还原成换行，面板才读得下去"
    assert top["zones"] == {"logic": 4533, "lang": 264, "leaks": "-"}
    assert top["inject"]["kept"] == 4 and top["inject"]["dropped"] == 0
    assert len(top["inject"]["items"]) == 2
    assert "<RAG-Faiss-Memory>" in top["inject"]["items"][0], "尖括号原样保留，转义是前端的事"
    assert top["tools"]["count"] == 12
    assert top["exit"] == {"chars": 10, "said": "门的事本王改到想吐了", "secs": 14}


def test_shadow_turn_keeps_rehearsal_and_miss_reason():
    data = ws.parse_logic_chains(RAW, DAY)
    shadow = next(c for c in data["items"] if c["trace"] == "400323")
    assert shadow["wall"]["speak"] is False
    assert shadow["wall"]["reason"] == "interject_missed"
    assert shadow["rehearsal"]["chars"] == 21
    assert "\n" in shadow["rehearsal"]["say"]
    assert "exit" not in shadow


def test_skipped_turn_has_verdict_but_no_wall():
    data = ws.parse_logic_chains(RAW, DAY)
    skipped = next(c for c in data["items"] if c["trace"] == "777001")
    assert skipped["verdict"] == "skipped"
    assert "wall" not in skipped


def test_other_day_and_traceless_lines_are_excluded():
    data = ws.parse_logic_chains(RAW, DAY)
    traces = {c["trace"] for c in data["items"]}
    assert "999999" not in traces, "昨天的不该进今天的链"
    assert all(c["trace"] for c in data["items"]), "tick 那种 trace=- 的行不聚链"


def test_limit_and_order():
    data = ws.parse_logic_chains(RAW, DAY, limit=2)
    assert len(data["items"]) == 2
    assert [c["trace"] for c in data["items"]] == ["514398", "400323"]


def test_empty_ledger_is_survivable():
    assert ws.parse_logic_chains("", DAY)["items"] == []
    assert ws.parse_logic_chains(None, DAY)["count"] == 0


class _Context:
    def get_using_provider(self, *_a, **_kw):
        return None


@pytest.mark.asyncio
async def test_web_trace_serves_the_chains(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "STATE_PATH", tmp_path / "sovereign_state.json")
    monkeypatch.setattr(rt, "ADJ_LOG", tmp_path / "adj.log")
    (tmp_path / "adj.log").write_text(RAW.replace(DAY, time.strftime("%Y-%m-%d")), encoding="utf-8")
    core = rt.SovereignCore(_Context(), {})
    payload = await core._web_trace()
    assert payload["ok"] is True
    assert payload["data"]["count"] == 3
    assert payload["data"]["items"][0]["exit"]["chars"] == 10


@pytest.mark.asyncio
async def test_ledger_view_cached_until_file_changes(tmp_path, monkeypatch):
    """面板 10s 轮询：账本没变不重读重解析，变了立刻重算。"""
    monkeypatch.setattr(rt, "STATE_PATH", tmp_path / "sovereign_state.json")
    monkeypatch.setattr(rt, "ADJ_LOG", tmp_path / "adj.log")
    (tmp_path / "adj.log").write_text(RAW.replace(DAY, time.strftime("%Y-%m-%d")), encoding="utf-8")
    core = rt.SovereignCore(_Context(), {})
    first = await core._web_trace()
    second = await core._web_trace()
    assert second["data"] is first["data"]
    (tmp_path / "adj.log").write_text(
        RAW.replace(DAY, time.strftime("%Y-%m-%d")) + f"\n{time.strftime('%Y-%m-%d')} 03:59:00 | mode=shadow | trace=111222 | umo=x | text='new'"
        " | speak=False reason=cooldown timing=light priority=1.00 energy=1.0 p=0.00 roll=0.00\n",
        encoding="utf-8")
    third = await core._web_trace()
    assert third["data"] is not first["data"]
    assert third["data"]["count"] == 4


class _Energy:
    def __init__(self, v):
        self.value = v

    def peek(self, now=None):
        return self.value


class _Affect:
    warmth = 0.1
    volatility = 0.2
    focus = 0.5


class _Baseline:
    def label_or_empty(self, now=None):
        return ""


class _State:
    def __init__(self, energy, spoke_ago):
        self.energy = _Energy(energy)
        self.affect = _Affect()
        self.baseline = _Baseline()
        self.spoken_count = 1
        self.last_spoke_ts = 1000.0 - spoke_ago


class _Runtime:
    def __init__(self, state):
        self._state = state

    def sessions(self):
        return ["助手:GroupMessage:1"]

    def state(self, umo, now=None):
        return self._state


def test_snapshot_carries_cooldown_and_base_probability():
    """冷却倒计时与基础插话概率：概率墙同款算术，不含问卷权重。"""
    cfg = {
        "min_gap_seconds": 12.0, "th_interject": 30.0, "energy_max": 100.0,
        "interject_probability_floor": 0.2, "interject_probability_cap": 0.85,
        "energy_floor": 20.0,
    }
    snap = ws.build_snapshot(_Runtime(_State(40.0, 5.0)), None, config=cfg, now=1000.0)
    row = snap["sessions"][0]
    assert row["cooldown_left"] == 7.0
    # ratio=(40-30)/70 → base=0.2+0.65*0.142857≈0.2929
    assert abs(row["interject_base"] - 29.3) < 0.05

    cold = ws.build_snapshot(_Runtime(_State(25.0, 0.0)), None, config=cfg, now=1000.0)
    assert cold["sessions"][0]["interject_base"] == 0.0, "低于插话线基础概率必须是 0"
    assert cold["sessions"][0]["cooldown_left"] == 12.0

    ready = ws.build_snapshot(_Runtime(_State(40.0, 30.0)), None, config=cfg, now=1000.0)
    assert ready["sessions"][0]["cooldown_left"] == 0.0, "冷却过了不该再倒计时"