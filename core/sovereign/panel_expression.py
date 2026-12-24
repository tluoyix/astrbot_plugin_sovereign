"""Read-only expression panel. Observe B2's existing selection and dispatch paths."""
from __future__ import annotations

import hashlib
import re
import time
import weakref
from collections import Counter, OrderedDict
from copy import deepcopy
from dataclasses import dataclass, field

from .learning_derive.core.contract import clean_persona_id
from .learning_derive.core.phrasing import _valid, format_wording, phrase_used
from .learning_derive.core.profiles import account_id

_MAX_GROUPS = 32
_MAX_TURNS = 24
_MAX_PHRASES = 96
_MAX_RECEIPTS = 16
_TRACE = re.compile(r"(?!.*(?:sk-|api[_-]?key|bearer|token))[a-zA-Z0-9_.:-]{1,80}", re.I)
_SCOPE = re.compile(r"[^:\s]{1,128}:GroupMessage:[^:\s]{1,128}")


def _missing(reason):
    return {"available": False, "reason": reason, "data": {}}


def _tag(core, umo):
    rt = getattr(core.expression_host, "_sessions", {}).get(umo)
    if getattr(rt, "umo", umo) != umo or getattr(rt, "session_key", umo) != umo:
        raise ValueError("scope mismatch")
    return (id(core), id(rt), getattr(rt, "epoch", None), core.internal_learning.engine.scope_token(umo))


def _excluded(core, umo):
    host = core.expression_host
    store = core.internal_learning.engine.store
    peers = getattr(host._runtime_config, "peer_bot_ids", ())
    excluded = {account_id(uid) for uid in peers} | store.expressions.own_ids(umo)
    excluded.update(store.local_muted_members(umo))
    registry = getattr(host, "series_privacy", None)
    if registry is not None:
        excluded.update(row["member_id"] for row in registry.list_muted(umo)
                        if {"learning", "global"}.intersection(row["scopes"]))
    return excluded


def _learning_sample(expressions, pair, excluded):
    sample = expressions.panel_samples.get(pair)
    if sample is None:
        return None
    timestamp, rows = sample
    usable = [(uid, day) for uid, day in rows if uid not in excluded]
    messages = len(usable)
    members = len({uid for uid, _ in usable})
    days = len({day for _, day in usable})
    reasons = [name for name, count, required in (
        ("insufficient_messages", messages, 30), ("insufficient_members", members, 3),
        ("insufficient_days", days, 2),
    ) if count < required]
    return {"messages": messages, "members": members, "days": days, "sampled_at": timestamp,
            "threshold_reasons": reasons}


def _inventory(core, umo, key, learned, skipped, excluded, selected=()):
    """Aggregate only the already verified frequency scan. No sampling or SQL."""
    engine = core.internal_learning.engine
    expressions = engine.expressions
    pair = (umo, key)
    until, votes = expressions.frequency.get(pair, (0, {}))
    cached = expressions.panel_frequency.get(pair)
    counts = None
    sample_count = None
    if until > time.time() and engine.store.expressions.own_ids(umo):
        if cached and until == cached[0]:
            _, totals, samples, sample_count = cached
            counts = totals.copy()
            for uid in excluded:
                counts.subtract(votes.get(uid, {}))
                sample_count -= samples.get(uid, 0)
        else:
            # Older caches only prove the phrases present, not a denominator.
            counts = Counter()
            for uid, totals in votes.items():
                if account_id(uid) not in excluded:
                    counts.update(totals)

    rows = {}
    for source, pool in (("learned", learned), ("manual", expressions.manual)):
        for item in pool:
            phrase, label = item["phrase"], item["situation"]
            if not _valid(phrase, 16) or not _valid(label, 24):
                continue
            if phrase not in rows:
                covered = counts is not None and phrase in counts
                rows[phrase] = {"phrase": phrase, "situations": [], "sources": [],
                                "frequency": counts[phrase] if covered else None}
            row = rows[phrase]
            if label not in row["situations"] and len(row["situations"]) < 8:
                row["situations"].append(label)
            if source not in row["sources"]:
                row["sources"].append(source)
    # Always keep the actual choices when a large inventory needs truncation.
    order = list(dict.fromkeys((*selected, *rows)))
    return {
        "expressions": [rows[phrase] for phrase in order[:_MAX_PHRASES]],
        "omitted_count": max(0, len(order) - _MAX_PHRASES),
        "sample_count": sample_count, "window_days": 30,
        "learning_sample": _learning_sample(expressions, pair, excluded),
        "excluded_entries": dict(skipped),
    }


