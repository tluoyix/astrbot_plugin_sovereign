"""One bounded topic suggestion from the already-approved participation request."""
from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256

from ..discussion_llm import DiscussionJudgment
from ..session_runtime import source_recalled
from ..topic_identity import node_topic_id


def _stamp(text):
    return sha256(text.strip().encode("utf-8")).digest()


@dataclass
class DiscussionTurn:
    # Store no source text and retain no runtime objects beyond admission.
    room: str
    epoch: int
    mid: str
    author: str
    fingerprint: bytes = field(repr=False)
    config_id: str
    sources: dict = field(repr=False)
    offered: dict = field(default_factory=dict, repr=False)
    answer: tuple | None = None
    asked: bool = False

    def extend(self, state, questions):
        from .. import jev_decision as jd
        from ..topic_jev import topic_question
        # Reuse only the messages the normal bounded Jev payload already exposes.
        rows = state.get("conversation", {}).get("background", ())
        options = {}
        for row in reversed(rows):
            mid = row.get("message_id")
            source = self.sources.get(mid)
            if source and source[0] not in options and _stamp(row.get("text") or "") == source[2]:
                options[source[0]] = mid
                if len(options) == 4:
                    break
        if not options:
            return state, questions
        mapping = {f"topic_{i}": mid for i, mid in enumerate(options.values())}
        topics = {key: {"message_id": mid} for key, mid in mapping.items()}
        enriched = {**state, "active_topics": topics}
        extended = {**questions, "topic": topic_question(topics)}
        if (jd.request_size(enriched, extended) > jd.MAX_TOTAL_REQUEST_CHARS
                or jd._size(enriched) > jd.MAX_TOTAL_STATE_CHARS):
            return state, questions
        self.offered = mapping
        self.asked = True
        return enriched, extended

    def resolve(self, answers):
        row = answers.get("topic") or {}
        token, score = row.get("choice"), row.get("confidence")
        if (self.asked and token in self.offered and type(score) in (float, int) and 0 <= score <= 1):
            self.answer = self.offered[token], score


def prepare(core, turn):
    host = getattr(core, "expression_host", None)
    cfg = getattr(host, "_runtime_config", None)
    room = turn.session_key
    rt = getattr(host, "_sessions", {}).get(room)
    if (not cfg or not rt or getattr(rt, "scope_kind", None) != "group"
            or not cfg.rule_topic_routing_enabled or not cfg.conversation_router_enabled
            or not cfg.topic_reranker_enabled or cfg.discussion_judgment_mode != "llm"
            or core.cfg.get("mode") != "takeover" or core.cfg.get("dry_run")
            or not core._permitted(room) or not turn.messages or turn.explicit):
        return None
    # A separately configured discussion provider is a deliberate operator choice.
    if (cfg.discussion_llm_provider or cfg.reply_provider_id or "").strip() != str(
            core.cfg.get("jev_provider_id") or "").strip():
        return None
    now = host.time_service.time()
    sources = {}
    for msg in turn.background:
        node = rt.dag.get_node(msg.message_id)
        if (node is None or not msg.message_id or msg.author != node.user_id or source_recalled(rt, node)
                or node.text.strip() != msg.text.strip()
                or not 0 <= now - node.timestamp <= host.thread_router.topic_resolver.window_seconds):
            continue
        topic = node_topic_id(node)
        if not topic and node.metadata.get("discussion_seed"):
            topic = node.msg_id
        if not topic or (topic != node.msg_id and topic not in rt.routing_state.topics):
            continue
        sources[node.msg_id] = (topic, node.user_id, _stamp(node.text), id(node),
                                rt.topic_stop_revisions.get(node.user_id, 0))
    if sources:
        return DiscussionTurn(room, rt.epoch, turn.messages[-1].message_id, turn.author,
                              _stamp(turn.text), host._turn_config_identity(), sources)
    return None


class ReusedDiscussion:
    """Feed a verified opinion into the normal routing commit and staleness checks."""
    def __init__(self, turn, host, runtime, node, configured):
        self.turn, self.host, self.runtime, self.node = turn, host, runtime, node
        self.threshold, self.margin = configured.threshold, configured.margin

    async def judge_scoped(self, text, candidates, *, history, author_id, umo):
        advice, rt = self.turn, self.runtime
        stale = DiscussionJudgment(reason="jev_topic_stale")
        if (self.host._sessions.get(umo) is not rt or rt.epoch != advice.epoch or umo != advice.room
                or author_id != advice.author or _stamp(text) != advice.fingerprint
                or self.node.msg_id != advice.mid or source_recalled(rt, self.node)
                or self.host._turn_config_identity() != advice.config_id):
            return stale
        if advice.answer is None:
            return DiscussionJudgment(reason="jev_topic_uncertain")
        mid, score = advice.answer
        topic, author, digest, identity, revision = advice.sources[mid]
        source = rt.dag.get_node(mid)
        if (source is None or id(source) != identity or source.user_id != author or source_recalled(rt, source)
                or rt.topic_stop_revisions.get(author, 0) != revision or _stamp(source.text) != digest
                or topic not in {candidate.topic_id for candidate in candidates}
                or not (node_topic_id(source) == topic or
                        (mid == topic and source.metadata.get("discussion_seed")))):
            return stale
        if score < self.threshold:
            return DiscussionJudgment(reason="jev_topic_uncertain")
        # Never synthesize a reply edge, recipient, permission, or a new topic.
        return DiscussionJudgment(((float(score), topic),), "ranked")


def reuse(host, turn, configured):
    from .budget import attached
    budget = attached(turn.result.last_event)
    advice = getattr(budget, "discussion", None)
    if (not advice or not advice.asked or budget.closed or len(turn.turn_nodes) != 1
            or turn.node.msg_id != advice.mid or not callable(getattr(configured, "judge_scoped", None))):
        return configured
    return ReusedDiscussion(advice, host, turn.runtime, turn.node, configured)
