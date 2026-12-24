"""Short-lived, read-only projections of a SessionRuntime's admitted DAG messages.

Call synchronously on the session loop. Time is the DAG clock, never the wall
clock used by Sovereign. Entries are weak references, not a transcript. No
draft, model output, reminder or tool result is a delivery receipt.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from weakref import ReferenceType, ref

from .message_features import analyze_text
from .routing_contract import addressee_is_ambiguous
from .topic_identity import confirmed_topic_id, node_topic_id

if TYPE_CHECKING:
    from .graph import ConversationNode
    from .platform_bridge import SendResult
    from .session_runtime import SessionRuntime

SCHEMA_VERSION = 1
MAX_SOURCES = 64
MAX_ITEMS = 6
MAX_PARTICIPANTS = 12
MAX_TEXT = 160
TTL_SECONDS = 900.0

# Match a whole, short utterance. Never mine a promise out of a quote, a
# condition, a question, a truncated excerpt, or an intention in a draft.
_PROMISE = re.compile(
    r"我(?:承诺|答应你|保证)[，, ]?(?:我会|会)?[^。！？!?；;「」『』“”\"'\n]{2,100}[。！!]?"
)
_DOUBT = re.compile(
    r"不|没|如果|要是|假如|除非|可能|也许|尽量|试试|但是|吗|呢|的话|比如|例如|[：:<>《》]"
    r"|承诺过|答应过|保证过|已经|曾经|开玩笑|[（(【\[]"
)
_ACTION = re.compile(r"帮你|给你|替你|陪你|提醒你|答复你|告诉你|回复你|整理|完成|核对|提交|检查|发送|发给|归还|补上")
_CONFIRM_REQUEST = re.compile(r"确认|确定|同意|可以吗|行吗|好吗|是否|要不要|对吗|哪一|哪个|哪种")
_GOAL = re.compile(r"^(?:我的目标是|目标[：:]|我需要你|请你帮我|请帮我|帮我)(?:\s*)\S{2,}")
_CONFIRMED = re.compile(r"(?:确认|确定|是的|可以|同意|好|好的|行|就这样|没问题)[。！!]*")
_CANCEL = re.compile(r"(?:取消(?:了|吧|这个|这件事)?|不用了|不需要了|算了|不用再做了|别做了)[。！!]*")
_DONE = re.compile(r"(?:已(?:经)?解决了?|解决了|搞定了|已(?:经)?完成了?|完成了|已(?:经)?收到(?:了)?)[。！!]*")
_CHANGE = re.compile(r"(?:请)?(?:改成|改为|改到|换成|换为|更改为)\s*\w.{0,63}")
_UNCLEAR = re.compile(
    r"[？?「」『』“”‘’\"'\n；;]|[。！!].|不|没|如果|要是|假如|除非|可能|也许|或者|还是|的话|比如|例如|"
    r"怎么|能否|是否|再说|再想|等等|稍等|等一下|看看|大概|暂时|听说|他说|她说|行吗|好吗"
)


def _response(raw, features) -> str:
    """Classify authored text once. Even an accepted routing edge can be a question."""
    if not features or features.question_ending:
        return ""
    if _CONFIRMED.fullmatch(raw):
        return "confirmed"
    if _CANCEL.fullmatch(raw):
        return "cancelled"
    if _DONE.fullmatch(raw):
        return "resolved"
    if _UNCLEAR.search(raw):
        return ""
    if _CHANGE.fullmatch(raw):
        return "changed"
    # A routed value such as "版本 2" answers a clarification, never a promise.
    return "responded" if features.is_answer_like and not features.is_filler else ""


def short_plain_text(message) -> str:
    """Read short, unambiguous plain payloads without retaining any SDK object."""
    try:
        chain = getattr(message, "chain", message)
        if not isinstance(chain, (tuple, list)) or len(chain) != 1:
            return ""
        part = chain[0]
        if isinstance(part, str):
            text = part
        elif type(part).__name__ in {"Plain", "Text"}:
            text = part.text
        else:
            return ""
        return text.strip() if isinstance(text, str) and len(text) <= MAX_TEXT else ""
    except Exception:
        # A malformed adapter payload must not affect the actual send.
        return ""


def summary_for_event(host, event, *, max_chars: int = 240, eligible_ids: frozenset[str] | None = None) -> str:
    """Look up the exact UMO, author and platform message. Never create a session."""
    from . import member_boundary

    umo = str(getattr(event, "unified_msg_origin", "") or "")
    rt = getattr(host, "_sessions", {}).get(umo)
    if (not rt or not umo or rt.session_key != umo or rt.umo != umo or rt.dag is None
            or rt.dag.session_id != umo or getattr(event, "_sovereign_boundary_silence", False)):
        return ""
    mid = str(getattr(getattr(event, "message_obj", None), "message_id", "") or "")
    anchor = rt.dag.get_node(mid)
    if anchor is None or anchor.metadata.get("platform_message_id") is not True:
        return ""
    try:
        uid = str(event.get_sender_id() or "")
        gid = str(event.get_group_id() or "")
        if (not uid or anchor.user_id != uid or uid == rt.bot_id or str(event.get_self_id()) != rt.bot_id
                or rt.group_id != gid or rt.scope_kind != ("group" if gid else "private")
                or getattr(event, "_sovereign_epoch", rt.epoch) != rt.epoch
                or getattr(event, "_sovereign_user_revision", rt.user_revisions.get(uid, 0))
                != rt.user_revisions.get(uid, 0)):
            return ""
        policy, _, state = member_boundary.peek(host, event, uid)
        if (member_boundary.fail_closed(state) or (state.service is not None and not state.available)
                or member_boundary.blocked(policy)):
            return ""
        view = rt.working_memory(now=host.time_service.time(), anchor_id=mid, eligible_ids=eligible_ids,
                                 current_event=event)
        return view.summary(max_chars=max_chars)
    except (AttributeError, TypeError, ValueError):
        return ""


@dataclass(frozen=True, slots=True)
class Source:
    message_id: str
    author_id: str
    timestamp: float


@dataclass(frozen=True, slots=True)
class Fact(Source):
    text: str
    owner_id: str
    topic_id: str
    basis: str
    trigger_id: str = ""


@dataclass(frozen=True, slots=True)
class ItemUpdate:
    """A visible reply and the single earlier item it affected in this projection."""

    kind: str
    target: Fact
    evidence: Source


@dataclass(frozen=True, slots=True)
class WorkingMemoryView:
    """One immutable turn, with only the focus member's outstanding items."""

    session_key: str
    scope_kind: str
    epoch: int
    version: int
    _generation: object = field(repr=False)
    schema_version: int = SCHEMA_VERSION
    anchor: Source | None = None
    current_topic: Fact | None = None
    participants: tuple[Source, ...] = ()
    open_questions: tuple[Fact, ...] = ()
    pending_confirmations: tuple[Fact, ...] = ()
    pending_items: tuple[Fact, ...] = ()
    goal: Fact | None = None
    commitments: tuple[Fact, ...] = ()
    updates: tuple[ItemUpdate, ...] = ()

    def _open(self, mid: str) -> Fact | None:
        items = (*self.open_questions, *self.pending_confirmations, *self.pending_items,
                 *self.commitments, self.goal)
        return next((item for item in items if item and item.message_id == mid), None)

    def summary(self, *, max_chars: int = 240) -> str:
        """Compact data for Logic/Planner. Omit whole fields to keep JSON valid."""
        limit = min(480, max(0, max_chars))
        data = {}
        result = ""
        update = self.updates[0] if self.updates and self.updates[0].evidence == self.anchor else None
        confirmed = update and update.kind == "confirmed" and update.target.basis == "delivered_question"
        if update and update.target.basis == "receipt":
            # Do not feed a withdrawn promise back to Logic as an instruction.
            status = {"confirmed": "用户已确认，履行情况未核实", "cancelled": "已取消",
                      "changed": "用户已更改要求", "resolved": "用户已结项"}[update.kind]
            encoded = json.dumps({"承诺状态": status}, ensure_ascii=False, separators=(",", ":"))
            if len(encoded) <= limit:
                data, result = {"承诺状态": status}, encoded
        for name, facts in (
            ("已确认", (update.target,) if confirmed else ()),
            ("目标", (self.goal,) if self.goal else ()),
            ("待确认", self.pending_confirmations),
            ("未决问题", self.open_questions),
            ("已送达承诺", self.commitments),
            ("待办", self.pending_items),
            ("话题摘录", (self.current_topic,) if self.current_topic else ()),
        ):
            if not facts or not facts[0].text or facts[0].text in data.values():
                continue
            candidate = {**data, name: facts[0].text}
            encoded = json.dumps(candidate, ensure_ascii=False, separators=(",", ":"))
            if len(encoded) <= limit:
                data, result = candidate, encoded
        return result


