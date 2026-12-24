import asyncio
from types import SimpleNamespace

import pytest

from astrbot_plugin_sovereign.core.topic_annotations import TopicAnnotations
from astrbot_plugin_sovereign.core.graph import ConversationNode
from astrbot_plugin_sovereign.core import web_api


def fixture_plugin():
    kv = {}
    async def get(key, default):
        return kv.get(key, default)
    async def put(key, value):
        await asyncio.sleep(0)
        kv[key] = value
    node = ConversationNode("m", "user", "private body", 1, metadata={"routing": {"topic_id": "t", "topic_confidence": .6}})
    plugin = SimpleNamespace(get_kv_data=get, put_kv_data=put, dags={"a": SimpleNamespace(nodes={"m": node}), "b": SimpleNamespace(nodes={"m": node})}, console_show_message_content=False, _shutting_down=False)
    return plugin, kv


def label(session="a", **overrides):
    return {"session_key": session, "msg_id": "m", "expected_topic": "NEW", "error_type": "topic_merge", **overrides}


@pytest.mark.asyncio
async def test_persist_isolate_replace_and_metrics():
    plugin, kv = fixture_plugin()
    store = TopicAnnotations(plugin)
    await store.save(label())
    await store.save(label("b", expected_topic="UNKNOWN", error_type="premature_assignment"))
    reloaded = TopicAnnotations(plugin)
    assert (await reloaded.read("a"))["metrics"]["confusion"] == [{"predicted": "t", "expected": "NEW", "count": 1}]
    await reloaded.save(label(expected_topic="CORRECT"))
    assert (await reloaded.read("a"))["metrics"]["error_counts"] == {"correct": 1}
    assert (await reloaded.read("b"))["metrics"]["error_counts"] == {"premature_assignment": 1}
    assert "private body" not in str(kv)
    assert plugin.dags["a"].nodes["m"].metadata["routing"]["topic_id"] == "t"


@pytest.mark.asyncio
async def test_concurrent_annotations_preserved():
    plugin, _ = fixture_plugin()
    plugin.dags["a"].nodes["m2"] = ConversationNode("m2", "u", "second", 2)
    store = TopicAnnotations(plugin)
    await asyncio.gather(store.save(label()), store.save(label(msg_id="m2")))
    assert (await store.read("a"))["metrics"]["total"] == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("overrides", [{"msg_id": "absent"}, {"expected_topic": "foreign"}, {"error_type": "bad"}, {"expected_topic": []}, {"extra": "x"}])
async def test_invalid_annotation(overrides):
    plugin, kv = fixture_plugin()
    with pytest.raises(ValueError):
        await TopicAnnotations(plugin).save(label(**overrides))
    assert kv == {}


@pytest.mark.asyncio
async def test_api_redacts_previously_stored_text(monkeypatch, offline_web_responses):
    from unittest.mock import AsyncMock

    plugin, _ = fixture_plugin()
    plugin.console_show_message_content = True
    api = web_api.ConsoleWebAPI(plugin)
    monkeypatch.setattr(api, "_narrative_admin_allowed", AsyncMock(return_value=True))
    await api.topic_annotations.save(label())
    plugin.console_show_message_content = False
    monkeypatch.setattr(web_api, "_query_param", lambda name: "a")
    result = await api.annotations_get()
    assert result["ok"] and "text" not in result["data"]["records"][0]
    async def body():
        return label(msg_id="absent")
    monkeypatch.setattr(web_api, "_json_body", body)
    assert (await api.annotations_post())["status_code"] == 400




@pytest.mark.asyncio
async def test_unreviewed_topic_is_separate_from_unknown_in_metrics():
    from astrbot_plugin_sovereign.core.candidate_metrics import annotation_metrics
    plugin, _ = fixture_plugin()
    store = TopicAnnotations(plugin)
    await store.save(label(expected_topic="KEEP", error_type="unreviewed", expected_reply=True))
    data = await store.read("a")
    assert data["metrics"]["total"] == 0 and data["metrics"]["unreviewed"] == 1
    assert data["recipient_metrics"]["expected_reply"] == 1
    assert data["records"][0]["expected_topic"] == ""
    assert data["records"][0]["topic_reviewed"] is False
    with pytest.raises(ValueError, match="invalid annotation value"):
        await store.save(label(expected_topic="", error_type="unreviewed"))
    assert annotation_metrics(data["records"])["outcomes"]["unattributable"] == 1
    await store.save(label(expected_topic="UNKNOWN", error_type="premature_assignment"))
    assert (await store.read("a"))["metrics"]["total"] == 1


@pytest.mark.asyncio
async def test_same_tick_duplicate_submission_rejects_one_editor(monkeypatch):
    from astrbot_plugin_sovereign.core import topic_annotations

    monkeypatch.setattr(topic_annotations, "time", SimpleNamespace(time=lambda: 1234.0))
    plugin, _ = fixture_plugin()
    store = TopicAnnotations(plugin)
    first = await store.save(label(recipient_ids=["private"]))
    # Both clients received the same redacted page and send the same edit.
    edit = label(recipient_ids=[], expected_revision=first["revision"])
    results = await asyncio.gather(store.save(edit), store.save(edit), return_exceptions=True)
    assert sum(isinstance(item, ValueError) and "修改" in str(item) for item in results) == 1
    saved, = [item for item in results if isinstance(item, dict)]
    assert saved["revision"] != first["revision"]
    assert saved["record"]["recipient_ids"] == ["private"]
    assert saved["record"]["annotated_at"] == first["record"]["annotated_at"]
    reloaded = TopicAnnotations(plugin)
    assert (await reloaded.read("a"))["revisions"]["m"] == saved["revision"]
    with pytest.raises(ValueError, match="修改"):
        await reloaded.save(edit)
    newer = await reloaded.save(label(expected_revision=saved["revision"]))
    assert newer["revision"] not in (first["revision"], saved["revision"])


@pytest.mark.asyncio
async def test_annotation_upgrades_legacy_row_without_rewriting_other_sessions(monkeypatch):
    from astrbot_plugin_sovereign.core import topic_annotations

    monkeypatch.setattr(topic_annotations, "time", SimpleNamespace(time=lambda: 1234.0))
    plugin, kv = fixture_plugin()
    store = TopicAnnotations(plugin)
    legacy = {"msg_id": "m", "predicted_topic": "t", "expected_topic": "NEW",
              "error_type": "topic_merge", "recipient_ids": ["private"]}
    kv[store.key("a")] = [legacy]
    other = await store.save(label("b"))
    revision = (await store.read("a"))["revisions"]["m"]
    saved = await store.save(label(expected_revision=revision))
    assert saved["record"]["recipient_ids"] == ["private"]
    assert saved["revision"] != revision
    assert (await store.read("b"))["revisions"]["m"] == other["revision"]
