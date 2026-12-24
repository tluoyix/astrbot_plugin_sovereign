"""Read-only ranking of the conditional question 'if this is a reply, which prior turn?'."""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from .relations import explicit_edge
from . import review
from .recovery import ANNOUNCEMENT, EXCLUDE, FRESH, STATE_REPORT, STOP, _shape
from .acts import TRANSITIONS


@dataclass(slots=True)
class Item:
    turn: object
    position: int
    age: float
    lag: float
    score: float
    semantics: float
    relation: float
    time: float
    recency: float
    incoming: bool
    question: bool
    third: bool
    interrupted: bool
    after_self: bool
    mention_support: float = 0.0
    history_support: float = 0.0


def _features(state, active, graph=None):
    m = state.msg
    q = state.enc
    uid = m.uid
    # Optional hour/day history has no text and can never introduce a candidate.
    history_calls = graph.mention_support(m) if graph is not None else {}
    history = list(reversed(active))
    previous = next((p for p in history if p.msg.uid == uid), None)
    latest_own = previous.msg.mid if previous else ""
    pairs = Counter()
    answers = set()
    contacts = {}
    requests = {}
    # Only real, verified citations by distinct speakers count. A model pointer
    # (including an earlier guess from this ranker) never creates a citation.
    quoted_by = {}
    lookup = {p.msg.mid: p for p in history}
    sent_mentions = set()
    received_mentions = set()
    called = Counter()
    latest_pair = ""
    positions = {}
    last_out = ""
    outgoing = {}
    timed = m.stamp is not None and all(p.msg.stamp is not None for p in history)
    for d, p in enumerate(history, 1):
        positions[p.msg.mid] = d
        edge = explicit_edge(p)
        if not edge:
            continue
        pairs[edge.source, edge.target] += 1
        if not latest_pair and uid in (edge.source, edge.target):
            latest_pair = edge.target if edge.source == uid else edge.source
        if p.msg.mentions and not p.msg.quote:
            called[edge.target] += 1
            if edge.source == uid:
                sent_mentions.add(edge.target)
            if edge.target == uid:
                received_mentions.add(edge.source)
        if edge.source == uid:
            if p.msg.quote:
                answers.add(p.msg.quote)
            if not last_out:
                last_out = edge.target
            outgoing.setdefault(edge.target, d)
        elif edge.target == uid:
            contacts.setdefault(edge.source, d)
        if edge.source != uid and p.msg.quote in lookup:
            target = lookup[p.msg.quote]
            if target.msg.uid == edge.target and target.msg.mid != p.msg.mid:
                quoted_by.setdefault(p.msg.quote, set()).add(edge.source)
        requests[p.msg.mid] = edge.target
    since_self = positions.get(latest_own, 999)
    # When several explicit calls were observed, weigh participants separately
    # from the citation pattern. Current mention metadata never reaches this path.
    use_calls = bool(sent_mentions) or sum(called.values()) >= 2
    peers = []
    common = set(q.raw) - EXCLUDE
    freq = Counter()
    for d, p in enumerate(history, 1):
        if p.msg.uid == uid or p.msg.hidden:
            continue
        if not p.msg.text or p.msg.media or any(p.msg.visual):
            continue
        if (p.msg.scope, p.msg.channel) != (m.scope, m.channel):
            continue
        age = m.stamp - p.msg.stamp if timed else 6 * d
        if age < 0:
            continue
        peers.append((d, p, age))
        freq.update(common.intersection(p.enc.raw))
    length = min(38, len(q.raw))
    delay = 1 + length * 0.066
    rows = []
    last_speakers = {p.msg.uid for p in active[-4:]}
    intervening = set()
    recent_by_user = Counter()
    own_prefix = [0]
    for p in history:
        own_prefix.append(own_prefix[-1] + int(p.msg.uid == uid))
    for d, p, age in peers:
        u = p.msg.uid
        k = p.enc
        inc = requests.get(p.msg.mid) == uid
        quote_me = bool(inc and p.msg.quote)
        latest_back = bool(quote_me and latest_own and p.msg.quote == latest_own)
        third = bool(not inc and (p.explicit or p.msg.quote or p.msg.mentions or p.msg.author))
        last = last_out == u
        reciprocal = bool((uid, u) in pairs and (u, uid) in pairs)
        pair_count = pairs[uid, u] + pairs[u, uid]
        new = d < since_self
        open_call = bool(new and inc and d == contacts.get(u))
        shadow = bool(not third and not inc and u in contacts and d < contacts[u] <= min(since_self, d + 4))
        answered = outgoing.get(u, 999) < d
        question = bool(
            "question" in k.flags or k.ask or (p.act and p.act.events & {"request", "ask_binary", "reproach"})
        )
        lexical = common.intersection(k.raw)
        unique = any(freq[c] == 1 for c in lexical)
        uni = len(q.uni & k.uni)
        bi = len(q.bi & k.bi)
        latin = len(q.ascii & k.ascii)
        typed = bool(q.answer & k.ask)
        concept = bool(q.concepts.keys() & k.concepts.keys())
        if state.act and p.act:
            concept |= bool(state.act.axes & p.act.axes)
            compatibility = max(
                (
                    val
                    for a in state.act.answers
                    for ev, val in TRANSITIONS.get(a, {}).items()
                    if ev in p.act.events
                ),
                default=0,
            )
            mismatch = bool(state.act.axes and p.act.axes and not state.act.axes & p.act.axes)
        else:
            compatibility = 0
            mismatch = False
        clash = any(k.facets[key] and vals.isdisjoint(k.facets[key]) for key, vals, _ in q.active_facets)
        semantic = (
            0.85 * min(uni, 2)
            + 1.36 * bool(bi)
            + 1.45 * bool(latin)
            + 0.32 * bool(lexical)
            + 0.53 * unique
            + 0.72 * concept
            + 1.45 * typed
            + 0.51 * min(compatibility, 3.5)
            + 0.50 * question
            + 0.19 * ("second" in k.flags)
            + 0.4 * bool(question and q.flags & {"reply", "binary", "feedback"})
            - 0.65 * bool(k.ask and q.answer and not typed)
            - 1.6 * clash
            - 0.92 * mismatch
        )
        if q.raw == k.raw:
            semantic -= 0.65
        rel = (
            1.04 * inc
            + 0.80 * open_call
            + 0.39 * quote_me
            + 0.43 * latest_back
            + 0.74 * last
            + 0.5 * reciprocal
            + 0.24 * min(3, max(0, pair_count - int(inc)))
            + 0.84 * shadow
            - 0.99 * third
            - 0.55 * (answered and inc)
            - 0.68 * (inc and contacts.get(u) != d)
            - 1.43 * (p.msg.mid in answers)
            + 0.48 * bool(previous and last and outgoing.get(u) == since_self)
        )
        ratio = age / delay
        if ratio < 2.7:
            time = -4.9
        elif ratio < 5.5:
            time = -2.8 + (ratio - 2.7)
        elif ratio <= 16:
            time = 0.15
        else:
            time = 0.15 - 1.14 * math.log(ratio / 16)
        if not timed:
            time = 0
        recency = (
            -0.11 * (d - 1)
            - 0.17 * len(intervening)
            - 0.18 * min(recent_by_user[u], 3)
            - 0.27 * bool(not new)
            + 0.13 * bool(len(k.raw) >= 6)
        )
        if ratio >= 4 or not timed:
            intervening.add(u)
            recent_by_user[u] += 1
        # These coefficients were selected using development aggregates, never a target ID.
        score = 1.30 * semantic + rel + 0.85 * time + 0.85 * recency
        if timed:
            score -= 1.2 * (age < 5) + 0.28 * (ratio < 5)
        score += 0.47 * bool(not new and u in last_speakers)
        score += 0.31 * question + 0.15 * inc - 0.46 * (len(k.raw) < 3)
        # Short acknowledgements can sit between a detailed question and its
        # response. Use the question's supporting evidence before recency.
        mention_support = 0.0
        if use_calls:
            mention_support = (
                1.15 * (u in sent_mentions) + 0.65 * (u in received_mentions) + 0.24 * min(3, called[u])
            )
            score += mention_support
        else:
            explicit_other = bool(p.msg.quote in lookup and requests.get(p.msg.mid) not in (None, uid))
            if len(k.raw) <= 3 and not typed:
                score -= 1.10 if k.flags & {"noise", "vague", "echo", "close"} else 0.40
            score -= 1.05 * explicit_other
            score += 0.65 * min(2.0, math.log1p(len(quoted_by.get(p.msg.mid, ()))))
            score -= 0.30 * min(3, own_prefix[d - 1])
            if timed:
                score += 0.28 * min(2.6, math.log1p(age / (10 + len(q.raw))))
        score += 0.10 * (u == latest_pair)
        history_support = history_calls.get(u, 0.0)
        score += history_support
        rows.append(
            Item(
                p,
                d,
                age,
                ratio,
                score,
                semantic,
                rel,
                time,
                recency,
                inc,
                question,
                third,
                ratio < 4,
                new,
                mention_support,
                history_support,
            )
        )
    return rows


