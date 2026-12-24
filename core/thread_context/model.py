"""Causal, in-memory conversation attribution. No persistence, API calls or bot actions."""

from __future__ import annotations

from dataclasses import dataclass, replace

from .encoding import Encoding, Message, address, encode, name_index
from .language import add_projections, projections
from .dialogue import rerank, topic_evidence
from .focus import corroborate
from .relations import confirmed_target
from . import acts, recovery, full
from .network import (
    decode,
    load_weights,
    pool_topics,
    project,
    sparse_features,
    suppress_ties,
    validate,
    kernel_for,
    query_features,
)


@dataclass(slots=True)
class Turn:
    msg: Message
    enc: Encoding
    tid: str
    title: str
    to: tuple[str, ...]
    explicit: bool
    parent: str
    clean: str
    confirmed_target: str
    act: acts.Act | None
    known_topic: bool
    reason: str
    # Keep optional readout separate, so no guessed link can change later evidence.
    recovered: recovery.Attribution | None = None


def _kind(ids, uid):
    if len(ids) > 1:
        return "multi"
    return "self" if ids == (uid,) else "single" if ids else "unknown"


def _title(s):
    s = s.strip(" \n，。：！？!?,.:~～")
    return s[:27] + "…" if len(s) > 28 else s


def _age(now, prev, distance):
    return now - prev if now is not None and prev is not None else distance * 6


def _resolve_calls(history, names, current):
    """A first-time speaker's name can clarify an earlier call in this prefix.

    Do not rewrite cached turns. Explicit platform IDs always take precedence.
    """
    seen = []
    for p in history:
        if p.msg.mentions or p.msg.quote:
            seen.append(p)
            continue
        text = p.msg.text
        if "@" in text or "＠" in text or p.explicit or current.name in text or current.uid in text:
            ids, via, _ = address(p.msg, names)
            if via in ("mention", "vocative", "unresolved_name"):
                target = confirmed_target(p.msg, via, ids, "")
                p = replace(p, to=ids, explicit=bool(ids), confirmed_target=target)
        seen.append(p)
    return seen


