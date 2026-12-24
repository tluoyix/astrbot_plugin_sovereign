"""Poke / 戳一戳 is a social tap, not a media attachment."""

from __future__ import annotations

import random
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.agent_bridge import AstrBotAgentBridge
from astrbot_plugin_sovereign.core.media_gate import MediaAirGate, detect_media_kinds
from astrbot_plugin_sovereign.core.poke import (
    PokeReplyDecision,
    PokeReplyPolicy,
    next_poke_streak,
)
from astrbot_plugin_sovereign.core.platform_bridge import (
    build_poke_chain,
    is_poke_placeholder,
    parse_group_event,
)
from astrbot_plugin_sovereign.core.vibe_analyzer import GroupChatMode
from astrbot_plugin_sovereign.tests.test_jev_decision_layer import answers, jev_plugin as jev_plugin
from astrbot_plugin_sovereign.tests.test_persona_model import drain, flush
from astrbot_plugin_sovereign.tests.test_platform_bridge import FakeEvent
from astrbot_plugin_sovereign.tests.test_plugin_lifecycle import MockEvent, _plugin
from astrbot_plugin_sovereign.tests.test_sovereign_budget import core as core, sdk as sdk


class Poke:
    def __init__(self, qq: str):
        self.qq = qq
        self.id = qq

    def target_id(self) -> str:
        return str(self.qq)


def test_parse_poke_is_not_media_and_fills_social_text():
    event = FakeEvent("", self_id="bot", comps=[Poke("bot")])
    parsed = parse_group_event(event)
    assert parsed.has_media is False
    assert parsed.media_only is False
    assert parsed.has_poke is True
    assert parsed.poke_at_bot is True
    assert parsed.poke_target_id == "bot"
    assert "戳一戳" in parsed.text
    assert "[媒体附件]" not in parsed.text
    assert is_poke_placeholder(parsed.text) is True


def test_parse_poke_at_others_is_not_addressed():
    event = FakeEvent("", self_id="bot", comps=[Poke("someone-else")])
    parsed = parse_group_event(event)
    assert parsed.has_poke is True
    assert parsed.poke_at_bot is False
    assert parsed.has_media is False
    assert "别人" in parsed.text


def test_outline_poke_is_not_media():
    event = FakeEvent("")
    event.get_message_outline = lambda: "[戳一戳]"
    parsed = parse_group_event(event)
    assert parsed.has_poke is True
    assert parsed.has_media is False


def test_media_gate_does_not_treat_poke_as_image():
    has_image, has_voice = detect_media_kinds(
        has_media=True, media_component_types=["Poke"], text="[戳一戳]"
    )
    assert has_image is False
    assert has_voice is False
    verdict = MediaAirGate().evaluate(
        text="[戳一戳] 有人戳了你",
        has_media=False,
        media_component_types=["Poke"],
    )
    assert verdict.reason_code == "no_media"
    assert verdict.allow_speak is True


def test_poke_policy_never_sends_text_and_poke_back_together():
    for seed in range(60):
        for streak in (1, 3, 4, 8):
            decision = PokeReplyPolicy(rng=random.Random(seed)).decide(
                at_bot=True,
                presence="lively",
                streak=streak,
                vibe=GroupChatMode.FAST_BANTER,
            )
            assert not (decision.text and decision.poke_back), (seed, streak, decision)


def test_poke_policy_varies_with_streak_and_presence():
    first = PokeReplyPolicy(rng=random.Random(1)).decide(at_bot=True, presence="sensible", streak=1)
    repeat = PokeReplyPolicy(rng=random.Random(1)).decide(at_bot=True, presence="lively", streak=4)
    spam = PokeReplyPolicy(rng=random.Random(2)).decide(at_bot=True, presence="sensible", streak=8)
    others = PokeReplyPolicy().decide(at_bot=False)
    assert first.speak is True
    assert first.reason == "poke_ack"
    assert first.text == ""
    assert repeat.speak is True
    assert repeat.reason == "poke_repeat"
    assert others.speak is False
    assert spam.reason in {"poke_spam", "poke_annoyed"}


