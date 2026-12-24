"""Read only one exact session / optional trace. Do not join against the text log."""

from __future__ import annotations

import json
import re

from . import panel_budget, panel_emotion, panel_expression, panel_injection, panel_memory, panel_relation

_MODULES = dict(budget=panel_budget, relation=panel_relation, injection=panel_injection,
                memory=panel_memory, emotion=panel_emotion, expression=panel_expression)
_SESSION = re.compile(r"[^:\s]{1,128}:(?:GroupMessage|FriendMessage):[^:\s][^\s]{0,382}")
_TRACE = re.compile(r"[0-9]{1,24}")


def forget(core, umo, mid=None):
    """Retire observations only. No changes to live turns or the learned inventory."""
    if not core or not isinstance(umo, str) or not umo:
        return
    panel_budget.invalidate(core, umo, mid)
    panel_injection.forget(core, umo)
    learner = getattr(core, "internal_learning", None)
    expressions = getattr(getattr(learner, "engine", None), "expressions", None)
    history = getattr(expressions, "panel_turns", None)
    if isinstance(history, dict):
        history.pop(umo, None)
    if mid is None:
        getattr(core, "_panel_emotion", {}).pop(umo, None)


def response(core, *, umo, mode, trace):
    if not (type(umo) is str and umo.isprintable() and _SESSION.fullmatch(umo)
            and ((mode == "current" and trace == "") or
                 (mode == "turn" and type(trace) is str and _TRACE.fullmatch(trace)))):
        return {"ok": False, "error": "invalid_scope", "data": {}}
    host = getattr(core, "expression_host", None)
    rt = getattr(host, "_sessions", {}).get(umo)
    if (getattr(host, "sovereign", None) is not core or rt is None
            or getattr(rt, "session_key", None) != umo or getattr(rt, "umo", None) != umo):
        return {"ok": False, "error": "session_unavailable", "data": {}}
    selected = trace if mode == "turn" else None
    parts = {}
    for name, adapter in _MODULES.items():
        try:
            row = adapter.snapshot(core, umo=umo, trace=selected)
            data = row["data"]
            if (type(row["available"]) is not bool or not isinstance(data, dict)
                    or data.get("umo", umo) != umo
                    or (selected and data.get("trace", selected) != selected)
                    or (selected and name == "expression" and row["available"]
                        and data["turn"]["trace"] != selected)):
                raise ValueError("invalid evidence")
            json.dumps(row, allow_nan=False)
            parts[name] = row
        except Exception:
            parts[name] = {"available": False, "reason": "snapshot_unavailable", "data": {}}
    return {"ok": True, "data": {"umo": umo, "trace": selected, "mode": mode, "parts": parts}}
