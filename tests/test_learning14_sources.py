import json

import pytest

from astrbot_plugin_sovereign.core.integrations import dynamics_learning as bridge
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.history_preview import preview_expression_history
from .test_expression_sources import SCOPE, approved_style, collect, group, message  # noqa: F401
from .test_learning13_sources import linked


@pytest.mark.asyncio
async def test_purge_preview_observes_exact_evidence_without_mutation(group):
    host, rt, engine = group
    bridge.observe_expression_source(host, rt, *linked())
    await engine.consume_record(engine.queue.get_nowait()[1])
    sample, _, _ = await collect(group)
    store = engine.store
    persona = engine.current_personas[SCOPE]
    approved_style(store, sample)
    store.set_local_privacy_mute(SCOPE, "17", True)
    before = store.db.total_changes
    def preview(uid, scope=SCOPE, role=persona):
        return preview_expression_history(store, scope=scope, persona=role, member=uid)
    store.db.execute("PRAGMA query_only=ON")
    try:
        for uid in ("16", "17", "18"):
            result = preview(uid)
            assert result["preview_only"] and not result["deletion_allowed"]
            counts = result["counts"]
            for table in ("profile_messages", "proposals", "entries"):
                assert counts[table] == dict(direct=0, associated=1, review=0)
            assert all(v not in json.dumps(result, ensure_ascii=False)
                       for v in ("卧槽", "900", SCOPE, uid, persona))
        assert preview("11")["counts"]["profile_messages"]["direct"] == 10
        for result in (preview("17", "q:GroupMessage:42"), preview("17", role="other"), preview("99")):
            assert not any(sum(c.values()) for c in result["counts"].values())
        for args in (("",), ("unknown",), ("17", "42"), ("17", SCOPE, "__none__")):
            with pytest.raises(ValueError):
                preview(*args)
        assert store.db.total_changes == before
        assert store.is_local_privacy_muted(SCOPE, "17")
    finally:
        store.db.execute("PRAGMA query_only=OFF")


@pytest.mark.asyncio
async def test_unresolved_or_mixed_history_requires_review(group):
    _, _, engine = group
    sample, _, _ = await collect(group, reply_to="910")
    store = engine.store
    approved_style(store, sample)
    role = engine.current_personas[SCOPE]
    result = preview_expression_history(store, scope=SCOPE, persona=role, member="11")
    for table in ("profile_messages", "proposals", "entries"):
        assert result["counts"][table]["review"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["muted", "conflict", "late", "withdrawn", "other_platform", "series"])
async def test_id_only_parent_resolved_from_same_verified_persona(group, mode, monkeypatch):
    host, rt, engine = group
    store = engine.store
    bridge.observe_expression_source(host, rt, *message("14", "900", "原话"))
    await engine.consume_record(engine.queue.get_nowait()[1])
    role = engine.current_personas[SCOPE]
    if mode in ("muted", "other_platform"):
        store.set_local_privacy_mute(SCOPE if mode == "muted" else "q:GroupMessage:42", "14", True)
    if mode == "series":
        from astrbot_plugin_sovereign.core.sovereign.learning_derive.core import engine as engine_module
        monkeypatch.setattr(engine_module, "is_member_privacy_muted",
                            lambda context, scope, uid, policy: uid == "14" and scope == SCOPE)
    if mode == "withdrawn":
        store.source_withdrawals.record(SCOPE, "14", "900")
    event, parsed = message()
    parsed.reply_to_id = "900"
    if mode == "conflict":
        parsed.reply_sender_id = "19"
    bridge.observe_expression_source(host, rt, event, parsed)
    await engine.consume_record(engine.queue.get_nowait()[1])
    def sources():
        return store.profiles.sources_for_events(SCOPE, role, [{"message_id": "1"}], include_expression=True)
    if mode in ("conflict", "muted", "withdrawn", "series"):
        assert not store.db.execute("SELECT 1 FROM profile_messages WHERE source_id='1'").fetchone()
        assert not sources()
        return
    assert sources()["1"]["context"]["reply_sender_id"] == "14"
    if mode == "late":
        # Older rows did not duplicate the quoted sender in mentions.
        with store.db:
            store.db.execute("UPDATE profile_messages SET body=json_remove(body,'$.context.mentions')")
        related = {}
        store.expressions.phrase_counts(SCOPE, [role], ["卧槽"], related=related)
        assert "14" in related["11"]
        store.set_local_privacy_mute(SCOPE, "14", True)
        assert not sources()


@pytest.mark.parametrize("bad", ["16", ["unknown"], [None], [False]])
def test_malformed_mentions_cannot_silently_drop_participants(group, bad):
    host, rt, engine = group
    event, parsed = message()
    parsed.platform_mentions = bad
    bridge.observe_expression_source(host, rt, event, parsed)
    assert engine.queue.empty()
