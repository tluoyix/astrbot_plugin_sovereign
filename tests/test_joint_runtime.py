"""Offline contracts across peer admission, budget, local memory and language isolation."""

from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.config import parse_runtime_config
from astrbot_plugin_sovereign.core.sovereign import budget, logic
from .test_config_concurrency import Config, panel_for
from .test_fish_heart_bridge import A, SECRET, turn  # noqa: F401
from .test_peer_precheck import OTHER, counts, event, mode, run, setup  # noqa: F401
from .test_working_memory import PROMISE, deliver, room, user


@pytest.mark.asyncio
async def test_precheck_defaults_reject_invalid_and_save_directly():
    assert parse_runtime_config({})[0].peer_precheck_mode == "shadow"
    cfg, warnings = parse_runtime_config({"peer_precheck_mode": "enabled"})
    assert cfg.peer_precheck_mode == "shadow"
    assert any("peer_precheck_mode" in item for item in warnings)
    panel = panel_for(Config())
    with pytest.raises(ValueError):
        await panel.save_config_values({"peer_precheck_mode": "bad"})
    saved = await panel.save_config_values({"peer_precheck_mode": "active"})
    assert saved["effective"]["peer_precheck_mode"] == "active"
    assert saved["effective"]["peer_relation_mode"] == "shadow"


@pytest.mark.asyncio
@pytest.mark.parametrize("precheck,expected", [("shadow", 1), ("active", 0)])
async def test_skipped_jev_does_not_spend_an_attempt(setup, precheck, expected):
    host, rt, model = setup
    try:
        mode(host, precheck)
        msg = event("请把文件发我", OTHER)
        await run(host, rt, msg)
        assert budget.attached(msg).calls == ["jev"] * expected
        assert len(model.calls) == counts(host)["calls"] == expected
        assert counts(host)["skipped"] == 1 - expected
    finally:
        await host.terminate()


@pytest.mark.asyncio
async def test_exhausted_turn_never_counts_unsent_questionnaire(setup):
    host, rt, model = setup
    try:
        msg = event("请把文件发我", OTHER)
        turn_budget = host.sovereign._turns.get(msg, msg.unified_msg_origin)
        turn_budget.charge("rank")
        turn_budget.charge("rank")
        await run(host, rt, msg)
        assert counts(host)["calls"] == len(model.calls) == 0
        assert turn_budget.calls == ["rank", "rank"] and turn_budget.closed
    finally:
        await host.terminate()


def _attach(core, ev):
    rt = room(A)
    rt.bot_id = ev.get_self_id()
    rt.group_id = "42"
    rt.umo = A
    first = user(rt, "u", "请帮我整理清单", uid="user_1")
    deliver(rt, first)
    ev._text = "你刚才答应了什么？"
    ev.get_group_id = lambda: "42"
    ev.message_obj = NS(message_id="next")
    user(rt, "next", ev._text, uid="user_1", ts=3)
    core.expression_host._sessions = {A: rt}
    core.expression_host.time_service = NS(time=lambda: 3)
    return rt


@pytest.mark.asyncio
async def test_stable_prefix_and_bounded_scoped_evidence(turn, monkeypatch):
    core, ev, fish, now = turn
    rt = _attach(core, ev)
    prompt = "回谁：甲\n工具事实：无\n要表达：把清单整理好\n语气方向：轻松"
    invoke = AsyncMock(return_value=prompt)
    monkeypatch.setattr(logic, "run", invoke)
    projection = Mock(side_effect=AssertionError("unexpected eager world read"))
    monkeypatch.setattr(core, "internal_world", NS(get_reply_extra=projection))
    monkeypatch.setattr(core, "_learning_context_for", lambda *_: "群内黑话")
    monkeypatch.setattr(core, "_horizons_context_for", lambda *_: "相关见闻")
    monkeypatch.setattr(core, "expression_hint", lambda *a, **k: "可选说法")
    await core.prepare_for_turn(ev, A, now)
    first = invoke.await_args.args[3]
    out = core.take_exit_request(ev)
    assert core.merge_apply_prompt(ev, out)
    assert fish.calls and not out.func_tool and "可选说法" in out.prompt
    assert "可选说法" not in first.system_prompt + first.scene
    assert SECRET not in out.prompt + first.scene
    for datum in (PROMISE, "群内黑话", "相关见闻", "稍显轻快"):
        assert first.scene.count(datum) == 1
        assert datum not in first.system_prompt + out.prompt + out.system_prompt
    rt.mark_recalled("b")
    assert PROMISE not in core._continuation_context(ev, A, ev._text)
    monkeypatch.setattr(core, "_learning_context_for", lambda *_: "")
    monkeypatch.setattr(core, "_horizons_context_for", lambda *_: "")
    second = await core._zones_for(ev, A, now, None, budget=budget.TurnBudget(A))
    assert first.system_prompt == second.system_prompt
    assert PROMISE not in second.scene and "群内黑话" not in second.scene
    projection.assert_not_called()


@pytest.mark.parametrize("case", ["unrelated", "different_session", "shadow", "blocked", "other_user"])
def test_local_evidence_does_not_escape_scope(turn, case):
    core, ev, _, _ = turn
    _attach(core, ev)
    assert PROMISE in core._continuation_context(ev, A, ev._text)
    if case == "unrelated":
        ev._text = "今晚天气怎么样"
    elif case == "different_session":
        ev.unified_msg_origin = "two:GroupMessage:42"
    elif case == "shadow":
        core.expression_host._runtime_config.peer_shadow_sessions = (A,)
    elif case == "blocked":
        ev._sovereign_boundary_silence = True
    else:
        ev.get_sender_id = lambda: "someone-else"
    assert not core._continuation_context(ev, A, ev._text)
