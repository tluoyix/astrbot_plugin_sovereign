"""Six-panel route and session lifetime, no external IO."""
from types import SimpleNamespace as NS
from unittest.mock import Mock
import json

import pytest

from astrbot_plugin_sovereign.core import web_compat
from astrbot_plugin_sovereign.core.sovereign import panel_budget, panel_view
from .test_plugin_lifecycle import _plugin

A = "mock:GroupMessage:100"
B = "other:GroupMessage:100"
T = "1797711545533139800"


def prepare(plugin, scope=A):
    core = plugin.sovereign
    rt = plugin._get_or_create_runtime(scope, group_id="100", umo=scope, bot_id="bot_42")
    core._turns.panel.add(scope, panel_budget.Evidence(trace=T), "id1")
    return rt


@pytest.mark.asyncio
async def test_route_exact_trace_and_session(monkeypatch):
    plugin = _plugin()
    try:
        prepare(plugin)
        core = plugin.sovereign
        params = {"mode": "turn", "umo": A, "trace": T}
        monkeypatch.setattr(web_compat, "request", NS(query=params))
        result = await core._web_evidence()
        assert result["ok"] and result["data"]["trace"] == T
        parts = result["data"]["parts"]
        assert parts["budget"]["available"] and parts["budget"]["data"]["trace"] == T
        assert set(parts) == {"relation", "memory", "injection", "budget", "expression", "emotion"}
        assert json.loads(json.dumps(result, allow_nan=False)) == result
        params["umo"] = B
        assert not (await core._web_evidence())["ok"]
        assert B not in plugin._sessions
        params.update(umo=A, trace="123")
        found = (await core._web_evidence())["data"]["parts"]
        assert not found["budget"]["available"]
        params["trace"] = ""
        assert not (await core._web_evidence())["ok"]
        params["mode"] = "current"
        assert (await core._web_evidence())["data"]["parts"]["budget"]["available"]
        params["trace"] = T
        assert not (await core._web_evidence())["ok"]
    finally:
        await plugin.terminate()


@pytest.mark.asyncio
async def test_one_broken_or_misbound_module_does_not_leak(monkeypatch):
    plugin = _plugin()
    try:
        prepare(plugin)
        core = plugin.sovereign
        monkeypatch.setattr(panel_view.panel_relation, "snapshot", Mock(side_effect=ValueError("PRIVATE")))
        monkeypatch.setattr(panel_view.panel_memory, "snapshot", Mock(return_value={
            "available": True, "reason": None, "data": {"trace": "123", "note": "PRIVATE"}}))
        result = panel_view.response(core, umo=A, mode="turn", trace=T)
        assert "PRIVATE" not in json.dumps(result)
        parts = result["data"]["parts"]
        assert parts["budget"]["available"]
        for k in ["relation", "memory"]:
            assert parts[k] == {"available": False, "reason": "snapshot_unavailable", "data": {}}
    finally:
        await plugin.terminate()


@pytest.mark.asyncio
async def test_group_recall_without_umo_clears_observations():
    plugin = _plugin()
    try:
        prepare(plugin)
        core = plugin.sovereign
        core._panel_injection_rows = {(A, T): 1, (B, T): 2}
        old = core.internal_learning
        hints = {A: {T: 1}, B: {T: 2}}
        core.internal_learning = NS(engine=NS(expressions=NS(panel_turns=hints)))
        try:
            notice = NS(unified_msg_origin="", message_obj=NS(raw_message={
                "notice_type": "group_recall", "group_id": "100", "message_id": "id1"}))
            await plugin.on_platform_recall_notice(notice)
            assert not panel_budget.snapshot(core, umo=A, trace=T)["available"]
            assert list(core._panel_injection_rows) == [(B, T)]
            assert list(hints) == [B]
        finally:
            core.internal_learning = old
    finally:
        await plugin.terminate()


@pytest.mark.asyncio
async def test_eviction_then_recreation_does_not_restore_evidence():
    plugin = _plugin()
    try:
        rt = prepare(plugin)
        prepare(plugin, B)
        core = plugin.sovereign
        async with rt.state_lock:
            plugin._drop_session(A, debounce_active=False)
            assert panel_budget.snapshot(core, umo=A, trace=T)["available"]
        plugin._drop_session(A, debounce_active=False)
        assert A not in plugin._sessions
        plugin._get_or_create_runtime(A, group_id="100", umo=A, bot_id="bot_42")
        assert not panel_budget.snapshot(core, umo=A, trace=T)["available"]
        assert panel_budget.snapshot(core, umo=B, trace=T)["available"]
    finally:
        await plugin.terminate()
