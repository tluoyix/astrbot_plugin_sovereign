"""Synthetic replay through the real sovereign Jev adapter, never a live provider."""
import asyncio
import time
from collections import Counter
from functools import wraps
from types import SimpleNamespace as Box
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core import member_boundary, peer_bot_policy, peer_precheck as checks
from astrbot_plugin_sovereign.core import peer_routing as peers
from astrbot_plugin_sovereign.core.agent_bridge import AstrBotAgentBridge
from astrbot_plugin_sovereign.core.arbiter import ArbitrationResult
from astrbot_plugin_sovereign.core.platform_bridge import parse_group_event
from .test_plugin_lifecycle import At, MockEvent, Reply, _plugin
from .test_sovereign_jev_merge import _ModelContext


SELF, ACTOR, OTHER = "bot_42", "user_1", "member_2"
UMO, SIDE = "mock:GroupMessage:group_100", "mock:GroupMessage:side"
PREFIX = "peer_relation_precheck_"


def event(text, *mentions, mid="m", quote=None, group="group_100", sender=ACTOR):
    parts = [At(uid) for uid in mentions]
    if quote:
        link = Reply("quoted")
        link.sender_id = quote
        parts.append(link)
    item = MockEvent(text, sender_id=sender, group_id=group, message_id=mid, components=parts)
    item._extras = {}
    item.get_extra = item._extras.get
    item.set_extra = item._extras.__setitem__
    item.get_message_str = lambda: item.message_str
    return item


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.setattr(AstrBotAgentBridge, "check", lambda _: False)
    host = _plugin(dict(sovereign_mode="takeover", sovereign_dry_run=False,
                        sovereign_group_allow=["group_100"], peer_shadow_sessions=[SIDE],
                        sovereign_jev_provider_id="synthetic", sovereign_persona_text="助手",
                        sovereign_foreign_hard_veto=False, sovereign_baseline_enabled=False,
                        bot_names=["助手"], peer_bot_ids=["peer"], peer_bot_weight_enabled=True,
                        daily_rhythm_enabled=False, natural_reply_rhythm_enabled=False))
    core = host.sovereign
    runtime = host._get_or_create_runtime(UMO, group_id="group_100", umo=UMO, bot_id=SELF)
    model = _ModelContext()
    monkeypatch.setattr(core, "context", model)
    monkeypatch.setattr(core.rt, "_rng", lambda: 0.)
    monkeypatch.setattr(core, "prepare_for_turn", AsyncMock())
    monkeypatch.setattr(core, "participation_veto", AsyncMock(return_value=(False, "")))
    state = core.rt.state(UMO, time.time())
    state.energy.value, state.last_spoke_ts = 100., 0.
    return host, runtime, model


def mode(host, precheck, relation="active"):
    object.__setattr__(host._runtime_config, "peer_precheck_mode", precheck)
    object.__setattr__(host._runtime_config, "peer_relation_mode", relation)


def counts(host):
    return Counter({k[len(PREFIX):]: v for k, v in host._metrics.items() if k.startswith(PREFIX)})


async def run(host, runtime, item):
    parsed = parse_group_event(item)
    with checks.observe(host, runtime, item, parsed):
        probe = checks.current(host.sovereign, item)
        async for _ in host.sovereign.adjudicate(item):
            pytest.fail("Jev must not deliver anything")
    assert checks.current(host.sovereign, item) is None
    return probe


