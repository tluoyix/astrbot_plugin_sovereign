"""Read-only comparison of a validated Logic brief with one admitted group turn.

An inbound X -> self edge supports replying to X. A quote, a display name,
or an inferred recipient alone cannot designate a new outgoing account.
Call synchronously on the session loop. Results are never delivery commands.
"""
from __future__ import annotations

import hashlib
import re

from .. import member_boundary
from . import panel_relation

_MAX_REFS = 8
_SPEAKER = frozenset({"发言者", "本轮发言者", "当前发言者", "当前发言人", "当前说话人",
                      "提问者", "本轮提问者", "当前用户", "消息发送者", "对方"})
_GROUP = frozenset({"大家", "全群", "群里所有人", "所有人", "全体成员", "群友们"})
_SKIP = frozenset({"recipient_stopped", "recipient_unresolved", "recipient_llm_match",
                   "recipient_llm_none", "peer_estimate"})
_RULES = ("rule_recipient_continuation", "rule_recipient_reciprocal", "active_dialogue_answer")


def _empty(reason, *, status="unknown", source="", evidence=""):
    return dict(status=status, reason=reason, source=source, evidence=evidence, target_uid="",
                message_id="", support_ids=[], epoch=None, stamp="")


def _valid_id(value):
    return (isinstance(value, str) and 0 < len(value) <= 128
            and value not in {"0", "all", "unknown", "None", "-"}
            and re.fullmatch(r"[\w.:-]+", value) is not None)


def _strong(score):
    return type(score) in (float, int) and .8 <= score <= 1.


def _active_relation(core, rt, trace, node):
    # The trace-specific reader rejects ambiguous traces and stale windows.
    # Do not use the preview, shadow-only rows, candidate list or round counters.
    host = core.expression_host
    cfg = host._runtime_config
    if (not trace or trace == "-" or host.shadow_mode or cfg.peer_relation_mode != "active"
            or rt.umo in cfg.peer_shadow_sessions):
        return None
    data = panel_relation.snapshot(core, umo=rt.umo, trace=trace)["data"]
    for row in data.get("turns", ()):
        rel = row.get("relation", {})
        if (row["message_id"] == node.msg_id and row["sender_id"] == node.user_id
                and row["bot_id"] == rt.bot_id and rel.get("mode") == "active"
                and not rel.get("protected") and (rel.get("hint_published") or rel.get("applied"))):
            return rel["estimate"]
    return None


def _route(node):
    route = node.metadata.get("routing")
    if not isinstance(route, dict) or route.get("semantic_recipient_decision"):
        return None
    codes = route.get("evidence")
    if not isinstance(codes, (tuple, list)) or not 0 < len(codes) <= 32 or _SKIP.intersection(codes):
        return None
    return route


def _to_self(route, bot):
    return (route and route.get("bot_is_addressee") is True
            and route.get("addressee_ids") == [bot] and route.get("addressee_ambiguous") is False
            and _strong(route.get("addressee_confidence")))


def _direct(node, bot, prior):
    route = _route(node)
    if not _to_self(route, bot):
        return ""
    codes = route["evidence"]
    mentions = node.metadata.get("actual_mentions", node.mentioned_users)
    if mentions != node.mentioned_users:
        return ""
    if mentions:
        return "explicit_mention" if mentions == [bot] and "explicit_mention" in codes else ""
    if node.reply_to_id:
        parent = prior.get(node.reply_to_id)
        if (parent and parent.user_id == bot and route.get("parent_message_id") == parent.msg_id
                and ("explicit_reply" in codes or "explicit_mention" in codes and node.metadata.get("is_wake"))):
            # RuleTopicRouter also marks a real quote of self as a wake.
            return "explicit_reply"
        return ""
    return "direct_name_call" if "direct_name_call" in codes else ""


