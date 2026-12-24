"""Bounded evidence from existing peer decisions. Snapshot never evaluates a policy.

A platform message is the join key within a live session. Only the authoritative
event's sovereign_trace can make a row addressable by trace. In particular an
ingress refusal and an independent local observation normally have no trace.
"""
from __future__ import annotations

import re
import weakref
from copy import deepcopy
from dataclasses import dataclass, field
from functools import wraps

from ..evidence import ROUTING_CODES, finite_number


_LIMIT = 32
_REASONS = frozenset({
    "explicit_mention", "direct_name", "explicit_reply", "unresolved_reference",
    "low_information", "open_address", "self_supplement", "recent_speaker",
    "question_answer", "incoming_contact", "pending_followup", "reply_followup",
    "no_context", "weak_evidence", "close_candidates", "peer_llm",
    "thread_reply", "thread_recipient",
})


def _identifier(value):
    if isinstance(value, str) and re.fullmatch(r"[\w.:-]{1,128}", value) and value not in {"-", "None", "unknown"}:
        return value
    return None


def _ids(values, limit=16):
    if not isinstance(values, (tuple, list)) or len(values) > limit or not all(_identifier(v) for v in values):
        raise ValueError("invalid evidence IDs")
    return list(values)


def _passive(func):
    """Telemetry must not affect admission, delivery, recall or exception handling."""
    @wraps(func)
    def capture(*args, **kwargs):
        try:
            func(*args, **kwargs)
        except Exception:
            pass
    return capture


@dataclass
class _Entry:
    row: dict
    refs: set = field(default_factory=set)
    roles: dict = field(default_factory=dict)


@dataclass
class _Window:
    owner: weakref.ReferenceType
    epoch: int
    rows: dict[str, _Entry] = field(default_factory=dict)

    @_passive
    def forget(self, mid):
        for key, entry in list(self.rows.items()):
            if mid in entry.refs:
                del self.rows[key]


def _session(core, umo):
    if not isinstance(umo, str) or not re.fullmatch(r"[^\s:]+:GroupMessage:[^\s:]+", umo):
        return None
    host = getattr(core, "expression_host", None)
    if host is None or getattr(host, "sovereign", None) is not core:
        return None
    rt = host._sessions.get(umo)
    if (rt is not None and rt.umo == rt.session_key == umo and rt.scope_kind == "group"
            and str(rt.group_id) == umo.rsplit(":", 1)[-1]):
        return rt
    return None


def _live(rt, refs):
    for mid in refs:
        if rt.is_recalled(mid):
            return False
        node = rt.dag.get_node(mid)
        if node and (node.metadata.get("recalled") or node.metadata.get("quoted_recalled")):
            return False
    return True


def _save(host, rt, event, mid, sender, key, value, *, refs=(), participants=(), local=False):
    core = host.sovereign
    source_id = getattr(event, "message_id", None) or getattr(getattr(event, "message_obj", None), "message_id", None)
    if (_session(core, rt.umo) is not rt or not _identifier(mid) or not _identifier(sender)
            or str(source_id or "") != mid
            or getattr(event, "unified_msg_origin", None) != rt.umo
            or getattr(event, "_sovereign_epoch", rt.epoch) != rt.epoch
            or getattr(event, "_sovereign_boundary_silence", False)):
        return
    trace = None if local else _identifier(core._trace(event))
    refs = {mid, *(x for x in refs if x)}
    if not _live(rt, refs):
        return
    window = getattr(rt, "_panel_relation", None)
    if not window or window.owner() is not core or window.epoch != rt.epoch:
        window = rt._panel_relation = _Window(weakref.ref(core), rt.epoch)
    entry = window.rows.get(mid)
    if entry is None:
        entry = _Entry(dict(message_id=mid, sender_id=sender, trace=trace, bot_id=_identifier(rt.bot_id)))
    elif (entry.row["sender_id"] != sender or entry.row["bot_id"] != rt.bot_id
          or (entry.row["trace"] and trace != entry.row["trace"])):
        return
    if not entry.row["trace"] and trace:
        # The ingress check runs before the same message is given a trace.
        if set(entry.row) - {"message_id", "sender_id", "trace", "bot_id", "round"}:
            return
        entry.row["trace"] = trace
    peers = host._runtime_config.peer_bot_ids
    for uid in (sender, rt.bot_id, *participants):
        if _identifier(uid):
            entry.roles.setdefault(uid, "self" if uid == rt.bot_id else "group" if uid == "all"
                                   else "peer_bot" if uid in peers else "member")
    if len(entry.refs | refs) > 192:
        return
    entry.refs.update(refs)
    if key == "round" and entry.row.get("round", {}).get("delivered") and not value["delivered"]:
        # A late tail send check cannot undo the successful first fragment.
        value["delivered"] = True
    entry.row[key] = value
    window.rows[mid] = entry
    if len(window.rows) > _LIMIT:
        del window.rows[next(iter(window.rows))]