@pytest.mark.asyncio
async def test_synthetic_shadow_denominators(setup, monkeypatch):
    host, rt, model = setup
    # A synthetic positive is a turn whose recipient is us, including protected
    # follow-ups. No-context and mixed-recipient cases must also pass through.
    rows = [
        ("at", event("你怎么看？", SELF), "us"),
        ("name", event("助手，帮我看看"), "us"),
        ("quoted_self", event("你说什么？", quote=SELF), "us"),
        ("pending", event("睡着了？"), "us"),
        ("reply", event("那你怎么看？"), "us"),
        ("chain", event("然后呢？"), "us"),
        ("call_about_member", event("助手，帮我问问", OTHER), "us"),
        ("quoted_other_to_us", event("请你解释", SELF, quote=OTHER), "us"),
        ("other", event("明天几点开会？", OTHER), "peer"),
        ("other_2", event("周末来打球吗？", "member_3"), "peer"),
        ("other_3", event("请把文件发我", OTHER), "peer"),
        ("switch", event("换个话题，周末干什么？", OTHER), "abstain"),
        ("quote", event("看一下这个", OTHER, quote="member_3"), "abstain"),
        ("mixed", event("你们怎么看？", OTHER, "member_3"), "abstain"),
        ("unknown", event("那边情况怎么样？"), "abstain"),
        ("broadcast", event("大家周末有空吗？"), "abstain"),
        ("filler", event("哈哈"), "abstain"),
    ]
    reasons = []
    estimate = peers._estimate

    def capture(*args):
        result = estimate(*args)
        reasons.append(result["reason"])
        return result

    monkeypatch.setattr(peers, "_estimate", capture)
    kept, missed, flagged = [], [], []
    try:
        for name, item, label in rows:
            item.message_obj.message_id = item.message_id = name
            if name == "pending":
                rt.dag.add_message("q", ACTOR, "你在吗？", host.time_service.time()-5, mentioned_users=[SELF])
            elif name == "reply":
                rt.dag.add_message("r", SELF, "我在", host.time_service.time()-3,
                                   metadata={"dialogue_delivered": True, "trigger_user_id": ACTOR})
            elif name == "chain":
                rt.dag.add_message("prior", ACTOR, "那你怎么看？", host.time_service.time()-1)
            probe = await run(host, rt, item)
            assert not probe.skipped and not probe.filter_enabled
            assert "sovereign_peer_preview" not in item._extras
            if probe.candidate:
                flagged.append(name)
            if label == "us":
                (missed if probe.candidate else kept).append(name)
        c = counts(host)
        assert len(kept) == 8 and not missed
        assert flagged == ["other", "other_2", "other_3"]
        assert "pending_followup" in reasons and reasons.count("reply_followup") >= 2
        assert c["observed"] == len(rows) == 17
        # Three real self @/quotes bypass Jev, one filler stops at the free wall.
        assert c["calls"] == len(model.calls) == 13
        assert c["candidate"] == c["would_save"] == c["agree"] == 3
        assert c["skipped"] == c["unresolved"] == c["conflict"] == c["error"] == 0
        print("replay", dict(c), "self-labelled", len(kept), "missed", missed)
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("precheck,relation,expected", [
    ("off", "active", 1), ("shadow", "shadow", 1), ("active", "shadow", 1),
    ("shadow", "active", 1), ("active", "off", 1), ("active", "active", 0),
])
async def test_skip_requires_both_switches_and_real_transport_evidence(setup, precheck, relation, expected):
    host, rt, model = setup
    mode(host, precheck, relation)
    item = event("请把资料发我", OTHER)
    try:
        await run(host, rt, item)
        assert len(model.calls) == expected
        assert counts(host)["skipped"] == 1 - expected
        assert not item.get_extra("sovereign_verdict")["speak"]
        if not expected:
            assert item.get_extra("sovereign_intent").reason == "peer_precheck"
            assert not host.sovereign.jev_fallback and not host.sovereign.jev_model
        assert not item.replies_sent
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("guard", ["silence", "recalled", "blocked", "media", "missing_id",
                                    "unknown_id", "changed_mention", "atall", "cross_session", "partial"])
