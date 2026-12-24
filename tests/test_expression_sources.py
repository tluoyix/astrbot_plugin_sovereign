"""Synthetic group ingress, evidence isolation and OneBot withdrawal."""
from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.integrations import dynamics_learning as bridge
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.contract import candidate, encode
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.profiles import native_message
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.model_projection import (
    build_batch_review_payload, build_single_review_payload, project_event_for_model,
)
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.engine import Engine
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.store import Conflict, Store
from astrbot_plugin_sovereign.core.sovereign.learning_derive.host_main import LearningSubsystem
from astrbot_plugin_sovereign.main import SovereignPlugin

SCOPE = "p:GroupMessage:42"


class Box(SimpleNamespace):
    pass


@pytest.fixture
def group(tmp_path):
    store = Store(tmp_path / "learning.sqlite3")
    engine = Engine(store, {"enabled": True, "sessions": [SCOPE], "expression_style_enabled": True}, None)
    learner = Box(engine=engine, ready=True, closed=False, learning_capabilities=lambda: {},
                  get_learning_context=lambda **_: {}, ingest_dynamics_event=engine.ingest)
    learner.observe_source_recall = lambda ev: LearningSubsystem.observe_source_recall(learner, ev)
    host = Box(
        _shutting_down=False, enabled=True, _sessions={}, shadow_mode=False,
        is_runtime_scope_enabled=lambda rt: True, is_session_shadow_mode=lambda *a, **kw: False,
        _persona_mode=lambda: False, _turn_config_identity=lambda: "cfg",
        _runtime_config=Box(peer_bot_ids={"99"}, decision_backend="rules", reply_probability_threshold=50),
        sovereign=Box(internal_learning=learner, cfg={"mode": "takeover"}, _permitted=lambda scope: True,
                      learning_persona=lambda: Box(persona_id="A", prompt="persona")),
    )
    runtime = Box(umo=SCOPE, session_key=SCOPE, scope_kind="group", group_id="42", bot_id="88", epoch=0,
                  is_recalled=lambda mid: False, dag=Box(get_node=lambda mid: None))
    try:
        yield host, runtime, engine
    finally:
        store.close()


def message(uid="11", mid="1", content="卧槽"):
    event = Box(unified_msg_origin=SCOPE, get_messages=lambda: [], get_sender_id=lambda: uid,
                message_obj=Box(self_id="88", message_id=mid), get_message_str=lambda: content)
    parsed = Box(group_id="42", sender_id=uid, message_id=mid, reply_to_id="", reply_to="",
                 has_media=False, has_poke=False, is_command=False, text=content)
    return event, parsed


@pytest.mark.asyncio
async def test_group_hook_captures_once_before_debounce_and_never_for_commands(group, monkeypatch):
    from .test_plugin_lifecycle import MockEvent, _plugin

    host, _, engine = group
    plugin = _plugin({"debounce_base_cooldown": 30.0})
    owner = plugin.sovereign

    async def no_response(_):
        if False:
            yield

    plugin.sovereign = host.sovereign
    plugin.sovereign.merge_enabled = lambda: True
    monkeypatch.setitem(owner.cfg, "dry_run", False)
    plugin.sovereign.merge_override = owner.merge_override
    plugin.sovereign.discard_exit_request = Mock(wraps=owner.discard_exit_request)
    plugin.sovereign.prepare_for_turn = AsyncMock()
    plugin.sovereign.command_only = plugin.sovereign.adjudicate = no_response
    monkeypatch.setattr(plugin, "_persona_mode", lambda: False)
    try:
        for mid, text in (("1", "我悟了"), ("1", "我悟了"), ("2", "/统御")):
            ev = MockEvent(text, sender_id="11", group_id="42", message_id=mid, self_id="88")
            ev.unified_msg_origin = SCOPE
            ev.get_message_str = lambda: ev.message_str
            await plugin.on_group_message(ev)
            assert not ev.replies_sent
        assert plugin.sovereign.discard_exit_request.called
        plugin.sovereign.prepare_for_turn.assert_not_awaited()
        assert engine.queue.qsize() == 1
        assert engine.queue.get_nowait()[1]["text"] == "我悟了"
    finally:
        plugin.sovereign = owner
        await plugin.terminate()


def recall(mid="1", uid="11"):
    return Box(
        unified_msg_origin=SCOPE, get_platform_name=lambda: "aiocqhttp", get_platform_id=lambda: "p",
        get_sender_id=lambda: uid, get_group_id=lambda: "42",
        message_obj=Box(raw_message={"post_type": "notice", "notice_type": "group_recall",
                                    "group_id": "42", "user_id": uid, "message_id": mid}),
    )