@dataclass(frozen=True, slots=True)
class _PanelEvidence:
    """Admission-time cues shared by live reads and traces. No event, text or prompts."""

    version: int
    trace: str | None
    topic: str
    direct: bool
    question_ending: bool
    is_filler: bool
    can_start_topic: bool
    response: str
    promise: bool
    asks_confirmation: bool
    goal: bool
    action: str
    wall_time: float | None
    pending: str | None


@dataclass(frozen=True, slots=True)
class _PanelSource:
    owner: str
    timestamp: float
    version: int
    wall_time: float | None
    trigger: str
    trace: str | None


@dataclass(frozen=True, slots=True)
class _PanelProjection:
    view: WorkingMemoryView
    version: int
    sources: dict[str, _PanelSource]
    changes: tuple[tuple[str, str, str], ...]


def _event_trace(rt: SessionRuntime, node: ConversationNode, event) -> str | None:
    if (event is None or node.metadata.get("platform_message_id") is not True
            or event.unified_msg_origin != rt.umo or rt.session_key != rt.umo
            or str(event.message_obj.message_id) != node.msg_id
            or str(event.get_sender_id()) != node.user_id or str(event.get_self_id()) != rt.bot_id
            or str(event.get_group_id() or "") != rt.group_id
            or getattr(event, "_sovereign_user_revision", rt.user_revisions.get(node.user_id, 0))
            != rt.user_revisions.get(node.user_id, 0)):
        return None
    getter = getattr(event, "get_extra", None)
    trace = getter("sovereign_trace") if callable(getter) else None
    return trace if isinstance(trace, str) and re.fullmatch(r"[0-9]{1,24}", trace) else None


