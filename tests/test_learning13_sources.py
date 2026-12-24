"""Synthetic native sources and local SQLite only."""
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.integrations import dynamics_learning as bridge
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core import member_commands, series_bridge
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.reply_projection import private_material
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.store import Store
from .test_expression_sources import SCOPE, approved_style, collect, group, message, recall  # noqa: F401


def linked(mid="1"):
    event, parsed = message(mid=mid)
    event.get_messages = lambda: [
        type("At", (), {"qq": 16})(),
        type("Reply", (), {"id": "900", "sender_id": "17"})(),
        type("Plain", (), {"text": "卧槽"})(),
    ]
    parsed.platform_mentions = ["18"]
    parsed.reply_to_id = "900"
    return event, parsed


@pytest.mark.parametrize("member", ["11", "16", "17", "18"])
@pytest.mark.asyncio
async def test_refusal_before_ingress_and_after_queue(group, member):
    host, rt, engine = group
    bridge.observe_expression_source(host, rt, *linked())
    row = engine.queue.get_nowait()[1]
    engine.store.set_local_privacy_mute(SCOPE, member, True)
    bridge.observe_expression_source(host, rt, *linked("2"))
    assert engine.queue.empty()
    await engine.consume_record(row)
    assert not engine.store.db.execute("SELECT 1 FROM profile_messages").fetchone()


@pytest.mark.parametrize("bad", ["group_id", "message_id", "platform", "quote", "author", "overflow"])
def test_reject_disagreeing_envelopes(group, bad):
    host, rt, engine = group
    event, parsed = linked()
    if bad == "platform":
        event.get_platform_id = lambda: "remote"
    elif bad == "quote":
        parsed.reply_to_id = "901"
    elif bad == "author":
        parsed.reply_sender_id = "19"
    elif bad == "overflow":
        event.get_messages = lambda: [type("At", (), {"qq": i})() for i in range(20, 37)]
    else:
        event.message_obj.raw_message = {bad: "999"}
    bridge.observe_expression_source(host, rt, event, parsed)
    assert engine.queue.empty()


@pytest.mark.asyncio
async def test_shared_failure_local_restart_and_global_stays_muted(group, monkeypatch, tmp_path):
    host, rt, engine = group
    engine._host_context = object()
    owner = NS(set_series_privacy_muted=AsyncMock(side_effect=OSError("offline")),
               get_series_privacy_muted=Mock(return_value={"muted": False, "scopes": []}))
    for mod in (member_commands, series_bridge):
        monkeypatch.setattr(mod.series_panels, "find_plugin_owner", lambda *a: owner)
    async def command(arg):
        return await member_commands.handle_learning_mute_command(
            engine, engine._host_context, scope=SCOPE, member="16", arg=arg)
    status = await command("开启")
    assert status["muted"] and not status["synced_core"]
    reopened = Store(tmp_path / "learning.sqlite3")
    try:
        assert reopened.is_local_privacy_muted(SCOPE, "16")
        assert not reopened.is_local_privacy_muted("remote:GroupMessage:42", "16")
    finally:
        reopened.close()
    owner.get_series_privacy_muted.return_value = {"muted": True, "scopes": ["global"]}
    assert (await command("关闭"))["muted"]
    assert not engine.store.is_local_privacy_muted(SCOPE, "16")
    assert owner.set_series_privacy_muted.await_count == 1
    owner.get_series_privacy_muted.side_effect = OSError("offline")
    assert engine.is_privacy_muted(SCOPE, "16")
    bridge.observe_expression_source(host, rt, *linked())
    assert engine.queue.empty()


@pytest.mark.asyncio
async def test_late_refusal_blocks_analysis_and_cached_style_then_exact_recall(group, tmp_path):
    host, rt, engine = group
    bridge.observe_expression_source(host, rt, *linked())
    await engine.consume_record(engine.queue.get_nowait()[1])
    sample, _, _ = await collect(group)
    persona = engine.current_personas[SCOPE]
    store = engine.store
    assert len(sample) == 30
    approved_style(store, sample)
    await engine.refresh()
    engine.expressions.manual = []
    request = dict(scope=SCOPE, persona=persona, persona_id="A", member="14", query="居然一发就中了！")
    assert "卧槽" in engine.expressions.wording(**request)
    assert set(engine.cache[0]["source_uids"]) >= {"16", "17", "18"}
    store.set_local_privacy_mute(SCOPE, "16", True)
    assert not engine.expressions.wording(**request)
    assert not engine.expressions.sources_allowed(SCOPE, sample)
    # Nine remaining rows no longer meet the ten-per-contributor minimum.
    assert len(store.expressions.sample(SCOPE, persona)[0]) == 20
    assert len(store.profiles.sources_for_events(SCOPE, persona, sample, include_expression=True)) == 29
    engine.invoke_model = AsyncMock()
    await engine.expressions.analyze(SCOPE, persona)
    engine.invoke_model.assert_not_awaited()
    store.set_local_privacy_mute(SCOPE, "16", False)
    assert len(store.expressions.sample(SCOPE, persona)[0]) == 30
    learner = host.sovereign.internal_learning
    await learner.observe_source_recall(recall("900", "19"))
    assert engine.cache[0]["active"]
    store.source_withdrawals.record("remote:GroupMessage:42", "17", "900")
    assert len(store.expressions.sample(SCOPE, persona)[0]) == 30
    await learner.observe_source_recall(recall("900", "17"))
    assert not engine.cache[0]["active"]
    reopened = Store(tmp_path / "learning.sqlite3")
    try:
        reopened.expressions.remember_self(SCOPE, "88")
        assert not reopened.entries()[0]["active"]
        assert len(reopened.expressions.sample(SCOPE, persona)[0]) == 20
        assert len(reopened.profiles.sources_for_events(SCOPE, persona, sample, include_expression=True)) == 29
        assert not reopened.source_withdrawals.record(SCOPE, "17", "900")
        assert reopened.db.execute("SELECT count(*) FROM profile_messages").fetchone()[0] == 30
    finally:
        reopened.close()


