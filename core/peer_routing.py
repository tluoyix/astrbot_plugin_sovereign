"""One ephemeral group-turn estimate, never a new platform fact or a learning label."""
from __future__ import annotations

import time
from copy import deepcopy
from hashlib import blake2b
from contextlib import contextmanager
from dataclasses import dataclass, replace

from . import member_boundary
from .evidence import routing_ledger
from .graph import ConversationNode
from .peer_relations import infer
from .session_runtime import source_recalled
from .sovereign import panel_relation

KINDS = ("single", "multi", "group", "self", "quote", "unknown")
METRICS = tuple("peer_relation_" + key for key in (
    "shadow_only_seen", "shadow_only_different", "pending_followup", "reply_followup",
    "seen", "different", "recovered", "bot_to_peer", "applied", "stale", "error",
    "thread_reply", "thread_recipient", "pointer_error", "reused",
    "rank_calls", "rank_fallback", "llm_calls", "llm_fallback", "elapsed_ms", *KINDS))
_PROTECTED = {"explicit_reply", "explicit_mention", "direct_name_call", "platform_wake",
              "recipient_stopped", "recipient_unresolved", "recipient_llm_match", "recipient_llm_none"}
_HINTS = {
    "peer": "这句很可能在接另一位群友的话，避免替对方回答。",
    "multi": "这句可能在和多位群友交谈。",
    "bot": "这句可能在接你先前的话，结合现场核对。",
    "group": "这句可能面向全群。",
    "self": "发言者可能在补充自己的上一句话。",
    "quote": "引用的原作者和实际对话对象可能不同。",
}


def _mark(host, name, amount=1):
    host._metric("peer_relation_" + name, amount)


def _observe_only(cfg, runtime):
    # Match the full platform-scoped group, never a suffix or a bare group ID.
    umo = getattr(runtime, "umo", "") or ""
    group = str(getattr(runtime, "group_id", "") or "")
    platform, sep, tail = umo.rpartition(":GroupMessage:")
    return bool(platform and sep and group and tail == group and
                umo in getattr(cfg, "peer_shadow_sessions", ()))


def _mode(host, runtime):
    cfg = host._runtime_config
    if (not cfg.conversation_router_enabled or not cfg.rule_topic_routing_enabled
            or runtime.scope_kind != "group" or not runtime.bot_id):
        return "off"
    in_scope = getattr(host, "is_runtime_scope_enabled", None)
    mode = getattr(cfg, "peer_relation_mode", "off")
    if mode not in ("shadow", "active") or (callable(in_scope) and not in_scope(runtime)):
        return "off"
    if _observe_only(cfg, runtime):
        return "shadow" if callable(in_scope) else "off"
    permits = getattr(getattr(host, "sovereign", None), "_permitted", None)
    if callable(permits) and not permits(runtime.umo):
        return "off"
    return mode


def _shadow(host, runtime):
    check = getattr(host, "is_session_shadow_mode", None)
    cfg = getattr(getattr(host, "sovereign", None), "cfg", {}) or {}
    return (host.shadow_mode or cfg.get("dry_run") or cfg.get("mode") in {"off", "shadow"}
            or (callable(check) and check(runtime.umo, group_id=runtime.group_id)))


def _source(runtime, row):
    meta = row.metadata
    return (row.msg_id, row.timestamp, row.user_id, row.text, row.reply_to_id,
            tuple(row.mentioned_users), tuple(meta.get("actual_mentions") or ()),
            meta.get("quoted_author_id"), meta.get("is_wake"), meta.get("sender_name"),
            meta.get("dialogue_stop_revision"), meta.get("has_media"), meta.get("has_poke"),
            meta.get("turn_id"), meta.get("trigger_user_id"), meta.get("dialogue_delivered"),
            source_recalled(runtime, row))


def _prior(runtime, node, cache, *, preview=False):
    # A tied timestamp is resolved by DAG order, never by the platform ID.
    recent = runtime.dag.get_recent_nodes(cache + 1)
    if not recent or recent[-1].timestamp > node.timestamp or (
            not preview and recent[-1] is not node):
        recent = runtime.dag.get_recent_nodes(0)
    if preview:
        return [n for n in recent if n.timestamp <= node.timestamp and n.msg_id != node.msg_id][-cache:]
    for i, item in enumerate(recent):
        if item is node:
            return recent[max(0, i - cache):i]
    return None