def _rank(items, preferred_user="", preferred_mid="", alpha=1.0):
    """Return a consistent author-first pair, and ranked backups without duplicate IDs."""
    if not items:
        return [], []
    order = sorted(items, key=lambda x: -x.score)
    maximum = order[0].score
    weights = Counter()
    for s in order:
        weights[s.turn.msg.uid] += math.exp((s.score - maximum) * alpha)
    by_mid = {p.turn.msg.mid: p for p in order}
    if preferred_mid in by_mid:
        head = by_mid[preferred_mid]
        preferred_user = head.turn.msg.uid
    elif preferred_user in weights:
        head = next(i for i in order if i.turn.msg.uid == preferred_user)
    else:
        preferred_user = max(weights, key=weights.get)
        head = next(i for i in order if i.turn.msg.uid == preferred_user)
    authors = [preferred_user] + [
        u for u in sorted(weights, key=weights.get, reverse=True) if u != preferred_user
    ]
    return [head] + [s for s in order if s is not head], authors


COVERAGE_MODES = ("all", "forced", "adaptive")
NO_TOPIC_MODES = ("off", "root", "self", "previous")
HARD_SOURCE = frozenset(
    ("mention", "vocative", "quote", "quote_author", "all", "unresolved_name", "correction")
)
SELF_CONTINUE = (
    "而且",
    "以及",
    "还有一点",
    "还有就是",
    "另外还",
    "我再",
    "我接着",
    "我这边还",
    "还没修",
    "还没完",
    "顺便补",
    "也就是说",
    "结果发现",
    "准确点",
    "准确来说",
    "具体来说",
    "刚才说的",
    "接上",
    "继续说",
    "接着说",
    "漏掉",
    "对了还有",
    "再补",
    "还有一句",
    "还有一件",
)