async def collect(group, base=0, *, reply_to=""):
    host, rt, engine = group
    rows = []
    for i in range(30):
        event, parsed = message(str(11 + i % 3), str(i + 1 + base))
        if i == 0 and reply_to:
            reply = type("Reply", (), {"id": reply_to})()
            plain = type("Plain", (), {"text": "卧槽"})()
            event.get_messages = lambda: [reply, plain]
            parsed.reply_to_id = reply_to
        bridge.observe_expression_source(host, rt, event, parsed)
        token, row = engine.queue.get_nowait()
        assert token == engine.scope_token(SCOPE) and row["kind"] == "native_source"
        row["created"] -= 86400 if i < 15 else 0
        rows.append(row)
    await engine.consume_batch([*rows, rows[0]])
    key = engine.current_personas[SCOPE]
    return engine.store.expressions.sample(SCOPE, key)


@pytest.mark.asyncio
async def test_non_reply_messages_are_verified_once_for_expression_only(group):
    _, _, engine = group
    sample, parents, frontier = await collect(group)
    assert len(sample) == frontier == 30 and not parents
    assert all(s["context"]["source_verified"] and s["text"] == "卧槽" for s in sample)
    key = engine.current_personas[SCOPE]
    assert engine.resolve_persona_id(SCOPE, key) == "A"
    assert not engine.store.expressions.sample(SCOPE, "other")[0]
    assert not engine.store.expressions.sample("p:GroupMessage:43", key)[0]
    assert not engine.store.profiles.sources(SCOPE, key)
    assert not engine.store.profiles.sources_for_events(SCOPE, key, sample)
    assert not engine.store.profiles.proposals(SCOPE, key)
    assert not engine.store.events(SCOPE, key)
    assert not engine.store.batches(1)


@pytest.mark.asyncio
async def test_parent_outside_balanced_sample_available_only_for_expression(group):
    host, rt, engine = group
    bridge.observe_expression_source(host, rt, *message("14", "905", "居然一发就中了！"))
    await engine.consume_record(engine.queue.get_nowait()[1])
    sample, parents, _ = await collect(group, reply_to="905")
    assert [p["message_id"] for p in parents] == ["905"]
    assert "905" not in {r["message_id"] for r in sample}
    assert not engine.store.profiles.sources_for_events(SCOPE, engine.current_personas[SCOPE], parents)


@pytest.mark.parametrize("condition", [
    "disabled", "dry_run", "shadow", "session_shadow", "global_shadow", "group", "allow",
    "media", "poke", "command", "prefix", "self", "peer", "missing_id", "different_id", "muted",
    "silence", "boundary", "scope", "recall", "empty_persona", "muted_quote", "muted_mention", "observer",
])
def test_excluded_sources_never_enter_queue(group, condition):
    host, rt, engine = group
    event, parsed = message({"self": "88", "peer": "99"}.get(condition, "11"))
    if condition == "disabled":
        engine.config["expression_style_enabled"] = False
    elif condition == "dry_run":
        host.sovereign.cfg["dry_run"] = True
    elif condition == "shadow":
        host.sovereign.cfg["mode"] = "shadow"
    elif condition == "session_shadow":
        host.is_session_shadow_mode = lambda *a, **kw: True
    elif condition == "global_shadow":
        host.shadow_mode = True
    elif condition == "group":
        host.is_runtime_scope_enabled = lambda _: False
    elif condition == "allow":
        host.sovereign._permitted = lambda _: False
    elif condition == "media":
        parsed.has_media = True
    elif condition == "poke":
        parsed.has_poke = True
    elif condition == "command":
        parsed.is_command = True
    elif condition == "prefix":
        event.get_message_str = lambda: "/foo"
    elif condition == "missing_id":
        parsed.message_id = ""
    elif condition == "different_id":
        event.message_obj.message_id = "2"
    elif condition == "muted":
        engine.is_privacy_muted = lambda *_: True
    elif condition == "observer":
        host._runtime_config.peer_shadow_sessions = {SCOPE}
    elif condition in {"muted_quote", "muted_mention"}:
        engine.is_privacy_muted = lambda _, uid: uid == "16"
        if condition == "muted_quote":
            parsed.reply_sender_id = "16"
        else:
            parsed.platform_mentions = ["16"]
    elif condition == "silence":
        event._sovereign_boundary_silence = True
    elif condition == "boundary":
        host._runtime_config.autonomous_blocking_required = True
    elif condition == "scope":
        event.unified_msg_origin = "other:GroupMessage:42"
    elif condition == "recall":
        rt.is_recalled = lambda _: True
    elif condition == "empty_persona":
        host.sovereign.learning_persona = lambda: Box(persona_id="", prompt="")
    bridge.observe_expression_source(host, rt, event, parsed)
    assert engine.queue.empty()


