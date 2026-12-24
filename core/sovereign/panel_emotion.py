"""只在已有群回复中记录鱼的心的有限投影。面板只读，不重新请求或补齐数据。"""
from __future__ import annotations

import math
import time
from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
from itertools import islice
from weakref import ref

from . import baseline
from .fish_heart_bridge import CLOCK_SKEW, MAX_TICK_AGE, PLUGIN, Observation, Tone, event_allows

MAX_SESSIONS = 64
MAX_TURNS = 24
MAX_FRAGMENTS = 32


def _group(umo):
    if type(umo) is not str or len(umo) > 512:
        return None
    parts = umo.split(":")
    if len(parts) != 3 or not all(p and p.strip() == p and p.isprintable() for p in parts):
        return None
    return parts[2] if parts[1] == "GroupMessage" else None


def _valid_trace(value):
    return (type(value) is str and 0 < len(value) <= 128 and value != "-"
            and value.strip() == value and value.isprintable())


def _identity(core, persona):
    # An explicit character override may change without changing persona_id.
    fields = (persona, core.cfg.get("persona_text") or "", core.cfg.get("persona_inject_logic") or "")
    return sha256(repr(fields).encode()).digest()


def _session(core, umo):
    group = _group(umo)
    rt = getattr(core.expression_host, "_sessions", {}).get(umo)
    if (group and rt is not None and rt.session_key == rt.umo == umo and rt.scope_kind == "group"
            and rt.group_id == group and rt.dag is not None):
        return rt
    return None


@dataclass(frozen=True)
class _Source:
    umo: str
    persona: bytes
    session: ref
    epoch: int
    bot: str
    trace: str | None
    nodes: tuple[ref, ...]

    def matches(self, rt, persona):
        return (self.session() is rt and self.epoch == rt.epoch and self.bot == rt.bot_id
                and self.persona == persona)

    def same_turn(self, other):
        rt = self.session()
        return (other is not None and rt is not None and self.umo == other.umo
                and self.trace == other.trace and self.matches(rt, other.persona)
                and other.matches(rt, self.persona) and len(self.nodes) == len(other.nodes)
                and all(a() is not None and a() is b() for a, b in zip(self.nodes, other.nodes)))

    def invalid(self, rt):
        # Weak references never keep a message alive. Identity also rejects a
        # reset followed by reuse of the same platform message id.
        for link in self.nodes:
            node = link()
            if node is None or rt.dag.get_node(node.msg_id) is not node:
                return "source_unavailable"
            if (rt.is_recalled(node.msg_id) or rt.is_recalled(node.reply_to_id)
                    or node.metadata.get("recalled") or node.metadata.get("quoted_recalled")):
                return "recalled"
        return None


def bind(core, event, umo: str, persona: str) -> _Source | None:
    """Bind to the existing DAG before the synchronous bridge call. Never create a session."""
    try:
        rt = _session(core, umo)
        group_id = getattr(event, "get_group_id", None)
        if (rt is None or event.unified_msg_origin != umo
                or (callable(group_id) and str(group_id()) != rt.group_id)
                or getattr(event, "_sovereign_epoch", rt.epoch) != rt.epoch
                or (rt.bot_id and str(event.get_self_id()) != rt.bot_id)):
            return None
        mid = getattr(event, "message_id", None) or getattr(getattr(event, "message_obj", None), "message_id", "")
        node = rt.dag.get_node(str(mid)) if mid else None
        if (node is None or node.metadata.get("platform_message_id") is not True
                or node.user_id != str(event.get_sender_id()) or node.user_id == rt.bot_id):
            return None
        nodes = [node]
        count = node.metadata.get("message_count", 1)
        if type(count) is not int or not 1 <= count <= MAX_FRAGMENTS:
            return None
        if count > 1:
            # turn_pipeline inserts the debounced fragments consecutively.
            turn = node.metadata.get("turn_id")
            if not turn or node.metadata.get("turn_index") != count - 1:
                return None
            nodes = [n for n in islice(reversed(rt.dag.nodes.values()), MAX_FRAGMENTS * 2)
                     if n.metadata.get("turn_id") == turn]
            if (len(nodes) != count or nodes[0] is not node
                    or any(n.metadata.get("platform_message_id") is not True
                           or n.metadata.get("turn_index") != i for i, n in enumerate(reversed(nodes)))):
                return None
        trace = core._trace(event)
        return _Source(umo, _identity(core, persona), ref(rt), rt.epoch, rt.bot_id,
                       trace if _valid_trace(trace) else None, tuple(map(ref, nodes)))
    except Exception:
        return None


