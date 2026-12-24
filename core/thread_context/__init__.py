"""ThreadLM-derived, read-only scoring of one boundary-approved prefix.

The host DAG owns order, revocations, turns and delivery. Only lexical features
may survive an evaluation. No second history, predicted edges or graph writes.
"""
from __future__ import annotations

from functools import lru_cache


@lru_cache(maxsize=1)
def engine():
    from .model import Pointer
    return Pointer()


def resolve(events, node, bot, names, features=None):
    from .encoding import Message, encode
    from .model import Turn
    from .acts import classify

    def message(row):
        return Message(
            mid=str(row.msg_id), uid=str(row.user_id),
            name=str(row.metadata.get("sender_name") or row.user_id),
            text=row.text.strip()[:512], stamp=float(row.timestamp), scope="", channel=(),
            topic="", label="", mentions=tuple(row.mentioned_users or ()),
            quote=str(row.reply_to_id or ""), author=str(row.metadata.get("quoted_author_id") or ""),
            hidden=False, media=False,
        )

    active, visible = [], {}
    keep = {}
    for row, targets, reason in events:
        m = message(row)
        cached = features.get(m.mid) if features is not None else None
        if cached is None or cached[0] != m.text:
            enc = encode(m.text)
            cached = m.text, enc, classify(m, enc)
        keep[m.mid] = cached
        _, enc, act = cached
        parent = visible.get(m.quote)
        target = parent.msg.uid if parent else (
            targets[0] if reason == "explicit_mention" and len(targets) == 1 else "")
        # Only verified platform quotes carry a topic forward. Never replay
        # previously inferred membership, weak recipients or self hypotheses.
        turn = Turn(m, enc, parent.tid if parent else "t:" + m.mid, "",
                    tuple(targets), bool(targets), m.quote if parent else "",
                    m.text, target, act, bool(parent), reason or "")
        visible[m.mid] = turn
        active.append(turn)
    if features is not None:
        features.clear()
        features.update(keep)
    reply = engine().predict(message(node), active, {bot: list(names)} if bot else {})
    route = reply["route"]
    if (reply["reason"] == "excluded" or route["provisional"]
            or route["competing_questions"] or route["kind"] not in {"reply", "recipient"}
            or len(reply["addressee_ids"]) != 1):
        return None
    uid, mid = reply["addressee_ids"][0], reply["reply_to_id"]
    if uid == node.user_id or not any(t.msg.uid == uid for t in active):
        return None
    anchor = visible.get(mid)
    if mid and (not anchor or anchor.msg.uid != uid):
        return None
    # Only the formal pointer leaves this module. No text, topic title or
    # conditional candidates may become platform facts or permission inputs.
    return uid, mid