@pytest.mark.asyncio
async def test_persona_snapshot_binds_native_source_without_another_observation(group):
    host, rt, engine = group
    host._persona_mode = lambda: True
    event, parsed = message()
    bridge.observe_expression_source(host, rt, event, parsed)
    assert engine.queue.empty()
    turn = Box(session_key=SCOPE, author="11", text=parsed.text, messages=[parsed], wake_kind="none",
               mandatory_reply=False)
    item = Box(context=turn, events=[event], shadow=False, private_direct=False)
    persona = Box(persona_id="B", prompt="actual")
    bridge.begin(host, rt, item, persona)
    assert engine.queue.qsize() == 2
    rows = [engine.queue.get_nowait()[1] for _ in range(2)]
    assert [row["kind"] for row in rows] == ["observed", "native_source"]
    await engine.consume_batch(rows)
    key = bridge.scope_for(host, turn, persona)["persona"]
    assert engine.store.expressions.sample(SCOPE, key)[2] == 1
    assert len(engine.store.events(SCOPE, key)) == 1


def approved_style(store, sample, label="短句"):
    ids = [row["id"] for row in sample]
    raw = {"category": "expression_style", "key": "group_expression_style", "member": "",
           "reason": "离线测试", "evidence_ids": ids, "value": {"sample_ids": ids, "traits": [
               {"kind": "length", "observation": label, "guidance": label, "source_ids": ids[:3]},
           ], "expressions": [{"situation": "表达惊叹", "phrase": "卧槽", "source_ids": ids}]}}
    p = store.propose(candidate(raw, sample, None), "llm", "test")
    p = store.review(p["id"], {"verdict": "approve", "risks": [], "reason": "OK"}, "llm:test", p["updated"])
    return store.apply(p["id"], "system:test", p["updated"])


@pytest.mark.asyncio
async def test_recall_expires_only_exact_active_style_without_a_live_runtime(group):
    host, _, engine = group
    sample, _, frontier = await collect(group)
    store = engine.store
    p = approved_style(store, sample)
    await engine.refresh()
    engine.expressions.manual = []
    request = dict(scope=SCOPE, persona=engine.current_personas[SCOPE], persona_id="A", member="14",
                   query="居然一发就中了！")
    assert "卧槽" in engine.expressions.wording(**request)
    assert engine.cache[0]["active"]
    assert store.expressions.reserve(SCOPE, "A", frontier, time.time())
    bad = recall()
    bad.get_platform_id = lambda: "not-p"
    for notice in (bad, recall(uid="12"), recall(mid="999")):
        await SovereignPlugin.on_platform_recall_notice(host, notice)
        assert engine.cache[0]["active"]
    await SovereignPlugin.on_platform_recall_notice(host, recall())
    assert not engine.cache[0]["active"] and engine.cache[0]["revision"] == 2
    assert not engine.expressions.wording(**request)
    assert not store.entries()[0]["active"]
    assert store.get(p["id"])["state"] == "archived"
    assert store.expressions.reserve(SCOPE, "A", frontier, time.time())
    await SovereignPlugin.on_platform_recall_notice(host, recall())
    assert engine.cache[0]["revision"] == 2


@pytest.mark.asyncio
async def test_recalled_history_cannot_replace_newer_version_or_revive_on_rollback(group):
    host, _, engine = group
    sample, _, _ = await collect(group)
    store = engine.store
    old = approved_style(store, sample)
    newer, _, _ = await collect(group, base=100)
    assert "1" not in {s["message_id"] for s in newer}
    current = approved_style(store, newer, "另一种表达")
    await engine.refresh()
    await SovereignPlugin.on_platform_recall_notice(host, recall())
    assert engine.cache[0]["active"] and engine.cache[0]["proposal_id"] == current["id"]
    with pytest.raises(Conflict):
        store.restore_version(old["id"], "human:test")
    store.rollback(current["id"], "human:test")
    assert not store.entries()[0]["active"]


@pytest.mark.asyncio
async def test_recall_before_consumer_wins(group):
    host, rt, engine = group
    bridge.observe_expression_source(host, rt, *message())
    await SovereignPlugin.on_platform_recall_notice(host, recall())
    await engine.consume_record(engine.queue.get_nowait()[1])
    assert engine.store.expressions.sample(SCOPE, engine.current_personas[SCOPE])[2] == 0