def _root_id(m, active):
    out = "t:" + m.mid
    existing = {p.tid for p in active}
    existing.update(p.recovered.topic for p in active if p.recovered and p.recovered.topic)
    while out in existing:
        out = "t:" + out
    return out


_ADDITION = re.compile(
    r"^(?:又或者|所以我|并且|所以说|不对我|其实我|然后|就是说|之前说|还有|就是我|再加上|另一个|顺便说|我还"
    r"|(?:and|also|or|so|but|i mean|except|because|plus|that is|which|as well|btw)\b)"
)


def _fragment(state, active, own, distance, shared):
    """Look for a continuation within a short burst, even across unrelated interruptions."""
    q = state.enc
    uid = state.msg.uid
    now = state.msg.stamp
    if (
        distance > 5
        or now - own.msg.stamp > 60
        or q.flags & {"reply", "noise", "vague", "question", "echo", "binary"}
        or q.ask
        or state.act.answers
        or FRESH.match(q.raw)
        or STATE_REPORT.match(q.raw)
        or ANNOUNCEMENT.search(q.raw)
    ):
        return False
    # Arrival order, not timestamp inequality: multiple turns may share a clock tick.
    for p in reversed(active[len(active) - distance + 1 :]):
        if p.explicit and uid not in p.to:
            continue
        if p.enc.ask or "question" in p.enc.flags or q.bi & p.enc.bi or q.ascii & p.enc.ascii:
            return False
    if shared or q.raw.startswith(SELF_CONTINUE) or _ADDITION.match(q.raw):
        return True
    if distance == 1 and own.msg.text.rstrip().endswith(("，", ",", "：", ":", "、", "……", "...")):
        return True
    # A real self-quote may indicate a series of edits. Never count a previous fallback.
    for p in reversed(active):
        if p.msg.stamp is None or now - p.msg.stamp > 120 or p.enc.flags & {"shift", "close"}:
            break
        if STOP.search(p.enc.raw) or (p.act and p.act.stop):
            break
        if p.msg.uid == uid and p.msg.quote and p.parent == p.msg.quote and p.confirmed_target == uid:
            return True
    return False


