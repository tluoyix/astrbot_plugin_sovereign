"""Carry approved, visible Horizons offers to a confirmed native delivery.

The holder is shared by SDK copies of the same turn. It never contains the
projection document, user quotes, tool output, or a reference to the host.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from hashlib import sha256

from . import turn_evidence
from .horizons_derive.core.contract import normalize_identity


@dataclass
class _Offer:
    key: tuple
    engine_id: int
    persona: str
    identity: str
    epoch: int | None
    pending: list = field(default_factory=list, repr=False)
    tools: dict = field(default_factory=dict, repr=False)
    anchors: dict = field(default_factory=dict, repr=False)
    consumed: bool = False

    def __deepcopy__(self, memo):
        return self

    def add(self, kind, value, label):
        cap = {"topics": 12, "question_ids": 8, "log_ids": 4}[kind]
        entries = self.anchors.setdefault(kind, {})
        label = str(label or "").strip()[:120]
        value = str(value or "").strip()
        if (not value or len(value) > (80 if kind == "topics" else 128)
                or len(label) < 2 or (kind == "log_ids" and not value.startswith("log_"))):
            return
        if len(entries) < cap:
            entries.setdefault(value, label)


def begin(core, event, umo, persona):
    """Set up an empty holder even when an explicit ask will need the tool."""
    try:
        event._sovereign_horizons_receipt = None
        if not umo or ":GroupMessage:" not in umo or event.unified_msg_origin != umo:
            return
        sub = core.internal_horizons
        key = turn_evidence._key(sub, event, turn_evidence.user_text(event))
        if not event.get_sender_id() or not event.get_extra("sovereign_trace") or not event.message_obj.message_id:
            return
        identity = sub.engine.projection.resolve_identity(umo=umo, persona=persona) or ""
        event._sovereign_horizons_receipt = _Offer(
            key, id(sub.engine), persona, identity, getattr(event, "_sovereign_epoch", None),
        )
    except Exception:
        return


def project(event, sel):
    """Stage only the fields rendered into Logic. Reading summaries stay local."""
    offer = getattr(event, "_sovereign_horizons_receipt", None)
    if not isinstance(offer, _Offer) or not offer.identity or not sel.get("matched"):
        return
    for q in (sel.get("reply_projection") or {}).get("questions", [])[:3]:
        if isinstance(q, dict):
            label = str(q.get("question") or "").strip()
            if not label or len(label) > 80:
                continue
            offer.pending.append(("· 待讨论：", "question_ids", q.get("question_id"), label))
    for topic in sel.get("topics", [])[:3]:
        if isinstance(topic, str) and len(topic.strip()) <= 60:
            offer.pending.append(("· 话题：", "topics", topic, topic.strip()))


def visible(event, scene):
    """Only complete entries in the clipped reference section can be used."""
    offer = getattr(event, "_sovereign_horizons_receipt", None)
    if not isinstance(offer, _Offer):
        return
    _, marker, section = scene.rpartition("【本轮参考资料】")
    reference = " ".join(section.partition("【角色见闻参考")[2].split()) if marker else ""
    for prefix, kind, value, label in offer.pending:
        line = " ".join((prefix + label).split())
        _, found, tail = reference.partition(line)
        if found and (not tail or tail.startswith(" ")):
            offer.add(kind, value, label)
            reference = tail
    offer.pending.clear()


def tool(sub, event, identity, result, offered, wire):
    """Stage per-result offers on the SDK copy, without retaining tool output."""
    offer = getattr(event, "_sovereign_horizons_receipt", None)
    if (not isinstance(offer, _Offer) or offer.consumed or not identity or len(offer.tools) >= 8
            or offer.engine_id != id(sub.engine) or result.get("available") is not True):
        return
    if (offer.key != turn_evidence._key(sub, event, turn_evidence.user_text(event))
            or (offer.identity and offer.identity != identity)):
        return
    offer.identity = identity
    entries = []
    for q in result.get("questions", [])[:8]:
        if q.get("question_id") in offered.get("question_ids", ()):
            entries.append(("question_ids", q["question_id"], q.get("question")))
    for reading in result.get("readings", [])[:8]:
        if reading.get("log_id") in offered.get("log_ids", ()):
            entries.append(("log_ids", reading["log_id"], (reading.get("citation") or {}).get("title")))
    labels = {r.get("topic") for key in ("questions", "interests") for r in result.get(key, ())}
    labels.update((r.get("citation") or {}).get("title") for r in result.get("readings", ()))
    for topic in offered.get("topics", ())[:12]:
        if topic and topic in labels:
            entries.append(("topics", topic, topic))
    offer.tools[sha256(wire.encode()).digest()] = entries


def tool_dispatch(event, messages):
    """Only promote a complete, same-call result in the next Logic request."""
    offer = getattr(event, "_sovereign_horizons_receipt", None)
    if not isinstance(offer, _Offer) or offer.consumed or not offer.tools:
        return
    try:
        from .panel_injection import _field
        calls = {}
        for msg in messages or ():
            if _field(msg, "role") == "assistant":
                for call in _field(msg, "tool_calls") or ():
                    key = _field(call, "id")
                    if key:
                        name = _field(_field(call, "function"), "name")
                        calls[key] = key not in calls and name == "query_horizons_topics"
            elif _field(msg, "role") == "tool" and calls.pop(_field(msg, "tool_call_id"), False):
                text = _field(msg, "content")
                if isinstance(text, str) and len(text) <= 65536:
                    for entry in offer.tools.pop(sha256(text.encode()).digest(), ()):
                        offer.add(*entry)
    except Exception:
        return


def _used(label, content):
    # A conservative local prefilter avoids background review for unrelated
    # deliveries. The existing feedback worker still verifies exact quotes.
    candidate = label.casefold().rstrip("。！？!?…")
    return len(re.sub(r"\W", "", candidate)) >= 2 and candidate in content


def delivered(host, runtime, event, text, *, message_id="", message_ids=()):
    """Consume at most one successful, scoped, text-bearing receipt."""
    offer = getattr(event, "_sovereign_horizons_receipt", None)
    if not isinstance(offer, _Offer) or offer.consumed:
        return
    offer.consumed = True
    try:
        if not offer.anchors or not text or getattr(host, "_shutting_down", False):
            return
        core = host.sovereign
        sub = core.internal_horizons
        umo = runtime.umo
        if (event.get_extra("sovereign_merge_turn") is not True
                or event.get_extra("sovereign_exit_umo") != umo
                or runtime.scope_kind != "group" or not core._permitted(umo)
                or not host.is_runtime_scope_enabled(runtime) or host.shadow_mode
                or host.is_session_shadow_mode(umo, group_id=runtime.group_id)
                or core.cfg.get("mode") != "takeover" or core.cfg.get("dry_run")
                or host._sessions.get(umo) is not runtime or sub.closed or not sub.ready
                or id(sub.engine) != offer.engine_id
                or not sub.config.get("enabled", True) or not sub.engine.is_session_allowed(umo)
                or event.unified_msg_origin != umo or runtime.epoch != offer.epoch
                or not host._event_user_revision_is_current(event, runtime)):
            return
        user = turn_evidence.user_text(event)
        if not user or offer.key != turn_evidence._key(sub, event, user):
            return
        member = str(event.get_sender_id())
        source = str(event.message_obj.message_id)
        if (not source or runtime.is_recalled(source) or member == str(runtime.bot_id)
                or str(core.learning_persona().persona_id) != offer.persona):
            return
        identity = sub.engine.projection.resolve_identity(umo=umo, persona=offer.persona)
        if not identity or normalize_identity(identity) != normalize_identity(offer.identity):
            return
        reply = text.strip()[:2000]
        normalized = reply.casefold()
        matched = {kind: [k for k, label in values.items() if _used(label, normalized)]
                   for kind, values in offer.anchors.items()}
        if not any(matched.values()):
            return
        ids = list(dict.fromkeys(str(x)[:128] for x in (message_id, *(message_ids or ())) if x))[:64]
        # The internal subsystem validates identity and queues work off the loop.
        # Never rediscover an external provider or turn the offer into a binding.
        sub.ingest_dynamics_event({
            "schema_version": 1, "kind": "delivery.success", "delivered": True,
            "umo": umo, "member": member, "identity": identity, "text": user[:2000],
            "turn_id": f"{runtime.epoch}:{source}", "source_message_id": source,
            "reply_message_ids": ids, "reply_text": reply, **matched,
        })
    except Exception:
        # Optional feedback must not interrupt sending, learning or cleanup.
        return