def _estimate(result):
    kind, reason = result["kind"], result["reason"]
    if kind not in {"quote", "group", "self", "single", "multi", "unknown"} or reason not in _REASONS:
        raise ValueError("unrecognized estimate")
    candidates = []
    for row in result["candidates"][:4]:  # three members plus the reserved self candidate
        uid, mid = _identifier(row["user_id"]), _identifier(row["message_id"])
        if uid and mid and row["reason"] in _REASONS:
            candidates.append(dict(user_id=uid, message_id=mid, score=finite_number(row["score"]),
                                   reason=row["reason"]))
    return dict(kind=kind, ids=_ids(result["ids"]), reason=reason, confidence=finite_number(result["confidence"]),
                ambiguous=bool(result["ambiguous"]), quoted_author_id=_identifier(result["quoted_author_id"]),
                candidates=candidates, support_ids=_ids(result["support_ids"]),
                question_ids=_ids(result["question_ids"], 32))


def _evidence(estimate):
    refs = [*estimate["support_ids"], *estimate["question_ids"]]
    members = [*estimate["ids"], estimate["quoted_author_id"]]
    if estimate["kind"] == "group":
        members.append("all")
    for candidate in estimate["candidates"]:
        refs.append(candidate["message_id"])
        members.append(candidate["user_id"])
    return refs, members


@_passive
def record_relation(host, rt, event, node, routing, result, targets, *, mode, elapsed_ms,
                    protected=False, hinted=False, applied=False, fragments=()):
    """Called after validation, before the ephemeral gate view can replace routing."""
    estimate = _estimate(result)
    refs, members = _evidence(estimate)
    refs.extend(n.msg_id for n in fragments)
    refs.extend(n.reply_to_id for n in fragments)
    refs.append(node.reply_to_id)
    mentions = _ids(node.metadata.get("actual_mentions", node.mentioned_users))
    old = None
    previous = _ids(routing.get("addressee_ids", ()))
    if "addressee_ids" in routing and set(previous) <= set(targets) | {rt.bot_id, "all"}:
        anchor = _identifier(routing.get("recipient_anchor_id"))
        old = dict(ids=previous, confidence=finite_number(routing.get("addressee_confidence")),
                   ambiguous=bool(routing.get("addressee_ambiguous", not previous)), anchor_id=anchor,
                   evidence=[x for x in routing.get("evidence", ()) if x in ROUTING_CODES][:12])
        refs.append(anchor)
        members.extend(previous)
    value = dict(mode=mode, previous=old, estimate=estimate, mentions=mentions,
                 quote_id=_identifier(node.reply_to_id), protected=protected, elapsed_ms=int(elapsed_ms),
                 different=(set(previous) != set(estimate["ids"])) if old is not None else None,
                 hint_published=hinted, applied=applied)
    _save(host, rt, event, node.msg_id, node.user_id, "relation", value, refs=refs,
          participants=members + mentions, local=mode == "local_only")