@pytest.mark.asyncio
async def test_parent_withdrawal_beats_queue(group):
    host, rt, engine = group
    bridge.observe_expression_source(host, rt, *linked())
    await host.sovereign.internal_learning.observe_source_recall(recall("900", "17"))
    await engine.consume_record(engine.queue.get_nowait()[1])
    assert not engine.store.db.execute("SELECT 1 FROM profile_messages").fetchone()


def test_private_identity_and_authorization(group):
    _, _, engine = group
    private = "p:FriendMessage:11"
    identity = dict(umo=private, platform="p", persona_id="A", instance_id="i")
    engine.current_personas[SCOPE] = "role"
    origin = engine.character_scopes[SCOPE, "role"] = dict(identity, umo=SCOPE)
    entry = dict(scope=SCOPE, persona="role", category="style", key="k", member="11",
                 active=True, expires=time.time()+90, id="1", proposal_id="p1", revision=1,
                 value="短句", source_uids=["11"], profile_policy=1, provenance_complete=True)
    engine.cache = [entry, dict(entry, id="2", proposal_id="p2", category="expression_example",
                                value={"situation": "测试词", "expression": "测试词"}),
                    dict(entry, id="3", proposal_id="p3", source_uids=["11", "12"])]
    def read(person="11", **overrides):
        return private_material(engine, private, "role", person, dict(identity, **overrides), "测试词")["items"]
    assert not read()
    engine.config["private_shared_group_sources"] = ["other:GroupMessage:42"]
    assert not read()
    engine.config["private_shared_group_sources"] = [SCOPE]
    assert [x["source_id"] for x in read()] == ["p1"]
    assert not read("12") and not read(platform="remote") and not read(persona_id="B")
    assert not read(instance_id="") and not read(umo=SCOPE)
    origin["platform"] = "remote"
    assert not read()
    origin["platform"] = "p"
    engine.store.set_local_privacy_mute(SCOPE, "11", True)
    assert not read()


def test_lookup_independent_of_trial_permission(group, tmp_path):
    from astrbot_plugin_sovereign.core.group_memory import GroupMemoryNotebook

    _, _, engine = group
    engine.cache = [dict(scope=SCOPE, persona="A", category="jargon", key="咕咕", member="",
                         active=True, expires=time.time()+90, id="1", proposal_id="p1", revision=1,
                         value="临时推迟", source_uids=["11"], provenance_complete=True)]
    request = dict(scope=SCOPE, member="11", baseline="b", host_version="1", query="咕咕是什么意思")
    assert "临时推迟" in engine.context(persona="A", **request)["context"]
    assert "临时推迟" not in engine.context(persona="B", **request)["context"]
    assert not GroupMemoryNotebook(tmp_path).try_use_slang(SCOPE, persona_id="A")


@pytest.mark.asyncio
async def test_binding_rejects_foreign_character_and_disabled_scope_can_revoke(group):
    host, rt, engine = group
    bridge.observe_expression_source(host, rt, *linked())
    row = engine.queue.get_nowait()[1]
    identity = row["expression_binding"]["context"]["character_scope"]
    identity["umo"] = "other:GroupMessage:42"
    await engine.consume_record(row)
    assert not engine.store.db.execute("SELECT 1 FROM profile_messages").fetchone()
    identity["umo"] = SCOPE
    await engine.consume_record(row)
    withdrawals = engine.store.source_withdrawals
    assert not withdrawals.record(SCOPE, "19", "900", authorized=False)
    assert withdrawals.record(SCOPE, "17", "900", authorized=False)
    assert not engine.store.profiles.sources_for_events(
        SCOPE, engine.current_personas[SCOPE], [{"message_id": "1"}], include_expression=True)