def _snapshot(host, runtime, event, history, node):
    """Filter provenance before both local inference and optional model calls."""
    cfg, bot = host._runtime_config, runtime.bot_id
    stops = runtime.topic_stop_revisions
    frames, rows, authors = [], {}, {}
    for row in [*history, node]:
        meta = row.metadata
        uid = row.user_id
        owner = meta.get("trigger_user_id") if uid == bot else uid
        revision = stops.get(owner, 0)
        # Old snapshots did not retain media flags. Do not forward their captions.
        legacy = uid != bot and meta.get("turn_id") and "has_media" not in meta
        if (not uid or legacy or source_recalled(runtime, row) or meta.get("has_poke") or meta.get("has_media") or
                any(meta.get(k) for k in ("hidden", "deleted", "is_private", "is_forward", "forwarded",
                                          "image_blocked", "multi_speaker_ambient", "merged_into")) or
                (uid == bot and meta.get("dialogue_delivered") is False) or
                meta.get("dialogue_stop_revision", 0) != revision or
                not 0 <= node.timestamp - row.timestamp <= max(cfg.peer_active_seconds, cfg.peer_question_seconds)):
            continue
        mentions = list(meta.get("actual_mentions", row.mentioned_users) or ())
        quoted = authors.get(row.reply_to_id) or meta.get("quoted_author_id", "")
        if row.reply_to_id and not quoted:
            continue
        authors[row.msg_id] = uid
        sources = {x for x in (uid, *mentions, quoted, owner) if x and x != "all"}
        frames.append(dict(frame_id=row.msg_id, author_uid=uid, source_uids=sorted(sources),
                           text=row.text[:1024], kind="event", provenance_complete=True))
        rows[row.msg_id] = ConversationNode(row.msg_id, uid, "", row.timestamp, row.reply_to_id,
            mentions, metadata={"sender_name": str(meta.get("sender_name") or "")[:40],
                                "quoted_author_id": quoted, "is_wake": bool(meta.get("is_wake")),
                                "trigger_user_id": owner if uid == bot and meta.get("dialogue_delivered") is True else "",
                                "dialogue_delivered": meta.get("dialogue_delivered") if uid == bot else None})
    if not frames or frames[-1]["frame_id"] != node.msg_id:
        return None
    allowed, state = member_boundary.filter_frames(host, event, frames, purpose="role_input")
    if not state.available and (member_boundary.fail_closed(state) or state.service is not None):
        return None
    texts = {f["frame_id"]: f["text"] for f in allowed if isinstance(f.get("text"), str)}
    visible, targets = [], set()
    for frame in frames:
        mid = frame["frame_id"]
        if mid not in texts:
            continue
        row = rows[mid]
        row.text = texts[mid][:1024]
        visible.append(row)
        targets.update(frame["source_uids"])
    if not visible or visible[-1].msg_id != node.msg_id:
        return None
    captured = getattr(event, "_sovereign_boundary_policy_snapshot", None)
    if not member_boundary.dispatch_targets_current(host, event, targets, captured):
        return None
    return visible[:-1], visible[-1], targets


def identity_of(host):
    cfg = getattr(getattr(host, "sovereign", None), "cfg", {}) or {}
    return cfg.get("persona_id"), cfg.get("self_name")


def _fingerprint(history, node, cfg):
    data = [(n.msg_id, n.timestamp, n.user_id, n.text, n.reply_to_id,
             tuple(n.mentioned_users), n.metadata) for n in (*history, node)]
    return (cfg.peer_window, cfg.peer_cache, cfg.peer_top_k, cfg.peer_active_seconds,
            cfg.peer_question_seconds, blake2b(repr(data).encode(), digest_size=20).digest())