def test_poke_policy_lively_banter_can_poke_back_only():
    hits = 0
    for seed in range(40):
        decision = PokeReplyPolicy(rng=random.Random(seed)).decide(
            at_bot=True,
            presence="lively",
            streak=1,
            vibe=GroupChatMode.FAST_BANTER,
        )
        if decision.reason == "poke_back_only":
            hits += 1
            assert decision.poke_back is True
            assert decision.text == ""
    assert hits >= 1


def test_poke_streak_resets_after_idle_window():
    store: dict[tuple[str, str], tuple[int, float]] = {}
    assert next_poke_streak(store, session_id="s", user_id="u", now=10.0) == 1
    assert next_poke_streak(store, session_id="s", user_id="u", now=20.0) == 2
    assert next_poke_streak(store, session_id="s", user_id="u", now=200.0) == 1


def test_build_poke_chain_carries_target():
    chain = build_poke_chain("user_9")
    names = [type(item).__name__.lower() for item in getattr(chain, "chain", [])]
    assert "poke" in names


@pytest.mark.asyncio
async def test_plugin_replies_to_poke_at_bot_without_media_path():
    plugin = _plugin({"pipeline_mode": "filter", "presence_knob": "lively"})
    plugin.poke_policy = PokeReplyPolicy(rng=random.Random(0))
    event = MockEvent(
        "",
        group_id="poke-bot",
        message_id="poke-1",
        self_id="bot_42",
        components=[Poke("bot_42")],
    )
    await plugin.on_group_message(event)
    assert event.call_llm is True
    assert event.is_stopped is True
    assert plugin._metrics.get("poke_seen", 0) >= 1
    assert plugin._metrics.get("media_seen", 0) == 0
    assert event.replies_sent
    assert len(event.replies_sent) == 1
    assert not any("媒体附件" in item for item in event.replies_sent)
    assert plugin._metrics.get("poke_replied", 0) >= 1
    await plugin.on_group_message(event)
    assert len(event.replies_sent) == 1


@pytest.mark.asyncio
async def test_plugin_ignores_poke_at_others():
    plugin = _plugin({"pipeline_mode": "filter"})
    event = MockEvent(
        "",
        group_id="poke-others",
        message_id="poke-2",
        self_id="bot_42",
        components=[Poke("someone")],
    )
    await plugin.on_group_message(event)
    assert event.call_llm is True
    assert event.replies_sent == []
    assert plugin._metrics.get("poke_seen", 0) >= 1
    assert plugin._metrics.get("poke_replied", 0) == 0
    assert plugin.debounce.get_pending_count(event.unified_msg_origin) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "empty", "error", "reset", "send_failed"])
async def test_poke_text_uses_reply_llm_and_commits_only_on_success(outcome):
    plugin = _plugin({"pipeline_mode": "filter", "presence_knob": "sensible", "reply_provider": "poke-model"})
    plugin.poke_policy = PokeReplyPolicy(rng=random.Random(0))
    event = MockEvent("", group_id="poke-llm", message_id="poke-generated", self_id="bot_42",
                      components=[Poke("bot_42")])
    calls = []

    async def generate(**kwargs):
        calls.append(kwargs)
        if outcome == "error":
            raise RuntimeError("provider unavailable")
        if outcome == "reset":
            plugin._sessions[event.unified_msg_origin].epoch += 1
        return SimpleNamespace(completion_text="" if outcome == "empty" else "刚刚在想你说的事呢。")

    plugin.context.llm_generate = generate
    if outcome == "send_failed":
        event.send = AsyncMock(return_value=False)
    await plugin.on_group_message(event)
    assert len(calls) == 1
    assert calls[0]["chat_provider_id"] == "poke-model"
    assert "连续第 1 次" in calls[0]["prompt"]
    runtime = plugin._sessions[event.unified_msg_origin]
    if outcome == "success":
        assert event.replies_sent == ["刚刚在想你说的事呢。"]
        assert runtime.last_bot_node.text == "刚刚在想你说的事呢。"
        await plugin.on_group_message(event)
        assert len(calls) == 1
    else:
        assert not event.replies_sent
        assert runtime.last_bot_node is None
        assert not plugin.arbiter.has_bot_spoken(event.unified_msg_origin)
    await plugin.terminate()


def _poke_event():
    event = MockEvent("", sender_id="1234", group_id="5678", message_id="tap", components=[Poke("bot_42")])
    event._extras = {}
    event.get_extra = event._extras.get
    event.set_extra = event._extras.__setitem__
    event.get_message_str = lambda: event.message_str
    return event


