"""Synthetic native events, local stores and an isolated series registry only."""
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.integrations import dynamics_learning as bridge
from astrbot_plugin_sovereign.core.series_privacy import SeriesPrivacyRegistry
from astrbot_plugin_sovereign.core.sovereign.learning_derive.host_main import LearningSubsystem
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core import member_commands, series_bridge
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.contract import candidate
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.native import private_projection
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.reply_projection import private_material
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.store import Conflict, Store
from .test_expression_sources import SCOPE, group, message, recall  # noqa: F401

OTHER = "q:GroupMessage:42"
ROLE = "role16"


def observed(mid="701", **context):
    return dict(schema_version=1, kind="observed", scope=SCOPE, persona=ROLE, member="11",
                turn_id="turn" + mid, message_id=mid, text="synthetic-only", baseline="b", host_version="v",
                baseline_threshold=0, mandatory=False, context=context)


def add_jargon(engine, mid="701", *, mentions=None, current=None):
    engine.current_personas[SCOPE] = ROLE
    event = dict(observed(mid, mentions=mentions or []), id="e" + mid)
    raw = dict(category="jargon", key="云团", member="", value="样本" + mid, reason="合成",
               evidence_ids=[event["id"]])
    store = engine.store
    p = store.propose(candidate(raw, [event], current), "human", "test")
    applied = store.apply(p["id"], "human:test", p["updated"])
    engine.cache = store.entries()
    return applied


def read(engine):
    return engine.context(scope=SCOPE, persona=ROLE, member="12", baseline="b", host_version="v", query="云团")


async def command(engine, arg, member="17", scope=SCOPE):
    return await member_commands.handle_learning_mute_command(
        engine, engine._host_context, scope=scope, member=member, arg=arg)


def owner_for(engine, monkeypatch, owner):
    engine._host_context = object()
    for module in (member_commands, series_bridge):
        monkeypatch.setattr(module.series_panels, "find_plugin_owner", lambda *args: owner)


@pytest.mark.asyncio
@pytest.mark.parametrize("who", ["11", "17", "18"])
async def test_live_registry_local_exit_blocks_queued_and_new_turns(group, monkeypatch, who):
    _, _, engine = group
    registry = SeriesPrivacyRegistry(None)
    owner = NS(get_series_privacy_muted=registry.get_muted, set_series_privacy_muted=registry.set_muted)
    owner_for(engine, monkeypatch, owner)
    row = observed(mentions=["17"], reply_sender_id="18", reply_to="700")
    assert engine.ingest(row)
    queued = engine.queue.get_nowait()[1]
    result = await command(engine, "开启", who)
    assert result["muted"] and result["synced_core"]
    assert registry.get_muted(SCOPE, who, "learning")["muted"]
    assert not registry.get_muted(OTHER, who, "learning")["muted"]
    assert not engine.is_privacy_muted(OTHER, who)
    await engine.consume_record(queued)
    assert not engine.store.db.execute("SELECT 1 FROM events").fetchone()
    assert not engine.ingest(row)
    registry.set_muted(SCOPE, who, True, scopes=["global"])
    assert (await command(engine, "关闭", who))["muted"]
    assert registry.get_muted(SCOPE, who, "learning")["scopes"] == ["global"]
    assert not engine.ingest(row)
    registry.set_muted(SCOPE, who, False, scopes=["global"])
    assert engine.ingest(row)


@pytest.mark.asyncio
async def test_cached_jargon_rechecks_all_participants_after_failed_sync(group, monkeypatch):
    _, _, engine = group
    add_jargon(engine, mentions=["17"])
    assert "样本701" in read(engine)["context"]
    owner = NS(get_series_privacy_muted=Mock(return_value={"muted": False, "scopes": []}),
               set_series_privacy_muted=AsyncMock(side_effect=OSError("offline")))
    owner_for(engine, monkeypatch, owner)
    assert not (await command(engine, "开启"))["synced_core"]
    owner.get_series_privacy_muted.reset_mock()
    assert engine.is_privacy_muted(SCOPE, "17")
    owner.get_series_privacy_muted.assert_not_called()
    assert "样本701" not in str(read(engine))
    assert not member_commands.query_group_jargon_list(engine, scope=SCOPE)["terms"]
    assert not (await command(engine, "关闭"))["muted"]
    assert "样本701" in read(engine)["context"]


