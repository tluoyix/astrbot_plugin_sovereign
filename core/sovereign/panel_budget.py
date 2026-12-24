"""Bounded, process-local observations. No event, prompt, tool payload or response is retained."""

from __future__ import annotations

import asyncio
import re
import time
from collections import OrderedDict, deque
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field

MAX_SESSIONS = 64
MAX_TURNS = 16
MAX_TOOLS = 16
MAX_SOURCES = 32
_STAGES = ("jev", "veto", "planner", "logic", "language", "routing", "peer_rank")
_TRACE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")


def _full(umo):
    return (type(umo) is str and 0 < len(umo) <= 512 and umo == umo.strip()
            and umo.count(":") >= 2 and all(part.strip() for part in umo.split(":")))


def _usage(response):
    """Only read explicit counters. SDK TokenUsage.input_cached defaults to 0 even if absent."""
    try:
        obj = response.get("usage") if isinstance(response, dict) else getattr(response, "usage", None)
        if isinstance(obj, dict):
            values = (obj.get("input_tokens", obj.get("prompt_tokens")),
                      obj.get("output_tokens", obj.get("completion_tokens")),
                      obj.get("cached_input_tokens", obj.get("cached_tokens")))
        else:
            values = (getattr(obj, "input", None) or None, getattr(obj, "output", None) or None,
                      getattr(obj, "input_cached", None) or None)
        return {key: value if type(value) is int and 0 <= value < 2**53 else None
                for key, value in zip(("input", "output", "cached_input"), values)}
    except Exception:
        return {"input": None, "output": None, "cached_input": None}


# The Jev/Veto/Planner transports strip the response to text before returning.
# Scope the observation to that exact await, including asyncio.wait_for's child task.
_transport: ContextVar[dict | None] = ContextVar("budget_transport", default=None)


def mark_dispatch():
    """Measure queue time at the actual provider boundary, not at budget debit."""
    row = _transport.get()
    if row is not None and row.get("status") == "running":
        now = time.perf_counter()
        row["queue_ms"] = round(max(0., now - row["_start"]) * 1000, 3)
        row["_dispatch"] = now


def report_usage(response):
    row = _transport.get()
    if row is not None and row["status"] == "running":
        row["tokens"] = _usage(response)
        try:
            if getattr(response, "role", None) == "err":
                row["status"] = "error"
        except Exception:
            pass


def _ms(start):
    return round(max(0.0, time.perf_counter() - start) * 1000, 3)


def _end(row, status, response=None):
    when = row.pop("_dispatch", None)
    if when is not None:
        row["provider_ms"] = _ms(when)
    row.update(status=status, ms=_ms(row.pop("_start")))
    if response is not None:
        row["tokens"] = _usage(response)