@_passive
def record_precheck(host, rt, event, parsed, probe, stamp):
    if (stamp != (rt.epoch, getattr(rt, "_panel_reset", 0), rt.topic_stop_revisions.get(parsed.sender_id, 0))
            or probe.core_id != id(host.sovereign) or probe.session != rt.umo):
        return
    preview = _estimate(probe.preview) if probe.preview else None
    refs, members = _evidence(preview) if preview else ([], [])
    refs.append(parsed.reply_to_id)
    potential = probe.called and probe.candidate
    value = dict(mode=probe.mode, candidate=probe.candidate, filter_enabled=probe.filter_enabled,
                 quote_id=_identifier(parsed.reply_to_id), hint_published=probe.hinted,
                 called=probe.called, skipped=probe.skipped, would_save=potential,
                 comparison=probe.comparison if potential else None, preview=preview)
    _save(host, rt, event, parsed.message_id, parsed.sender_id, "precheck", value,
          refs=refs, participants=members)


@_passive
def record_weight(host, rt, events, nodes, history, weight, blocked):
    # No copy of node text, provider output or the random seed. Never draw again.
    target = _identifier(weight.target_id)
    value = dict(scene=weight.scene, target_id=target, basis=weight.basis, depth=weight.depth,
                 scene_factor=weight.scene_factor, chain_factor=weight.chain_factor,
                 factor=weight.factor, sample=finite_number(weight.sample),
                 sample_rejected=weight.withheld, blocked=blocked)
    refs = [mid for n in nodes for mid in (n.msg_id, n.reply_to_id)]
    if weight.depth > 1:
        refs.extend(n.msg_id for n in history)
    _save(host, rt, events[-1], nodes[-1].msg_id, nodes[-1].user_id, "weight", value,
          refs=refs, participants=(target,))


@_passive
def record_round(host, rt, event, parsed, uid, source, sources, *, allowed, delivered, touch):
    """Observe the existing hard check, including denials before adjudication."""
    if uid != parsed.sender_id or parsed.unified_msg_origin != rt.umo:
        return
    cfg = host._runtime_config
    shadow = bool(touch and host.shadow_mode)
    value = dict(stage="commit" if delivered else "ingress" if touch else "send", shadow=shadow,
                 used=len(sources), limit=cfg.peer_bot_max_rounds, reset_seconds=cfg.peer_bot_reset_seconds,
                 counted=source in sources, allowed=allowed, blocked=not allowed and not delivered and not shadow,
                 delivered=delivered)
    _save(host, rt, event, parsed.message_id, uid, "round", value, refs=(parsed.reply_to_id,))


def _edges(row):
    sender = row["sender_id"]
    edges = []

    def edge(target, kind, mode, reason, *, source=sender):
        if source and target:
            edges.append(dict(source=source, target=target, kind=kind, mode=mode, reason=reason,
                              message_id=row["message_id"], trace=row["trace"]))

    relation = row.get("relation")
    preview = row.get("precheck", {}).get("preview")
    if relation:
        for uid in relation["mentions"]:
            edge(uid, "mention", "platform", "explicit_mention")
        old = relation["previous"]
        if old:
            for uid in old["ids"]:
                edge(uid, "previous", "baseline", next(iter(old["evidence"]), None))
    estimate = relation["estimate"] if relation else preview
    if estimate:
        edge(estimate["quoted_author_id"], "quote", "platform", "explicit_reply")
        targets = {"group": ["all"], "self": [sender]}.get(estimate["kind"], estimate["ids"])
        if relation:
            mode = "gate" if relation["applied"] else "hint" if relation["hint_published"] else (
                "observe" if relation["mode"] == "active" else relation["mode"])
        else:
            mode = "skip" if row["precheck"]["skipped"] else (
                "hint" if row["precheck"]["hint_published"] else "preview")
        for uid in targets:
            edge(uid, "estimate" if relation else "preview", mode, estimate["reason"])
    if weight := row.get("weight"):
        edge(weight["target_id"], "weight", "blocked" if weight["blocked"] else "retained", weight["basis"])
    if row.get("round", {}).get("delivered"):
        edge(sender, "delivery", "commit", "peer_round", source=row["bot_id"])
    return edges


def _ratio(n, d):
    return round(n / d, 4) if d else None


