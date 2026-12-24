"""Synthetic B2 panel checks. No model, transport or real plugin state."""
from __future__ import annotations

import json
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.integrations import dynamics_learning as bridge
from astrbot_plugin_sovereign.core.platform_bridge import SendResult
from astrbot_plugin_sovereign.core.sovereign import logic, panel_expression as panel
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core import phrasing
from astrbot_plugin_sovereign.main import SovereignPlugin
from . import test_expression_meaning
from .test_expression_sources import Box, SCOPE, message, recall
from .test_sovereign_chain_merge import _Event

expression_setup = test_expression_meaning.setup


def _snapshot(host, trace=None, scope=SCOPE):
    result = panel.snapshot(host.sovereign, umo=scope, trace=trace)
    assert result["available"] and result["reason"] is None, result
    if trace is not None:
        assert set(result["data"]) == {"turn"}
        return result["data"]["turn"]
    return result["data"]


def _rows(data):
    return {item["phrase"]: item for item in data["expressions"]}


async def _prepare(host, monkeypatch, trace, target="惊叹", *, event=None, scope=SCOPE):
    if event is None:
        event = _Event("测试输入不回显")
        event.unified_msg_origin = scope
    event.set_extra("sovereign_trace", trace)
    brief = f"回谁：测试对象\n工具事实：sk-secret-test\n要表达：{target}\n语气方向：自然"
    monkeypatch.setattr(logic, "run", AsyncMock(return_value=brief))
    await host.sovereign.prepare_for_turn(event, scope, time.time())
    request = host.sovereign.take_exit_request(event)
    assert request is not None
    return event, request


async def _dispatch(host, event, request):
    await SovereignPlugin.sovereign_inject_finish(host, event, request)
    assert not event.is_stopped()


async def _ingest(host, engine, inputs):
    rt = Box(umo=SCOPE, session_key=SCOPE, scope_kind="group", group_id="42",
             bot_id="88", epoch=0, is_recalled=lambda mid: False)
    for i, (uid, text) in enumerate(inputs, 1):
        bridge.observe_expression_source(host, rt, *message(uid, str(i), text))
    rows = []
    while not engine.queue.empty():
        row = engine.queue.get_nowait()[1]
        row["created"] -= 86400 if len(rows) < 15 else 0
        rows.append(row)
    await engine.consume_batch([*rows, rows[0]])
    await engine.expressions.analyze(SCOPE, engine.current_personas[SCOPE])
    return len(rows)


@pytest.mark.asyncio
async def test_independent_evidence_and_frozen_read(expression_setup, monkeypatch):
    host, _, engine = expression_setup
    event, request = await _prepare(host, monkeypatch, "t1")
    before = _snapshot(host, "t1")
    assert before["selected"] == ["卧槽"]
    assert before["sample_count"] is None and before["injected_count"] is None
    assert before["delivered_hit_count"] is None
    assert _rows(before)["我悟了"]["reason"] == "unrelated"
    await _dispatch(host, event, request)
    assert "卧槽" in request.prompt
    after = _snapshot(host, "t1")
    assert after["injected_count"] == 1 and after["delivered_hit_count"] is None
    panel.record_delivery(host, event, SCOPE, SendResult(False, "failed"), "卧槽")
    assert _snapshot(host, "t1") == after
    panel.record_delivery(host, event, SCOPE, SendResult(True, "m1"), "我悟了，私密回复")
    panel.record_delivery(host, event, SCOPE, SendResult(True, "m1"), "卧槽")
    evidence = _snapshot(host, "t1")
    assert evidence["verified_messages"] == evidence["delivered_hit_count"] == 1
    rows = _rows(evidence)
    assert rows["卧槽"]["injected"] is True and rows["卧槽"]["delivered_hit"] is False
    assert rows["我悟了"]["selected"] is rows["我悟了"]["injected"] is False
    assert rows["我悟了"]["delivered_hit"] is True
    engine.expressions.manual = phrasing.parse_examples(["表达惊叹 → 哇塞"])
    await _prepare(host, monkeypatch, "t2")
    forbidden = Mock(side_effect=AssertionError("read side effect"))
    for obj, names in ((engine.store.expressions, ("sample", "phrase_counts")),
                       (engine.expressions, ("wording", "context", "analyze")),
                       (host.sovereign, ("expression_hint",)), (engine, ("call_model",)),
                       (phrasing, ("_draw", "select_expression"))):
        for name in names:
            monkeypatch.setattr(obj, name, forbidden)
    cache = dict(engine._logical_entries_cache)
    for _ in range(3):
        current = _snapshot(host)
        assert current["turn"]["trace"] == "t2" and current["usage"]["turns"] == 2
        assert _rows(current["usage"])["卧槽"]["injected"] == 1
        assert _rows(current["usage"])["哇塞"]["delivered_hit"] is None
        assert _snapshot(host, "t1") == evidence
        current["turn"]["expressions"].clear()
        _snapshot(host, "t1")["selected"].clear()
    forbidden.assert_not_called()
    assert engine._logical_entries_cache == cache
    raw = json.dumps(evidence, ensure_ascii=False)
    for secret in ("sk-secret-test", "测试对象", "语气方向", "私密回复", "测试输入", "m1", "source_ids", "prompt"):
        assert secret not in raw
    assert not panel.snapshot(host.sovereign, umo=SCOPE, trace="missing")["available"]


