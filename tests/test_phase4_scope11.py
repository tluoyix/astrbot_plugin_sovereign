"""Cross-component contracts for ownership, privacy and stale events."""
import asyncio
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_sovereign.core.sovereign import runtime as rt, prompt_audit
from astrbot_plugin_sovereign.core.sovereign.ledger import Ledger
from astrbot_plugin_sovereign.core.sovereign.turn_reads import TurnReads
from astrbot_plugin_sovereign.core.sovereign.tool_exec import recall_text
from astrbot_plugin_sovereign.core.useful_proactive import UsefulProactiveGate
from .test_admin11_control import host, KEY
from .test_sovereign_chain_merge import _Event
from .test_plugin_lifecycle import _plugin
from . import test_peer_precheck as ingress


@pytest.mark.asyncio
async def test_middle_recall_invalidates_recent_and_inflight_keyword_only_in_scope():
    ledger = Ledger()
    reads = TurnReads()
    for scope in (KEY, "other"):
        ledger.add(scope, text="相同关键词", message_id="1")
        ledger.add(scope, text="相同关键词", message_id="2")
        ledger.add(scope, text="最后", message_id="3")
    assert len(reads.recent(ledger, KEY, drop_last=1)) == 2

    async def call(*args, **kwargs):
        assert ledger.forget(KEY, "1")
        return NS(ok=True, text="旧内容")

    assert not await reads.recall(ledger, KEY, NS(call=call), "相同")
    assert len(reads.recent(ledger, KEY, drop_last=1)) == 1
    assert [n.message_id for n in ledger.lines(KEY)] == ["2", "3"]
    assert ledger.count("other") == 3 and not ledger.forget(KEY, "")
    ledger.add_self(KEY, "演练不能变成事实", unsent=True)
    assert not recall_text(ledger.lines(KEY), "演练")
    ledger.add(KEY, text="无来源消息")
    assert not recall_text(ledger.lines(KEY), "无来源")
    assert "未发出" in ledger.recent(KEY)[-2] and "未发出" not in ledger.recent(KEY)[-1]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,merge,blocked", [
    ("takeover", False, True), ("takeover", True, True),
    ("shadow", True, True), ("shadow", False, False), ("off", True, False)])
async def test_failed_core_does_not_start_independent_generation(mode, merge, blocked):
    plugin = _plugin({"sovereign_mode": mode, "sovereign_chain_merge": merge})
    try:
        plugin._sovereign_start_failed = True
        assert plugin._required_core_failed() is blocked
        if blocked:
            plugin._run_generation_loop = AsyncMock()
            plugin.persona_engine.submit = AsyncMock()
            event = ingress.event("帮忙看看？", ingress.SELF, mid="failed")
            await plugin.on_group_message(event)
            assert event.call_llm
            plugin._run_generation_loop.assert_not_awaited()
            plugin.persona_engine.submit.assert_not_awaited()
    finally:
        await plugin.terminate()


def test_snapshot_generation_and_stale_tokens(tmp_path):
    cfg = {"prompt_snapshot_keep": 2}
    event = _Event("secret")
    scope = event.unified_msg_origin
    zones = NS(system_prompt="persona", scene="private text", idea="brief", prompt="draft")
    prompt_audit.prepare(tmp_path, cfg, event, scope, "123", zones, "persona")
    stale = _Event("old")
    stale.set_extra("sovereign_snapshot_token", event.get_extra("sovereign_snapshot_token"))
    prompt_audit.prepare(tmp_path, cfg, event, scope, "123", zones, "persona")
    prompt_audit.advance(tmp_path, stale, "123", "cancelled")
    prompt_audit.advance(tmp_path, event, "123", "dispatched", NS(system_prompt="safety", prompt="final"))
    row = prompt_audit.read(tmp_path, cfg)["123"]
    assert row["status"] == "dispatched" and row["changed"]
    assert "private text" not in str(row) and "draft" not in str(row)
    assert row["prepared"]["prompt"]["sha256"] != row["dispatched"]["prompt"]["sha256"]
    prompt_audit.advance(tmp_path, event, "123", "delivered")
    prompt_audit.advance(tmp_path, event, "123", "cancelled")
    assert prompt_audit.read(tmp_path, cfg)["123"]["status"] == "delivered"
    prompt_audit.prepare(tmp_path, cfg, event, scope, "../escaped", zones, "")
    assert not (tmp_path / "escaped.json").exists()


