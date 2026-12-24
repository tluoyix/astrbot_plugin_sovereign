import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign import series_panels
from astrbot_plugin_sovereign.core.discussion_reranker import DiscussionReranker
from astrbot_plugin_sovereign.core.topic_reranker import RerankCandidate
from astrbot_plugin_sovereign.core.rule_topic_router import _rank_once
from .test_budget12_transport import shared

CHOICES = [RerankCandidate("1", "a", ("A",)), RerankCandidate("2", "b", ("B",))]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["queued", "pressure", "cancel", "replace"])
async def test_shared_rerank_admission_and_one_usage_receipt(monkeypatch, outcome):
    record = Mock()
    monkeypatch.setattr(series_panels, "record_series_llm_usage", record)
    provider = NS(rerank=AsyncMock(return_value=[
        NS(index=0, relevance_score=.8), NS(index=1, relevance_score=.1)]))
    ctx = NS(get_provider_by_id=lambda _: provider)
    budget, rows = shared(ctx)
    ranker = DiscussionReranker(ctx, "model", timeout=2)
    async with budget.slot("model", "title"):
        job = asyncio.create_task(ranker.rank("question", CHOICES))
        for _ in range(10):
            await asyncio.sleep(0)
        assert not job.done() and not provider.rerank.await_count
        async with budget.slot("model", "reply"):
            if outcome == "pressure":
                monkeypatch.setattr(budget, "_memory_watermark", lambda: {"state": "hard"})
            elif outcome == "cancel":
                job.cancel()
            elif outcome == "replace":
                ctx.get_provider_by_id = lambda _: NS()
    if outcome == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await job
    else:
        result = await job
        assert result.reason == {"queued": "ranked", "pressure": "budget_busy",
                                 "replace": "provider_changed"}[outcome]
    assert provider.rerank.await_count == record.call_count == int(outcome == "queued")
    assert not rows and not budget.active and not ranker.calls.probes


@pytest.mark.asyncio
async def test_legacy_signature_and_no_retry_on_provider_type_error():
    calls = []

    async def old(query):
        return query

    async def broken(query, **kwargs):
        calls.append(query)
        raise TypeError("failure after dispatch")

    assert await _rank_once(old, "q", rule_confidence=.4) == "q"
    with pytest.raises(TypeError):
        await _rank_once(broken, "q", rule_confidence=.4)
    assert calls == ["q"]