class Pointer:
    """CPU-only readout over the host's already filtered conversation graph."""

    def __init__(self):
        self.weights = load_weights()
        validate(self.weights)
        self.tables = projections(self.weights)
        self._kernel = kernel_for(self.weights)
        self.policy, self.relations = "balanced", "window"
        self.compatibility, self.coverage, self.no_topic = "full", "adaptive", "off"

    @staticmethod
    def _output(m, ids, kind, source, tid, status, title, parent, reply_source, reason, trace):
        out = {
            "msg_id": m.mid,
            "sender_id": m.uid,
            "addressee_kind": kind,
            "addressee_ids": list(ids),
            "addressee_source": source,
            "topic_id": tid,
            "topic_status": status,
            "topic_label": title or None,
            "reply_to_id": parent.msg.mid if parent else None,
            "reply_source": reply_source,
            "reply_to_user_id": parent.msg.uid if parent else None,
            "reply_text": None,
            "quoted_id": m.quote or None,
            "reason": reason,
        }
        if trace is not None:
            out["trace"] = trace
        return out

    def predict(self, m, active, aliases):
        trace, ranked, graph = False, 0, None
        names = name_index([p.msg for p in active] + [m], aliases)
        ids, source, clean = address(m, names)
        # Share only immutable lexical data from the current, unexpired session.
        # Names, reply targets, elapsed time and topic membership are always fresh.
        q = next((p.enc for p in reversed(active) if p.clean == clean), None)
        if q is None:
            q = encode(clean)
        f = q.flags
        act = acts.classify(m, q) if self.compatibility != "off" else None
        parent = next((p for p in active if p.msg.mid == m.quote), None)
        if parent and m.author and parent.msg.uid != m.author:
            parent = None
        missing = bool(m.quote and not parent)
        unresolved = source == "unresolved_name"
        kind = _kind(ids, m.uid)
        if source == "all" or (not source and "room" in f):
            source = source or "public"
            kind = "room"
        if parent and not source:
            ids, source = (parent.msg.uid,), "quote"
            kind = _kind(ids, m.uid)
        if (
            missing
            and not source
            and m.author
            and not any(p.msg.mid == m.quote for p in active)
        ):
            ids, source = (m.author,), "quote_author"
            kind = _kind(ids, m.uid)
        explicit = bool(ids or kind == "room" or unresolved)
        shift = "shift" in f
        correction = "correction" in f and not m.quote
        if correction and not explicit:
            kind, source, explicit = "self", "correction", True
        tid, status, label = None, "unknown", ""
        reply_source = "quote" if parent else "none"
        reason = "insufficient"
        trace_obj = {"candidates": [], "tokens": {}} if trace else None

        def inherit(p):
            return p.tid, "continued", p.title or _title(p.enc.raw)

        def new_topic():
            tid = "t:" + m.mid
            used = {p.tid for p in active}
            while tid in used:
                tid = "t:" + tid
            return tid, "new", _title(clean)

        if shift:
            tid, status, label = new_topic()
            reason = "topic_shift"
            if not explicit:
                kind, source = "room", "public"
        elif parent:
            tid, status, label = inherit(parent)
            reason = "quote"
        elif missing:
            reason = "unavailable_quote"
        elif not q.usable or "noise" in f or "close" in f:
            reason = "no_text" if not q.usable else "reaction"
        else:
            active = _resolve_calls(active, names, m)
            visible = list(reversed(active))
            usable = [
                (i, p)
                for i, p in enumerate(visible, 1)
                if p.enc.usable and not ("close" in p.enc.flags or "noise" in p.enc.flags)
            ]
            own = next((p for p in visible if p.msg.uid == m.uid), None)
            if correction:
                own_turns = [p for i, p in usable if p.msg.uid == m.uid]
                if own_turns:
                    parent = own_turns[0]
                    tid, status, label = inherit(parent)
                    reason, reply_source = "correction", "self"
            if not correction and usable and not unresolved:
                candidates, vectors = self._features(m, q, ids, own, usable)
                public = kind == "room"
                adjust = not explicit
                if adjust:
                    topic_evidence(q, candidates, vectors, self.weights["scales"])
                    if self.policy != "v03":
                        corroborate(q, candidates, vectors, self.weights["scales"]["words"])
                decoded = decode(
                    self.weights,
                    vectors,
                    candidates,
                    m.uid,
                    mask_reply=public or len(ids) > 1,
                    address=ids,
                    trace=trace,
                    ranked=ranked,
                    kernel=self._kernel,
                )
                if adjust:
                    decoded = rerank(
                        m,
                        q,
                        visible,
                        candidates,
                        vectors,
                        decoded,
                        self.policy,
                        self.weights["scales"],
                        trace,
                        ranked,
                        self.relations,
                        graph,
                    )
                tid, mid, target, picks, audit = decoded
                ti, ri, _ = picks
                if tid:
                    tid, status, label = inherit(candidates[ti])
                    reason = "topic"
                if mid:
                    parent, reply_source = candidates[ri], "model"
                    reason = "model"
                if not explicit and target:
                    ids, kind, source = (target,), "single", "model"
                    reason = "relationship" if any(v.get("relationship") for v in vectors) else "model"
                if (
                    not explicit
                    and not target
                    and tid
                    and candidates[ti].msg.uid == m.uid
                    and vectors[ti]["continuing"]
                ):
                    ids, source = candidates[ti].to, "continuation"
                    kind = _kind(ids, m.uid)
                    reason = "continuation"
                elif not explicit and not target and tid and candidates[ti].msg.uid == m.uid:
                    kind, source = "self", "continuation"
            if not tid and not correction and not unresolved:
                short = len(q.raw) <= 4
                ambiguous = (
                    "vague" in f
                    or "follow" in f
                    or "echo" in f
                    or (short and "question" not in f)
                    or bool(q.answer and "reply" in f)
                )
                question = "question" in f
                if kind == "room" or (not ambiguous and (question or "new" in f or len(q.raw) >= 5)):
                    tid, status, label = new_topic()
                    reason = "new" if reason == "insufficient" else reason
                    if not explicit and not ids and "second" not in f and "reply" not in f:
                        kind, source = "room", "opening"
        if (
            act is not None
            and not (explicit or m.quote or correction or shift)
            and source not in {"continuation", "public", "correction"}
        ):
            decision = acts.choose(
                m,
                q,
                act,
                active,
                self.policy,
                self.compatibility,
                self.weights["scales"],
                ids[0] if len(ids) == 1 else None,
                parent.msg.mid if parent else None,
                tid,
                None,
            )
            if (
                decision is None
                and not ids
                and parent is None
                and status != "continued"
                and not act.stop
                and not q.flags & acts.PUBLIC
                and q.raw
                and not q.raw.startswith(("“", "「", "『", '"', "转发", "引用"))
            ):
                decision = acts.directed_response(m, q, act, active, self.policy, self.weights["scales"])
            if decision is not None:
                ref = decision.anchor
                if decision.kind == "new":
                    tid, status, label = new_topic()
                elif decision.kind in {"link", "both", "topic"}:
                    tid, status, label = inherit(ref)
                else:
                    tid, status, label = None, "unknown", ""
                ids = (ref.msg.uid,) if decision.kind in {"actor", "both", "link"} else ()
                kind, source = ("single", "model") if ids else ("unknown", "insufficient")
                parent = ref if decision.kind == "link" else None
                reply_source = "model" if parent else "none"
                reason = decision.rationale
                if trace or ranked:
                    trace_obj = acts.diagnostics(trace_obj, decision, act, trace, ranked)
        if unresolved:
            reason = "unresolved_name"
        if status == "unknown" and explicit and reason == "insufficient":
            reason = source or reason
        out = self._output(
            m, ids, kind, source or "insufficient", tid, status, label, parent, reply_source, reason, trace_obj
        )
        # Even a previously unclassified utterance can be pointed to later.
        state = Turn(
            m,
            q,
            tid or ("t:" + m.mid),
            label or _title(clean),
            ids,
            source in ("mention", "vocative", "quote", "quote_author"),
            parent.msg.mid if parent else "",
            clean,
            confirmed_target(m, source, ids, parent.msg.uid if parent else ""),
            act,
            bool(tid),
            reason,
        )
        if (
            self.coverage != "off"
            and not explicit
            and not missing
            and not parent
            and not m.topic
            and not m.label
            and all(self.weights["scales"][k] for k in ("recent", "words", "answer", "contact"))
        ):
            level = "expanded" if self.coverage in full.COVERAGE_MODES else self.coverage
            recovery.enrich(state, active, out, level, trace, ranked)
        full.complete(state, active, out, self.coverage, self.no_topic, trace, ranked, graph=graph)
        return out

    def _features(self, m, q, ids, own, usable):
        candidates, vectors = [], []
        seen_authors, answered = set(), set()
        dyad = len({p.msg.uid for dist, p in usable if dist <= 8 and p.msg.uid != m.uid}) == 1
        contacts = [
            p
            for d, p in usable
            if p.msg.uid != m.uid
            and p.explicit
            and m.uid in p.to
            and _age(m.stamp, p.msg.stamp, d) <= 150
            and d <= 12
        ]
        contact_count = len({p.msg.uid for p in contacts})
        common = query_features(q, contact_count)
        for dist, p in usable:
            u = p.msg.uid
            age = _age(m.stamp, p.msg.stamp, dist)
            same = u == m.uid
            direct = u in ids
            inbound = bool(not same and m.uid in p.to and p.explicit and age <= 150 and dist <= 12)
            returns = bool(
                own
                and own.explicit
                and u in own.to
                and u not in seen_authors
                and _age(m.stamp, own.msg.stamp, dist) <= 120
                and dist <= 12
            )
            third = bool(p.to and m.uid not in p.to and not same and p.explicit and u not in p.to)
            continuing = bool(
                own is p
                and dist == 1
                and age <= 32
                and p.explicit
                and p.to
                and not ids
                and "new" not in q.flags
                and "vague" not in q.flags
                and (q.flags & {"second", "follow", "reply"})
            )
            if p.parent:
                answered.add(p.parent)
            vector = sparse_features(
                q,
                p.enc,
                distance=dist,
                age=age,
                to=direct,
                same=same,
                incoming=inbound,
                returns=returns,
                has_target=bool(ids),
                third=third,
                answered=p.msg.mid in answered,
                continuing=continuing,
                was_mine=bool(own and p.parent == own.msg.mid),
                common=common,
                newest=bool(contacts and p is contacts[0]),
                exchanged=bool(own and p.msg.uid in own.to and own.explicit and inbound),
            )
            vector["recent_pair"] = int(dyad and age < 60)
            candidates.append(p)
            vectors.append(vector)
            seen_authors.add(u)
        suppress_ties(vectors, q)
        pool_topics(vectors, q, candidates, self.weights, self._kernel)
        add_projections(vectors, q, candidates, self.tables)
        project(vectors, self.weights, self._kernel)
        return candidates, vectors
