"""Gate authority over real plugin ingress, using synthetic SDK events only."""

import asyncio
from unittest.mock import AsyncMock, Mock
import pytest

from .test_peer_precheck import setup as setup, event, SELF, OTHER
from ..core.sovereign import budget
from ..core.sovereign.permit import fragment

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("answer", ["allow", "ignore", "error", "veto", "rules"])
async def test_conditional_only_after_local_permission(setup, answer):
    host, rt, model = setup
    core = host.sovereign
    model.answer_kwargs = dict(action="ignore", join=.01) if answer == "ignore" else dict(action="reply", join=.99)
    model.fail = answer == "error"
    if answer == "rules":
        core.cfg["jev_backend"] = "rules"
    core.participation_veto = AsyncMock(return_value=(answer == "veto", "sensitive"))
    core.rt._rng = Mock(side_effect=AssertionError("a second probability wall"))
    msg = event("助手，这件事我还没想好")
    try:
        await host.on_group_message(msg)
        turn = budget.attached(msg)
        assert len(model.calls) == int(answer != "rules")
        assert turn.panel.permit["outcome"] == ("allow" if answer in ("allow", "rules") else "silent")
        assert core.prepare_for_turn.await_count == int(answer in ("allow", "rules"))
        assert core.participation_veto.await_count == int(answer in ("allow", "rules", "veto"))
        assert not msg.replies_sent and not core.rt._rng.called
        if answer == "error":
            assert core.jev_fallback == 1 and turn.panel.stages["question"] == "fallback"
    finally:
        await host.terminate()


@pytest.mark.parametrize("case", ["at", "name", "quote", "other", "ambient", "pause", "incomplete", "recalled"])
async def test_local_conclusions_do_not_pay_for_jev(setup, case):
    host, rt, model = setup
    content = {"at":"你怎么看", "name":"助手，请帮我回答", "quote":"再解释一下",
               "other":"请发给我", "ambient":"大家怎么看", "pause":"助手，先别回复",
               "incomplete":"助手，我想问一下", "recalled":"助手，感觉不太对"}
    msg = event(content[case], *([SELF] if case == "at" else [OTHER] if case == "other" else []),
                quote=SELF if case == "quote" else None)
    if case == "recalled":
        rt.mark_recalled(msg.message_id)
    try:
        await host.on_group_message(msg)
        called = int(case in ("at", "name", "quote"))
        assert not model.calls and host.sovereign.prepare_for_turn.await_count == called
        assert host.sovereign.participation_veto.await_count == called and not msg.replies_sent
    finally:
        await host.terminate()


@pytest.mark.parametrize("cancel", ["none", "stop", "recall"])
async def test_one_pending_input_window(setup, cancel):
    host, rt, model = setup
    first = event("助手，我想问一下", SELF, mid="m1")
    second = event("上次那个问题，还有", mid="m2")
    last = event("最后一步应该怎么做？", mid="m3")
    try:
        await host.on_group_message(first)
        await host.on_group_message(second)
        assert not model.calls and not host.sovereign.prepare_for_turn.called
        if cancel == "stop":
            await host.on_group_message(event("助手，先别回复", mid="stop"))
        if cancel == "recall":
            rt.mark_recalled("m1")
        await host.on_group_message(last)
        await asyncio.sleep(0)
        turn = budget.attached(last)
        if cancel == "none":
            assert host.sovereign.prepare_for_turn.await_count == 1
            assert all(s in turn.merged_text for s in ("我想问一下", "上次那个问题", "最后一步"))
            assert not model.calls
        else:
            assert not host.sovereign.prepare_for_turn.called
            assert not model.calls
        assert not last.replies_sent
    finally:
        await host.terminate()


async def test_do_not_confuse_discussing_stop_with_a_command():
    assert fragment("助手，请翻译‘别回复’是什么意思？", ["助手"]) == ""
    assert fragment("助手，我还没说完", ["助手"]) == "wait"
    assert fragment("先别回复", []) == "stop"