@dataclass(frozen=True)
class _Row:
    source: _Source
    sample: Observation
    observed_at: float
    fallback: str | None
    tone: Tone
    local_affect_count: int
    reused: bool

    @property
    def expires_at(self):
        # A fresh query of an old heartbeat must never renew that heartbeat.
        return min(self.observed_at, self.sample.tick_ts or self.observed_at) + MAX_TICK_AGE

    def invalid(self, rt, now):
        reason = self.source.invalid(rt)
        if reason:
            return reason
        if not math.isfinite(now) or now + CLOCK_SKEW < self.observed_at:
            return "clock_changed"
        if now > self.expires_at:
            return "heartbeat_expired" if self.sample.tick_ts is not None else "observation_expired"
        return None

    def reuse_error(self, now):
        reason = self.invalid(self.source.session(), now) or self.sample.reason
        if reason:
            return reason
        # A rejected service or stale result cannot become live again on the
        # next consumer. Local tone selection alone never revokes the channels.
        if self.fallback not in (None, "no_tone_cue", "local_affect"):
            return self.fallback
        if self.sample.query_expires_at is None or now > self.sample.query_expires_at:
            return "query_expired"
        return None

    def decision(self):
        # Evidence of logic_lines assembly only. Dispatch is tracked by panel_injection.
        applied = None
        reason = self.fallback
        if not reason and (self.tone.rest or self.tone.mood):
            applied = "sleep" if self.tone.rest else "emotion"
            reason = "sleep_priority" if self.tone.rest and self.tone.mood else "tone_cue"
        return {
            "local_affect_count": self.local_affect_count, "external_source": applied,
            "external_cue": (self.tone.rest or self.tone.mood) if applied else None,
            "reason": reason, "reused": self.reused,
        }


def _current_turn(core, source):
    """Only the most recent exact, attributable turn can supply a second consumer."""
    if source is None or not source.trace:
        return None
    rows = getattr(core, "_panel_emotion", {}).get(source.umo, ())
    if rows and source.same_turn(rows[-1].source) and rows[-1].sample.reason != "ambiguous_trace":
        return rows[-1]
    return None


def record(core, event, source, sample, observed_at, fallback, *, tone=Tone(), local_affect_count=0, reused=False):
    """Publish a bounded immutable sequence on this core only, after the tone decision."""
    if source is None:
        return
    rt = _session(core, source.umo)
    if (rt is None or event.unified_msg_origin != source.umo
            or getattr(event, "_sovereign_boundary_silence", False)
            or not baseline._scope_allowed(core, source.umo)
            or not source.same_turn(bind(core, event, source.umo, baseline._persona(core)))
            or source.invalid(rt)):
        return
    store = getattr(core, "_panel_emotion", None)
    if store is None:
        store = core._panel_emotion = OrderedDict()
    kept = []
    for row in store.get(source.umo, ()):
        if not row.source.matches(rt, source.persona) or row.invalid(rt, observed_at):
            continue
        if source.trace and row.source.trace == source.trace:
            # Never let a second message claim a live turn's trace.
            if row.sample.reason == "ambiguous_trace" or not source.same_turn(row.source):
                sample = Observation(reason="ambiguous_trace")
                fallback = sample.reason
                tone, local_affect_count, reused = Tone(), 0, False
            continue
        kept.append(row)
    kept.append(_Row(source, sample, observed_at, fallback, tone, local_affect_count, reused))
    store[source.umo] = tuple(kept[-MAX_TURNS:])
    store.move_to_end(source.umo)
    while len(store) > MAX_SESSIONS:
        store.popitem(last=False)