@pytest.mark.asyncio
@pytest.mark.parametrize("target,reason", [
    ("普通聊天", "unrelated"), ("需要安慰", "serious_context"), ("我不觉得惊讶", "negated"),
    ("他游戏打得很差", "personal_attack"),
])
async def test_zero_injection_and_exact_reasons(expression_setup, monkeypatch, target, reason):
    host, _, _ = expression_setup
    event, request = await _prepare(host, monkeypatch, "none", target)
    await _dispatch(host, event, request)
    turn = _snapshot(host, "none")
    assert "可选的群聊说法" not in request.prompt
    assert turn["candidate_count"] == turn["selected_count"] == turn["injected_count"] == 0
    assert turn["delivered_hit_count"] is None and _rows(turn)["卧槽"]["reason"] == reason


@pytest.mark.asyncio
async def test_guard_can_drop_the_frozen_selection(expression_setup, monkeypatch):
    host, _, engine = expression_setup
    event, request = await _prepare(host, monkeypatch, "removed")
    engine.expressions.manual = []
    await _dispatch(host, event, request)
    turn = _snapshot(host, "removed")
    assert turn["selected_count"] == 1 and turn["injected_count"] == 0
    assert turn["injection_reason"] == "removed_at_guard"
    assert "卧槽" not in request.prompt and turn["delivered_hit_count"] is None


@pytest.mark.asyncio
async def test_frequency_and_rare_candidate_without_extra_draw(expression_setup, monkeypatch):
    host, _, engine = expression_setup
    host._runtime_config.peer_bot_ids = {"99"}
    engine.expressions.manual = phrasing.parse_examples(
        ["表达惊叹 → 卧槽、天呐、我去、哇塞", "表示震惊 → 好家伙、卧槽", "突然明白原因 → 我悟了"])
    inputs = [("11", "卧槽卧槽")] * 9 + [("12", "天呐")] * 3 + [
        ("13", "好家伙"), ("13", "我去吃饭"), ("13", "我去！"), ("13", "卧槽是什么意思"),
        ("88", "好家伙"), ("99", "好家伙")]
    assert await _ingest(host, engine, inputs) == len(inputs) - 2
    inventory = _snapshot(host)["inventory"]
    assert inventory["sample_count"] == 15 and inventory["learning_sample"]["messages"] == 0
    assert set(inventory["learning_sample"]["threshold_reasons"]) == {
        "insufficient_days", "insufficient_members", "insufficient_messages"}
    assert {s: item["frequency"] for s, item in _rows(inventory).items()} == {
        "卧槽": 9, "天呐": 3, "好家伙": 1, "哇塞": 0, "我去": 1, "我悟了": 0}
    draw = Mock(wraps=phrasing._draw)
    monkeypatch.setattr(phrasing, "_draw", draw)
    for i in range(24):
        event, request = await _prepare(host, monkeypatch, str(i))
        turn = _snapshot(host, str(i))
        await _dispatch(host, event, request)
        assert turn["candidate_count"] == 5 and turn["selected_count"] == 3
        assert _rows(turn)["好家伙"]["weight_base"] == 1 and _rows(turn)["卧槽"]["weight_base"] == 9
        assert tuple(turn["selected"]) == event._sovereign_wording_draw["choices"]
        assert sum(row["reason"] == "weighted_out" for row in turn["expressions"]) == 2
        if "好家伙" in turn["selected"]:
            break
    assert "好家伙" in turn["selected"] and draw.call_count == i + 1
    engine.store.set_local_privacy_mute(SCOPE, "11", True)
    assert _rows(_snapshot(host)["inventory"])["卧槽"]["frequency"] == 0
    assert _rows(_snapshot(host, str(i)))["卧槽"]["frequency"] == 9
    engine.store.set_local_privacy_mute(SCOPE, "11", False)
    await host.sovereign.internal_learning.observe_source_recall(recall())
    assert not panel.snapshot(host.sovereign, umo=SCOPE, trace=str(i))["available"]
    assert _snapshot(host)["inventory"]["sample_count"] is None
    await engine.expressions.analyze(SCOPE, engine.current_personas[SCOPE])
    assert _rows(_snapshot(host)["inventory"])["卧槽"]["frequency"] == 8
    await engine.purge(SCOPE)
    assert not _snapshot(host)["usage"]["turns"] and _snapshot(host)["inventory"]["learning_sample"] is None