def _estimate(host, history, node, bot, scores=None, runtime=None):
    cfg = host._runtime_config
    # Only the estimate can fall back to the persona name. Keep wake aliases unchanged.
    aliases = host.bot_names
    if not aliases:
        identity = getattr(getattr(host, "sovereign", None), "cfg", None) or {}
        name = str(identity.get("self_name") or "").strip()
        aliases = (name,) if name else ()
    features = None
    if runtime is not None:
        scope = (runtime.umo, runtime.epoch, bot, tuple(aliases), identity_of(host))
        if getattr(runtime, "_pointer_scope", None) != scope:
            runtime._pointer_scope = scope
            runtime._pointer_features = {}
            runtime._pointer_last = None
        features = runtime._pointer_features
        # Re-apply membership and privacy filtering on every pass. Store no
        # originating messages in the deduplication key.
        keep = {row.msg_id: row.text.strip()[:512] for row in history[-32:]}
        for mid in list(features):
            if keep.get(mid) != features[mid][0]:
                del features[mid]
        key = _fingerprint(history, node, cfg)
        previous = getattr(runtime, "_pointer_last", None)
        if scores is None and previous and previous[0] == key:
            _mark(host, "reused")
            return deepcopy(previous[1])
    result = infer(history, node, bot, bot_names=aliases, window=cfg.peer_window,
                   cache=cfg.peer_cache, top_k=cfg.peer_top_k, active_seconds=cfg.peer_active_seconds,
                   question_seconds=cfg.peer_question_seconds, semantic_scores=scores,
                   features=features)
    if result.get("pointer_error"):
        _mark(host, "pointer_error")
    elif runtime is not None and scores is None:
        runtime._pointer_last = key, deepcopy(result)
    return result


def _hint(result, bot):
    if not result or result["ambiguous"] or result["confidence"] < .8:
        return ""
    kind = result["kind"]
    if kind != "quote" and bot in result["ids"]:
        kind = "bot"
    elif kind == "single":
        kind = "peer"
    return _HINTS.get(kind, "")


def before_jev(host, runtime, event, parsed, *, measure=False):
    """Early sovereign Jev runs before debounce. Offer a local hint, never wait for I/O."""
    try:
        if not runtime:
            return
        mode = _mode(host, runtime)
        publish = mode == "active" and not _shadow(host, runtime)
        if (mode == "off" or (not publish and not measure)
                or getattr(event, "_sovereign_boundary_silence", False)
                or host._looks_like_strong_address(parsed, runtime)
                or parsed.has_poke or parsed.has_media or not parsed.text):
            return
        # A replay must not turn a withdrawn or media event into a fresh text
        # event, or pick up messages that arrived after the original event.
        existing = runtime.dag.get_node(parsed.message_id) if parsed.message_id else None
        if existing and (source_recalled(runtime, existing) or existing.metadata.get("has_media")
                         or existing.metadata.get("has_poke")):
            return
        node = ConversationNode(parsed.message_id or "_incoming", parsed.sender_id, parsed.text,
            existing.timestamp if existing else host.time_service.time(), parsed.reply_to_id, list(parsed.platform_mentions),
            metadata={"quoted_author_id": getattr(parsed, "reply_sender_id", ""),
                      "dialogue_stop_revision": runtime.topic_stop_revisions.get(parsed.sender_id, 0)})
        history = _prior(runtime, existing or node, host._runtime_config.peer_cache, preview=existing is None)
        if history is None:
            return
        snap = _snapshot(host, runtime, event, history, node)
        if snap:
            result = _estimate(host, snap[0], snap[1], runtime.bot_id, None, runtime)
            if publish:
                hint = _hint(result, runtime.bot_id)
                if hint:
                    event.set_extra("sovereign_peer_preview", hint)
                    if measure:
                        result = dict(result, preview_hint_published=True)
            if measure:
                return snap[0], snap[1], result
    except Exception:
        _mark(host, "error")


@dataclass
class Opinion:
    mode: str
    result: dict
    stamp: tuple
    targets: set
    protected: bool
    elapsed_ms: int = 0