def _competing_peer(state, active, own, prefer_previous, shared):
    """Keep a new root when another participant is still a plausible recipient."""
    cue = state.enc
    now = state.msg.stamp
    continuation = cue.raw.startswith(SELF_CONTINUE)
    reaction = bool(cue.flags & {"vague", "noise", "binary", "echo", "question"} or state.act.answers)
    after_own = True
    for p in reversed(active):
        if p is own:
            after_own = False
            continue
        t = p.msg
        if t.stamp is None or now - t.stamp > 120:
            break
        if t.uid == state.msg.uid or not p.enc.usable or t.media or any(t.visual):
            continue
        if p.explicit and state.msg.uid not in p.to:
            continue
        if p.enc.flags & {"shift", "close"} or STOP.search(p.enc.raw):
            break
        if after_own and (
            p.enc.ask or "question" in p.enc.flags or cue.bi & p.enc.bi or cue.ascii & p.enc.ascii
        ):
            return True
        if prefer_previous:
            # An earlier call may already have been answered by the speaker's last turn.
            if cue.answer & p.enc.ask:
                return True
            continue
        age = now - t.stamp
        if p.explicit and state.msg.uid in p.to:
            return True
        if age < 3.7 * (1 + 0.066 * min(len(cue.raw), 38)):
            continue
        asked = bool(p.enc.ask or "question" in p.enc.flags)
        paired = bool(cue.answer & p.enc.ask)
        repeated = bool(cue.bi & p.enc.bi or cue.ascii & p.enc.ascii)
        if paired or (asked and reaction) or (repeated and not shared):
            return True
        if continuation or shared:
            continue
        return True
    return False


def _previous_self(state, active, *, prefer_previous=False, opening=False):
    """Connect a recent same-speaker continuation, including very short adjacent fragments."""
    q = state.enc
    m = state.msg
    if m.stamp is None:
        return None
    for d, p in enumerate(reversed(active), 1):
        if (
            d > (32 if prefer_previous else 12)
            or p.msg.stamp is None
            or not 0 <= m.stamp - p.msg.stamp <= (900 if prefer_previous else 120)
        ):
            return None
        if p.enc.flags & {"shift", "close"} or STOP.search(p.enc.raw) or (p.act and p.act.stop):
            return None
        if p.msg.uid != m.uid:
            if p.explicit and m.uid in p.to:
                return None
            continue
        if p.msg.hidden or p.msg.media or not p.enc.usable or any(p.msg.visual):
            return None
        if state.act and p.act and state.act.axes and p.act.axes and not state.act.axes & p.act.axes:
            return None
        if q.flags & {"new", "report", "shift", "room", "second"}:
            return None
        lexical = bool(q.bi & p.enc.bi or q.ascii & p.enc.ascii or len(q.uni & p.enc.uni) >= 2)
        fragment = _fragment(state, active, p, d, lexical)
        if p.explicit and p.to and p.to != (m.uid,):
            # Only the broader mode can group a second bubble after an addressed message.
            # It points to the same speaker and never recovers the previous addressee.
            if not (prefer_previous and fragment and explicit_edge(p)):
                return None
        if fragment:
            return p
        if opening or _competing_peer(state, active, p, prefer_previous, lexical):
            return None
        if prefer_previous:
            # This is a user-selected placement, never proof of a conversational link.
            return p
        continuation = bool(
            q.raw.startswith(SELF_CONTINUE)
            or (
                not q.flags & {"noise", "vague", "question", "echo", "binary"}
                and not state.act.answers
                and (q.flags & {"follow", "feedback"} or q.raw.startswith(("然后", "我还", "顺带")))
            )
        )
        if (
            lexical
            or continuation
            or (
                d == 1
                and m.stamp - p.msg.stamp <= 18
                and len(q.raw) <= 8
                and not q.flags & {"noise", "vague", "question", "echo", "binary"}
                and not state.act.answers
            )
        ):
            return p
        return None
    return None