@pytest.mark.asyncio
async def test_learned_phrase_and_recall_invalidate_inflight_turn(expression_setup, monkeypatch):
    host, _, engine = expression_setup
    engine.expressions.manual = []

    async def model(role, instruction, data):
        if role == "analysis_provider":
            refs = [row["id"] for row in data["sample"]]
            return {"style": {"expressions": [{"situation": "表达惊叹", "phrase": "芜湖", "source_ids": refs}]}}
        return {"verdict": "approve", "reason": "offline", "risks": []}

    engine.call_model = model
    await _ingest(host, engine, [(str(11 + i % 3), "芜湖") for i in range(30)])
    await engine.refresh()
    inventory = _snapshot(host)["inventory"]
    assert inventory["learning_sample"]["messages"] == 30
    assert inventory["learning_sample"]["members"] == 3 and inventory["learning_sample"]["days"] == 2
    assert not inventory["learning_sample"]["threshold_reasons"]
    assert _rows(inventory)["芜湖"]["sources"] == ["learned"]
    assert _rows(inventory)["芜湖"]["frequency"] is None
    host._runtime_config.peer_bot_ids = {"12"}
    filtered = _snapshot(host)["inventory"]
    assert filtered["learning_sample"]["messages"] == 20 and not filtered["expressions"]
    assert filtered["excluded_entries"] == {"source_blocked": 1}
    host._runtime_config.peer_bot_ids = ()
    event, request = await _prepare(host, monkeypatch, "learned")
    assert _snapshot(host, "learned")["selected"] == ["芜湖"]
    await host.sovereign.internal_learning.observe_source_recall(recall())
    await _dispatch(host, event, request)
    panel.record_delivery(host, event, SCOPE, SendResult(True, "ok"), "芜湖")
    assert "芜湖" not in request.prompt
    assert not panel.snapshot(host.sovereign, umo=SCOPE, trace="learned")["available"]
    assert "芜湖" not in json.dumps(_snapshot(host), ensure_ascii=False)


def test_persona_material_has_no_language_dispatch_evidence(expression_setup):
    from astrbot_plugin_sovereign.core import reply_adaptation

    host, event, engine = expression_setup
    event.set_extra("sovereign_trace", "p1")
    persona = host.sovereign.learning_persona()
    uid = event.get_sender_id()
    identity = bridge.scope_for(host, NS(session_key=SCOPE, author=uid), persona)
    packet = {**identity, "schema_version": 1, "items": [], "versions": [],
              "expression_selection": engine.expressions.context(**identity, persona_id="A")}
    payload = {"conversation": {"author": uid, "text": "我突然明白了"},
               "turn_signals": {"communication_intent": "sharing", "expression_mode": "literal"},
               "response_plan": {"action": "reply"}}
    material, guard = reply_adaptation.compose({}, {}, payload, packet, host, event, persona)
    assert "我悟了" in material["situational_expression"] and guard(force=True)
    panel.record_delivery(host, event, SCOPE, SendResult(True, "1"), "我悟了")
    assert _snapshot(host, "p1")["verified_messages"] == 0
    panel.record_delivery(host, event, SCOPE, SendResult(True, "2"), "我悟了", path="persona")
    turn = _snapshot(host, "p1")
    assert turn["path"] == "persona" and turn["injected_count"] is None
    assert turn["selected_count"] == turn["delivered_hit_count"] == 1
    assert _snapshot(host)["usage"]["turns"] == 1


