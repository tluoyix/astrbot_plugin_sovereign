"""单出口语义（K6/K2）。

``stop_event`` 只封住宿主管道，封不住统御核心自己——adjudicate 是在
``on_group_message`` 内部被调用的。所以接管态必须额外留下 ``sovereign_owns_turn``
让调用方在锚点 return，否则 arbiter 那条 900 秒深冷却的旧链会在同一轮再判一次。

本文件钉住「什么时候宣布归我」：只有接管态且非沙盘。影子态和沙盘态一律不宣布，
否则彩排期间群里就没人说话了。
"""

from __future__ import annotations

import time
import types

import pytest

from astrbot_plugin_sovereign.core.sovereign import runtime as rt
from astrbot_plugin_sovereign.core.sovereign import zones

UMO = "助手:GroupMessage:200000002"
SELF_ID = "bot_42"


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
        self._result = None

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
        return SELF_ID

    def set_extra(self, key, value):
        self._extras[key] = value

    def get_extra(self, key, default=None):
        return self._extras.get(key, default)

    def stop_event(self):
        self._stopped = True

    def is_stopped(self):
        return self._stopped

    def set_result(self, result):
        self._result = result

    def get_result(self):
        return self._result

    def clear_result(self):
        self._result = None


def _at_me():
    obj = type("At", (), {})()
    obj.qq = SELF_ID
    obj.name = "助手"
    return obj


@pytest.fixture
def build(tmp_path, monkeypatch):
    """把状态与账本指到 tmp，绝不碰实例里的真文件。"""
    monkeypatch.setattr(rt, "STATE_PATH", tmp_path / "sovereign_state.json")
    monkeypatch.setattr(rt, "ADJ_LOG", tmp_path / "adj.log")

    def _build(**cfg):
        conf = {f"sovereign_{k}": v for k, v in cfg.items()}
        return rt.SovereignCore(_Context(), conf)

    return _build


async def _run(core, event):
    async for _ in core.adjudicate(event):
        pass


def test_owns_turn_retired_in_merge():
    """M2：owns_turn 早退退役，单出口靠旧链判决段总闸，不再靠事件标记。"""
    assert not hasattr(rt.SovereignCore, "_own_turn")


@pytest.mark.asyncio
async def test_takeover_silent_turn_stays_out_of_merge_send(build):
    """判沉默不进合并发送：总闸读 verdict 会 withhold，别家生命周期照常。"""
    core = build(mode="takeover", dry_run=False)
    event = _Event("嗯")
    await _run(core, event)
    assert event.get_extra("sovereign_merge_turn") is None
    assert not event.is_stopped(), "不许 stop_event，别家生命周期要活着"


@pytest.mark.asyncio
async def test_dry_run_never_owns(build):
    """沙盘态不封下游：统御没真发，拦住旧链群里就没人说话了。"""
    core = build(mode="takeover", dry_run=True)
    event = _Event("嗯")
    await _run(core, event)
    assert not event.get_extra("sovereign_owns_turn")
    assert not event.is_stopped()
    assert not event.call_llm


@pytest.mark.asyncio
async def test_shadow_never_owns(build):
    core = build(mode="shadow", dry_run=False)
    event = _Event("嗯")
    await _run(core, event)
    assert not event.get_extra("sovereign_owns_turn")
    assert not event.is_stopped()
    assert not event.call_llm


@pytest.mark.asyncio
async def test_off_never_owns(build):
    core = build(mode="off", dry_run=False)
    event = _Event("那你怎么看")
    await _run(core, event)
    assert not event.get_extra("sovereign_owns_turn")
    assert not event.is_stopped()
    assert not event.call_llm


@pytest.mark.asyncio
async def test_takeover_speaking_turn_enters_merge(build, monkeypatch):
    """B0：锚点只判输入；本地门控放行后 prepare_for_turn 才准备发送物。"""
    core = build(mode="takeover", dry_run=False)
    asked = []

    async def _fake_prepare(event, umo, now, verdict, intent=None):
        asked.append(umo)
        event.set_extra("sovereign_merge_turn", True)

    async def _fake_deliver(*args, **kwargs):
        raise AssertionError("接管态非沙盘不该再走自主投递")

    monkeypatch.setattr(core, "_merge_prepare", _fake_prepare)
    monkeypatch.setattr(core, "_deliver", _fake_deliver)
    event = _Event("那你怎么看", components=[_at_me()])
    await _run(core, event)
    assert event.get_extra("sovereign_verdict")["speak"] is True
    assert asked == [], "锚点不再准备发送物（B0）"
    await core.prepare_for_turn(event, UMO, time.time())
    assert asked == [UMO], "门控放行后却没进合并准备"
    assert event.get_extra("sovereign_merge_turn") is True
    assert not event.is_stopped(), "不许 stop_event，别家生命周期要活着"


@pytest.mark.asyncio
async def test_takeover_silent_turn_stashes_nothing(build):
    core = build(mode="takeover", dry_run=False)
    event = _Event("嗯")
    await _run(core, event)
    assert event.get_extra("sovereign_exit_request") is None
    assert event.get_extra("sovereign_merge_zones") is None