def _takeover(monkeypatch, *, bridge=False, poke_back=False):
    monkeypatch.setattr(AstrBotAgentBridge, "check", lambda self: bridge)
    host = _plugin(dict(
        sovereign_mode="takeover", sovereign_dry_run=False, sovereign_group_allow=["5678"],
        daily_rhythm_enabled=False, base_thinking_delay=0,
    ))
    host.poke_policy.decide = Mock(return_value=PokeReplyDecision(
        True, "", poke_back, "poke_back_only" if poke_back else "poke_ack",
    ))
    host.sovereign.poke_reply = AsyncMock(return_value="干嘛戳我呀。")
    host.sovereign._write = Mock()
    host.persona_engine.submit = AsyncMock()
    host.context.llm_generate = AsyncMock()
    return host


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["success", "veto", "logic_error"])
async def test_takeover_poke_runs_the_shared_text_stages(monkeypatch, core, sdk, outcome):
    host = _takeover(monkeypatch, bridge=True)
    event = _poke_event()
    key = event.unified_msg_origin
    core.cfg["veto_enabled"] = True
    core.rt.state(key, time.time()).energy.value = 100
    sdk.veto = outcome == "veto"
    if outcome == "logic_error":
        sdk.script = ["fail"]
    try:
        with monkeypatch.context() as patch:
            patch.setattr(host, "sovereign", core)
            await host.on_group_message(event)
        assert sdk.calls == {
            "success": ["veto", "logic", "language"],
            "veto": ["veto"],
            "logic_error": ["veto", "logic"],
        }[outcome]
        assert not any(r.get("func_tool") for r in sdk.requests)
        host.context.llm_generate.assert_not_awaited()
        host.persona_engine.submit.assert_not_awaited()
        if outcome == "success":
            assert event.replies_sent == ["先听听大家的想法吧。"]
            assert host._sessions[key].last_bot_node.text == event.replies_sent[0]
        else:
            assert not event.replies_sent
            assert host._sessions[key].last_bot_node is None
            assert (key, event.message_id) not in host._poke_replied_ids
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("unavailable", [False, True])
async def test_persona_poke_without_jev_approval_never_falls_back_to_local_policy(jev_plugin, unavailable):
    host, bridge = jev_plugin
    host.jev.payload = None if unavailable else answers(
        action="ignore", state="observing", reason="other_recipient",
        recipient={"type": "choice", "choice": "other", "confidence": 0.9},
    )
    host.poke_policy.decide = Mock(side_effect=AssertionError("poke policy bypass"))
    host.sovereign.poke_reply = AsyncMock()
    event = _poke_event()
    try:
        await host.on_group_message(event)
        await flush(host, event)
        await drain(host)
        assert len(host.jev.calls) == 1
        assert not bridge.requests and not bridge.commits and not host.decision_calls
        host.poke_policy.decide.assert_not_called()
        host.sovereign.poke_reply.assert_not_awaited()
        assert not event.replies_sent
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("bridge", [False, True])
@pytest.mark.parametrize("poke_back", [False, True])
async def test_takeover_poke_uses_one_exit_even_on_duplicate_delivery(monkeypatch, bridge, poke_back):
    host = _takeover(monkeypatch, bridge=bridge, poke_back=poke_back)
    event = _poke_event()
    event.get_platform_name = lambda: "aiocqhttp"
    # The outbound observer wraps call_action on the adapter instance.
    action = AsyncMock(return_value={"status": "ok", "retcode": 0})
    event.bot = SimpleNamespace(call_action=action)
    try:
        await host.on_group_message(event)
        duplicate = _poke_event()
        duplicate.bot, duplicate.get_platform_name = event.bot, event.get_platform_name
        await host.on_group_message(duplicate)
        runtime = host._sessions[event.unified_msg_origin]
        host.persona_engine.submit.assert_not_awaited()
        host.context.llm_generate.assert_not_awaited()
        assert not duplicate.replies_sent
        host.poke_policy.decide.assert_called_once()
        assert host._metrics["poke_replied"] == 1
        assert host.sovereign.rt_sent == int(not poke_back)
        if not poke_back:
            assert any("exit=poke" in c.args[0] for c in host.sovereign._write.call_args_list)
        ledger = host.sovereign._ledger.lines(event.unified_msg_origin)
        assert [r.text for r in ledger if r.is_self] == ([] if poke_back else event.replies_sent)
        assert host.arbiter.has_bot_spoken(event.unified_msg_origin)
        if poke_back:
            host.sovereign.poke_reply.assert_not_awaited()
            action.assert_awaited_once_with("send_poke", user_id="1234", group_id="5678")
            assert not event.replies_sent and runtime.last_bot_node.text == "[戳一戳]"
        else:
            host.sovereign.poke_reply.assert_awaited_once_with(event, "[]", 1)
            action.assert_not_awaited()
            assert event.replies_sent == ["干嘛戳我呀。"]
            assert runtime.last_bot_node.text == event.replies_sent[0]
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["empty", "send_failed", "recalled", "scope", "shadow", "dry_run", "stop"])
async def test_takeover_poke_abandons_failed_or_stale_text(monkeypatch, outcome):
    host = _takeover(monkeypatch)
    event = _poke_event()
    key = event.unified_msg_origin

    async def generate(*args):
        runtime = host._sessions[key]
        if outcome == "empty":
            return ""
        if outcome == "recalled":
            runtime.mark_recalled(event.message_id)
        elif outcome == "scope":
            host.sovereign._allow = {"another"}
        elif outcome == "shadow":
            host.is_session_shadow_mode = lambda *a, **kw: True
        elif outcome == "dry_run":
            host.sovereign.cfg["dry_run"] = True
        elif outcome == "stop":
            runtime.user_revisions[event.sender_id] = runtime.user_revisions.get(event.sender_id, 0) + 1
        return "未送达"

    host.sovereign.poke_reply.side_effect = generate
    event.send = AsyncMock(return_value=False)
    try:
        await host.on_group_message(event)
        host.sovereign.poke_reply.assert_awaited_once()
        assert event.send.await_count == int(outcome == "send_failed")
        assert host._sessions[key].last_bot_node is None
        assert not host.arbiter.has_bot_spoken(key)
        assert (key, event.message_id) not in host._poke_replied_ids
        host.context.llm_generate.assert_not_awaited()
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("reason", ["dry_run", "shadow", "scope"])
@pytest.mark.parametrize("poke_back", [False, True])
async def test_takeover_poke_checks_permission_before_action_or_generation(monkeypatch, reason, poke_back):
    host = _takeover(monkeypatch, poke_back=poke_back)
    event = _poke_event()
    if reason == "dry_run":
        host.sovereign.cfg["dry_run"] = True
    elif reason == "shadow":
        host.is_session_shadow_mode = lambda *a, **kw: True
    else:
        host.sovereign._allow = {"another"}
    try:
        await host.on_group_message(event)
        assert not event.replies_sent
        host.sovereign.poke_reply.assert_not_awaited()
        host.context.llm_generate.assert_not_awaited()
        assert (event.unified_msg_origin, event.message_id) not in host._poke_replied_ids
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("poke_back", [False, True])
async def test_takeover_poke_rechecks_recall_at_dispatch(monkeypatch, poke_back):
    host = _takeover(monkeypatch, poke_back=poke_back)
    event = _poke_event()
    send = host._send_owned

    async def recall_at_send(runtime, *args, **kwargs):
        runtime.mark_recalled(event.message_id)
        return await send(runtime, *args, **kwargs)

    host._send_owned = AsyncMock(side_effect=recall_at_send)
    try:
        await host.on_group_message(event)
        host._send_owned.assert_awaited_once()
        assert not event.replies_sent
        assert host._sessions[event.unified_msg_origin].last_bot_node is None
        assert (event.unified_msg_origin, event.message_id) not in host._poke_replied_ids
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_poke_cannot_consume_another_turns_gate(monkeypatch):
    host = _takeover(monkeypatch)
    event = _poke_event()
    runtime = host._get_or_create_runtime(event.unified_msg_origin, group_id=event.group_id,
                                          umo=event.unified_msg_origin, bot_id=event.self_id)
    pending = object()
    runtime._pending_gate_skin = pending
    try:
        await host.on_group_message(event)
        assert event.replies_sent and runtime._pending_gate_skin is pending
        host.sovereign.after_poke_send(event, runtime.umo, event.replies_sent[0])
        assert host.sovereign.rt_sent == 1
    finally:
        await host.terminate()