def _to_self(state, active, out, mode, trace, ranked):
    from .recovery import Attribution

    m = state.msg
    f = state.enc.flags
    if (
        mode == "off"
        or out["addressee_ids"]
        or out["reply_to_id"]
        or out["quoted_id"]
        or out["topic_status"] in ("continued", "provided")
        or m.quote
        or m.mentions
        or m.author
        or m.topic
        or m.label
        or m.media
        or any(m.visual)
        or not state.enc.usable
        or state.act is None
        or state.act.stop
        or state.act.mode != "text"
        or f & {"shift", "room", "report", "close", "correction"}
        or STOP.search(state.enc.raw)
        or out["reason"] in ("competing", "unavailable_quote", "unresolved_name", "different_event")
        or out["addressee_source"] not in ("opening", "insufficient", "continuation")
        or out["addressee_kind"] in ("multi",)
        or "@" in m.text
        or "＠" in m.text
    ):
        return
    # A newly detected opening needs a connective or evidence of a continuing burst.
    continuation = out["topic_status"] == "unknown" or state.enc.raw.startswith(SELF_CONTINUE)
    if mode == "previous":
        p = _previous_self(state, active, prefer_previous=True)
    else:
        p = _previous_self(state, active, opening=not continuation) if mode == "self" else None
    topic = p.tid if p else out["topic_id"] or _root_id(m, active)
    if p and p.recovered and p.recovered.reason in ("self_fallback", "self_root"):
        topic = p.recovered.topic
    if p and p.recovered and not p.recovered.user:
        topic = "t:" + p.msg.mid
    reason = "self_fallback" if p else "self_root"
    out.update(
        addressee_ids=[m.uid],
        addressee_kind="self",
        addressee_source="fallback",
        topic_id=topic,
        topic_status="continued" if p else "new",
        topic_label=(p.title if p else state.title) or None,
        reply_to_id=p.msg.mid if p else None,
        reply_to_user_id=m.uid if p else None,
        reply_source="self_fallback" if p else "none",
        reply_text=p.msg.text if p and mode != "previous" else None,
        reason=reason,
    )
    state.recovered = Attribution(m.uid, p.msg.mid if p else "", topic, reason)
    if trace or ranked:
        audit = out.setdefault("trace", {"candidates": [], "tokens": {}})
        audit["tokens"] = {
            "recipient": [],
            "reply": [],
            "topic": [{"id": topic, "score": 1.0, "label": out["topic_label"]}],
        }
        if trace:
            audit["fallback"] = {"kind": reason, "base_reason": state.reason}


def _semantic_state(state, out):
    m = state.msg
    if m.quote:
        if not out["reply_to_id"]:
            return "unavailable_quote"
        if out["reply_to_user_id"] == m.uid:
            return "self_quote"
        return "quote"
    if m.topic or m.label:
        return "provided"
    if m.mentions or out["addressee_source"] in HARD_SOURCE:
        if out["reason"] == "unresolved_name":
            return "unresolved_name"
        if out["addressee_source"] == "correction":
            return "self_reply" if out["reply_to_id"] else "self"
        return "public" if out["addressee_kind"] == "room" else "addressed"
    if m.author:
        return "quote_author"
    if STOP.search(state.enc.raw) or (state.act and state.act.stop):
        return "stop"
    if "shift" in state.enc.flags:
        return "new_topic"
    if "room" in state.enc.flags or out["addressee_source"] in ("all", "public"):
        return "public"
    if out["reply_to_id"]:
        return "self_reply" if out["reply_to_user_id"] == m.uid else "reply"
    if out["addressee_ids"]:
        return "self" if out["addressee_kind"] == "self" else "recipient"
    if out["topic_status"] == "continued":
        return "topic"
    if m.media or any(m.visual):
        return "media"
    if not m.text.strip():
        return "no_content"
    if out["reason"] == "competing":
        return "ambiguous"
    if not state.enc.usable or state.enc.flags & {"vague", "noise", "echo"}:
        return "reaction"
    if "report" in state.enc.flags:
        return "reported_speech"
    if out["topic_status"] == "new":
        return "new_topic"
    if out["addressee_kind"] == "self":
        return "self"
    return "unresolved"