@pytest.mark.asyncio
async def test_withdrawal_reaches_active_jargon_and_prevents_historical_restore(group, tmp_path):
    host, _, engine = group
    store = engine.store
    first = add_jargon(engine)
    second = add_jargon(engine, "702", current=engine.cache[0])
    revoke = host.sovereign.internal_learning.observe_source_recall
    await revoke(recall("701"))
    assert engine.cache[0]["active"] and "样本702" in str(read(engine))
    with pytest.raises(Conflict):
        store.restore_version(first["id"], "human:test")
    store.rollback(second["id"], "human:test")
    assert not store.entries()[0]["active"]
    add_jargon(engine, "703", current=store.entries()[0])
    await revoke(recall("703", "17"))
    assert engine.cache[0]["active"]
    await revoke(recall("703"))
    assert not engine.cache[0]["active"] and "样本703" not in str(read(engine))
    reopened = Store(tmp_path / "learning.sqlite3")
    try:
        assert not reopened.entries()[0]["active"]
        assert not reopened.source_withdrawals.record(SCOPE, "11", "703")
    finally:
        reopened.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["platform", "sender", "group", "missing", "unknown", "raw_group"])
async def test_mute_command_rejects_inconsistent_event(group, mode):
    host, _, engine = group
    sub = host.sovereign.internal_learning
    sub.context = None
    event, _ = message()
    event.get_platform_id = lambda: "q" if mode == "platform" else "p"
    event.get_group_id = lambda: "99" if mode == "group" else "42"
    event.message_obj.raw_message = {"group_id": "9" if mode == "raw_group" else "42",
                                     "user_id": "12" if mode == "sender" else "11"}
    if mode == "missing":
        del event.get_platform_id
    if mode == "unknown":
        event.get_sender_id = lambda: "unknown"
    event.plain_result = str
    results = [r async for r in LearningSubsystem.cmd_learning_mute(sub, event, "开启")]
    assert results and not engine.store.db.execute("SELECT 1 FROM member_privacy_mutes").fetchone()


@pytest.mark.asyncio
async def test_two_handles_and_nested_rollback_never_lose_local_refusal(group, tmp_path):
    _, _, engine = group
    store = engine.store
    other = Store(tmp_path / "learning.sqlite3")
    try:
        other.set_local_privacy_mute(SCOPE, "11", True)
        assert engine.is_privacy_muted(SCOPE, "11")
        with pytest.raises(RuntimeError):
            with store.transaction():
                store.set_local_privacy_mute(SCOPE, "11", False)
                raise RuntimeError("abort")
        assert engine.is_privacy_muted(SCOPE, "11")
        other.set_local_privacy_mute(SCOPE, "11", False)
        assert not engine.is_privacy_muted(SCOPE, "11")
    finally:
        other.close()


def test_series_internal_type_error_never_retried_without_scope(group, monkeypatch):
    _, _, engine = group

    def getter(*args):
        if len(args) == 3:
            raise TypeError("internal")
        return {"muted": False}

    owner = NS(get_series_privacy_muted=Mock(side_effect=getter))
    owner_for(engine, monkeypatch, owner)
    assert engine.is_privacy_muted(SCOPE, "11")
    assert owner.get_series_privacy_muted.call_count == 1
    owner.get_series_privacy_muted = lambda scope, member: {"muted": False}
    assert not engine.is_privacy_muted(SCOPE, "11")


@pytest.mark.parametrize("fault", ["instance", "member", "origin", "foreign", "sentinel", "mixed",
                                    "private_mute", "source_mute", "missing_sources", "incomplete"])