def _basis(core, rt, node, prior, trace):
    bot = rt.bot_id
    direct = _direct(node, bot, prior)
    if direct:
        return "routing", direct, None
    route = _route(node)
    if (not route or node.reply_to_id or node.mentioned_users or node.metadata.get("actual_mentions")
            or node.metadata.get("is_wake")):
        return None
    estimate = _active_relation(core, rt, trace, node)
    if estimate and (estimate["kind"] != "single" or estimate["ids"] != [bot]):
        # An active gate view can disagree with the restored routing snapshot.
        return None
    if _to_self(route, bot):
        for code in _RULES:
            if code in route["evidence"]:
                key = "parent_message_id" if code == "active_dialogue_answer" else "recipient_anchor_id"
                return "routing", code, prior.get(route.get(key))
    if (estimate and route.get("addressee_ids") == [] and "recipient_unknown" in route["evidence"]
            and not estimate["ambiguous"] and _strong(estimate["confidence"])
            and estimate["reason"] in {"pending_followup", "reply_followup"}
            and len(estimate["support_ids"]) == 1):
        return "relation", estimate["reason"], prior.get(estimate["support_ids"][0])
    return None


def _check_claim(host, node, prior, claim, bot):
    # Compare against an independently established sender, never pick a UID
    # by looking up a string. A name collision can only cause abstention.
    uid = node.user_id
    if claim in _SPEAKER:
        return "confirmed", "sender_role"
    explicit = re.fullmatch(r"(?i:uid|qq|用户ID)\s*[:：=]\s*([\w.:-]{1,128})", claim)
    if explicit:
        return ("confirmed", "sender_uid") if explicit[1] == uid else ("conflict", "other_uid")
    label = claim.removeprefix("@").strip()
    if not label or label in {"未知", "不确定", "无", "群友", "用户"}:
        return "unknown", "unclear_claim"
    if label in _GROUP:
        return "conflict", "group_claim"
    name = node.metadata.get("sender_name")
    other = {n.user_id for n in prior.values() if n.user_id != uid
             and (n.user_id == label or n.metadata.get("sender_name") == label)}
    if label == bot or label in getattr(host, "bot_names", ()):
        other.add(bot)
    if len(other) > 1 or (other and label in (name, uid)):
        return "unknown", "ambiguous_name"
    if label == uid:
        return "confirmed", "sender_uid"
    if label == name and len(label) <= 60:
        return "confirmed", "sender_name"
    if other:
        return "conflict", "other_recipient"
    return "unknown", "unverified_claim"


def _sources(rt, node, prior, evidence, anchor):
    """Follow only named, earlier DAG references. Include the receipt's trigger."""
    uid, bot = node.user_id, rt.bot_id
    if evidence in (*_RULES, "pending_followup", "reply_followup"):
        if anchor is None:
            return None
        if anchor.user_id == bot:
            if evidence == "pending_followup" or anchor.metadata.get("trigger_user_id") != uid:
                return None
        elif (evidence in {"reply_followup", "active_dialogue_answer"} or anchor.user_id != uid
              or not _direct(anchor, bot, prior)):
            return None
        if evidence in {"pending_followup", "reply_followup"} and node.timestamp - anchor.timestamp > 30:
            return None
    rows = [node]
    if anchor:
        rows.append(anchor)
    positions = {mid: i for i, mid in enumerate(prior)}
    positions[node.msg_id] = len(prior)
    for row in rows:
        meta = row.metadata
        owner = meta.get("trigger_user_id") if row.user_id == bot else row.user_id
        if (len(rows) > _MAX_REFS or meta.get("platform_message_id") is not True
                or not _valid_id(row.msg_id) or not _valid_id(owner)
                or meta.get("dialogue_stop_revision", 0) != rt.topic_stop_revisions.get(owner, 0)
                or meta.get("has_poke") or meta.get("narration")):
            return None
        if row.user_id == bot:
            if (meta.get("dialogue_delivered") is not True or row.msg_id not in rt.sent_id_set
                    or not row.reply_to_id):
                return None
        elif meta.get("sender_is_bot") or meta.get("dialogue_delivered") or row.msg_id in rt.sent_id_set:
            return None
        if row.reply_to_id:
            parent = prior.get(row.reply_to_id)
            if (parent is None or positions[parent.msg_id] >= positions[row.msg_id]
                    or row.edge_kinds.get(parent.msg_id) != "reply"
                    or meta.get("quoted_author_id") not in (None, "", parent.user_id)):
                return None
            if all(item is not parent for item in rows):
                rows.append(parent)
    return rows