def _source_text(node: ConversationNode, trigger: str) -> str:
    from .topic_formation import topic_text

    source = node.text if trigger else node.metadata.get("topic_source_text", node.text)
    if not isinstance(source, str) or len(source) > MAX_TEXT:
        return ""
    return source.strip() if trigger else topic_text(node)


@dataclass(slots=True)
class _Entry:
    node: ReferenceType[ConversationNode]
    owner: str
    stop: int
    user_revision: int
    stamp: int
    trigger: str = ""
    resolved_by: ReferenceType[ConversationNode] | None = None
    panel: _PanelEvidence | None = None
    ambiguous_trace: bool = False
    event_ref: ReferenceType | None = None


def _stamp(node: ConversationNode) -> int:
    # Never retain the text itself. Detect edits to the source or its attribution.
    meta = node.metadata
    source = meta.get("topic_source_text")
    return hash((node.user_id, node.timestamp, node.text, node.reply_to_id,
                 source if isinstance(source, str) else None,
                 meta.get("dialogue_delivered") is True, meta.get("platform_message_id") is True,
                 str(meta.get("trigger_user_id") or "")))


def _visible(rt: SessionRuntime, node: ConversationNode, now: float) -> bool:
    meta = node.metadata
    return bool(
        rt.dag is not None and rt.dag.get_node(node.msg_id) is node
        and isinstance(node.msg_id, str) and 0 < len(node.msg_id) <= 256
        and isinstance(node.user_id, str) and 0 < len(node.user_id) <= 256
        and isinstance(node.text, str) and math.isfinite(now)
        and (node.reply_to_id is None or isinstance(node.reply_to_id, str) and len(node.reply_to_id) <= 256)
        and 0 <= now - node.timestamp < TTL_SECONDS
        and (rt.dag.ttl_seconds <= 0 or now - node.timestamp < rt.dag.ttl_seconds)
        and not rt.is_recalled(node.msg_id) and not rt.is_recalled(node.reply_to_id)
        and not (meta.get("recalled") or meta.get("quoted_recalled") or meta.get("hidden")
                 or meta.get("visibility") == "hidden" or meta.get("bot_identity_pending"))
        and meta.get("scope_kind", rt.scope_kind) == rt.scope_kind
    )


