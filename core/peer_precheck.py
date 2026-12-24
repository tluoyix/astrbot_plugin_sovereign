"""Compare local recipient evidence with the *existing* Jev request.

No message text, model answer, user ID or prediction is added to event extras.
The context is scoped to one adjudication and inherited by its wait_for task.
"""
from __future__ import annotations

import time
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from . import peer_routing as peers
from .graph import ConversationNode
from .peer_relations import _BOUNDARY, _CHECK_IN, _PUBLIC, _SUPPLEMENT
from .platform_bridge import _extract_components
from .sovereign import panel_relation


METRICS = tuple("peer_relation_precheck_" + name for name in (
    "observed", "candidate", "calls", "would_save", "agree", "conflict",
    "unresolved", "skipped", "local_only", "error",
))
_CURRENT = ContextVar("sovereign_peer_precheck", default=None)


@dataclass
class Probe:
    core_id: int
    event_id: int
    session: str
    candidate: bool
    filter_enabled: bool
    called: bool = False
    skipped: bool = False
    comparison: str = "unresolved"
    preview: dict | None = None
    mode: str = "shadow"
    hinted: bool = False

    def compare(self, mapped):
        # A fallback is not a confirmed decision against replying.
        if mapped.action in {"reply", "acknowledge", "clarify", "close"}:
            self.comparison = "conflict"
        elif mapped.action == "ignore" and not mapped.reason_code.endswith(
                ("invalid_answer", "low_confidence", "uncertain", "unavailable", "wait")):
            self.comparison = "agree"


def current(core, event):
    probe = _CURRENT.get()
    if probe is not None and (probe.core_id, probe.event_id) == (id(core), id(event)):
        return probe
    return None


def dispatched(core, umo):
    """Count only a real transport attempt, including a failed request."""
    probe = _CURRENT.get()
    if probe is not None and probe.core_id == id(core) and probe.session == umo:
        probe.called = True


def independent(host, parsed):
    """A separate, fully qualified observation group outside speaking scope.

    A normal speaking group also listed for relation-only shadowing keeps its
    existing reply policy. That overlap never authorizes a precheck veto.
    """
    key = str(parsed.unified_msg_origin or "")
    if key not in getattr(host._runtime_config, "peer_shadow_sessions", ()):
        return False
    platform, _, group = key.rpartition(":GroupMessage:")
    if not platform or not group or group != str(parsed.group_id):
        return False
    permitted = getattr(host.sovereign, "_permitted", None)
    return not callable(permitted) or not permitted(key)


def _mark(host, name):
    peers._mark(host, "precheck_" + name)


def record_local(host, runtime, event, parsed):
    """Under the ingress lock, after dedup. No queues, generation or model hooks."""
    try:
        if (not independent(host, parsed) or peers._mode(host, runtime) != "shadow"
                or not parsed.message_id or not parsed.sender_id or not parsed.text
                or parsed.has_media or parsed.has_poke or runtime.dag.get_node(parsed.message_id)
                or getattr(event, "_sovereign_boundary_silence", False)):
            return
        started = time.monotonic()
        now = host.time_service.time()
        mentions = list(parsed.platform_mentions)
        meta = dict(actual_mentions=mentions, quoted_author_id=parsed.reply_sender_id,
                    dialogue_stop_revision=runtime.topic_stop_revisions.get(parsed.sender_id, 0),
                    sender_name=parsed.sender_name, platform_message_id=True,
                    has_media=False, has_poke=False, is_wake=runtime.bot_id in mentions)
        node = ConversationNode(parsed.message_id, parsed.sender_id, parsed.text, now,
                                parsed.reply_to_id, mentions, metadata=meta)
        history = peers._prior(runtime, node, host._runtime_config.peer_cache, preview=True)
        snapshot = peers._snapshot(host, runtime, event, history, node)
        if not snapshot:
            return
        prefix, visible, targets = snapshot
        result = peers._estimate(host, prefix, visible, runtime.bot_id)
        saved = runtime.dag.add_message(node.msg_id, node.user_id, visible.text, now,
                                        node.reply_to_id, mentions, meta)
        host._route_message(runtime, saved)
        elapsed = round((time.monotonic() - started) * 1000)
        routing = saved.metadata.get("routing", {})
        peers.record_estimate(host, runtime, routing, result, elapsed)
        panel_relation.record_relation(host, runtime, event, saved, routing, result, targets,
                                       mode="local_only", elapsed_ms=elapsed)
        _mark(host, "local_only")
    except Exception:
        _mark(host, "error")