async def test_incomplete_provenance_never_skips(setup, guard, monkeypatch):
    host, rt, _ = setup
    mode(host, "active")
    item = event("把资料发我", OTHER)
    parsed = parse_group_event(item)
    if guard == "silence":
        item._sovereign_boundary_silence = True
    elif guard == "recalled":
        rt.recalled_id_set.add(item.message_id)
    elif guard == "blocked":
        monkeypatch.setattr(member_boundary, "dispatch_targets_current", lambda *_: False)
    elif guard == "media":
        parsed.has_media = True
    elif guard == "missing_id":
        parsed.message_id = ""
    elif guard == "unknown_id":
        parsed.platform_mentions = ["0"]
    elif guard == "changed_mention":
        item.message_obj.message[0].qq = SELF
    elif guard == "atall":
        item.message_obj.message.append(type("AtAll", (), {})())
    elif guard == "cross_session":
        parsed.unified_msg_origin = SIDE
    elif guard == "partial":
        parsed.text = "a" * 1030
    try:
        with checks.observe(host, rt, item, parsed):
            probe = checks.current(host.sovereign, item)
            assert not probe or not probe.candidate
        assert not counts(host)["skipped"] and not counts(host)["error"]
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("block", ["cooldown", "rules", "energy", "no_provider", "failure", "conflict"])
async def test_cost_uses_transport_not_all_candidates(setup, block, monkeypatch):
    host, rt, model = setup
    core = host.sovereign
    if block == "cooldown":
        core.rt.state(UMO, time.time()).last_spoke_ts = time.time()
    elif block == "rules":
        core.cfg["jev_backend"] = "rules"
    elif block == "energy":
        core.rt.state(UMO, time.time()).energy.value = 0.
    elif block == "no_provider":
        core.cfg["jev_provider_id"] = ""
    elif block == "failure":
        model.fail = True
    elif block == "conflict":
        # Simulate an adapter disagreeing. This is a disagreement with a Jev
        # decision, not proof that the platform actually delivered a reply.
        bridge = core.lib["jev_bridge"]
        original = bridge.map_intent

        def conflicting(decision, answers, **kw):
            return original(Box(action="reply", reason_code="jev_open_group_topic"), answers, **kw)

        monkeypatch.setattr(bridge, "map_intent", conflicting)
    try:
        item = event("周末一起打球吗？", OTHER)
        await run(host, rt, item)
        c = counts(host)
        assert c["candidate"] == 1
        assert c["calls"] == c["would_save"] == len(model.calls) == int(block in {"failure", "conflict"})
        assert c["conflict"] == int(block == "conflict")
        assert c["unresolved"] == int(block == "failure")
        assert not c["skipped"] and not c["agree"]
        if block == "conflict":
            assert item.get_extra("sovereign_verdict")["speak"]
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_independent_session_never_enters_model_or_send_and_keeps_local_stats(setup, monkeypatch):
    host, _, model = setup
    mode(host, "active")

    def forbidden(*args, **kwargs):
        pytest.fail("local-only group entered a provider, weighting or delivery path")

    for owner, name in ((host.sovereign, "adjudicate"), (host, "_schedule_neural_embed"),
                        (host, "_send_owned"), (host.persona_engine, "submit"),
                        (host, "_flush_single_event"), (peer_bot_policy, "_sample")):
        monkeypatch.setattr(owner, name, forbidden)
    try:
        for mid, text, mentions in [("a", "助手，帮我看", [SELF]), ("b", "睡着了？", []),
                                     ("b", "睡着了？", [])]:
            item = event(text, *mentions, mid=mid, group="side")
            await host.on_group_message(item)
            assert item.call_llm and not item.replies_sent
            assert not item.get_extra("sovereign_peer_preview")
        assert host._metrics["peer_relation_shadow_only_seen"] == counts(host)["local_only"] == 2
        assert host._metrics["peer_relation_pending_followup"] == 1
        assert host._metrics["duplicate_ignored"] == 1
        assert not model.calls and not counts(host)["calls"] and not counts(host)["skipped"]
        assert not host.context.llm_prompts and not host.context.agent_prompts
        assert len(host._sessions[SIDE].dag.get_recent_nodes(0)) == 2
        assert not checks.independent(host, Box(unified_msg_origin="different:GroupMessage:side", group_id="side"))
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_concurrent_duplicate_only_reserves_one_call_and_weight_is_drawn_once(setup, monkeypatch):
    host, rt, model = setup
    entered, release = asyncio.Event(), asyncio.Event()
    original = model.llm_generate

    @wraps(original)
    async def delayed(**kwargs):
        assert not rt.state_lock.locked()
        entered.set()
        await release.wait()
        return await original(**kwargs)

    monkeypatch.setattr(model, "llm_generate", delayed)
    sample = Mock(return_value=0.)
    monkeypatch.setattr(peer_bot_policy, "_sample", sample)
    monkeypatch.setattr(host.arbiter, "evaluate", Mock(return_value=ArbitrationResult(True, .92, .6, "ok")))
    item = event("助手，这个办法我想再斟酌一下")
    task = asyncio.create_task(host.on_group_message(item))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        duplicate = event("助手，这个办法我想再斟酌一下")
        await host.on_group_message(duplicate)
        assert host._metrics["duplicate_ignored"] == 1
        sample.assert_not_called()
        release.set()
        await asyncio.wait_for(task, 4)
        assert len(model.calls) == counts(host)["calls"] == 1 and not counts(host)["would_save"]
        sample.assert_not_called()
        assert not item.replies_sent and not duplicate.replies_sent
        host.sovereign.prepare_for_turn.assert_awaited_once()
        # An explicitly targeted peer request consumes a single weight draw;
        # an excluded candidate must not buy a second questionnaire.
        sample.return_value = .99
        original_calls = len(model.calls)
        for _ in range(2):
            await host.on_group_message(event("请帮我看一看", OTHER, sender="peer", mid="peer-only"))
        sample.assert_called_once()
        assert len(model.calls) == original_calls
        host.sovereign.prepare_for_turn.assert_awaited_once()
    finally:
        release.set()
        await task
        await host.terminate()