@pytest.mark.asyncio
async def test_frozen_reason_and_expired_frequency(expression_setup, monkeypatch):
    host, _, engine = expression_setup
    engine.expressions.manual = phrasing.parse_examples(["表达惊叹 → 卧槽、天呐、我去"])
    engine.expressions.recent[(SCOPE, "A")] = {"markers": {"天呐"}, "expires": time.time() + 100}
    engine.expressions.frequency[(SCOPE, "A")] = (time.time() - 1, {"11": {"我去": 9}})
    event = _Event("卧槽")
    event.unified_msg_origin = SCOPE
    event, request = await _prepare(host, monkeypatch, "reasons", event=event)
    await _dispatch(host, event, request)
    panel.record_delivery(host, event, SCOPE, SendResult(True, "1"), "我去吃饭")
    turn = _snapshot(host, "reasons")
    rows = _rows(turn)
    assert rows["天呐"]["reason"] == "recent_delivery" and rows["卧槽"]["reason"] == "in_query"
    assert turn["delivered_hit_count"] == 0 and turn["selected"] == ["我去"]
    assert rows["我去"]["frequency"] is None and rows["我去"]["delivered_hit"] is False


@pytest.mark.asyncio
async def test_instance_isolation_and_diagnostics_failure(expression_setup, monkeypatch):
    from copy import copy

    host, _, _ = expression_setup
    await _prepare(host, monkeypatch, "original")
    other_core = copy(host.sovereign)
    other_host = other_core.expression_host = copy(host)
    other_host.sovereign = other_core
    assert not panel.snapshot(other_core, umo=SCOPE, trace="original")["available"]
    monkeypatch.setattr(panel, "_inventory", Mock(side_effect=RuntimeError("sk-test")))
    event, request = await _prepare(host, monkeypatch, "unavailable")
    await _dispatch(host, event, request)
    assert "卧槽" in request.prompt
    assert panel.snapshot(host.sovereign, umo=SCOPE) == {
        "available": False, "reason": "evidence_unavailable", "data": {}}
    assert not panel.snapshot(host.sovereign, umo=SCOPE, trace="unavailable")["available"]


@pytest.mark.asyncio
async def test_full_scope_epoch_bounded_history_and_collisions(expression_setup, monkeypatch):
    host, _, engine = expression_setup
    core = host.sovereign
    other = "p:GroupMessage:43"
    core._allow = set()
    engine.config["expression_sessions"] = [SCOPE, other]
    host._sessions = {SCOPE: NS(epoch=0), other: NS(epoch=0)}
    event, _ = await _prepare(host, monkeypatch, "same")
    await _prepare(host, monkeypatch, "same", "恍然大悟", scope=other)
    panel.record_delivery(host, event, other, SendResult(True, "1"), "我悟了")
    assert _snapshot(host, "same")["selected"] == ["卧槽"]
    assert _snapshot(host, "same", other)["selected"] == ["我悟了"]
    assert _snapshot(host, "same", other)["verified_messages"] == 0
    for invalid in ("42", "", "p:FriendMessage:42", "q:GroupMessage:42", "p:GroupMessage:", " :GroupMessage:42"):
        assert not panel.snapshot(core, umo=invalid, trace="same")["available"]
    for invalid in ("", "-", " same", "sk-example", 1):
        assert not panel.snapshot(core, umo=SCOPE, trace=invalid)["available"]
    host._sessions[SCOPE].epoch += 1
    panel.record_delivery(host, event, SCOPE, SendResult(True, "1"), "卧槽")
    assert not panel.snapshot(core, umo=SCOPE, trace="same")["available"]
    assert _snapshot(host)["turn"] is None and _snapshot(host, "same", other)
    monkeypatch.setattr(panel, "_MAX_TURNS", 2)
    for i in ("one", "two", "three"):
        await _prepare(host, monkeypatch, i)
    assert len(engine.expressions.panel_turns[SCOPE]) == 2
    assert not panel.snapshot(core, umo=SCOPE, trace="one")["available"]
    await _prepare(host, monkeypatch, "three", "恍然大悟")
    assert not panel.snapshot(core, umo=SCOPE, trace="three")["available"]
    await engine.purge(SCOPE)
    assert _snapshot(host)["turn"] is None
    assert _snapshot(host, "same", other)["selected"] == ["我悟了"]


@pytest.mark.asyncio
async def test_unknown_trace_uncertain_injection_and_delivery_withdrawal(expression_setup, monkeypatch):
    host, event, engine = expression_setup
    assert not _snapshot(host)["turn"]
    assert host.sovereign.expression_hint(event, SCOPE, idea="要表达：惊叹")
    assert not _snapshot(host)["turn"]
    event, request = await _prepare(host, monkeypatch, "withdrawn")
    request.prompt = "卧槽，仅这个词不能证明整个区块已注入"
    panel.record_injection(host.sovereign, event, request)
    assert _snapshot(host, "withdrawn")["injected_count"] is None
    await _dispatch(host, event, request)
    panel.record_delivery(host, event, SCOPE, SendResult(True, "87"), "卧槽")
    assert _snapshot(host, "withdrawn")["delivered_hit_count"] == 1
    await host.sovereign.internal_learning.observe_source_recall(recall(mid="87", uid="88"))
    panel.record_delivery(host, event, SCOPE, SendResult(True, "87"), "卧槽")
    assert not panel.snapshot(host.sovereign, umo=SCOPE, trace="withdrawn")["available"]
    assert _snapshot(host)["usage"]["turns"] == 0
    engine.config["expression_style_enabled"] = False
    assert panel.snapshot(host.sovereign, umo=SCOPE)["reason"] == "scope_disabled"