@dataclass
class Evidence:
    """Single writer event loop. Late callbacks only mutate their original object."""

    trace: str | None = None
    sources: set[str] = field(default_factory=set)
    hidden: bool = False
    owner: object | None = field(default=None, repr=False)
    closed_by: str | None = None
    planner: dict = field(default_factory=lambda: {"status": "not_reached", "reason": None, "ms": None})
    logic: dict = field(default_factory=lambda: {"status": "not_reached", "ms": None})
    language: str = "not_reached"
    language_block: str | None = None
    fallbacks: dict = field(default_factory=dict)
    jev_threshold: dict | None = None
    # These finite labels describe decisions, not message text or permission tokens.
    stages: dict = field(default_factory=dict)
    permit: dict = field(default_factory=dict)
    strategy: str | None = None
    events: list[dict] = field(default_factory=list)
    denied: dict | None = None
    tools: int = 0
    _open_tools: dict = field(default_factory=dict)
    _last_logic: dict | None = None
    _handoff: dict | None = None
    _last_tools: int = 0
    _planner_start: float | None = None

    def identify(self, trace):
        if type(trace) is str and _TRACE.fullmatch(trace):
            if self.trace and trace != self.trace:
                self.hidden = True
            self.trace = trace

    def mark(self, name, value):
        if name in {"question", "advice", "gate", "veto", "exit", "delivery"} and value in {
                "rules", "direct", "skipped", "fallback", "valid", "allow", "withhold",
                "not_used", "outdated", "issued", "discarded", "confirmed_text",
                "confirmed_media", "confirmed_mixed", "partial", "unconfirmed", "failed"}:
            self.stages[name] = value

    def source(self, mid):
        if mid:
            if len(mid) > 256 or (len(self.sources) >= MAX_SOURCES and mid not in self.sources):
                self.hidden = True
            else:
                self.sources.add(mid)

    def close(self, reason):
        self.closed_by = self.closed_by or reason
        if self.planner["status"] == "not_reached":
            self.plan("skipped", self.closed_by)

    def reject(self, stage, reserve, reason):
        if self.denied is None:
            self.denied = {"stage": stage if stage in _STAGES else "other",
                           "reserve": reserve, "reason": reason, "after": len(self.events)}
        self.close(reason)

    def plan(self, status, reason=None):
        self.planner.update(status=status, reason=reason)
        if status == "running":
            self._planner_start = time.perf_counter()
        elif self._planner_start is not None:
            self.planner["ms"] = _ms(self._planner_start)
            self._planner_start = None

    def debit(self, stage, reserve, handoff):
        row = {"kind": "handoff" if handoff else "model",
               "stage": stage if stage in _STAGES else "other", "reserve": reserve,
               "status": "dispatched" if handoff else "debited", "ms": None, "tokens": _usage(None)}
        if stage == "logic":
            previous = self._last_logic
            if not previous:
                cause = "initial"
            elif self.tools > self._last_tools:
                cause = "tool_followup"
            elif previous["status"] in ("error", "empty_output", "timeout"):
                cause = "retry"
            else:
                cause = "additional"
            row["cause"] = cause
            self._last_logic, self._last_tools = row, self.tools
        if stage == "language":
            self.language = "handoff" if handoff else "direct"
            self.close("language")
            if handoff:
                row["_start"] = time.perf_counter()
                self._handoff = row
        self.events.append(row)

    def measure(self):
        return self._measure(self.events[-1])

    @contextmanager
    def _measure(self, row):
        row.update(status="running", _start=time.perf_counter())
        token = _transport.set(row)
        try:
            yield
        except asyncio.CancelledError:
            _end(row, "cancelled")
            raise
        except asyncio.TimeoutError:
            _end(row, "timeout")
            raise
        except Exception as exc:
            _end(row, "empty_output" if type(exc).__name__ == "EmptyModelOutputError" else "error")
            raise
        else:
            _end(row, "error" if row["status"] == "error" else "ok")
        finally:
            _transport.reset(token)

    def language_succeeded(self):
        return bool(self._handoff and self._handoff["status"] == "ok")

    def receipt(self, trace, status, response) -> float | None:
        """Only the first matching final response supplies elapsed time and usage."""
        row = self._handoff
        if not row or trace != self.trace or row["status"] != "dispatched":
            return None
        _end(row, status, response)
        return row["ms"]

    def tool_start(self, tool):
        self.tools += 1
        if self.tools <= MAX_TOOLS:
            row = {"kind": "tool", "stage": "logic", "status": "started", "ms": None,
                   "number": self.tools, "_start": time.perf_counter()}
            self.events.append(row)
            # The SDK may pass different argument dicts at start/end. Never retain them.
            key = (id(asyncio.current_task()), id(tool))
            if key in self._open_tools:
                self._open_tools[key]["status"] = "unknown"
            self._open_tools[key] = row

    def tool_end(self, tool, result):
        row = self._open_tools.pop((id(asyncio.current_task()), id(tool)), None)
        if row:
            _end(row, "unknown" if result is None else "error" if getattr(result, "isError", False) else "ok")

    def logic_end(self, status, ms):
        self.logic.update(status=status, ms=ms)
        for row in self._open_tools.values():
            row["status"] = "unknown"
        self._open_tools.clear()
        if self.planner["status"] == "deferred":
            self.plan("skipped", self.logic.get("reason", "logic_interrupted"))

    def view(self, limit):
        events = [{k: v for k, v in row.items() if not k.startswith("_")} for row in self.events]
        calls = [e["stage"] for e in events if e["kind"] != "tool"]
        limit += self.logic.get("tool_slots", 0)
        unused = limit - len(calls)
        handoffs = int(self._handoff is not None)
        receipt = self._handoff["status"] if self._handoff else None
        return deepcopy({
            "trace": self.trace, "limit": limit, "used": len(calls), "unused": unused,
            "local_attempts": len(calls) - handoffs, "host_handoffs": handoffs,
            "host_receipt": "unobserved" if receipt == "dispatched" else receipt,
            "remaining": 0 if self.closed_by else unused, "closed_by": self.closed_by,
            "calls": calls, "events": events, "denied": self.denied, "planner": self.planner,
            "logic": self.logic, "language": self.language, "host_retries": None,
            "language_block": self.language_block, "fallbacks": self.fallbacks,
            "jev_threshold": self.jev_threshold, "stages": self.stages, "permit": dict(self.permit), "strategy": self.strategy,
            "tools": self.tools, "tools_truncated": self.tools > MAX_TOOLS,
        })