@pytest.mark.asyncio
async def test_single_bounded_preview_and_no_hint_in_global_shadow(setup, monkeypatch):
    host, rt, model = setup
    mode(host, "active")
    host.shadow_mode = True
    now = host.time_service.time()
    for index in range(45):
        rt.dag.add_message(f"m{index}", f"u{index}", "此前的群消息", now - 45 + index)
    normal = peers.infer
    observed = []

    def inspect(history, node, bot, **kwargs):
        result = normal(history, node, bot, **kwargs)
        observed.append((len(history), kwargs["window"], kwargs["cache"], kwargs["top_k"]))
        assert len(result["candidates"]) <= 3
        return result

    monkeypatch.setattr(peers, "infer", inspect)
    try:
        for item in (event("请把资料发我", OTHER), event("新的话题", mid="more")):
            probe = await run(host, rt, item)
            assert not probe.filter_enabled and not probe.skipped
            assert "sovereign_peer_preview" not in item._extras
        assert observed == [(32, 12, 32, 3)] * 2
        assert len(model.calls) == counts(host)["calls"] == 2
        assert counts(host)["would_save"] == 1
    finally:
        await host.terminate()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["epoch", "stop", "recall", "boundary", "local_only"])
async def test_invalidation_while_jev_runs_never_releases_a_reply(setup, change, monkeypatch):
    host, rt, model = setup
    item = event("助手，这份资料我还拿不准")
    original = model.llm_generate

    @wraps(original)
    async def invalidate(**kwargs):
        if change == "epoch":
            rt.epoch += 1
        elif change == "stop":
            rt.topic_stop_revisions[ACTOR] = 1
        elif change == "recall":
            rt.recalled_id_set.add(item.message_id)
        elif change == "local_only":
            object.__setattr__(host._runtime_config, "peer_shadow_sessions", frozenset([UMO]))
            host.sovereign._allow = {"different_group"}
        else:
            monkeypatch.setattr(member_boundary, "dispatch_targets_current", lambda *_: False)
        return await original(**kwargs)

    monkeypatch.setattr(model, "llm_generate", invalidate)
    # The local gate now runs first. The questionnaire must never reopen a stale candidate.
    try:
        await host.on_group_message(item)
        assert len(model.calls) == 1 and item.call_llm
        host.sovereign.participation_veto.assert_not_awaited()
        host.sovereign.prepare_for_turn.assert_not_awaited()
        assert not item.replies_sent
    finally:
        await host.terminate()