def test_both_private_paths_require_exact_identity_and_provenance(group, fault):
    _, _, engine = group
    private = "p:FriendMessage:11"
    identity = dict(umo=private, platform="p", persona_id="A", instance_id="i")
    member = "11"
    engine.current_personas[SCOPE] = ROLE
    origin = engine.character_scopes[SCOPE, ROLE] = dict(identity, umo=SCOPE)
    entry = dict(scope=SCOPE, persona=ROLE, category="style", key="k", member=member,
                 active=True, expires=9e10, id="1", proposal_id="p1", revision=1,
                 value="合成短句", source_uids=[member], profile_policy=1, provenance_complete=True)
    engine.cache = [entry]

    def both():
        return [private_material(engine, private, ROLE, member, identity)["items"],
                private_projection(engine, identity, member)]

    assert not any(both())
    engine.config["private_shared_group_sources"] = [SCOPE]
    assert all(both())
    if fault == "instance":
        origin["instance_id"] = "i2"
    elif fault == "member":
        identity["umo"] = private = "p:FriendMessage:22"
    elif fault == "origin":
        origin["umo"] = OTHER
    elif fault == "foreign":
        origin["platform"] = "q"
    elif fault == "sentinel":
        origin["persona_id"] = identity["persona_id"] = "__none__"
    elif fault == "mixed":
        entry["source_uids"].append("22")
    elif fault == "missing_sources":
        del entry["source_uids"]
    elif fault == "incomplete":
        entry["provenance_complete"] = False
    else:
        engine.store.set_local_privacy_mute(SCOPE if fault == "source_mute" else private, member, True)
    assert not any(both())



@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["allowed", "refused", "late", "recalled", "other_platform", "missing"])
async def test_merge_adapter_resolves_id_only_quote_in_exact_scope(group, mode):
    host, rt, engine = group
    if mode != "missing":
        bridge.observe_expression_source(host, rt, *message("17", "700", "合成引用"))
        await engine.consume_record(engine.queue.get_nowait()[1])
    if mode in {"refused", "other_platform"}:
        engine.store.set_local_privacy_mute(OTHER if mode == "other_platform" else SCOPE, "17", True)
    node = NS(msg_id="701", user_id="11", text="合成回复", reply_to_id="700",
              timestamp=time.time(), metadata={"sender_name": "sample"})
    rt.dag.get_node = lambda mid: node if mid == "701" else None
    bridge.begin_merge(host, rt, node, None, SCOPE, host.sovereign.learning_persona(), addressed=True)
    if mode in {"refused", "missing"}:
        assert engine.queue.empty()
        return
    event = engine.queue.get_nowait()[1]
    assert event["context"]["verified_quotes"] == {"700": "17"}
    if mode == "late":
        await command(engine, "开启")
    if mode == "recalled":
        await host.sovereign.internal_learning.observe_source_recall(recall("700", "17"))
    await engine.consume_record(event)
    stored = engine.store.events(SCOPE, event["persona"])
    assert bool(stored) == (mode in {"allowed", "other_platform"})
    if stored:
        assert not engine.store.source_withdrawals.has_withdrawn(SCOPE, stored)
        await host.sovereign.internal_learning.observe_source_recall(recall("700", "17"))
        assert engine.store.source_withdrawals.has_withdrawn(SCOPE, stored)


@pytest.mark.asyncio
async def test_actual_command_blocks_only_this_group_and_rejects_ambiguous_series(group, monkeypatch):
    host, _, engine = group
    sub = host.sovereign.internal_learning
    owner = NS(get_series_privacy_muted=Mock(return_value={"muted": False, "scopes": ["global"]}),
               set_series_privacy_muted=AsyncMock(return_value={"ok": True}))
    owner_for(engine, monkeypatch, owner)
    sub.context = engine._host_context
    event, _ = message()
    event.get_platform_id = lambda: "p"
    event.get_group_id = lambda: "42"
    event.plain_result = str
    assert [r async for r in LearningSubsystem.cmd_learning_mute(sub, event, "开启")]
    assert engine.store.is_local_privacy_muted(SCOPE, "11")
    assert not engine.store.is_local_privacy_muted(OTHER, "11")
    assert [r async for r in LearningSubsystem.cmd_learning_mute(sub, event, "关闭")]
    assert engine.is_privacy_muted(SCOPE, "11")
    assert owner.set_series_privacy_muted.await_count == 1