@pytest.mark.asyncio
async def test_dry_run_speaking_turn_does_not_own(build, monkeypatch):
    core = build(mode="takeover", dry_run=True)

    async def _fake_deliver(event, umo, now, verdict, intent):
        return None

    monkeypatch.setattr(core, "_deliver", _fake_deliver)
    event = _Event("那你怎么看", components=[_at_me()])
    await _run(core, event)
    assert not event.get_extra("sovereign_owns_turn")
    assert not event.is_stopped()
    assert not event.call_llm


class Plain:
    """宿主文本组件的最小替身。"""

    def __init__(self, text):
        self.text = text


class _Result:
    def __init__(self, *parts):
        self.chain = list(parts)


def test_stale_snapshot_never_proves_delivery(build):
    core = build(mode="takeover", dry_run=False)
    event = _Event("随便")
    event.set_extra("sovereign_merge_turn", True)
    event.set_extra("sovereign_exit_umo", UMO)
    event.set_extra("sovereign_said_snapshot", "待发草稿")
    event.clear_result()
    core.after_host_send(event, session_key=UMO)
    assert core.rt_sent == 0
    assert not event.get_extra("sovereign_send_accounted")


def test_receipt_cannot_cross_sessions_or_claim_another_plugins_turn(build):
    core = build(mode="takeover", dry_run=False)
    event = _Event("随便")
    event.set_extra("sovereign_exit_umo", UMO)
    core.after_host_send(event, delivered_text="别家的回复", session_key=UMO)
    event.set_extra("sovereign_merge_turn", True)
    core.after_host_send(event, delivered_text="其他会话", session_key=UMO + "1")
    assert core.rt_sent == 0
    assert not event.get_extra("sovereign_send_accounted")


def test_after_host_send_spends_energy_and_writes_the_ledger(build, tmp_path):
    core = build(mode="takeover", dry_run=False)
    event = _Event("那你怎么看")
    event.set_extra("sovereign_merge_turn", True)
    event.set_extra("sovereign_exit_umo", UMO)
    event.set_result(_Result(Plain("好啊。走。")))
    event.clear_result()

    now = time.time()
    before = core.rt.state(UMO, now).energy.peek(now)
    core.after_host_send(event)
    assert core.rt_sent == 0
    core.after_host_send(event, delivered_text="好啊。走。", session_key=event.unified_msg_origin)
    after = core.rt.state(UMO, now).energy.peek(now)

    assert after < before, "宿主替统御说了话，能量必须扣"
    assert core.rt_sent == 1
    log = (tmp_path / "adj.log").read_text(encoding="utf-8")
    assert "exit=host" in log
    assert "chars=5" in log


# ---------------------------------------------------------------- S4 工具归一
def _request_with_tools(*names):
    req = zones.build_request(zones=zones.assemble(tool_names=None))
    req.func_tool = types.SimpleNamespace(
        tools=[types.SimpleNamespace(name=n) for n in names]
    )
    return req


def test_sync_tool_face_ignores_requests_that_are_not_sovereign(build):
    """旁路开关：别家的请求一个字都不许改。"""
    core = build()
    req = _request_with_tools("search_meme")
    before = req.system_prompt
    assert core.sync_tool_face(_Event("随便"), req) == 0
    assert req.system_prompt == before


def test_sync_tool_face_writes_the_final_host_tool_list(build):
    core = build()
    req = _request_with_tools("search_meme", "send_meme")
    req._sovereign_exit_request = True
    assert core.sync_tool_face(_Event("随便"), req) == 2
    assert "本轮可用工具：search_meme、send_meme" in req.system_prompt
    assert zones.TOOL_UNKNOWN_LINE not in req.system_prompt


def test_sync_tool_face_empty_list_forbids_claiming_unverified(build):
    core = build()
    req = _request_with_tools()
    req._sovereign_exit_request = True
    core.sync_tool_face(_Event("随便"), req)
    assert zones.NO_TOOL_LINE in req.system_prompt


@pytest.mark.asyncio
async def test_merge_prepare_marks_turn_and_stashes_zones(build, monkeypatch):
    from astrbot_plugin_sovereign.core.sovereign import logic

    async def brief(*args):
        return "回谁：阿岚\n工具事实：无\n要表达：回应\n语气方向：轻松"

    monkeypatch.setattr(logic, "run", brief)
    core = build(mode="takeover", dry_run=False)

    async def _no_planner(*_a, **_kw):
        return None

    async def _persona():
        return "你是助手。"

    monkeypatch.setattr(core, "_ask_planner", _no_planner)
    monkeypatch.setattr(core, "_persona_text", _persona)
    event = _Event("那你怎么看")
    await core._merge_prepare(event, UMO, time.time(), None, None)
    assert event.get_extra("sovereign_merge_turn") is True
    assert not getattr(event, "_sovereign_owned_request", False)
    assert event.get_extra("sovereign_exit_request")._sovereign_language is True
    assert zones.TOOL_UNKNOWN_LINE not in event.get_extra("sovereign_merge_zones")["system_prompt"]
    req = core.take_exit_request(event)
    assert req is not None and core.take_exit_request(event) is None
    req.func_tool = _request_with_tools("search_meme").func_tool
    assert core.sync_tool_face(event, req) == 0
    assert core.merge_apply_prompt(event, req)
    assert req.func_tool is None and "search_meme" not in req.system_prompt