def _trend(rows, rt, now, scope):
    points = {}
    for row in rows:
        sample = row.sample
        if sample.reason or sample.scope != scope or row.invalid(rt, now):
            continue
        # One actual observation per heartbeat. Do not splice partial channels.
        points[sample.tick_ts] = {
            "tick_ts": sample.tick_ts, "observed_at": row.observed_at,
            "dimensions": dict(sample.emotion.get("dimensions", {})),
            "sleep_state": sample.sleep.get("state"),
        }
    return [points[stamp] for stamp in sorted(points)]


def _missing(reason, data=None):
    return {"available": False, "reason": reason, "data": data or {}}


def _result(row, invalid=None):
    sample = row.sample
    data = {
        "source": PLUGIN, "scope": sample.scope, "tick_source": sample.tick_source,
        "rechecked": sample.rechecked,
        "observed_at": row.observed_at, "tick_ts": sample.tick_ts, "expires_at": row.expires_at,
        "fallback_reason": invalid or row.fallback,
    }
    if invalid:
        return _missing(invalid, data)
    if sample.reason != "ambiguous_trace":
        data.update(decision=row.decision(), query_expires_at=sample.query_expires_at)
    data.update(emotion=deepcopy(sample.emotion), sleep=deepcopy(sample.sleep))
    if sample.reason:
        return _missing(sample.reason, data)
    return {"available": True, "reason": None, "data": data}


def turn_snapshot(core, event, *, umo: str) -> dict:
    """Passive handoff of fresh, copied channels for this event only. Never load a prior turn."""
    try:
        if getattr(event, "_sovereign_boundary_silence", False) or not baseline._scope_allowed(core, umo):
            return _missing("scope_disabled")
        source = bind(core, event, umo, baseline._persona(core))
        row = _current_turn(core, source)
        if row is None:
            return _missing("trace_unavailable")
        if not event_allows(event, umo):
            return _missing("service_changed")
        reason = row.reuse_error(time.time())
        if reason:
            return _missing(reason)
        return _result(row)
    except Exception:
        return _missing("snapshot_unavailable")


def snapshot(core, *, umo: str, trace: str | None = None) -> dict:
    """Return the last observed turn or one exact trace. No IO, polling or cache mutation."""
    try:
        if not _group(umo):
            return _missing("unsupported_scope" if type(umo) is str and ":FriendMessage:" in umo
                            else "invalid_umo")
        if trace is not None and not _valid_trace(trace):
            return _missing("invalid_trace")
        if core.cfg.get("baseline_enabled") is not True:
            return _missing("baseline_disabled")
        if not baseline._scope_allowed(core, umo):
            return _missing("scope_disabled")
        persona = baseline._persona(core)
        if not persona or persona.startswith("[%"):
            return _missing("unknown_persona")
        rt = _session(core, umo)
        if rt is None:
            return _missing("session_unavailable")
        rows = getattr(core, "_panel_emotion", {}).get(umo, ())
        if not rows or not rows[-1].source.matches(rt, _identity(core, persona)):
            return _missing("not_observed" if trace is None else "trace_unavailable")
        row = rows[-1] if trace is None else next((r for r in rows if r.source.trace == trace), None)
        if row is None:
            return _missing("trace_unavailable")
        now = time.time()
        invalid = row.invalid(rt, now)
        if invalid and invalid not in ("heartbeat_expired", "observation_expired"):
            return _missing(invalid)
        result = _result(row, invalid)
        if trace is None and result["available"]:
            result["data"]["trend"] = _trend(rows, rt, now, row.sample.scope)
        return result
    except Exception:
        return _missing("snapshot_unavailable")
