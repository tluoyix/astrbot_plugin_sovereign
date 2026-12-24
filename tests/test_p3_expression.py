"""Offline checks for selection reuse across the native language handoff."""
import time
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from astrbot_plugin_sovereign.core import member_boundary
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core import expression_learning, phrasing
from .test_expression_meaning import setup as expression_setup  # noqa: F401
from .test_expression_sources import SCOPE, approved_style, collect, recall
from .test_panel_expression import _prepare, _snapshot

pytestmark = pytest.mark.asyncio


def _style(**changes):
    return {
        "id": "style", "category": "expression_style", "expression_policy": 1, "member": "",
        "scope": SCOPE, "persona": "A", "persona_id": "A", "active": True, "expires": time.time() + 600,
        "proposal_id": "p1", "revision": 1, "source_uids": ["11", "12"], "provenance_complete": True,
        "value": {"expressions": [{"situation": "表达惊叹", "phrase": "芜湖", "source_ids": ["a", "b", "c"]}]},
        **changes,
    }


async def test_single_match_and_draw_even_if_event_draw_is_lost(expression_setup, monkeypatch):
    host, _, engine = expression_setup
    engine.cache = [_style()]
    engine.expressions.manual = phrasing.parse_examples(["表达惊叹 → 哇塞、天呐、好家伙"])
    spies = []
    for owner, name in ((engine.expressions, "wording"), (engine.expressions, "wording_pool"),
                        (expression_learning, "select_expression"), (phrasing, "_draw")):
        spy = Mock(wraps=getattr(owner, name))
        monkeypatch.setattr(owner, name, spy)
        spies.append(spy)
    event, request = await _prepare(host, monkeypatch, "single")
    original = request.prompt
    assert len(event._sovereign_wording_draw["choices"]) == 3
    del event._sovereign_wording_draw
    guard = event.get_extra("sovereign_merge_zones")["wording_guard"]
    assert all(text not in repr(guard) for text in ("测试输入", "sk-secret-test", "【可选的群聊说法】", "source_ids"))
    engine.expressions.frequency[SCOPE, "A"] = (time.time() + 60, {"19": {"天呐": 10000}})
    engine.bump_projection_generation("p:GroupMessage:43")
    for _ in range(3):
        request.prompt = "host rewrite"
        assert host.sovereign.merge_apply_prompt(event, request)
        assert request.prompt == original
    for spy in spies:
        spy.assert_called_once()


async def test_persona_guard_reuses_only_its_own_event_and_turn(expression_setup, monkeypatch):
    host, event, engine = expression_setup
    engine.cache = [_style()]
    core = host.sovereign
    select = Mock(wraps=expression_learning.select_expression)
    monkeypatch.setattr(expression_learning, "select_expression", select)
    binding = Mock(side_effect=AssertionError("unused host baseline"))
    monkeypatch.setattr(host, "_turn_config_identity", binding)
    params = dict(persona=core.learning_persona(), turn_id="persona-1", query="居然一发就中了")
    hint = core.expression_hint(event, SCOPE, **params, audit={})
    assert "芜湖" in hint
    assert core.expression_hint(event, SCOPE, **params) == hint
    engine.store.set_local_privacy_mute(SCOPE, "11", True)
    assert not core.expression_hint(event, SCOPE, **params)
    select.assert_called_once()
    binding.assert_not_called()
    engine.store.set_local_privacy_mute(SCOPE, "11", False)
    params["turn_id"] = "persona-2"
    assert core.expression_hint(event, SCOPE, **params, audit={})
    assert select.call_count == 2


async def test_equal_trace_does_not_authorize_another_event(expression_setup, monkeypatch):
    host, _, _ = expression_setup
    first, _ = await _prepare(host, monkeypatch, "duplicate")
    second, request = await _prepare(host, monkeypatch, "duplicate")
    second.get_extra("sovereign_merge_zones")["wording_guard"] = first.get_extra("sovereign_merge_zones")["wording_guard"]
    assert "卧槽" in request.prompt
    assert host.sovereign.merge_apply_prompt(second, request)
    assert "卧槽" not in request.prompt