class History:
    """Owned by one TurnRegistry, ordered by admission, never by completion or reads."""

    def __init__(self, limit):
        self.limit = limit
        self.owner = object()
        self.sessions = OrderedDict()

    def add(self, umo, evidence, mid=""):
        evidence.owner = self.owner
        if not _full(umo):
            return
        evidence.source(mid)
        turns = self.sessions.setdefault(umo, deque(maxlen=MAX_TURNS))
        turns.append(evidence)
        self.sessions.move_to_end(umo)
        if len(self.sessions) > MAX_SESSIONS:
            self.sessions.popitem(last=False)


def _history(core):
    return getattr(getattr(core, "_turns", None), "panel", None)


def invalidate(core, umo, mid=None):
    history = _history(core)
    if not isinstance(history, History) or not _full(umo):
        return
    if mid is None:
        history.sessions.pop(umo, None)
    else:
        turns = history.sessions.get(umo, ())
        for index, item in enumerate(turns):
            if mid in item.sources or not item.sources:
                # Keep a tombstone so that latest never falls back to a previous turn.
                turns[index] = Evidence(trace=item.trace, hidden=True)


def snapshot(core, *, umo: str, trace: str | None = None) -> dict:
    """Return detached JSON data. Never create a session, read a log or infer a missing trace."""
    def missing(reason):
        return {"available": False, "reason": reason, "data": {}}

    if not _full(umo):
        return missing("invalid_umo")
    if trace is not None and (type(trace) is not str or not _TRACE.fullmatch(trace)):
        return missing("invalid_trace")
    history = _history(core)
    if not isinstance(history, History):
        return missing("unavailable")
    turns = tuple(history.sessions.get(umo, ()))
    if not turns:
        return missing("no_evidence")
    item = turns[-1]
    if trace is not None:
        matches = [t for t in turns if t.trace == trace]
        if len(matches) != 1:
            return missing("ambiguous_trace" if matches else "no_evidence")
        item = matches[0]
    if item.hidden:
        return missing("no_evidence")
    # Also mask a recall already marked by the host, including one that raced admission.
    sessions = getattr(getattr(core, "expression_host", None), "_sessions", None)
    runtime = sessions.get(umo) if isinstance(sessions, dict) else None
    recalled = getattr(runtime, "recalled_id_set", None)
    if isinstance(recalled, (set, frozenset)) and not item.sources.isdisjoint(recalled):
        return missing("no_evidence")
    return {"available": True, "reason": None, "data": item.view(history.limit)}