def _topic(rt: SessionRuntime, node: ConversationNode) -> str | None:
    state = rt.routing_state
    tid = confirmed_topic_id(node)
    # A disputed/expired assignment is local to this request and its receipts.
    # An actually topicless conversation (e.g. private chat) can span turns.
    if node.msg_id in state.pending_assignments:
        return None
    if not tid:
        return None if node_topic_id(node) else ""
    if len(tid) > 256 or tid not in state.topics or node.msg_id not in state.topics[tid].message_ids:
        return None
    return tid


def _direct(rt: SessionRuntime, node: ConversationNode) -> bool:
    if rt.scope_kind == "private":
        return True
    routing = node.metadata.get("routing") or {}
    if not isinstance(routing, dict) or routing.get("bot_is_addressee") is not True:
        return False
    try:
        return not addressee_is_ambiguous(routing, default=True)
    except (TypeError, ValueError):
        return False


def _answer_to(node: ConversationNode) -> str:
    routing = node.metadata.get("routing")
    if not isinstance(routing, dict) or routing.get("parent_ambiguous"):
        return ""
    evidence = routing.get("evidence")
    if isinstance(evidence, (list, tuple, set)) and "active_dialogue_answer" in evidence:
        parent = str(routing.get("parent_message_id") or "")
        return parent if len(parent) <= 256 else ""
    return ""


def _pending(rt: SessionRuntime, now: float, topics=None) -> dict[str, tuple[str, str]]:
    """Use pending IDs only. Text, sender and lifetime come from the live DAG."""
    rhythm = rt.natural_rhythm_state
    ledger = rhythm.get("delivery_ledger", {})
    if not isinstance(ledger, dict) or rt.dag is None:
        return {}
    items = rhythm.get("pending_items")
    pending = {}
    for row in items[-MAX_SOURCES:] if isinstance(items, list) else ():
        if not isinstance(row, dict):
            continue
        mid = row.get("msg_id")
        if not isinstance(mid, str) or ledger.get(mid) != "pending" or row.get("status") != "pending":
            continue
        node = rt.dag.get_node(mid)
        if not node or row.get("author_id") != node.user_id:
            continue
        if row.get("topic_id") and row["topic_id"] != (topics.get(mid) if topics is not None else _topic(rt, node)):
            continue
        if row.get("persona_fingerprint") and row["persona_fingerprint"] != rhythm.get("persona_fingerprint"):
            continue
        wall, observed = row.get("wall_ts"), node.metadata.get("wall_timestamp")
        if (type(wall) in (int, float) and type(observed) in (int, float) and wall < observed):
            continue
        pending[mid] = (node.user_id, "rhythm")
    for node in rt.pending_hovers:
        if (0 <= now - node.timestamp <= 120 and ledger.get(node.msg_id, "pending") == "pending"
                and rt.dag.get_node(node.msg_id) is node):
            pending[node.msg_id] = (node.user_id, "hover")
    return pending