def _resolve(core, event, umo, brief):
    if not isinstance(brief, str) or len(brief) > 1600:
        return _empty("invalid_brief")
    lines = brief.splitlines()
    labels = ("回谁：", "工具事实：", "要表达：", "语气方向：")
    if len(lines) != 4 or any(not s.startswith(k) or not s[len(k):].strip() for s, k in zip(lines, labels)):
        return _empty("invalid_brief")
    claim = lines[0][len(labels[0]):].strip()
    if len(claim) > 144 or not claim.isprintable():
        return _empty("unclear_claim")
    # merge_speak suppresses the native fallback before running Logic.
    # The suppression marker is not a member silence flag.
    if (not isinstance(umo, str) or len(umo) > 512 or getattr(event, "unified_msg_origin", None) != umo
            or getattr(event, "_sovereign_boundary_silence", False)):
        return _empty("scope_mismatch")
    rt = panel_relation._session(core, umo)
    if (rt is None or rt.dag.session_id != umo or rt.group_id != str(event.get_group_id() or "")
            or not _valid_id(rt.bot_id) or rt.bot_id != str(event.get_self_id())
            or type(rt.epoch) is not int or type(getattr(event, "_sovereign_epoch", None)) is not int
            or event._sovereign_epoch != rt.epoch):
        return _empty("stale_session")
    host = core.expression_host
    uid = str(event.get_sender_id() or "")
    rev = rt.user_revisions.get(uid, 0)
    if (not _valid_id(uid) or uid == rt.bot_id or uid in host._runtime_config.peer_bot_ids
            or getattr(event, "_sovereign_user_revision", rev) != rev):
        return _empty("invalid_sender")
    outer = getattr(event, "message_id", None)
    inner = getattr(getattr(event, "message_obj", None), "message_id", None)
    mid = str(outer or inner or "")
    if not _valid_id(mid) or (outer and inner and str(outer) != str(inner)):
        return _empty("invalid_message")
    # Reuse admission stamps, weak DAG identities, epoch, TTL, visibility,
    # withdrawal and actual delivery checks. No pruning or lazy DAG sorting.
    prior = {}
    for node in rt._memory._live(rt, host.time_service.time(), prune=False):
        if node.msg_id == mid:
            break
        prior[node.msg_id] = node
    else:
        return _empty("not_live")
    if node.user_id != uid or node.metadata.get("message_count", 1) != 1:
        return _empty("ambiguous_turn")
    entry = rt._memory._entries[mid]
    trace = core._trace(event)
    if (not isinstance(trace, str) or len(trace) > 128 or entry.ambiguous_trace or entry.user_revision != rev
            or (entry.panel and entry.panel.trace and entry.panel.trace != trace)):
        return _empty("stale_turn")
    basis = _basis(core, rt, node, prior, trace)
    if not basis:
        return _empty("no_evidence")
    source, evidence, anchor = basis
    rows = _sources(rt, node, prior, evidence, anchor)
    if not rows:
        return _empty("invalid_support")
    targets = {n.user_id for n in rows}
    if not member_boundary.dispatch_targets_current(
            host, event, targets, getattr(event, "_sovereign_boundary_policy_snapshot", None)):
        return _empty("boundary")
    status, reason = _check_claim(host, node, prior, claim, rt.bot_id)
    result = _empty(reason, status=status, source=source, evidence=evidence)
    if status == "confirmed":
        # Bind the detached record to the same in-process objects, even after
        # a session replacement with matching message IDs and epoch number.
        binding = (id(core), id(rt), id(rt.dag), id(rt._memory._generation), id(event), umo, rt.bot_id, rev, trace, claim,
                   tuple((id(n), n.timestamp, n.metadata.get("dialogue_stop_revision")) for n in rows))
        result.update(target_uid=uid, message_id=mid, support_ids=[n.msg_id for n in rows[1:]],
                      epoch=rt.epoch, stamp=hashlib.blake2s(repr(binding).encode(), digest_size=16).hexdigest())
    return result


def resolve(core, event, umo, brief) -> dict:
    """Return a detached confirmed/conflict/unknown record for this Logic turn."""
    try:
        return _resolve(core, event, umo, brief)
    except Exception:
        # The shadow read must not affect the reply path or expose adapter errors.
        return _empty("unavailable")


def is_current(core, event, umo, brief, record) -> bool:
    """Recheck a confirmed record on the session loop immediately before use."""
    return (type(record) is dict and record.get("status") == "confirmed"
            and resolve(core, event, umo, brief) == record)