def _competing_questions(state, active):
    """A plausible answer to multiple open questions is not evidence of a new self-thread."""
    q = state.enc
    if not q.answer and not q.flags & {"binary", "vague", "echo"}:
        return False
    count = 0
    replied = set()
    for p in reversed(active):
        if (
            p.enc.flags & {"shift", "close"}
            or STOP.search(p.enc.raw)
            or (p.act and p.act.stop and "question" not in p.enc.flags)
        ):
            break
        if p.msg.uid == state.msg.uid:
            if p.msg.quote:
                replied.add(p.msg.quote)
            continue
        if p.msg.mid in replied or p.msg.media or (p.explicit and state.msg.uid not in p.to):
            continue
        matches_unit = bool(q.answer & p.enc.ask)
        matches_short = bool(
            q.flags & {"binary", "vague", "echo"} and p.enc.flags & {"question", "open"} and not q.answer
        )
        if matches_unit or matches_short:
            count += 1
            if count > 1:
                return True
    return False


def _estimate_allowed(state, active, item, out):
    """Even the offline projection needs evidence that this could be a reply."""
    q = state.enc
    p = item.turn
    if p.act is None or p.act.stop or p.enc.flags & {"report", "close", "shift"}:
        return False
    if any(
        r.act and r.act.stop or r.enc.flags & {"shift", "close"} or STOP.search(r.enc.raw)
        for r in active[len(active) - item.position + 1 :]
    ):
        return False
    if out["addressee_ids"]:
        return True
    if (
        not q.usable
        or q.flags & {"new", "report"}
        or FRESH.match(q.raw)
        or STATE_REPORT.match(q.raw)
        or ANNOUNCEMENT.search(q.raw)
    ):
        return False
    if item.age > 240 or item.lag < 3.7:
        return False
    return bool(
        _shape(q, state.act)
        or q.answer & p.enc.ask
        or q.bi & p.enc.bi
        or q.ascii & p.enc.ascii
        or len(q.uni & p.enc.uni) > 1
    )


