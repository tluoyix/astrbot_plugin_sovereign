"""Exercise the actual plugin callback across copies of the same SDK event."""
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from astrbot_plugin_sovereign.main import SovereignPlugin
from astrbot_plugin_sovereign.core.sovereign import slang_receipt
from .test_p3_budget import _issued, _snapshot, core  # noqa: F401


def plugin(core):
    return NS(sovereign=core, _shutting_down=False, _persona_mode=lambda: False,
              shadow_mode=False, series_telemetry=NS(record=Mock()))


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["chunk", "tool", "tool_call", "trace", "other_group", "stale", "unissued"])
async def test_invalid_callbacks_cannot_take_the_receipt(core, kind):
    owner = plugin(core)
    event, req = _issued(core)
    if kind != "unissued":
        core.claim_language(event, req)
    bad = deepcopy(event)
    response = NS(role="assistant", completion_text="fragment", usage={"input_tokens": 100})
    if kind == "chunk":
        response.is_chunk = True
    elif kind == "tool":
        response.role = "tool"
    elif kind == "tool_call":
        response.tools_call_name = ["a"]
    elif kind == "trace":
        bad.set_extra("sovereign_trace", "another")
    elif kind == "other_group":
        bad.unified_msg_origin = "p:GroupMessage:other"
    elif kind == "stale":
        bad.set_extra("sovereign_language_started", -1)
    await SovereignPlugin.on_llm_response(owner, bad, response)
    owner.series_telemetry.record.assert_not_called()
    if kind == "unissued":
        core.claim_language(event, req)
    assert _snapshot(core, event)["host_receipt"] == "unobserved"
    final = NS(role="assistant", completion_text="final", usage={"input_tokens": 5})
    await SovereignPlugin.on_llm_response(owner, event, final)
    owner.series_telemetry.record.assert_called_once()
    assert owner.series_telemetry.record.call_args.kwargs["response"] is final


@pytest.mark.asyncio
@pytest.mark.parametrize("role,text,ok", [("assistant", "reply", True), ("err", "failed", False),
                                          ("assistant", " ", False)])
async def test_copies_have_one_terminal_outcome_and_one_usage_record(core, monkeypatch, role, text, ok):
    owner = plugin(core)
    event, req = _issued(core)
    core.claim_language(event, req)
    clone = deepcopy(event)
    settle = Mock()
    monkeypatch.setattr(slang_receipt, "settle", settle)
    final = NS(role=role, completion_text=text, usage={"input_tokens": 11})
    await SovereignPlugin.on_llm_response(owner, event, final)
    late = NS(role="err", completion_text="late", usage={"input_tokens": 999})
    await SovereignPlugin.on_llm_response(owner, clone, late)
    await SovereignPlugin.on_llm_response(owner, clone, late)
    await SovereignPlugin.on_llm_response(owner, event, late)
    owner.series_telemetry.record.assert_called_once()
    receipt = owner.series_telemetry.record.call_args.kwargs
    assert receipt["purpose"] == "language" and receipt["ok"] is ok and receipt["response"] is final
    assert settle.call_count == int(not ok)
    data = _snapshot(core, event)
    assert data["host_handoffs"] == 1 and data["host_retries"] is None
    assert data["host_receipt"] == ("ok" if ok else "error")
    assert data["events"][-1]["tokens"]["input"] == 11