class WorkingMemory:
    """A bounded index of evidence. SessionRuntime owns exactly one instance."""

    def __init__(self) -> None:
        self._entries: dict[str, _Entry] = {}
        self._generation = object()
        self._scope = None
        self._revision = 0
        self._inputs = None

    def clear(self) -> None:
        self._entries.clear()
        self._generation = object()
        self._scope = self._inputs = None
        self._revision += 1

    def recall(self, message_id: str) -> None:
        for mid, entry in tuple(self._entries.items()):
            node = entry.node()
            if (mid == message_id or entry.trigger == message_id or node is None
                    or node.reply_to_id == message_id):
                del self._entries[mid]
            elif entry.resolved_by and getattr(entry.resolved_by(), "msg_id", None) == message_id:
                entry.resolved_by = None
        self._revision += 1

    @staticmethod
    def _identity(rt: SessionRuntime) -> tuple:
        return (rt.session_key, rt.umo, rt.scope_kind, rt.group_id, rt.bot_id, rt.epoch, id(rt.dag))

    def _bind(self, rt: SessionRuntime) -> None:
        scope = self._identity(rt)
        if self._scope != scope:
            self.clear()
            self._scope = scope

    def _capture(self, rt: SessionRuntime, node: ConversationNode, entry: _Entry, event) -> None:
        if (getattr(event, "_sovereign_epoch", rt.epoch) != rt.epoch
                or getattr(event, "_sovereign_boundary_silence", False)):
            return
        if event is not None:
            try:
                # A reset can reuse both a platform ID and an epoch. Never keep
                # an SDK event alive, or attach data to an event owned by the host.
                entry.event_ref = ref(event)
            except TypeError:
                pass
        try:
            trace = _event_trace(rt, node, event)
        except Exception:
            trace = None
        if trace:
            # Do not let a duplicate identity become unique again on recall.
            for other in self._entries.values():
                if other.panel and other.panel.trace == trace:
                    other.ambiguous_trace = entry.ambiguous_trace = True
        raw = _source_text(node, entry.trigger)
        features = analyze_text(raw) if raw else None
        wall = node.metadata.get("wall_timestamp")
        if type(wall) not in (float, int) or not math.isfinite(wall) or wall <= 0:
            wall = None
        action = node.metadata.get("dialogue_action")
        pending = _pending(rt, node.timestamp).get(node.msg_id) if trace else None
        entry.panel = _PanelEvidence(
            version=self._revision, trace=trace, topic=(_topic(rt, node) or "") if trace else "",
            direct=bool(trace and _direct(rt, node)),
            question_ending=bool(features and features.question_ending),
            is_filler=bool(features and features.is_filler),
            can_start_topic=bool(features and features.can_start_topic),
            response="" if entry.trigger else _response(raw, features),
            promise=bool(entry.trigger and _PROMISE.fullmatch(raw) and _ACTION.search(raw) and not _DOUBT.search(raw)),
            asks_confirmation=bool(entry.trigger and _CONFIRM_REQUEST.search(raw)),
            goal=bool(not entry.trigger and _GOAL.match(raw)),
            action=action if action in ("reply", "close", "clarify") else "",
            wall_time=wall, pending=pending[1] if pending and pending[0] == entry.owner else None,
        )

    def _admit(self, rt: SessionRuntime, node: ConversationNode, owner: str, trigger: str = "", *, event=None) -> bool:
        revision = rt.topic_stop_revisions.get(owner, 0)
        if (node.msg_id in self._entries
                or node.metadata.get("dialogue_stop_revision", revision) != revision):
            return False
        self._entries[node.msg_id] = _Entry(ref(node), owner, revision, rt.user_revisions.get(owner, 0),
                                           _stamp(node), trigger)
        if len(self._entries) > MAX_SOURCES:
            self._entries.pop(next(iter(self._entries)))
        self._revision += 1
        try:
            self._capture(rt, node, self._entries[node.msg_id], event)
        except Exception:
            # Diagnostics must never interrupt admission, delivery or generation.
            self._entries[node.msg_id].panel = None
        return True

    def observe(self, rt: SessionRuntime, node: ConversationNode, *, now: float, event=None) -> bool:
        """Ingress only, after the host's member/visibility checks, before any await."""
        self._bind(rt)
        if (not rt.bot_id or node.user_id == rt.bot_id or node.metadata.get("sender_is_bot")
                or node.metadata.get("dialogue_delivered") or node.msg_id in rt.sent_id_set
                or not _visible(rt, node, now)):
            return False
        node.metadata.setdefault("dialogue_stop_revision", rt.topic_stop_revisions.get(node.user_id, 0))
        return self._admit(rt, node, node.user_id, event=event)

    def delivered(self, rt: SessionRuntime, node: ConversationNode, trigger: ConversationNode | None,
                  receipt: SendResult, *, now: float) -> bool:
        """A terminal receipt for this exact delivered node and live request only."""
        from .platform_bridge import SendResult

        self._bind(rt)
        if (trigger is None or not isinstance(receipt, SendResult) or not rt.bot_id or node.user_id != rt.bot_id
                or not _visible(rt, node, now) or not _visible(rt, trigger, now)
                or node.timestamp < trigger.timestamp or node.msg_id not in rt.sent_id_set
                or node.metadata.get("trigger_user_id") != trigger.user_id
                or node.metadata.get("dialogue_delivered") is not True
                or node.metadata.get("platform_message_id") is not True
                or node.metadata.get("narration") or node.metadata.get("has_poke")
                or receipt.success is not True or receipt.delivery_uncertain or receipt.error
                or not receipt.message_id or str(receipt.message_id) != node.msg_id
                or (receipt.message_ids and receipt.message_ids != (node.msg_id,))
                or (receipt.parts is not None and (len(receipt.parts) != 1
                                                   or receipt.parts[0][1] != (node.msg_id,)))):
            return False
        parent = self._entries.get(trigger.msg_id)
        if (parent is None or not parent.panel or parent.node() is not trigger or parent.trigger
                or parent.user_revision != rt.user_revisions.get(parent.owner, 0)
                or parent.stamp != _stamp(trigger)
                or parent.stop != rt.topic_stop_revisions.get(parent.owner, 0)):
            return False
        if node.reply_to_id != trigger.msg_id:
            previous = self._entries.get(node.reply_to_id)
            if previous is None or previous.trigger != trigger.msg_id:
                return False
        return self._admit(rt, node, parent.owner, trigger.msg_id)

    def _live(self, rt: SessionRuntime, now: float, *, prune: bool = True) -> list[ConversationNode]:
        if prune:
            self._bind(rt)
        elif self._scope != self._identity(rt):
            return []
        nodes = []
        for mid, entry in tuple(self._entries.items()):
            node = entry.node()
            if node is not None and node.timestamp > now:
                continue
            if (node is None or not entry.panel or node.msg_id != mid
                    or not _visible(rt, node, now) or _stamp(node) != entry.stamp
                    or node.user_id != (rt.bot_id if entry.trigger else entry.owner)
                    or node.metadata.get("dialogue_stop_revision", entry.stop) != entry.stop
                    or (not entry.trigger and node.metadata.get("sender_is_bot"))
                    or (entry.trigger and (node.metadata.get("narration") or node.metadata.get("has_poke")))
                    or entry.stop != rt.topic_stop_revisions.get(entry.owner, 0)
                    or (entry.trigger and entry.trigger not in self._entries)):
                if prune:
                    del self._entries[mid]
                    self._revision += 1
                continue
            nodes.append(node)
        return sorted(nodes, key=lambda n: n.timestamp)

    def read(self, rt: SessionRuntime, *, now: float, anchor_id: str | None = None,
             eligible_ids: frozenset[str] | None = None, current_event=None) -> WorkingMemoryView:
        """Project at a turn watermark. Unknown anchors and empty visibility fail closed."""
        if not math.isfinite(now):
            raise ValueError("expected finite DAG time")
        nodes = self._live(rt, now)
        topics = {n.msg_id: _topic(rt, n) for n in nodes}
        pending = _pending(rt, now, topics)
        direct = {n.msg_id for n in nodes if _direct(rt, n)}
        inputs = (rt.revision, rt.turn_sequence, tuple(
            (n.msg_id, topics[n.msg_id], n.msg_id in direct, pending.get(n.msg_id),
             rt.user_revisions.get(n.user_id, 0), n.reply_to_id, str(n.metadata.get("dialogue_action") or "")[:32],
             _answer_to(n)[:256]) for n in nodes))
        if inputs != self._inputs:
            self._inputs = inputs
            self._revision += 1
        if current_event is not None:
            entry = self._entries.get(anchor_id)
            if (not entry or entry.trigger or (entry.event_ref and entry.event_ref() is not current_event)
                    or entry.user_revision != rt.user_revisions.get(entry.owner, 0)
                    or next((n.msg_id for n in reversed(nodes) if self._entries[n.msg_id].owner == entry.owner),
                            None) != anchor_id):
                return WorkingMemoryView(rt.session_key, rt.scope_kind, rt.epoch, self._revision, self._generation)
        return self._project(rt, nodes, topics, direct, pending, anchor_id, eligible_ids,
                             current_only=current_event is not None or anchor_id is None)

    def panel_view(self, rt: SessionRuntime, *, now: float, trace: str | None) -> _PanelProjection | None:
        """No rebinding, pruning, lazy version updates, retrieval or feedback into routing.

        For a trace, read only its original source and receipts. Never consult
        today's routing, queue or another turn to explain a historical decision.
        """
        if not math.isfinite(now):
            return None
        historical = trace is not None
        by_id = {}
        for node in self._live(rt, now, prune=False):
            entry = self._entries[node.msg_id]
            if entry.trigger and (entry.trigger not in by_id or node.reply_to_id not in by_id):
                continue
            by_id[node.msg_id] = node
        incoming = [mid for mid in by_id if not self._entries[mid].trigger]
        if historical:
            incoming = [mid for mid in incoming if self._entries[mid].panel.trace == trace
                        and not self._entries[mid].ambiguous_trace]
        if not incoming or (historical and len(incoming) != 1):
            return None
        # A late receipt belongs to its original request. It cannot take the
        # focus away from a newer incoming turn, even on equal clock ticks.
        focus = incoming[-1]
        if historical:
            by_id = {mid: node for mid, node in by_id.items()
                     if mid == focus or self._entries[mid].trigger == focus}
        cues = {mid: self._entries[mid].panel for mid in by_id}
        if historical:
            topics = {mid: c.topic for mid, c in cues.items()}
            direct = {mid for mid, c in cues.items() if c.direct}
            pending = {mid: (self._entries[mid].owner, c.pending) for mid, c in cues.items()
                       if c.pending and (c.pending != "hover" or now - by_id[mid].timestamp <= 120)}
        else:
            topics = {mid: _topic(rt, node) for mid, node in by_id.items()}
            direct = {mid for mid, node in by_id.items() if _direct(rt, node)}
            pending = _pending(rt, now, topics)
        changes = []
        view = self._project(rt, by_id.values(), topics, direct, pending,
                             historical=historical, changes=changes, focus_id=focus)
        if not view.anchor:
            return None
        sources = {}
        for mid, node in by_id.items():
            entry, cue = self._entries[mid], cues[mid]
            sources[mid] = _PanelSource(entry.owner, node.timestamp, cue.version, cue.wall_time,
                                        entry.trigger, None if entry.ambiguous_trace else cue.trace)
        version = max(c.version for c in cues.values()) if historical else view.version
        return _PanelProjection(view, version, sources, tuple(changes))

    def _project(self, rt, nodes, topics, direct, pending, anchor_id=None, eligible_ids=None,
                 *, historical=False, changes=None, focus_id=None, current_only=False) -> WorkingMemoryView:
        identity = (rt.session_key, rt.scope_kind, rt.epoch, self._revision, self._generation)
        visible = {}
        # For live reads, hiding a newer resolution must never resurrect
        # an old task. Fold once over live facts and restrict the output below.
        allowed = {}
        for node in nodes:
            mid = node.msg_id
            entry = self._entries[mid]
            if ((eligible_ids is None or mid in eligible_ids)
                    and (not entry.trigger or (entry.trigger in allowed and node.reply_to_id in allowed))):
                allowed[mid] = node
            if mid in allowed or (current_only and (not entry.trigger or
                    (entry.trigger in visible and node.reply_to_id in visible))):
                visible[mid] = node
            if mid == anchor_id:
                break
        anchor = allowed.get(anchor_id) if anchor_id is not None else next(reversed(allowed.values()), None)
        if focus_id is not None:
            anchor = visible.get(focus_id)
        if anchor is None:
            return WorkingMemoryView(*identity)

        focus = self._entries[anchor.msg_id]
        request = focus.trigger or anchor.msg_id
        topic = topics[request]
        people, unanswered, confirmations, promises, waiting = {}, {}, {}, {}, {}
        updates, acknowledged = [], set()
        goal = current = None
        for mid, node in visible.items():
            entry = self._entries[mid]
            tid = topics[entry.trigger or mid]
            if (tid != topic or (not topic and entry.owner != focus.owner)
                    or (topic is None and (entry.trigger or mid) != request)):
                continue
            source = Source(mid, node.user_id, node.timestamp)
            if mid in allowed:
                people[node.user_id] = source
            cue = entry.panel
            if entry.owner != focus.owner:
                continue
            if entry.trigger:
                waiting.pop(entry.trigger, None)
            raw = _source_text(node, entry.trigger)
            if not raw:
                continue

            def fact(basis: str) -> Fact:
                return Fact(mid, node.user_id, node.timestamp, raw, entry.owner, tid or "", basis, entry.trigger)

            if entry.trigger:
                action = cue.action if historical else node.metadata.get("dialogue_action")
                if cue.promise:
                    promises[mid] = fact("receipt")
                elif action != "close" and (action == "clarify" or cue.asks_confirmation) and cue.question_ending:
                    confirmations[mid] = fact("delivered_question")
                elif action == "reply" and not cue.question_ending:
                    if unanswered.pop(entry.trigger, None) and changes is not None:
                        changes.append(("replied", mid, entry.trigger))
                continue

            # Fold only earlier open items from this visible owner/topic. A quote
            # wins over inferred routing, even when the quote itself is hidden.
            parent = node.reply_to_id or ("" if historical else _answer_to(node))
            target = confirmations.get(parent)
            if node.reply_to_id:
                target = (target or promises.get(parent) or unanswered.get(parent)
                          or (goal if goal and goal.message_id == parent else None) or waiting.get(parent))
            kind = ""
            if target and mid in direct and not historical:
                resolution = self._entries[parent].resolved_by
                kind = "resolved" if resolution and resolution() is node else cue.response
                if kind == "responded" and node.reply_to_id:
                    kind = ""
                if kind == "confirmed" and (parent in acknowledged or not target.trigger_id):
                    kind = ""
            if kind:
                if parent in allowed and mid in allowed:
                    updates.append(ItemUpdate(kind, target, source))
                if changes is not None:
                    label = "responded" if kind == "confirmed" and parent in confirmations else kind
                    changes.append((label, mid, parent))
                confirmations.pop(parent, None)
                if kind == "confirmed":
                    acknowledged.add(parent)
                if kind in ("confirmed", "responded"):
                    continue
                promises.pop(parent, None)
                root = target.trigger_id or parent
                unanswered.pop(root, None)
                waiting.pop(root, None)
                if goal and goal.message_id == root:
                    goal = None
                if current and current.message_id == root:
                    current = None
                if kind != "changed":
                    continue
                if parent in allowed:
                    goal = fact("changed_goal")
            if topic and (not current or cue.can_start_topic):
                current = fact("topic")
            if mid in pending and pending[mid][0] == node.user_id:
                waiting[mid] = fact(pending[mid][1])
            if mid in direct:
                if cue.question_ending and not cue.is_filler:
                    unanswered[mid] = fact("question")
                elif cue.goal:
                    if goal and changes is not None:
                        changes.append(("goal_changed", mid, goal.message_id))
                    goal = fact("explicit_goal")

        def recent(items: dict[str, Fact]) -> tuple[Fact, ...]:
            return tuple(items[mid] for mid in reversed(items) if mid in allowed)[:MAX_ITEMS]

        if goal and goal.message_id not in allowed:
            goal = None
        if current and current.message_id not in allowed:
            current = None
        return WorkingMemoryView(
            *identity, anchor=Source(anchor.msg_id, anchor.user_id, anchor.timestamp),
            current_topic=current, participants=tuple(sorted(people.values(), key=lambda p: p.timestamp,
                                                             reverse=True)[:MAX_PARTICIPANTS]),
            open_questions=recent(unanswered), pending_confirmations=recent(confirmations),
            goal=goal, commitments=recent(promises), pending_items=recent(waiting),
            updates=tuple(reversed(updates[-MAX_ITEMS:])),
        )

    def resolve(self, rt: SessionRuntime, view: WorkingMemoryView, target_id: str,
                evidence: ConversationNode, *, now: float) -> bool:
        """Compare-and-set one open item using a later explicit reply in this view.

        The caller supplies the resolution judgement. Never infer completion from
        a successful send alone. Recalling the evidence reopens the item.
        """
        if (view._generation is not self._generation or not view.anchor or not evidence
                or view.session_key != rt.session_key or view.scope_kind != rt.scope_kind or view.epoch != rt.epoch):
            return False
        latest = self.read(rt, now=now)
        if (view._generation is not self._generation or latest.version != view.version
                or latest.anchor != view.anchor or evidence.msg_id != view.anchor.message_id
                or self._entries[evidence.msg_id].node() is not evidence or evidence.reply_to_id != target_id):
            return False
        # A filtered view may share the version and anchor yet omit a newer
        # goal or the evidence that already closed this particular item.
        target = view._open(target_id)
        source = self._entries[evidence.msg_id]
        if (target is None or target != latest._open(target_id) or target_id == evidence.msg_id
                or source.trigger or source.owner != target.owner_id or not _direct(rt, evidence)
                or source.user_revision != rt.user_revisions.get(source.owner, 0)
                or not source.panel or source.panel.response == "confirmed"
                or not _source_text(evidence, "")):
            return False
        self._entries[target_id].resolved_by = ref(evidence)
        self._revision += 1
        return True