def complete(state, active, out, coverage, no_topic, trace, ranked, *, graph=None):
    """Always label a visible turn. ID-only conditional guesses have no effect on history."""
    m = state.msg
    kind = _semantic_state(state, out)
    conflicting = not out["reply_to_id"] and _competing_questions(state, active)
    if (
        kind in ("new_topic", "unresolved", "reaction", "self")
        and not (
            out["reply_to_id"]
            or out["addressee_ids"]
            or state.enc.flags & {"shift", "room", "correction", "report"}
        )
        and conflicting
    ):
        kind = "ambiguous"
    fixed = kind in (
        "quote",
        "unavailable_quote",
        "self_quote",
        "unresolved_name",
        "addressed",
        "quote_author",
        "provided",
    )
    has_payload = bool(m.text.strip() and not m.media and not any(m.visual))
    can_rank = not (fixed or m.mentions or m.author or m.quote or m.topic or m.label or not has_payload)
    best = None
    if coverage in COVERAGE_MODES and can_rank:
        items = _features(state, active, graph)
        actor = out["addressee_ids"][0] if len(out["addressee_ids"]) == 1 else ""
        ptr = out["reply_to_id"]
        # Keep RC3's conditional order independent of whether this turn is accepted.
        ordered, users = _rank(items, actor, ptr)
        if coverage == "adaptive":
            raw, speakers = _rank(items) if actor or ptr else (ordered, users)
            decision = review.decide(state, active, out, kind, conflicting, raw, speakers, SELF_CONTINUE)
            if decision:
                kind = review.apply(state, out, decision, trace, ranked)
                actor = out["addressee_ids"][0] if len(out["addressee_ids"]) == 1 else ""
                ptr = out["reply_to_id"]
        if ordered:
            p = ordered[0].turn
            top = min(len(ordered), ranked or 3)
            basis = "linked" if ptr == p.msg.mid else "recipient_only" if actor == p.msg.uid else "ranking"
            best = dict(
                user_id=p.msg.uid,
                msg_id=p.msg.mid,
                basis=basis,
                conditional=True,
                actionable=False,
                third_party=ordered[0].third,
                user_ids=users[: ranked or 3],
                msg_ids=[s.turn.msg.mid for s in ordered[:top]],
            )
            if trace:
                audit = out.setdefault("trace", {"candidates": [], "tokens": {}})
                audit["hypothesis"] = [
                    dict(
                        msg_id=s.turn.msg.mid,
                        position=s.position,
                        score=round(s.score, 4),
                        words=round(s.semantics, 4),
                        interaction=round(s.relation, 4),
                        mention_support=round(s.mention_support, 4),
                        history_support=round(s.history_support, 4),
                        to_other=s.third,
                    )
                    for s in ordered[:top]
                ]
    out["reply_hypothesis"] = best
    if kind not in (
        "stop",
        "public",
        "provided",
        "unavailable_quote",
        "quote_author",
        "addressed",
        "self_reply",
        "media",
        "ambiguous",
        "no_content",
        "unresolved_name",
    ):
        fallback = "root" if no_topic != "off" and out["reason"] == "review_standalone" else no_topic
        _to_self(state, active, out, fallback, trace, ranked)
        if out["reason"] in ("self_root", "self_fallback"):
            kind = out["reason"]
    # Explicitly opted-in offline projection. Preserve marked addresses and all stop boundaries.
    if (
        coverage == "forced"
        and best
        and not conflicting
        and not best["third_party"]
        and not STOP.search(ordered[0].turn.enc.raw)
        and out["reason"] != "different_event"
        and not out["reply_to_id"]
        and kind in ("new_topic", "unresolved", "recipient", "topic")
        and not state.enc.flags & {"shift", "room", "close", "report", "correction"}
        and not ("@" in m.text or "＠" in m.text)
        and out["addressee_source"] in ("opening", "insufficient", "model", "continuation")
        and out["addressee_kind"] not in ("self", "multi")
        and (not out["addressee_ids"] or out["addressee_ids"] == [best["user_id"]])
        and _estimate_allowed(state, active, ordered[0], out)
    ):
        if not out["addressee_ids"]:
            out.update(addressee_ids=[best["user_id"]], addressee_kind="single", addressee_source="estimate")
        out.update(
            reply_to_id=best["msg_id"],
            reply_to_user_id=best["user_id"],
            reply_source="estimate",
            reply_text=None,
            reason="forced_estimate",
        )
        if trace or ranked:
            audit = out.setdefault("trace", {"candidates": [], "tokens": {}})["tokens"]
            audit["recipient"] = [dict(id=best["user_id"], score=round(ordered[0].score, 4))]
            audit["reply"] = [dict(id=best["msg_id"], score=round(ordered[0].score, 4))]
        kind = "estimate"
    # anchor_id is a routing marker. A root never becomes a self-loop in a DAG.
    if kind == "unresolved" and not active:
        kind = "no_history"
    anchor = out["reply_to_id"] or (m.mid if kind in ("new_topic", "self_root") else None)
    out["route"] = dict(
        kind=kind,
        anchor_id=anchor,
        # Unassigned, ambiguous and excluded content are never counted as a resolved link.
        has_prior_link=bool(out["reply_to_id"]),
        competing_questions=conflicting,
        actor_ids=list(out["addressee_ids"]),
        topic_id=out["topic_id"],
        provisional=kind in ("estimate", "self_root", "self_fallback"),
        no_topic=no_topic,
        peer_hypothesis_only=bool(best and out["reply_to_id"] != best["msg_id"]),
    )
