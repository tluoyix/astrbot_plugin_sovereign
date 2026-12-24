"""Admission and cancellation while providers yield control to the host."""

import asyncio
import copy
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.arbiter import ArbitrationResult
from astrbot_plugin_sovereign.core.integrations import dynamics_learning
from astrbot_plugin_sovereign.core.platform_bridge import parse_group_event
from astrbot_plugin_sovereign.core.sovereign.budget import attached
from .test_member_stop import _stop_event
from .test_peer_precheck import ACTOR, OTHER, SELF, UMO, event, setup as setup


@pytest.mark.asyncio
@pytest.mark.parametrize("wait_at", ["veto", "prepare"])
@pytest.mark.parametrize("change", [
    "none", "stop", "stop_other", "recall", "epoch", "revision", "member",
    "cancel", "provider_error", "replay", "scope", "context", "policy",
    "reset", "quoted", "replay_copy", "replaced",
])
async def test_merge_await_boundaries(setup, monkeypatch, wait_at, change):
    host, rt, _ = setup
    core = host.sovereign
    source = event("帮忙看看？", SELF, mid="source", quote=OTHER if change == "quoted" else None)
    parsed = parse_group_event(source)
    key = (UMO, id(source))
    entered, release = asyncio.Event(), asyncio.Event()
    begin = Mock(return_value=object())
    reads_seen = []
    draft = NS(_sovereign_trace="12345")
    source.set_extra("sovereign_trace", "12345")
    source.set_extra("sovereign_exit_request", object())
    built = asyncio.Event()

    async def barrier(stage, reads):
        reads_seen.append(reads)
        if wait_at == stage:
            entered.set()
            await release.wait()
            if change == "provider_error":
                raise RuntimeError("offline provider failure")

    async def veto(item, umo, now, *, reads):
        await barrier("veto", reads)
        return False, ""

    async def prepare(item, umo, now, *, reads):
        assert attached(item).begin_reply()
        await barrier("prepare", reads)
        item.set_extra("sovereign_merge_turn", True)
        item.set_extra("sovereign_exit_umo", umo)
        item.set_extra("sovereign_merge_zones", {"prompt": "synthetic"})
        item.set_extra("sovereign_exit_request", draft)
        built.set()

    monkeypatch.setattr(host.arbiter, "evaluate", Mock(return_value=ArbitrationResult(True, .92, .6, "ok")))
    monkeypatch.setattr(host, "_reply_owned_text", AsyncMock())
    monkeypatch.setattr(core, "participation_veto", AsyncMock(side_effect=veto))
    monkeypatch.setattr(core, "prepare_for_turn", AsyncMock(side_effect=prepare))
    monkeypatch.setattr(dynamics_learning, "begin_merge", begin)

    def flush():
        return host._flush_single_event(parsed, source, rt, native_pipeline=True)

    task = asyncio.create_task(flush())
    try:
        await asyncio.wait_for(entered.wait(), 2)
        assert not rt.state_lock.locked()
        assert source._sovereign_blocks_native and source.call_llm
        assert core.take_exit_request(source) is None
        assert host._native_context_by_event[key].gate is not None
        assert rt._pending_gate_skin is None
        if change in {"stop", "stop_other"}:
            member = ACTOR if change == "stop" else OTHER
            await asyncio.wait_for(host.cmd_stop_reply(_stop_event(source, member)), 2)
            assert rt.user_revisions[member] == 1
            reply = host._reply_owned_text.await_args.args[-1]
            assert ("已停止" in reply) == (change == "stop")
        elif change == "recall":
            await asyncio.wait_for(host.on_platform_recall_notice(NS(
                unified_msg_origin=UMO,
                message_obj=NS(raw_message={"notice_type": "group_recall", "message_id": "source",
                                            "group_id": "group_100"}),
            )), 2)
            assert rt.is_recalled("source")
        elif change == "epoch":
            rt.invalidate()
        elif change == "reset":
            async with rt.state_lock:
                host._reset_session_state(UMO)
        elif change == "quoted":
            rt.mark_recalled("quoted")
        elif change == "revision":
            rt.revision += 1
        elif change == "member":
            rt.user_revisions[ACTOR] = 1
        elif change == "scope":
            monkeypatch.setattr(core, "_permitted", lambda _: False)
        elif change == "context":
            host._drop_native_context(key)
        elif change == "replaced":
            async with rt.state_lock:
                replacement = copy.copy(host._native_context_by_event[key])
                host._native_context_by_event[key] = replacement
                release.set()
                if wait_at == "prepare":
                    await asyncio.wait_for(built.wait(), 2)
                    assert not task.done() and core.take_exit_request(source) is None
                    begin.assert_not_called()
        elif change == "policy":
            monkeypatch.setattr(host, "_turn_policy_identity", lambda: "changed")
        elif change == "cancel":
            task.cancel()
        elif change == "replay":
            await asyncio.wait_for(flush(), 2)
            host.arbiter.evaluate.assert_called_once()
        elif change == "replay_copy":
            duplicate = copy.copy(source)
            duplicate.call_llm = False
            await asyncio.wait_for(host._flush_single_event(parsed, duplicate, rt, native_pipeline=True), 2)
            assert duplicate.call_llm and (UMO, id(duplicate)) not in host._native_context_by_event
            host.arbiter.evaluate.assert_called_once()
        release.set()
        if change == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await task
        elif change == "provider_error":
            with pytest.raises(RuntimeError, match="offline provider failure"):
                await task
        else:
            await asyncio.wait_for(task, 2)
        publish = change in {"none", "stop_other", "replay", "replay_copy"}
        assert core.participation_veto.await_count == 1
        assert core.prepare_for_turn.await_count == int(publish or wait_at == "prepare")
        assert begin.call_count == int(publish)
        assert len({id(reads) for reads in reads_seen}) == 1
        if publish:
            assert source.get_extra("sovereign_learning_turn") is begin.return_value
            assert core.take_exit_request(source) is draft
            assert core.take_exit_request(source) is None
        else:
            assert attached(source).closed
            assert not source.get_extra("sovereign_merge_turn")
            assert not source.get_extra("sovereign_merge_zones")
            assert not source.get_extra("sovereign_learning_turn")
            assert source.get_extra("sovereign_exit_request") is None
            if change == "replaced":
                assert host._native_context_by_event[key] is replacement
            else:
                assert key not in host._native_context_by_event
        assert not source.replies_sent and not host.context.agent_prompts
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)
        await host.terminate()