@pytest.mark.asyncio
async def test_caps_keep_choices_and_positive_evidence(expression_setup, monkeypatch):
    host, _, engine = expression_setup
    monkeypatch.setattr(panel, "_MAX_PHRASES", 3)
    monkeypatch.setattr(panel, "_MAX_RECEIPTS", 1)
    engine.expressions.manual = phrasing.parse_examples(["表达惊叹 → 甲呀、乙呀、丙呀、丁呀"])
    event, request = await _prepare(host, monkeypatch, "cap")
    await _dispatch(host, event, request)
    turn = _snapshot(host, "cap")
    assert turn["omitted_count"] == 1 and turn["candidate_count"] == 4
    assert list(_rows(turn)) == turn["selected"] and len(turn["selected"]) == 3
    a, b, _ = turn["selected"]
    panel.record_delivery(host, event, SCOPE, SendResult(True, "1"), a)
    panel.record_delivery(host, event, SCOPE, SendResult(True, "2"), b)
    turn = _snapshot(host, "cap")
    assert turn["verified_messages"] == 1 and turn["delivery_incomplete"]
    assert _rows(turn)[a]["delivered_hit"] and _rows(turn)[b]["delivered_hit"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("receipt", [
    SendResult(True), SendResult(True, "1", delivery_uncertain=True),
    SendResult(True, "2", message_ids=("1", "2")), SendResult(True, "1", parts=((2, ("1",)),)),
])
async def test_ambiguous_receipts_are_unknown(expression_setup, monkeypatch, receipt):
    host, _, _ = expression_setup
    event, _ = await _prepare(host, monkeypatch, "uncertain")
    panel.record_delivery(host, event, SCOPE, receipt, "卧槽")
    turn = _snapshot(host, "uncertain")
    assert turn["delivered_hit_count"] is None and turn["delivery_incomplete"]
    assert _rows(turn)["卧槽"]["delivered_hit"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [True, False])
async def test_native_guard_first_and_tail_receipts(expression_setup, monkeypatch, success):
    from .test_member_stop import _prepare_native, build_plain_chain
    from .test_plugin_lifecycle import _plugin

    host, _, engine = expression_setup
    plugin = _plugin({"base_thinking_delay": 0.0})
    original = plugin.sovereign
    try:
        event, rt = await _prepare_native(plugin, group_id="42")
        scope = event.unified_msg_origin
        engine.config["expression_sessions"] = engine.config["sessions"] = [scope]
        plugin.sovereign = host.sovereign
        plugin.sovereign.expression_host = plugin
        extras = {}
        event.get_extra, event.set_extra = extras.get, extras.__setitem__
        event.get_message_str = lambda: event.message_str
        event, request = await _prepare(plugin, monkeypatch, "send", event=event, scope=scope)
        await plugin.sovereign_inject_finish(event, request)
        assert _snapshot(plugin, "send", scope)["injected_count"] == 1
        event.send = AsyncMock(return_value="head", side_effect=None if success else RuntimeError("offline"))
        plugin.pacer.shape_and_fragment = lambda *args, **kwargs: ["我悟了", "卧槽"]
        plugin.pacer.calculate_inter_burst_delay = lambda **kwargs: 0
        plugin._send_owned = AsyncMock(return_value=SendResult(True, "tail"))
        event.set_result(build_plain_chain("未送达草稿"))
        await plugin.on_decorating_result(event)
        if success:
            await event.send(event.get_result())
        else:
            with pytest.raises(RuntimeError):
                await event.send(event.get_result())
        await plugin.after_message_sent(event)
        turn = _snapshot(plugin, "send", scope)
        assert turn["verified_messages"] == (2 if success else 0)
        assert turn["delivered_hit_count"] == (2 if success else None)
        assert rt.epoch == 0
        plugin._reset_session_state(scope)
        assert not panel.snapshot(plugin.sovereign, umo=scope, trace="send")["available"]
    finally:
        plugin.sovereign = original
        await plugin.terminate()
