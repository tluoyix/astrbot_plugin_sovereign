"""Keep current integration contracts independent of the archived learning SDK."""

import time
from types import SimpleNamespace

import pytest

from astrbot_plugin_sovereign.core.integrations import dynamics_learning as dl
from .test_expression_sources import SCOPE, group as group


def test_provider_prefers_internal(group):
    host, _, engine = group
    assert dl.provider(host) is host.sovereign.internal_learning
    assert dl.provider(host).engine is engine


def test_learning_persona_fingerprint_stable():
    # 合并态 legacy 路径学习边界用的轻量 persona：cfg override 优先，指纹稳定。
    from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore
    stub = SovereignCore.__new__(SovereignCore)
    stub.cfg = {"persona_id": "p1", "persona_text": "助手人设"}
    stub._persona_cache = "缓存人设"
    p1 = stub.learning_persona()
    p2 = stub.learning_persona()
    assert p1.persona_id == "p1" and p1.prompt == "助手人设"
    assert (p1.persona_id, p1.prompt) == (p2.persona_id, p2.prompt)
    stub.cfg = {"persona_id": "p1", "persona_text": ""}
    assert stub.learning_persona().prompt == "缓存人设"


@pytest.mark.asyncio
async def test_begin_merge_ingests_observed(group):
    host, runtime, engine = group
    node = SimpleNamespace(msg_id="m1", user_id="11", text="群里聊啥", timestamp=time.time(),
                           reply_to_id="", metadata={"sender_name": "群友"})
    runtime.dag.get_node = lambda mid: node if mid == "m1" else None
    persona = host.sovereign.learning_persona()
    item = dl.begin_merge(host, runtime, node, None, SCOPE, persona, addressed=True)
    assert item is not None and item.context.messages[-1].message_id == "m1"
    assert engine.queue.qsize() == 1
    await engine.consume_record(engine.queue.get_nowait()[1])
    key = dl.scope_for(host, item.context, persona)["persona"]
    turns = engine.store.events(SCOPE, key)
    assert len(turns) == 1 and turns[0]["text"] == "群里聊啥" and turns[0]["kind"] == "observed"
    dl.delivered(runtime, item, "botm1", "来哪啊")
    assert engine.queue.qsize() == 1
    row = engine.queue.get_nowait()[1]
    assert row["kind"] == "outcome" and row["reply"]["message_id"] == "botm1"
    assert row["reply"]["delivered"]


@pytest.mark.parametrize("state", ["missing", "disabled", "starting", "closed", "engine_closed"])
def test_learning_never_forwards_to_a_registered_peer(group, state):
    from unittest.mock import Mock

    host, _, engine = group
    learner = host.sovereign.internal_learning
    learner.config = {"enabled": state != "disabled"}
    learner.ready = state != "starting"
    learner.closed = state == "closed"
    learner.external = None
    engine.closed = state == "engine_closed"
    if state == "missing":
        host.sovereign.internal_learning = None
    host.context = SimpleNamespace(get_all_stars=Mock(side_effect=AssertionError))
    assert dl.provider(host) is None
    assert learner.external is None
    host.context.get_all_stars.assert_not_called()


@pytest.mark.asyncio
async def test_social_event_writes_stay_opt_in(group):
    from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.native import (
        affection_query_allowed, replacement_allowed,
    )
    from astrbot_plugin_sovereign.core.sovereign.learning_derive.host_main import LearningSubsystem

    host, _, _ = group
    learner = host.sovereign.internal_learning
    learner.config = {"enabled": True}
    assert affection_query_allowed(learner)
    for flag in (None, False, "false"):
        if flag is not None:
            learner.config["replace_selflearning"] = flag
        assert not replacement_allowed(learner)
        result = await LearningSubsystem.observe_events(learner, [{"schema_version": 1}])
        assert not result["available"] and result["accepted"] == 0
    learner.config["replace_selflearning"] = True
    assert replacement_allowed(learner)
    learner.closed = True
    assert not replacement_allowed(learner) and not affection_query_allowed(learner)


@pytest.mark.asyncio
async def test_local_relation_tone_preserves_single_and_batch_source_receipts(group):
    from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.social import Social

    _, _, engine = group
    social = Social(engine)
    first, second = [
        social._build_record_payload(dict(scope=SCOPE, member="11", name="甲", text="谢谢你",
                                          directed=[("22", "reply", 1)], source_id=mid))
        for mid in ("first", "second")
    ]
    await social._record_one_coro(first)
    await social.graph.record_messages_batch([first, second])
    rows = engine.store.db.execute(
        "SELECT source_id FROM relation_source_receipts WHERE group_id=? ORDER BY source_id", (SCOPE,)
    ).fetchall()
    assert [r[0] for r in rows] == ["first", "second"]
    assert engine.store.db.execute("SELECT count(*) FROM directed_events").fetchone()[0] == 2
