"""One optional retention draw on an already admitted group turn.

Identity comes only from the configured peer IDs. No routing predictions, LLM
answers or shadow opinions are inputs. No counters are advanced by a draw.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from .bot_identity import BotIdentityMatcher
from .peer_relations import _PUBLIC, _answer, _question
from .session_runtime import source_recalled
from .sovereign import panel_relation


_DEFAULTS = {
    "human_asks": .75, "answers_human": .70, "asks_human": .80,
    "broadcast": .80, "pair": .50, "direct": .90,
}
_CHAIN = (.95, .80, .65, .50)
_REQUEST = re.compile(r"^(?:请问|麻烦|帮我|请帮|请你|求教|查一下|能否|可以帮|请查|请发)")
_RESPONSE = re.compile(r"^(?:答案是|结果是|查询结果|已为你|你可以|你要的|好的[，,]|是的|不是[，,]|不客气)")
_UNKNOWN = {"", "0", "None", "unknown", None}


@dataclass(frozen=True)
class Weight:
    scene: str
    depth: int
    factor: float
    sample: float
    target_id: str = ""
    basis: str = ""
    scene_factor: float | None = None
    chain_factor: float | None = None

    @property
    def withheld(self) -> bool:
        return self.sample >= self.factor


def _sample(session, sender, message_ids):
    """Stable across processes and retries. The same turn always uses the same draw."""
    key = json.dumps([session, sender, message_ids], separators=(",", ":")).encode()
    bits = hashlib.blake2s(key, digest_size=8, person=b"peerbot1").digest()
    return (int.from_bytes(bits, "big") >> 11) / (1 << 53)


def _scene(sender, bot, peers, text, mentions, self_call, quoted, quoted_question):
    """A real @ or an unambiguous vocative takes precedence over quote provenance."""
    asking = bool(_question(text) or _REQUEST.match(text))
    answer_types = _answer(text)
    answering = bool(answer_types or _RESPONSE.match(text))
    targets = set(mentions)
    if self_call:
        targets.add(bot)
    if not targets and _PUBLIC.match(text):
        targets.add("all")
    if not targets and quoted:
        # A forwarded statement is insufficient. Require evidence that the
        # new utterance talks to the author or answers their question.
        if (asking and re.match(r"^(?:请问)?你(?!们)", text)) or (
                quoted_question and not asking and
                (quoted_question in answer_types or _RESPONSE.match(text))):
            targets.add(quoted)
    if len(targets) != 1:
        return None
    target = targets.pop()
    if target in _UNKNOWN or target == sender:
        return None
    basis = ("explicit_mention" if mentions else "direct_name" if self_call
             else "open_address" if target == "all" else "quote_context")
    if sender not in peers:
        return ("human_asks", target, basis) if target in peers and asking else None
    if target == bot:
        return "direct", target, basis
    if target == "all":
        return "broadcast", target, basis
    if target in peers:
        return "pair", target, basis
    if asking:
        return "asks_human", target, basis
    if answering or (target == quoted and quoted_question and text):
        return "answers_human", target, basis
    return None


def _rounds(history, sender, bot, now, reset_seconds):
    """Count completed exchanges, not messages, fragments, attempts or hard-limit slots."""
    count, pending, last = 0, set(), None
    for row in history:
        if row.user_id == bot and row.metadata.get("dialogue_delivered") is not True:
            continue
        if last is not None and not 0 <= row.timestamp - last < reset_seconds:
            count = 0
            pending.clear()
        last = row.timestamp
        if row.user_id == sender:
            pending.add(row.msg_id)
        elif row.user_id != bot or row.metadata.get("trigger_user_id") != sender:
            count = 0  # A human or a different peer broke this pair's run.
            pending.clear()
        elif pending and (not row.reply_to_id or row.reply_to_id in pending):
            # A late fragment referencing an older message is not a new round.
            count += 1
            pending.clear()
    if last is None or not 0 <= now - last < reset_seconds:
        return 0
    return min(count, len(_CHAIN) - 1)


def assess(cfg, session, bot, nodes, history=(), *, names=(), at_all=False):
    """Pure assessment of canonical input fragments and their causal DAG prefix."""
    if getattr(cfg, "peer_bot_weight_enabled", False) is not True or not nodes:
        return None
    marked = getattr(cfg, "peer_bot_ids", ())
    if not isinstance(marked, (tuple, list, set, frozenset)):
        return None
    peers = {str(uid).strip() for uid in marked if isinstance(uid, (str, int)) and not isinstance(uid, bool)}
    peers.difference_update(_UNKNOWN, {bot, "all"})
    sender = nodes[0].user_id
    if (not peers or not session or session in getattr(cfg, "peer_shadow_sessions", ())
            or bot in _UNKNOWN or not bot or not sender
            or sender in _UNKNOWN or sender in {bot, "all"}):
        return None
    mentions = {"all"} if at_all else set()
    quotes = set()
    texts, ids = [], []
    for row in nodes:
        meta = row.metadata
        if (row.user_id != sender or not row.msg_id or meta.get("platform_message_id") is not True
                or meta.get("recalled") or meta.get("quoted_recalled") or meta.get("has_poke")):
            return None
        ids.append(row.msg_id)
        texts.append((row.text or "").strip())
        mentions.update(meta.get("actual_mentions") or ())
        if row.reply_to_id:
            quotes.add((row.reply_to_id, meta.get("quoted_author_id") or ""))
    if len(quotes) > 1 or len(set(ids)) != len(ids):
        return None
    quoted, question = "", ""
    if quotes:
        mid, quoted = quotes.pop()
        parent = next((n for n in reversed(history) if n.msg_id == mid), None)
        if parent:
            if ((quoted and quoted != parent.user_id) or parent.metadata.get("recalled")
                    or parent.timestamp > nodes[0].timestamp):
                return None
            quoted = parent.user_id
            question = _question(parent.text or "")
    text = "\n".join(texts).strip()
    self_call = any(BotIdentityMatcher.is_vocative(name, part) for name in names if name for part in texts)
    match = _scene(sender, bot, peers, text, mentions, self_call, quoted, question)
    if match is None:
        return None
    scene, target, basis = match
    factor = getattr(cfg, "peer_bot_" + scene, _DEFAULTS[scene])
    if type(factor) not in (float, int) or not 0 <= factor <= 1:
        return None
    depth = 0
    scene_factor, chain_factor = factor, None
    if sender in peers:
        completed = _rounds(history, sender, bot, nodes[0].timestamp,
                            getattr(cfg, "peer_bot_reset_seconds", 1800.))
        if completed or scene == "direct":
            depth = completed + 1
            chain_factor = _CHAIN[depth - 1]
            factor = min(factor, chain_factor)
    return Weight(scene, depth, factor, _sample(session, sender, ids), target, basis, scene_factor, chain_factor)


def withhold(host, runtime, nodes, events):
    """Locked gate adapter. Unknown facts leave the host decision untouched."""
    cfg = getattr(host, "_runtime_config", None)
    if (getattr(cfg, "peer_bot_weight_enabled", False) is not True or not getattr(cfg, "peer_bot_ids", ())
            or not nodes or not events or getattr(runtime, "scope_kind", None) != "group"):
        return False
    from . import member_boundary, peer_routing
    from .platform_bridge import _extract_components

    try:
        permitted = getattr(getattr(host, "sovereign", None), "_permitted", None)
        if (runtime.umo in getattr(cfg, "peer_shadow_sessions", ()) or peer_routing._shadow(host, runtime)
                or not host.is_runtime_scope_enabled(runtime) or (permitted and not permitted(runtime.umo))):
            return False
        if len(events) != len(nodes) or any(
                getattr(event, "_sovereign_boundary_silence", False)
                or getattr(event, "unified_msg_origin", runtime.umo) != runtime.umo for event in events):
            return False
        # Most admitted human messages have no marked recipient. Skip the
        # history and identity scans entirely on those turns.
        peers = cfg.peer_bot_ids
        if nodes[0].user_id not in peers and not any(
                row.reply_to_id or any(uid in peers for uid in row.metadata.get("actual_mentions") or ())
                for row in nodes):
            return False
        if any(source_recalled(runtime, n) or runtime.dag.get_node(n.msg_id) is not n for n in nodes):
            return False
        prior = peer_routing._prior(runtime, nodes[0], 64)
        if prior is None:
            return False
        history = []
        for row in reversed(prior):
            owner = row.metadata.get("trigger_user_id") if row.user_id == runtime.bot_id else row.user_id
            if (source_recalled(runtime, row)
                    or row.metadata.get("dialogue_stop_revision", 0) != runtime.topic_stop_revisions.get(owner, 0)):
                break
            history.append(row)
        history.reverse()
        identity = getattr(getattr(host, "sovereign", None), "cfg", {}) or {}
        names = (*getattr(host, "bot_names", ()), identity.get("self_name"))
        at_all = any(type(c).__name__.lower() == "atall" for e in events for c in _extract_components(e))
        weight = assess(cfg, runtime.umo, runtime.bot_id, nodes, history, names=names, at_all=at_all)
        if weight is None:
            return False
        blocked = False
        if weight.withheld:
            targets = {nodes[0].user_id}
            for row in nodes:
                targets.update(row.metadata.get("actual_mentions") or ())
                if row.reply_to_id:
                    parent = runtime.dag.get_node(row.reply_to_id)
                    targets.add(parent.user_id if parent else row.metadata.get("quoted_author_id"))
            targets.difference_update({"all", "", None})
            blocked = all(member_boundary.dispatch_targets_current(
                host, event, targets, getattr(event, "_sovereign_boundary_policy_snapshot", None)
            ) for event in events)
        panel_relation.record_weight(host, runtime, events, nodes, history, weight, blocked)
        return blocked
    except (AttributeError, TypeError, ValueError, LookupError):
        return False