@pytest.mark.parametrize("kind", [
    "getter_self", "raw_self", "sender_disagrees", "conflicting_self", "missing_self",
    "message_sent", "parsed_self", "runtime_changed", "sent_id", "spaces",
])
def test_own_and_ambiguous_envelopes_never_enter_learning(group, kind):
    host, rt, engine = group
    event, parsed = message(" 88 " if kind == "spaces" else "11")
    obj = event.message_obj
    if kind == "getter_self":
        obj.self_id = ""
        event.get_self_id = lambda: 11
    elif kind == "raw_self":
        obj.raw_message = {"self_id": 88, "user_id": 88}
    elif kind == "sender_disagrees":
        obj.raw_message = {"user_id": 11, "sender": {"user_id": 88}}
    elif kind == "conflicting_self":
        event.get_self_id = lambda: 77
    elif kind == "missing_self":
        obj.self_id = None
    elif kind == "message_sent":
        obj.raw_message = {"post_type": "message_sent", "user_id": 11}
    elif kind == "parsed_self":
        parsed.self_id = "11"
    elif kind == "runtime_changed":
        rt.bot_id = "77"
    elif kind == "sent_id":
        rt.sent_id_set = {"1"}
    bridge.observe_expression_source(host, rt, event, parsed)
    assert engine.queue.empty()
    if kind not in {"sent_id", "runtime_changed", "parsed_self"}:
        assert native_message(event) is None


def test_reply_to_self_only_learns_the_members_own_words(group):
    from astrbot.core.message.components import Plain, Reply
    host, rt, engine = group
    event, parsed = message(content="卧槽 我悟了")
    quoted = Reply(id="200", sender_id=88, message_str="卧槽", chain=[Plain("卧槽")])
    parsed.reply_sender_id, parsed.reply_to_id = "88", "200"
    rt.sent_id_set = {"200"}
    event.get_messages = lambda: [quoted]
    bridge.observe_expression_source(host, rt, event, parsed)
    assert engine.queue.empty()
    event.get_messages = lambda: [quoted, Plain("我悟了")]
    bridge.observe_expression_source(host, rt, event, parsed)
    assert engine.queue.get_nowait()[1]["text"] == "我悟了"


def test_late_loopback_does_not_bind_a_persona_turn(group):
    host, rt, engine = group
    host._persona_mode = lambda: True
    event, parsed = message()
    bridge.observe_expression_source(host, rt, event, parsed)
    assert hasattr(event, "_sovereign_expression_source")
    rt.sent_id_set = {"1"}
    turn = Box(session_key=SCOPE, author="11", text=parsed.text, messages=[parsed], wake_kind="none",
               mandatory_reply=False)
    item = Box(context=turn, events=[event], shadow=False, private_direct=False)
    bridge.begin(host, rt, item, Box(persona_id="B", prompt="actual"))
    assert engine.queue.empty()


@pytest.mark.asyncio
async def test_bot_cannot_contribute_even_through_queue_or_raw_store(group):
    host, rt, engine = group
    bridge.observe_expression_source(host, rt, *message())
    original = engine.queue.get_nowait()[1]
    forged = {**original, "member": "88", "expression_binding": {**original["expression_binding"], "member": "88"}}
    assert not engine.capture_expression(forged, forged["expression_binding"], "A")
    await engine.consume_record(forged)
    engine.store.profiles.observe(forged)
    key = engine.current_personas[SCOPE]
    assert engine.store.expressions.sample(SCOPE, key) == ([], [], 0)
    assert not engine.store.expressions.phrase_counts(SCOPE, [key], {"卧槽"})


@pytest.mark.asyncio
async def test_old_bot_messages_and_delivery_echoes_do_not_boost_popularity_or_reach_model(group):
    _, _, engine = group
    sample, _, _ = await collect(group, reply_to="echo-0")
    key = engine.current_personas[SCOPE]
    store = engine.store
    # Simulate legacy rows, including a loopback mislabelled as an ordinary member.
    with store.transaction():
        for author in ("88", "14"):
            for i in range(100):
                mid = ("me-" if author == "88" else "echo-") + str(i)
                row = {**sample[0], "member": author, "message_id": mid, "id": "old-" + mid}
                store.db.execute("INSERT INTO profile_messages VALUES(?,?,?,?,?,?)",
                                 (SCOPE, key, mid, author, time.time(), encode(row)))
                if author == "14":
                    store.expressions.delivered({**row, "reply": {"message_id": mid, "delivered": True,
                                                                  "text": "卧槽"}}, [])
    clean, parents, _ = store.expressions.sample(SCOPE, key)
    assert len(clean) == 30 and not parents
    assert store.expressions.phrase_counts(SCOPE, [key], {"卧槽"}) == {
        "11": {"卧槽": 10}, "12": {"卧槽": 10}, "13": {"卧槽": 10},
    }
    calls = []
    async def model(role, instruction, data):
        calls.append(role)
        assert data["statistics"]["messages"] == 30
        assert {r["member"] for r in data["sample"]} == {"11", "12", "13"}
        assert not data["parents"]
        return {"style": None}
    engine.call_model = model
    engine.config["situational_only"] = True
    await engine.expressions.analyze(SCOPE, key)
    assert calls == ["analysis_provider"]