def _stamp(turn, prefix):
    routing = turn.node.metadata.get("routing", {})
    return (turn.runtime.bot_id, tuple(sorted(turn.runtime.topic_stop_revisions.items())),
            tuple(_source(turn.runtime, n) for n in [*prefix, turn.node]),
            tuple(routing.get("addressee_ids", ())), routing.get("addressee_confidence"),
            routing.get("bot_is_addressee"), routing.get("addressee_ambiguous"),
            tuple(routing.get("evidence", ())), routing.get("recipient_anchor_id"))


def _valid(host, turn, opinion):
    mode = _mode(host, turn.runtime)
    if (not host._prepared_turn_current(turn) or mode == "off"
            or (opinion.mode == "active" and mode != "active")):
        return False
    prefix = _prior(turn.runtime, turn.node, host._runtime_config.peer_cache)
    if prefix is None or opinion.stamp != _stamp(turn, prefix):
        return False
    event = turn.result.last_event
    return member_boundary.dispatch_targets_current(host, event, opinion.targets,
        getattr(event, "_sovereign_boundary_policy_snapshot", None))


async def evaluate(host, turn):
    """Run after existing enrichment and before the gate. No I/O under the session lock."""
    try:
        runtime, cfg, node = turn.runtime, host._runtime_config, turn.node
        mode = _mode(host, runtime)
        if (mode == "off" or node.user_id == runtime.bot_id or turn.poke_context is not None
                or getattr(turn, "semantic_routing", None)
                or getattr(turn.result.last_event, "_sovereign_boundary_silence", False)):
            return None
        started = time.monotonic()
        async with runtime.state_lock:
            mode = _mode(host, runtime)
            if mode == "off" or not host._prepared_turn_current(turn):
                return None
            prefix = _prior(runtime, node, cfg.peer_cache)
            routing = node.metadata.get("routing", {})
            codes = set(routing.get("evidence", ()))
            if prefix is None or not routing or codes & {"recipient_stopped", "recipient_unresolved"}:
                return None
            snap = _snapshot(host, runtime, turn.result.last_event, prefix, node)
            if not snap:
                return None
            history, current, targets = snap
            # A previous fragment's pointers remain authoritative for the entire turn.
            protected = bool(turn.explicit_platform or codes & _PROTECTED or
                             any(n.reply_to_id or n.mentioned_users or n.metadata.get("is_wake")
                                 for n in (turn.turn_nodes or (node,))))
            if mode == "active" and _shadow(host, runtime):
                mode = "shadow"
            opinion = Opinion(mode, _estimate(host, history, current, runtime.bot_id, None, runtime),
                              _stamp(turn, prefix), targets, protected)
        result = opinion.result
        if (mode == "active" and not protected and result["ambiguous"]
                and result["reason"] != "low_information" and result["candidates"]
                and cfg.discussion_judgment_mode != "llm" and len(turn.turn_nodes) <= 1
                and not any(getattr(p, "has_media", False) for p in turn.parsed_events)):
            from .peer_models import rank_messages, disambiguate
            if cfg.peer_reranker_provider and len(result["candidates"]) > 1:
                _mark(host, "rank_calls")
                scores = await rank_messages(host.context, cfg.peer_reranker_provider, history, current,
                                             window=cfg.peer_window)
                if scores:
                    result = _estimate(host, history, current, runtime.bot_id, scores)
                else:
                    _mark(host, "rank_fallback")
            if cfg.peer_llm_provider and result["ambiguous"] and result["bot_plausible"]:
                from .llm_adapter import LLMAdapter
                async with runtime.state_lock:
                    if not _valid(host, turn, opinion) or _shadow(host, runtime):
                        _mark(host, "stale")
                        return None
                _mark(host, "llm_calls")
                answer = await disambiguate(LLMAdapter(host.context, configured_provider_id=cfg.peer_llm_provider),
                    runtime.umo, history, current, runtime.bot_id, result)
                if answer:
                    result = answer
                else:
                    _mark(host, "llm_fallback")
        return replace(opinion, result=result, elapsed_ms=round((time.monotonic() - started) * 1000))
    except Exception:
        _mark(host, "error")
        return None


