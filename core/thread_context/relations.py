"""Bounded evidence of explicit conversation links, local to one stream.

Only validated quote targets and unambiguous @ recipients add observations.
No inferred pointer is fed back into the graph. Counts never expose a message,
change the candidate window or turn a member into a new candidate.
"""

from __future__ import annotations

import math
from collections import Counter
from typing import NamedTuple

from .encoding import ALL
from .focus import FOCUS

RULES = FOCUS["relations"]
class Edge(NamedTuple):
    timestamp: float | None
    source: str
    target: str
    weight: float


def confirmed_target(msg, source, ids, quoted_user):
    """Keep the resolved author's identity separate from a name in the new text."""
    if msg.quote:
        return quoted_user
    return ids[0] if source == "mention" and len(ids) == 1 else ""


def explicit_edge(turn):
    msg = turn.msg
    if msg.hidden or not turn.explicit or len(turn.to) != 1:
        return None
    user = turn.to[0]
    if not user or user != turn.confirmed_target or user == msg.uid or user in ALL or len(msg.mentions) > 1:
        return None
    if msg.quote:
        # A quote can address somebody else. A matching platform @ and a
        # confirmed quote author describe one observation, not two.
        if (
            turn.parent != msg.quote
            or (msg.author and msg.author != user)
            or ((msg.mentions or "@" in msg.text or "＠" in msg.text) and msg.author != user)
        ):
            return None
        weight = RULES["quote"]
    else:
        weight = RULES["mentions"]
    return Edge(msg.stamp, msg.uid, user, weight)


def affinities(m, visible, mode, history=None):
    """Estimate reciprocal interaction above room activity, with sparse evidence shrunk to zero."""
    if mode == "off":
        return {}
    edges = (edge for p in visible if (edge := explicit_edge(p)) is not None)
    uid = m.uid
    sent = Counter()
    received = Counter()
    to = Counter()
    back = Counter()
    count = Counter()
    total = 0.0
    for _, u, v, w in edges:
        sent[u] += w
        received[v] += w
        total += w
        if u == uid:
            to[v] += w
            count[v] += 1
        if v == uid:
            back[u] += w
            count[u] += 1
    if not to or not back:
        return {}
    prior = RULES["prior"]
    denom = total + RULES["smoothing"]
    scores = {}
    for u, a in to.items():
        b = back[u]
        if not b or count[u] < RULES["min_events"]:
            continue
        expected_a = sent[uid] * (received[u] + prior) / denom
        expected_b = sent[u] * (received[uid] + prior) / denom
        value = (
            RULES["sent"] * math.log((a + prior) / (expected_a + prior))
            + RULES["received"] * math.log((b + prior) / (expected_b + prior))
            + RULES["out_share"] * a / (sent[uid] + 0.5)
            + RULES["in_share"] * b / (sent[u] + 0.5)
            + RULES["mutual"]
        )
        if value > 0:
            scores[u] = min(RULES["cap"], value)
    return scores