@pytest.mark.parametrize("change", [
    {"public": False}, {"public": "true"}, {"expired": True}, {"cancelled": True},
    {"status": "cancelled"}, {"nudged": True}, {"delivery_state": "uncertain"},
    {"delivery_state": "sending"}, {"due_at": 900}, {"due_at": float("nan")}, {"id": ""},
])
def test_appointment_never_becomes_cold_text(change):
    gate = UsefulProactiveGate()
    row = {"public": True, "id": "r", "text": "约见面吃饭", "due_at": 1005}
    mem = NS(list_all=lambda _: {"reminders": [row]})
    assert gate._appointment_gap(mem, KEY, stamp=1000) == "r"
    assert not gate._public_memory_line(mem, KEY, stamp=1000)
    row.update(change)
    assert gate._appointment_gap(mem, KEY, stamp=1000) is None


@pytest.mark.asyncio
async def test_override_disabled_reenabled_and_scope_exit(monkeypatch):
    plugin = host(shadow_mode=False)
    core = plugin.sovereign
    data = {}
    try:
        async def read(umo):
            return dict(data)
        async def write(umo, changes):
            await asyncio.sleep(0)
            data.update(changes)
        monkeypatch.setattr(rt, "_read_overrides", read)
        monkeypatch.setattr(rt, "_write_overrides", write)
        assert await core.sync_plugin_set(KEY) == "off"
        core.cfg["plugin_set_enabled"] = True
        calls = await asyncio.gather(*(core.sync_plugin_set(KEY) for _ in range(4)))
        assert calls.count("written") == 1 and rt.PLUGIN_SET_MARK in data["plugin_set"]
        core.cfg["plugin_set_enabled"] = False
        assert await core.sync_plugin_set(KEY) == "cleared"
        core.cfg["plugin_set_enabled"] = True
        assert await core.sync_plugin_set(KEY) == "written"
        core._allow = {"other"}
        assert await core.sync_plugin_set(KEY) == "cleared"
        data["plugin_set"] = []
        core._allow = set()
        assert await core.sync_plugin_set(KEY) == "skip" and data["plugin_set"] == []
    finally:
        await plugin.terminate()


def tick_fixture(monkeypatch):
    plugin = host(shadow_mode=False, daily_rhythm_enabled=False, sovereign_tick_enabled=True)
    core = plugin.sovereign
    runtime = plugin._get_or_create_runtime(KEY, group_id="42", umo=KEY, bot_id="bot")
    core.cfg.update(tick_prior=1., tick_idle_seconds=60, tick_alive_seconds=600)
    core.rt.state(KEY, time.time()).energy.value = 100
    monkeypatch.setattr(core.rt, "_rng", lambda: 0.)
    monkeypatch.setattr(core, "_standalone_speech", AsyncMock(return_value=NS(ok=True, bubbles=["hi"])))
    monkeypatch.setattr(core.context, "send_message", AsyncMock(return_value=True), raising=False)
    return plugin, core, runtime


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["empty", "stale", "too_fresh", "own", "dry", "stopped", "zero",
                                  "asleep", "silent", "outreach", "recall", "cooldown", "zero_quota"])
