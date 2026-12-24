"""Real Jev serialization and the live topic commit, no model or network."""
import json
from dataclasses import replace
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from astrbot_plugin_sovereign.core.discussion_llm import LLMDiscussionJudge
from astrbot_plugin_sovereign.core.sovereign.budget import attached
from astrbot_plugin_sovereign.core.sovereign.discussion_turn import reuse
from .test_peer_precheck import setup as setup, event, run, UMO, SELF
from .test_sovereign_jev_merge import _questions_from, _answers


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["same", "recalled", "stopped", "changed", "weak", "other_provider",
                                   "uncertain", "at", "wrong_room", "no_source"])
async def test_jev_topic_is_offered_once_and_guarded(setup, monkeypatch, case):
    host, rt, model = setup
    host._runtime_config = replace(host._runtime_config, rule_topic_routing_enabled=True,
        discussion_judgment_mode="llm", conversation_router_enabled=True, topic_reranker_enabled=True,
        discussion_llm_provider="different" if case == "other_provider" else "synthetic")
    host.thread_router.rule_enabled = True
    host.thread_router.judgment_mode = "llm"
    now = host.time_service.time()
    topic = "GPU 风扇和散热器拆装方案怎么选？"
    original = rt.dag.add_message("gpu", "a", topic, timestamp=now-8)
    host._route_message(rt, original)
    assert original.metadata.get("discussion_seed")
    core = host.sovereign
    core._ledger.add(UMO if case != "wrong_room" else "other", text=topic, sender_id="a",
                     message_id="gpu" if case != "no_source" else "", sender_name="老王")
    ev = event("那么散热风扇要怎么装呢？", *([SELF] if case == "at" else []), mid="new")
    payloads = []

    async def generate(**kwargs):
        questions = _questions_from(kwargs["system_prompt"], kwargs["prompt"])
        payloads.append(questions)
        response = json.loads(_answers(questions))
        if "topic" in questions:
            answer = response["answers"]["topic"]
            target = "KEEP" if case == "uncertain" else "topic_0"
            answer.update(choice=target, confidence=.2 if case == "weak" else .95,
                          probabilities={key: float(key == target) for key in answer["probabilities"]})
        return NS(completion_text=json.dumps(response))

    model.llm_generate = generate
    try:
        await run(host, rt, ev)
        if case == "at":
            assert not payloads
            return
        assert len(payloads) == 1
        budget = attached(ev)
        assert budget.calls == ["jev"]
        if case in {"wrong_room", "no_source", "other_provider"}:
            assert "topic" not in payloads[0]
            return
        assert "topic" in payloads[0] and budget.discussion.asked
        n = rt.dag.add_message("new", ev.get_sender_id(), ev.message_str, timestamp=now)
        host._route_message(rt, n)
        if case == "recalled":
            rt.mark_recalled("gpu")
        elif case == "stopped":
            rt.topic_stop_revisions["a"] = 1
        elif case == "changed":
            original.text = "另一个主题"
        configured = LLMDiscussionJudge(None)
        configured.judge_scoped = AsyncMock(side_effect=AssertionError("duplicate topic model"))
        prepared = NS(node=n, runtime=rt, result=NS(last_event=ev), turn_nodes=[n])
        provider = reuse(host, prepared, configured)
        await host.thread_router.rerank_pending(rt, n, provider)
        configured.judge_scoped.assert_not_awaited()
        assert not n.reply_to_id
        assert (n.metadata["routing"].get("topic_id") == "gpu") == (case == "same")
        assert len(payloads) == 1 and budget.calls == ["jev"]
    finally:
        await host.terminate()