def record_estimate(host, runtime, routing, result, elapsed_ms):
    """The inbound observation-only path shares the regular gate's counters."""
    old, ids = set(routing.get("addressee_ids", ())), result["ids"]
    _mark(host, "seen")
    extra = _observe_only(host._runtime_config, runtime)
    if extra:
        _mark(host, "shadow_only_seen")
    _mark(host, result["kind"])
    if result["reason"] in ("pending_followup", "reply_followup", "thread_reply", "thread_recipient"):
        _mark(host, result["reason"])
    _mark(host, "elapsed_ms", elapsed_ms)
    if old != set(ids):
        _mark(host, "different")
        if extra:
            _mark(host, "shadow_only_different")
        if not old and ids:
            _mark(host, "recovered")
        if runtime.bot_id in old and ids and runtime.bot_id not in ids:
            _mark(host, "bot_to_peer")


def gate_view(host, turn, opinion):
    """Caller holds the lock. A strong peer match may lower a gate score, never force a wake."""
    if opinion is None:
        return None
    observed = hinted = applied = False
    try:
        if getattr(turn, "semantic_routing", None) or not _valid(host, turn, opinion):
            _mark(host, "stale")
            return None
        routing = turn.node.metadata["routing"]
        result, bot = opinion.result, turn.runtime.bot_id
        old, ids = set(routing.get("addressee_ids", ())), result["ids"]
        record_estimate(host, turn.runtime, routing, result, opinion.elapsed_ms)
        shadow = opinion.mode != "active" or _shadow(host, turn.runtime)
        observed = True
        if shadow or result["ambiguous"] or result["confidence"] < .8 or len(turn.turn_nodes) > 1:
            return None
        hint = _hint(result, bot)
        if hint and (not opinion.protected or result["kind"] == "quote"):
            turn.result.last_event.set_extra("sovereign_peer_hint", hint)
            hinted = True
        if opinion.protected or bot in ids or (old == set(ids) and result["kind"] != "group"):
            return None
        if not ids and result["kind"] not in {"group", "self"}:
            return None
        if old and not set(routing.get("evidence", ())) & {"rule_recipient_continuation", "rule_recipient_reciprocal"}:
            return None
        evidence = [c for c in routing.get("evidence", ()) if c not in {
            "recipient_unknown", "rule_recipient_reciprocal", "rule_recipient_continuation"}]
        evidence.append("peer_estimate")
        view = dict(routing, addressee_ids=list(ids), addressee_ambiguous=not ids,
                    addressee_confidence=result["confidence"] if ids else 0.,
                    bot_is_addressee=False, bot_addressee_confidence=0., recipient_anchor_id="",
                    ambiguous=not ids or routing.get("topic_ambiguous", True), evidence=evidence)
        view["ledger"] = routing_ledger(view)
        _mark(host, "applied")
        applied = True
        return view
    except Exception:
        _mark(host, "error")
        return None
    finally:
        if observed:
            panel_relation.record_relation(
                host, turn.runtime, turn.result.last_event, turn.node, routing, result, opinion.targets,
                mode="shadow" if shadow else "active", elapsed_ms=opinion.elapsed_ms,
                protected=opinion.protected, hinted=hinted, applied=applied, fragments=turn.turn_nodes)


@contextmanager
def for_gate(host, turn, opinion):
    """Expose a temporary routing view only for the synchronous, locked gate."""
    view = gate_view(host, turn, opinion)
    if view is None:
        yield
        return
    meta = turn.node.metadata
    original = meta["routing"]
    # A broadcast must not inherit the author's previous direct wake as a
    # supplement. Keep this exclusion local to the synchronous admission step.
    flags = getattr(turn.result, "metadata", None)
    broadcast = opinion.result["kind"] == "group" and isinstance(flags, dict)
    if broadcast:
        had_flag, old_flag = "peer_directed" in flags, flags.get("peer_directed")
        flags["peer_directed"] = True
    meta["routing"] = view
    try:
        yield
    finally:
        meta["routing"] = original
        if broadcast:
            if had_flag:
                flags["peer_directed"] = old_flag
            else:
                flags.pop("peer_directed", None)