async def test_tick_requires_current_group_and_quiet_window(monkeypatch, case):
    plugin, core, runtime = tick_fixture(monkeypatch)
    try:
        now = time.time()
        if case != "empty":
            core._ledger.add(KEY, text="hello", message_id="post", is_self=case=="own",
                             ts=now-{"stale": 700, "too_fresh": 3}.get(case, 140))
        if case == "dry":
            core.cfg["dry_run"] = True
        if case == "stopped":
            core.cfg["tick_enabled"] = False
        if case == "zero":
            core.cfg["tick_prior"] = 0.
        if case == "silent":
            plugin.shadow_mode = True
        if case == "outreach":
            plugin.natural_rhythm.note_outreach_sent(KEY)
        if case == "recall":
            core._ledger.forget(KEY, "post")
        if case == "cooldown":
            core.rt.state(KEY, now).last_spoke_ts = now
        if case in ("asleep", "zero_quota"):
            from dataclasses import replace
            plugin._runtime_config = replace(plugin._runtime_config, daily_rhythm_enabled=case=="asleep",
                rhythm_force_sleep=True, proactive_quota_enabled=True, proactive_quota_per_hour=0 if case=="zero_quota" else 2)
        await core._tick_once()
        core._standalone_speech.assert_not_awaited()
        core.context.send_message.assert_not_awaited()
    finally:
        await plugin.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["accepted", "rejected", "new_post", "new_epoch", "outreach"])
async def test_tick_revalidates_before_dispatch_and_charges_only_success(monkeypatch, case):
    plugin, core, runtime = tick_fixture(monkeypatch)
    try:
        now = time.time()
        core._ledger.add(KEY, text="hello", message_id="post", ts=now-140)

        async def generate(*args):
            if case == "new_post":
                core._ledger.add(KEY, text="later", message_id="next")
            if case == "new_epoch":
                runtime.epoch += 1
            if case == "outreach":
                plugin.natural_rhythm.note_outreach_sent(KEY)
            return NS(ok=True, bubbles=["hello back"])

        core._standalone_speech.side_effect = generate
        core.context.send_message.return_value = False if case == "rejected" else {"message_id": "tick"}
        await core._tick_once()
        assert core._standalone_speech.await_count == 1
        assert core.context.send_message.await_count == int(case in ("accepted", "rejected"))
        assert core.rt_sent == int(case == "accepted")
        assert plugin.decision_gate.useful.quota_status(KEY)["proactive_used"] == int(case == "accepted")
    finally:
        await plugin.terminate()


def test_structured_speech_and_reentry_hint():
    from astrbot_plugin_sovereign.main import SovereignPlugin
    from astrbot_plugin_sovereign.core.sovereign.composer import split_bubbles
    code = chr(96) * 3 + "python\nif x:\n    print('!?')\n" + chr(96) * 3
    for body in (code, "1. 准备\n2. 执行", "https://example.invalid/a?q=1"):
        assert split_bubbles(body, max_chars=9) == [body]
    request = NS(extra_user_content_parts=[], prompt="question")
    for _ in range(2):
        SovereignPlugin._inject_vibe_hint(None, request, "消息归属提示")
    assert len(request.extra_user_content_parts) == 1


def test_supplement_renewal_uses_latest_anchor_and_outreach():
    plugin = host(shadow_mode=False, natural_reply_rhythm_enabled=True, rhythm_afterthought_enabled=True)
    runtime = plugin._get_or_create_runtime(KEY, group_id="42", umo=KEY, bot_id="bot")
    runtime.dag.add_message("original", "u", "hi", timestamp=1.)
    runtime.dag.add_message("answer", "bot", "hello", timestamp=2.)
    controller = plugin.natural_rhythm
    controller._book(KEY)
    slot = NS(cancelled=False, session_key=KEY, epoch=runtime.epoch, anchor_bot_msg_id="answer",
              trigger_msg_id="original", target_user_id="u", anchor_topic_id="", private_direct=False,
              finished_at_wall=10., finished_at_mono=2., persona_fingerprint="")
    assert controller.supplement_current(runtime, slot)
    runtime.dag.add_message("response", "u", "thanks", timestamp=3.)
    assert not controller.supplement_current(runtime, slot)
    slot.finished_at_mono = 3.
    controller.note_outreach_sent(KEY)
    assert not controller.supplement_current(runtime, slot)