def high_confidence(host, runtime, event, parsed, preview):
    """Allow one explicit @ or a tightly constrained reply to a direct peer question.

    An inferred target alone never suffices. Both opt-ins are still required.
    """
    if not preview or not parsed.message_id or not parsed.sender_id:
        return False
    history, visible, result = preview
    targets = list(parsed.platform_mentions or ())
    if (not runtime.bot_id or runtime.bot_id != parsed.self_id
            or parsed.unified_msg_origin != runtime.umo or parsed.sender_id == runtime.bot_id
            or parsed.reply_to_id or parsed.reply_sender_id or parsed.is_at_or_wake
            or parsed.has_media or parsed.has_poke or len(targets) > 1
            or tuple(targets) != host.sovereign._at_ids(event)
            or result["kind"] != "single" or result["ambiguous"] or len(result["ids"]) != 1
            or result["ids"][0] in {"", "0", "None", "unknown", "all", parsed.sender_id, runtime.bot_id}):
        return False
    text = visible.text.strip()
    aliases = (*host.bot_names, host.sovereign.cfg.get("self_name"))
    if (not text or visible.text != parsed.text or len(text) > 512
            or any(name and name.casefold() in text.casefold() for name in aliases)
            or _PUBLIC.match(text) or _BOUNDARY.match(text) or _SUPPLEMENT.match(text)
            or _CHECK_IN.fullmatch(text) or "[提及]" in text or "@" in text
            or any(type(c).__name__.lower() in {"atall", "reply"} for c in _extract_components(event))):
        return False
    if targets:
        return (result["ids"] == targets and result["reason"] == "explicit_mention"
                and result["confidence"] == 1.)
    return _direct_answer(history, visible, result, runtime, parsed)


def _direct_answer(history, current, result, runtime, parsed):
    """Only a literal time/amount reply to an actual, recent @ addressed to the sender."""
    if (result["reason"] != "question_answer" or result["bot_plausible"]
            or len(result["support_ids"]) != 1
            or result["question_ids"] != result["support_ids"]
            or not history or history[-1].msg_id != result["support_ids"][0]):
        return False
    parent = history[-1]
    source = runtime.dag.get_node(parent.msg_id)
    if (source is None or not source.metadata.get("platform_message_id")
            or source.user_id != result["ids"][0] or source.text != parent.text
            or source.reply_to_id or source.metadata.get("is_wake")
            or list(source.metadata.get("actual_mentions") or ()) != [parsed.sender_id]
            or parent.mentioned_users != [parsed.sender_id]
            or not 0 <= current.timestamp - parent.timestamp <= 25
            or any(runtime.bot_id == row.user_id or runtime.bot_id in row.mentioned_users
                   for row in history)):
        return False
    return bool(_LITERAL_ANSWER.fullmatch(current.text.strip()))


_LITERAL_ANSWER = re.compile(
    r"(?:[0-2]?\d[:：][0-5]\d|[零〇一二两三四五六七八九十\d]{1,3}点(?:半|[0-5]?\d分)?"
    r"|\d{1,6}(?:\.\d{1,2})?(?:元|块钱?))[。！!]?"
)


def _prepare(host, runtime, event, parsed):
    cfg = host._runtime_config
    mode = getattr(cfg, "peer_precheck_mode", "shadow")
    relation = peers._mode(host, runtime)
    measure = (mode in {"active", "shadow"} and relation != "off"
               and not peers._observe_only(cfg, runtime)
               and not getattr(event, "_sovereign_boundary_silence", False)
               and not getattr(event, "_sovereign_blocks_native", False))
    preview = peers.before_jev(host, runtime, event, parsed, measure=measure)
    if not measure:
        return None
    candidate = high_confidence(host, runtime, event, parsed, preview)
    core = host.sovereign
    active = (candidate and mode == "active" and relation == "active" and not peers._shadow(host, runtime)
              and core.cfg.get("mode") == "takeover" and core._permitted(runtime.umo))
    return Probe(id(core), id(event), runtime.umo, candidate, active,
                 preview=preview[2] if preview else None, mode=mode,
                 hinted=bool(preview and preview[2].get("preview_hint_published")))


@contextmanager
def resume(host, probe):
    """Complete the measured observation only when a later transport really ran."""
    if probe is None or probe.called:
        yield
        return
    token = _CURRENT.set(probe)
    try:
        yield
    finally:
        _CURRENT.reset(token)
        if probe.called:
            _mark(host, "calls")
            if probe.candidate:
                _mark(host, "would_save")
                _mark(host, probe.comparison)


@contextmanager
def observe(host, runtime, event, parsed):
    """One local preview, then compare against the dispatched Jev action only."""
    try:
        probe = _prepare(host, runtime, event, parsed)
    except Exception:
        _mark(host, "error")
        probe = None
    stamp = None
    if probe is not None:
        stamp = (runtime.epoch, getattr(runtime, "_panel_reset", 0), runtime.topic_stop_revisions.get(parsed.sender_id, 0))
    token = _CURRENT.set(probe)
    try:
        yield
    finally:
        _CURRENT.reset(token)
        if probe is not None:
            _mark(host, "observed")
            if probe.candidate:
                _mark(host, "candidate")
            if probe.skipped:
                _mark(host, "skipped")
            if probe.called:
                _mark(host, "calls")
                if probe.candidate:
                    _mark(host, "would_save")
                    _mark(host, probe.comparison)
            panel_relation.record_precheck(host, runtime, event, parsed, probe, stamp)