@pytest.mark.asyncio
async def test_own_account_excludes_old_approved_and_cached_sources_only_in_its_scope(group):
    _, _, engine = group
    sample, _, _ = await collect(group)
    approved_style(engine.store, sample)
    await engine.refresh()
    engine.expressions.manual = []
    query = dict(scope=SCOPE, persona=engine.current_personas[SCOPE], persona_id="A", member="14",
                 query="居然一发就中了！")
    engine.store.expressions.remember_self("p:GroupMessage:43", "11")
    assert engine.expressions.sources_allowed(SCOPE, sample)
    assert "卧槽" in engine.expressions.wording(**query)
    engine.store.expressions.remember_self(SCOPE, "11")
    assert not engine.expressions.sources_allowed(SCOPE, sample)
    assert not engine.expressions.wording(**query)
    assert not engine.store.expressions.phrase_counts(SCOPE, [query["persona"]], {"卧槽"}).get("11")
    await engine.purge(SCOPE)
    assert not engine.store.expressions.own_ids(SCOPE)
    assert engine.store.expressions.own_ids("p:GroupMessage:43") == {"11"}


def test_learning_and_single_and_batch_review_omit_generated_reply_text():
    row = {"scope": SCOPE, "id": "e1", "message_id": "1", "member": "11", "text": "群友原话",
           "reply": {"text": "助手自己的口头禅", "message_id": "d1", "delivered": True}}
    proposal = {"id": "p1", "scope": SCOPE, "persona": "A", "evidence": [row]}
    for data in (project_event_for_model(row), build_single_review_payload(proposal),
                 build_batch_review_payload(SCOPE, "A", [proposal])):
        assert "助手自己的口头禅" not in str(data) and "群友原话" in str(data)
        assert "d1" in str(data)
    assert row["reply"]["text"] == "助手自己的口头禅"


@pytest.mark.asyncio
async def test_previously_approved_echo_is_ignored_by_id_without_deleting_history(group):
    _, _, engine = group
    sample, _, _ = await collect(group)
    approved_style(engine.store, sample)
    engine.expressions.manual = []
    key = engine.current_personas[SCOPE]
    await engine.refresh()
    assert "卧槽" in engine.expressions.wording(SCOPE, key, "A", "14", "惊叹")
    engine.store.expressions.delivered({**sample[0], "reply": {
        "message_id": sample[0]["message_id"], "delivered": True, "text": "普通回复"}}, [])
    assert not engine.expressions.sources_allowed(SCOPE, sample)
    for scope in (SCOPE, None):
        await engine.refresh(scope=scope)
        assert not engine.expressions.wording(SCOPE, key, "A", "14", "惊叹")
        assert engine.cache[0]["active"] and not engine.cache[0]["provenance_complete"]


@pytest.mark.asyncio
async def test_restart_waits_for_account_and_never_weights_own_cached_turns(group, monkeypatch):
    from astrbot_plugin_sovereign.core.sovereign.learning_derive.core import phrasing
    _, _, engine = group
    await collect(group)
    key = engine.current_personas[SCOPE]
    restarted = Engine(engine.store, {**engine.config, "situational_only": True}, AsyncMock())
    store = restarted.store.expressions
    monkeypatch.setattr(store, "_self_ids", {})
    await restarted.expressions.analyze(SCOPE, key)
    restarted.call_model.assert_not_awaited()
    assert not store.sample(SCOPE, key)[0]
    assert not store.phrase_counts(SCOPE, [key], {"卧槽"})
    store.remember_self(SCOPE, "88")
    assert len(store.sample(SCOPE, key)[0]) == 30
    learned = restarted.expressions
    learned.manual = phrasing.parse_examples(["表达惊叹 → 卧槽、我去"])
    learned.frequency[(SCOPE, "A")] = (time.time() + 600, {"88": {"我去": 10000}, "12": {"卧槽": 2}})
    draw = Mock(wraps=phrasing._draw)
    monkeypatch.setattr(phrasing, "_draw", draw)
    assert learned.wording(SCOPE, key, "A", "11", "表达惊叹")
    assert draw.call_args.args[1] == {"卧槽": 2}