def test_preexisting_tombstone_filters_old_active_entry_on_reload(group, tmp_path):
    _, _, engine = group
    add_jargon(engine)
    with engine.store.transaction():
        engine.store.db.execute("INSERT INTO withdrawn_review_sources VALUES(?,?,?)", (SCOPE, "11", "701"))
    reopened = Store(tmp_path / "learning.sqlite3")
    try:
        assert not reopened.entries()[0]["active"]
        assert not reopened.entries_for_scope(SCOPE)[0]["active"]
    finally:
        reopened.close()


def test_review_and_apply_recheck_muted_participant(group):
    _, _, engine = group
    engine.current_personas[SCOPE] = ROLE
    event = dict(observed(mentions=["17"]), id="review16")
    raw = dict(category="jargon", key="云团", member="", value="测试含义", reason="合成",
               evidence_ids=["review16"])
    proposal = engine.store.propose(candidate(raw, [event], None), "llm", "test")
    assert engine.review_item(proposal).context.evidence_authorized
    engine.store.set_local_privacy_mute(SCOPE, "17", True)
    assert not engine.review_item(proposal).context.evidence_authorized
    with pytest.raises(ValueError, match="muted"):
        engine.validate_apply(proposal, "human:test")


@pytest.mark.parametrize("bad", [
    {"character_scope": {"platform": "q", "umo": SCOPE}}, {"character_scope": {"umo": OTHER}},
    {"mentions": [None]}, {"mentions": "17"}, {"verified_quotes": {"700": "18"}},
    {"message_ids": ["1"], "reply_to_ids": ["700", "701"]},
])
def test_invalid_dynamics_identity_never_queued(group, bad):
    _, _, engine = group
    assert not engine.ingest(observed(**bad))
    assert engine.queue.empty()



@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["before_send", "after_send", "withdraw", "cached_source"])
async def test_analysis_keeps_exact_payload_subjects_across_awaits(group, monkeypatch, stage):
    _, _, engine = group
    if stage == "cached_source":
        add_jargon(engine, "905", mentions=["17"])
    for mid, member in [("810", "11"), ("811", "12")]:
        raw = dict(observed(mid), member=member, mandatory=True)
        assert engine.ingest(raw)
        await engine.consume_record(engine.queue.get_nowait()[1])
    original = engine.character_context_for

    def change_during_assembly(*args):
        if stage in {"before_send", "cached_source"}:
            engine.store.set_local_privacy_mute(SCOPE, "17" if stage == "cached_source" else "11", True)
        return original(*args)

    async def model(*args):
        if stage == "after_send":
            engine.store.set_local_privacy_mute(SCOPE, "11", True)
        if stage == "withdraw":
            engine.store.source_withdrawals.record(SCOPE, "11", "810")
        return {"proposals": []}

    monkeypatch.setattr(engine, "character_context_for", change_during_assembly)
    engine.call_model = AsyncMock(side_effect=model)
    with pytest.raises(ValueError, match="invalidated"):
        await engine.analyze(SCOPE, ROLE)
    assert engine.call_model.await_count == int(stage in {"after_send", "withdraw"})
    assert not engine.store.db.execute("SELECT 1 FROM proposals WHERE state='pending'").fetchone()


@pytest.mark.asyncio
async def test_expression_binding_cannot_change_platform_in_queue(group):
    host, rt, engine = group
    bridge.observe_expression_source(host, rt, *message())
    row = engine.queue.get_nowait()[1]
    row["expression_binding"]["context"]["character_scope"]["platform"] = "q"
    await engine.consume_record(row)
    assert not engine.store.db.execute("SELECT 1 FROM profile_messages").fetchone()