def _stats(rows):
    relations = [r["relation"] for r in rows if "relation" in r]
    compared = [r for r in relations if r["different"] is not None]
    different = sum(r["different"] for r in compared)
    checks = [r["precheck"] for r in rows if "precheck" in r]
    calls = sum(c["called"] for c in checks)
    potential = sum(c["would_save"] for c in checks)
    agree = sum(c["comparison"] == "agree" for c in checks)
    conflict = sum(c["comparison"] == "conflict" for c in checks)
    return dict(
        relation=dict(observed=len(relations), compared=len(compared), different=different,
                      agreement_rate=_ratio(len(compared) - different, len(compared)),
                      shadow=sum(r["mode"] == "shadow" for r in relations),
                      local_only=sum(r["mode"] == "local_only" for r in relations),
                      applied=sum(r["applied"] for r in relations),
                      pending_followup=sum(r["estimate"]["reason"] == "pending_followup" for r in relations),
                      reply_followup=sum(r["estimate"]["reason"] == "reply_followup" for r in relations)),
        precheck=dict(observed=len(checks), candidate=sum(c["candidate"] for c in checks),
                      calls=calls, would_save=potential, potential_rate=_ratio(potential, calls),
                      skipped=sum(c["skipped"] for c in checks), agree=agree, conflict=conflict,
                      unresolved=potential - agree - conflict, agreement_rate=_ratio(agree, agree + conflict)),
        bot=dict(weighted=sum("weight" in r for r in rows),
                 weight_blocked=sum(r.get("weight", {}).get("blocked", False) for r in rows),
                 round_blocked=sum(r.get("round", {}).get("blocked", False) for r in rows)),
    )


def _limits(host, rt):
    # A live counter is *not* historical evidence. Mirror idle expiry without
    # calling _peer_reply_allowed (which can refresh/allocate actual counters).
    if not rt.peer_bot_rounds:
        return []
    cfg, now = host._runtime_config, host.time_service.wall_time()
    result = []
    for uid, state in rt.peer_bot_rounds.items():
        if uid not in cfg.peer_bot_ids or not _identifier(uid) or not isinstance(state, dict):
            continue
        left = cfg.peer_bot_reset_seconds - (now - float(state.get("last_activity", 0)))
        if left > 0:
            used = len(state["sources"])
            result.append(dict(peer_id=uid, used=used, limit=cfg.peer_bot_max_rounds,
                               remaining=max(0, cfg.peer_bot_max_rounds - used), reset_in=round(left, 1)))
        if len(result) == _LIMIT:
            break
    return result


def _missing(reason):
    return dict(available=False, reason=reason, data={})


def snapshot(core, *, umo: str, trace: str | None = None) -> dict:
    """Return a detached, session-local evidence window or exactly one known trace."""
    try:
        rt = _session(core, umo)
        if rt is None:
            return _missing("session_unavailable")
        if trace is not None and not _identifier(trace):
            return _missing("invalid_trace")
        window = getattr(rt, "_panel_relation", None)
        entries = []
        if window and window.owner() is core and window.epoch == rt.epoch:
            entries = [entry for entry in reversed(list(window.rows.values()))
                       if trace is None or entry.row["trace"] == trace]
        if trace is not None and len(entries) != 1:
            return _missing("trace_ambiguous" if entries else "trace_unavailable")
        turns, roles = [], {}
        for entry in entries:
            if _live(rt, entry.refs):
                turns.append(deepcopy(entry.row))
                for uid, role in entry.roles.items():
                    roles.setdefault(uid, role)
        data = dict(umo=umo, trace=trace, turns=turns, stats=_stats(turns),
                    nodes=[dict(id=uid, role=role) for uid, role in roles.items()],
                    edges=[edge for row in turns for edge in _edges(row)])
        if trace is None:
            data["round_limits"] = _limits(core.expression_host, rt)
        if not turns and not data.get("round_limits"):
            return _missing("trace_unavailable" if trace is not None else "no_evidence")
        return dict(available=True, reason=None, data=data)
    except Exception:
        return _missing("evidence_unavailable")