@dataclass
class _Turn:
    tag: tuple
    event: weakref.ReferenceType
    key: str
    details: dict
    injected: bool | None = None
    receipts: set = field(default_factory=set)
    hits: set = field(default_factory=set)
    incomplete: bool = False

    def view(self):
        data = deepcopy(self.details)
        verified = bool(self.receipts) and not self.incomplete
        for row in data["expressions"]:
            row["injected"] = None if self.injected is None else self.injected and row["selected"]
            row["delivered_hit"] = True if row["phrase"] in self.hits else False if verified else None
        data.update(
            injected_count=None if self.injected is None else len(data["selected"]) if self.injected else 0,
            injection_reason=("unobserved" if self.injected is None else "included" if self.injected
                              else "removed_at_guard" if data["selected"] else "no_selection"),
            verified_messages=len(self.receipts),
            delivery_incomplete=self.incomplete,
            delivered_hit_count=len(self.hits) if self.hits or verified else None,
        )
        return data


def record_selection(core, event, umo, audit, *, path="language"):
    """Freeze one decision. Never retain the event, brief, prompt, input or source rows."""
    try:
        trace = core._trace(event)
        if (not audit or not audit.get("complete") or event.unified_msg_origin != umo or not _SCOPE.fullmatch(umo)
                or trace == "-" or not _TRACE.fullmatch(trace)):
            return
        expressions = core.internal_learning.engine.expressions
        selected = list(audit.get("selected", ()))
        excluded = _excluded(core, umo)
        if not excluded.isdisjoint(audit.get("authors", ())):
            return  # Do not publish a legacy entry whose author is now a marked bot.
        data = _inventory(core, umo, audit["key"], audit["learned"], audit["skipped"], excluded, selected)
        candidates = audit.get("candidates", ())
        for row in data["expressions"]:
            phrase = row["phrase"]
            row.update(candidate=phrase in candidates, selected=phrase in selected,
                       weight_base=audit.get("weight_base", {}).get(phrase),
                       reason=audit.get("blocked") or audit["reasons"].get(phrase))
        data.update(trace=trace, path=path, situation=audit.get("situation"), candidate_count=len(candidates),
                    selected=selected, selected_count=len(selected))
        tag = _tag(core, umo)
        if tag[2] is not None and getattr(event, "_sovereign_epoch", tag[2]) != tag[2]:
            return
        turn = _Turn(tag, weakref.ref(event), audit["key"], data)
        groups = expressions.panel_turns
        history = groups.setdefault(umo, OrderedDict())
        groups.move_to_end(umo)
        if len(groups) > _MAX_GROUPS:
            groups.popitem(last=False)
        if trace in history:
            # A repeated trace on another event is ambiguous, even within the same group.
            old = history[trace]
            if old is None:
                return
            if old.tag == turn.tag:
                if (old.event() is not event or old.details["path"] != path
                        or old.details["selected"] != selected or old.details["situation"] != data["situation"]):
                    history[trace] = None
                return
        history[trace] = turn
        if len(history) > _MAX_TURNS:
            history.popitem(last=False)
    except Exception:
        return  # Optional instrumentation must never suppress or alter a reply.


def _pending(core, event, umo):
    if core is None or event.unified_msg_origin != umo:
        return None
    turns = core.internal_learning.engine.expressions.panel_turns
    turn = turns.get(umo, {}).get(core._trace(event))
    if turn and turn.event() is event and turn.tag == _tag(core, umo):
        return turn
    return None


def record_injection(core, event, request):
    """Only after the final host guard and language budget claim."""
    try:
        turn = _pending(core, event, event.unified_msg_origin)
        if (not turn or turn.details["path"] != "language"
                or not request._sovereign_language or request._sovereign_trace != turn.details["trace"]
                or turn.injected is not None):
            return
        zones = event.get_extra("sovereign_merge_zones")
        choices = turn.details["selected"]
        wording = format_wording(turn.details["situation"], choices) if choices else ""
        if not zones.get("language_only") or zones["wording"] != wording:
            return
        tail = "\n\n【本轮想法】\n" + zones["idea"]
        block = "\n\n" + wording if choices else ""
        if not zones["prompt"].endswith(block + tail):
            return
        if request.prompt == zones["prompt"]:
            turn.injected = bool(choices)
        elif choices and request.prompt == zones["prompt"].removesuffix(block + tail) + tail:
            turn.injected = False
    except Exception:
        return