@pytest.mark.parametrize("change", [
    "source_mute", "caller_mute", "source_boundary", "caller_boundary", "peer", "self", "disabled", "silence",
    "expired", "adjusted", "revoked", "policy", "revision", "provenance", "source_ids", "authors", "recent",
    "persona", "query", "bot", "epoch", "generation", "purged", "pending", "manual", "config", "missing_guard",
])
async def test_guard_drops_stale_selection_without_replacement(expression_setup, monkeypatch, change):
    host, _, engine = expression_setup
    core = host.sovereign
    host._sessions = {SCOPE: NS(epoch=0)}
    style = _style()
    adjustment = _style(id="penalty", category="expression_adjustment", active=False,
                        value={"target_id": "p1", "target_revision": 1})
    engine.cache = [style, adjustment]
    engine.expressions.manual = phrasing.parse_examples(["表示震惊 → 哇塞"])
    event, request = await _prepare(host, monkeypatch, "guard")
    assert "芜湖" in request.prompt and "哇塞" in request.prompt
    zones = event.get_extra("sovereign_merge_zones")
    clean = request.prompt.replace("\n\n" + zones["wording"], "", 1)
    if change in ("source_mute", "caller_mute"):
        engine.store.set_local_privacy_mute(SCOPE, "11" if change == "source_mute" else event.get_sender_id(), True)
    elif change in ("source_boundary", "caller_boundary"):
        deny = "11" if change == "source_boundary" else event.get_sender_id()
        monkeypatch.setattr(member_boundary, "dispatch_targets_current", lambda h, e, ids, s: deny not in ids)
    elif change == "peer":
        host._runtime_config.peer_bot_ids = {"12"}
    elif change == "self":
        engine.store.expressions.remember_self(SCOPE, "11")
    elif change == "disabled":
        engine.config["expression_style_enabled"] = False
    elif change == "silence":
        event._sovereign_boundary_silence = True
    elif change == "expired":
        style["expires"] = time.time() - 1
    elif change == "adjusted":
        adjustment["active"] = True
    elif change == "revoked":
        style["active"] = False
    elif change == "policy":
        style["expression_policy"] = 0
    elif change == "revision":
        style["revision"] += 1
    elif change == "provenance":
        style["provenance_complete"] = False
    elif change == "source_ids":
        style["value"]["expressions"][0]["source_ids"].pop()
    elif change == "authors":
        style["source_uids"].pop()
    elif change == "recent":
        engine.expressions.recent[SCOPE, "A"] = {"expires": time.time() + 60, "markers": {"芜湖"}}
    elif change == "persona":
        core.cfg["persona_text"] = "changed"
        # No field prepared by the previous persona may reach the new one.
        with pytest.raises(ValueError, match="stale_language_stage"):
            core.merge_apply_prompt(event, request)
        assert request.prompt == request.system_prompt == ""
        assert request.func_tool is None and not request.contexts
        assert event.get_extra("sovereign_language_started") is None
        return
    elif change == "query":
        event._text = "另一条也很惊讶"
    elif change == "bot":
        event.get_self_id = lambda: "bot_43"
    elif change == "epoch":
        host._sessions[SCOPE].epoch += 1
    elif change == "generation":
        engine.bump_projection_generation(SCOPE)
    elif change == "purged":
        engine.scope_generations[SCOPE] = 1
    elif change == "pending":
        engine.cache_refresh_pending = True
    elif change == "manual":
        engine.expressions.manual[0]["phrase"] = "天呐"
    elif change == "config":
        engine.config["expression_examples"] = []
    elif change == "missing_guard":
        zones.pop("wording_guard")
    assert core.merge_apply_prompt(event, request)
    assert request.prompt == clean


async def test_rejection_survives_host_retry_and_safety_prefix(expression_setup, monkeypatch):
    from astrbot.core.astr_agent_runtime.main_agent.persona import LLM_SAFETY_MODE_SYSTEM_PROMPT

    host, _, engine = expression_setup
    event, request = await _prepare(host, monkeypatch, "retry")
    assert "卧槽" in request.prompt
    request.system_prompt = LLM_SAFETY_MODE_SYSTEM_PROMPT
    for disabled in (True, False):
        engine.config["expression_style_enabled"] = not disabled
        assert host.sovereign.merge_apply_prompt(event, request)
        assert "卧槽" not in request.prompt and "【本轮想法】" in request.prompt
    host.sovereign.claim_language(event, request)
    assert _snapshot(host, "retry")["injection_reason"] == "removed_at_guard"
    fresh, next_request = await _prepare(host, monkeypatch, "next")
    assert host.sovereign.merge_apply_prompt(fresh, next_request)
    assert "卧槽" in next_request.prompt


async def test_recalled_approved_evidence_cannot_fall_back_to_identical_manual_phrase(expression_setup, monkeypatch):
    host, _, engine = expression_setup
    runtime = NS(umo=SCOPE, session_key=SCOPE, scope_kind="group", group_id="42", bot_id="88",
                 epoch=0, is_recalled=lambda mid: False)
    sample, _, _ = await collect((host, runtime, engine))
    approved_style(engine.store, sample)
    await engine.refresh()
    event, request = await _prepare(host, monkeypatch, "recall")
    assert "卧槽" in request.prompt and engine.cache[0]["active"]
    await host.sovereign.internal_learning.observe_source_recall(recall())
    assert not engine.cache[0]["active"]
    assert host.sovereign.merge_apply_prompt(event, request)
    assert "卧槽" not in request.prompt