def record_delivery(host, event, umo, receipt, text, *, path="language"):
    """Count only identified, successfully dispatched plain fragments, once per ID."""
    try:
        core = getattr(host, "sovereign", None)
        turn = _pending(core, event, umo)
        if not turn or core.expression_host is not host or turn.details["path"] != path or receipt.success is not True:
            return
        mid = str(receipt.message_id or "").strip()
        if (not account_id(mid) or receipt.delivery_uncertain or receipt.error
                or not isinstance(text, str) or not text.strip()
                or len(mid) > 128 or (receipt.message_ids and receipt.message_ids != (mid,))
                or (receipt.parts is not None and receipt.parts != ((0, (mid,)),))):
            turn.incomplete = True
            return
        if mid in turn.receipts:
            return
        if len(turn.receipts) >= _MAX_RECEIPTS:
            turn.incomplete = True
            return
        turn.receipts.add(mid)
        turn.hits.update(row["phrase"] for row in turn.details["expressions"] if phrase_used(row["phrase"], text))
    except Exception:
        return


def _usage(turns):
    """For each wording, distinguish confirmed zero from missing stage evidence."""
    totals = {}
    for turn in turns:
        for row in turn["expressions"]:
            item = totals.setdefault(row["phrase"], {
                "phrase": row["phrase"], "turns": 0, "selected": 0, "injected": None, "delivered_hit": None,
                "injection_known": 0, "delivery_known": 0,
            })
            item["turns"] += 1
            item["selected"] += int(row["selected"])
            for stage, known in (("injected", "injection_known"), ("delivered_hit", "delivery_known")):
                if row[stage] is not None:
                    item[known] += 1
                    item[stage] = (item[stage] or 0) + int(row[stage])
    return {"turns": len(turns), "limit": _MAX_TURNS, "expressions": list(totals.values())}


def snapshot(core, *, umo: str, trace: str | None = None) -> dict:
    """Return current inventory and recent usage, or strictly one frozen trace."""
    if not isinstance(umo, str) or not _SCOPE.fullmatch(umo):
        return _missing("invalid_umo")
    if trace is not None and (not isinstance(trace, str) or trace == "-" or not _TRACE.fullmatch(trace)):
        return _missing("invalid_trace")
    try:
        learner = getattr(core, "internal_learning", None)
        host = getattr(core, "expression_host", None)
        if (not host or host.sovereign is not core or not learner or not learner.ready or learner.closed
                or not learner.engine or learner.engine.closed):
            return _missing("learning_unavailable")
        engine = learner.engine
        expressions = engine.expressions
        if not expressions.enabled(umo):
            return _missing("scope_disabled")
        tag = _tag(core, umo)
        history = expressions.panel_turns.get(umo, {})
        if trace is not None:
            turn = history.get(trace)
            if not turn or turn.tag != tag:
                return _missing("trace_unavailable")
            return {"available": True, "reason": None, "data": {"turn": turn.view()}}

        # Use the actual bound persona. Do not fill the engine's logical lookup caches.
        persona = engine.current_personas.get(umo)
        if persona:
            pid = engine.resolve_persona_id(umo, persona)
        else:
            current = core.learning_persona()
            pid = clean_persona_id(current.persona_id)
            persona = hashlib.sha256((current.persona_id + "\0" + current.prompt).encode()).hexdigest()
        key = pid or persona
        excluded = _excluded(core, umo)
        entries = (r for r in engine._entries_for_scope(umo)
                   if r["category"] in {"expression_style", "expression_adjustment"}
                   and (not pid or not r.get("persona_id") or r["persona_id"] == pid))
        learned, skipped = expressions.wording_pool(
            umo, persona, pid, entries, time.time(),
            lambda authors: excluded.isdisjoint(account_id(uid) for uid in authors),
        )
        inventory = _inventory(core, umo, key, learned, skipped, excluded)
        records = tuple(history.values())
        turns = [turn.view() for turn in records if turn and turn.tag == tag and turn.key == key]
        latest = turns[-1] if turns and records[-1] and records[-1].details["trace"] == turns[-1]["trace"] else None
        data = {"inventory": inventory, "turn": latest, "usage": _usage(turns)}
        return {"available": True, "reason": None, "data": data}
    except Exception:
        return _missing("evidence_unavailable")
