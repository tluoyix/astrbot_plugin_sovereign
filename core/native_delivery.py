"""Instance-scoped observation of an AstrBot native message delivery.

AstrBot's respond stage keeps the :class:`MessageEventResult` on the event,
but sends a ``MessageChain`` derived from it.  The guard therefore uses object
identity at the event-result/chain/component boundary; it deliberately never
matches message text or other lossy representations.
"""

from __future__ import annotations

# The installed guard and the completion callback share one delivery contract.
import asyncio
from collections import deque
from dataclasses import dataclass, replace
from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent
from .session_runtime import FollowupBatch, uses_persona
from . import delivery_parts
from .sovereign import panel_expression, target_handoff
from .working_memory import short_plain_text
from .turn_limits import MAX_TURN_CHARS as _MAX_TURN_CHARS
from .vibe_analyzer import GroupChatMode

import functools
import inspect
import weakref
from typing import Any, Callable, Optional

from .platform_bridge import SendResult, _comp_type_name, _safe_call, as_send_result as _as_send_result


_MISSING = object()


def _visible_parts(message):
    """Copy visible text at dispatch, retaining indexes but no SDK objects."""
    try:
        if isinstance(message, str):
            return (message[:_MAX_TURN_CHARS],)
        chain = getattr(message, "chain", message)
        if not isinstance(chain, (list, tuple)):
            return ()
        result = []
        remaining = _MAX_TURN_CHARS
        for item in chain:
            value = item if isinstance(item, str) else (
                getattr(item, "text", "") if _comp_type_name(item) in {"Plain", "Text"} else ""
            )
            text = value[:remaining] if isinstance(value, str) else ""
            result.append(text)
            remaining -= len(text)
        return tuple(result)
    except Exception:
        return ()


def _kinds(message, parts):
    items = (message,) if isinstance(message, str) else getattr(message, "chain", message)
    media = {"image": "image", "record": "voice", "audio": "voice", "voice": "voice"}
    if not isinstance(items, (list, tuple)) or len(items) != len(parts):
        return ("",) * len(parts)
    return tuple("text" if text.strip() else media.get(_comp_type_name(item).lower(), "")
                 for text, item in zip(parts, items))


@dataclass
class _Dispatch:
    parts: tuple[str, ...]
    kinds: tuple[str, ...]
    result: Optional[SendResult] = None
    interrupted: bool = False


class NativeDeliveryGuard:
    """Observe and gate sends for one event/result pair.

    ``event.send`` is wrapped on the event instance only.  A call is observed
    when the event still owns the exact result supplied to this guard and the
    message argument is that result (or an SDK-derived chain sharing its
    chain/components by identity).  Unrelated calls continue through the
    original callable untouched.
    """

    def __init__(
        self,
        event: Any,
        result: Any,
        is_current: Callable[[], bool],
        bypass: Callable[[], bool],
        *,
        strip_automatic_quote_to: str | None = None,
        peer_lock: asyncio.Lock | None = None,
        peer_commit: Callable[[], None] | None = None,
    ) -> None:
        self.media_component = None
        self.media_check = None
        self._media_started = False
        self._result = result
        self._peer_lock = peer_lock
        self._peer_commit = peer_commit
        self.peer_committed = False
        self._is_current = is_current if callable(is_current) else (lambda: False)
        self._bypass = bypass if callable(bypass) else (lambda: False)
        self._strip_automatic_quote_to = strip_automatic_quote_to
        self._event_ref: Optional[weakref.ReferenceType[Any]] = None
        self._event_fallback: Any = None
        try:
            self._event_ref = weakref.ref(event)
        except TypeError:
            self._event_fallback = event

        self._result_chain = self._read_attr(result, "chain")
        self._component_ids = self._component_identity_set(self._result_chain)
        self._original_send: Any = None
        self._wrapper: Any = None
        self._installed = False
        self._outcome: Optional[SendResult] = None
        self._started = False
        self._dispatches: list[_Dispatch] = []
        self.confirmed_groups = ()
        self.confirmed_media = ()
        self._cancelled = False
        self.working_text = ""
        self.addressing = None

    @property
    def outcome(self) -> Optional[SendResult]:
        """The first observed send outcome, or ``None`` while unobserved."""
        return self._outcome

    @property
    def started(self) -> bool:
        """Whether a bound, non-bypassed send has entered the original call."""
        return self._started

    @property
    def cancelled(self) -> bool:
        """Whether a bound send was found stale before or during delivery."""
        return self._cancelled

    def install(self) -> bool:
        """Install an instance wrapper, returning ``False`` when impossible."""
        event = self._event()
        if event is None or self._result is None:
            return False

        try:
            current_send = getattr(event, "send")
        except Exception:
            return False
        if not callable(current_send):
            return False
        if self._installed and current_send is self._wrapper:
            return True

        original_send = current_send
        wrapper = self._make_wrapper(original_send)
        try:
            setattr(event, "send", wrapper)
        except Exception:
            return False
        self._original_send = original_send
        self._wrapper = wrapper
        self._installed = True
        return True

    def restore(self) -> None:
        """Restore only this guard's wrapper when it remains installed."""
        event = self._event()
        wrapper = self._wrapper
        original_send = self._original_send
        if event is not None and wrapper is not None:
            try:
                current_send = getattr(event, "send")
            except Exception:
                current_send = _MISSING
            if current_send is wrapper:
                try:
                    setattr(event, "send", original_send)
                except Exception:
                    # Keep the ownership record so a later restore can retry.
                    return
        self._original_send = None
        self._wrapper = None
        self._installed = False

    def _event(self) -> Any:
        if self._event_ref is not None:
            return self._event_ref()
        return self._event_fallback

    @staticmethod
    def _read_attr(value: Any, name: str) -> Any:
        try:
            return getattr(value, name)
        except Exception:
            return _MISSING

    @staticmethod
    def _component_identity_set(chain: Any) -> set[int]:
        if chain is _MISSING or chain is None or isinstance(chain, (str, bytes, bytearray)):
            return set()
        try:
            return {id(component) for component in chain}
        except (TypeError, RuntimeError):
            return set()

    @staticmethod
    def _call_message(args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
        if args:
            return args[0]
        for name in ("message", "chain", "result"):
            if name in kwargs:
                return kwargs[name]
        return _MISSING

    def _candidate_related(self, candidate: Any) -> bool:
        if candidate is self._result:
            return True
        if candidate is self._result_chain and candidate is not _MISSING:
            return True
        candidate_chain = self._read_attr(candidate, "chain")
        if candidate_chain is _MISSING:
            return False
        if candidate_chain is self._result_chain and candidate_chain is not _MISSING:
            return True
        candidate_ids = self._component_identity_set(candidate_chain)
        if self._component_ids.intersection(candidate_ids):
            return True
        # AstrBot may replace result.chain with freshly constructed Plain
        # components after the decoration hook (segmented_reply). The result
        # object remains ours, so bind sends derived from its *current* chain.
        current_chain = self._read_attr(self._result, "chain")
        return bool(self._component_identity_set(current_chain).intersection(candidate_ids))

    def _is_bound_send(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> bool:
        event = self._event()
        if event is None:
            return False

        getter = self._read_attr(event, "get_result")
        current_result_known = False
        current_result = _MISSING
        if callable(getter):
            try:
                current_result = getter()
            except Exception:
                pass
            else:
                current_result_known = True
                if current_result is not self._result:
                    return False

        candidate = self._call_message(args, kwargs)
        if candidate is _MISSING:
            return current_result_known
        return self._candidate_related(candidate) or bool(self.media_check and self.media_check.present(candidate))

    def _current_now(self) -> bool:
        try:
            return bool(self._is_current())
        except Exception:
            return False

    def _bypass_now(self) -> bool:
        try:
            return bool(self._bypass())
        except Exception:
            # An ownership predicate must not make an unrelated host send
            # raise.  The guarded path remains fail-closed below.
            return False

    def delivery(self):
        """Aggregate completed calls in dispatch order, once per platform ID."""
        if not self._dispatches:
            return self._outcome, ""
        valid, groups, seen = [], [], set()
        partial = self._cancelled
        for dispatch in self._dispatches:
            result = dispatch.result
            if result is None or not result.success:
                partial = True
                continue
            parts = delivery_parts.components(result, dispatch.parts, dispatch.kinds)
            # Several components of a single platform message may share an ID.
            group = tuple(row for row in parts if seen.isdisjoint(row[0]))
            if not group:
                partial = True
                continue
            partial |= bool(result.error or result.delivery_uncertain or len(group) != sum(map(bool, dispatch.kinds)))
            seen.update(mid for ids, _, _ in group for mid in ids)
            groups.append(group)
            valid.append(result)
        if not valid:
            unknown = any(d.interrupted or d.result is None or d.result.delivery_uncertain or d.result.success
                          for d in self._dispatches)
            return SendResult(False, error="unconfirmed_delivery" if unknown else "rejected",
                              delivery_uncertain=unknown), ""
        self.confirmed_groups, self.confirmed_media = delivery_parts.projections(groups)
        ids = delivery_parts.identities(self.confirmed_groups)
        return SendResult(True, ids[-1] if ids else None, error="partial" if partial else None,
                          message_ids=ids), delivery_parts.render(self.confirmed_groups)

    def _record(self, outcome: SendResult, dispatch=None) -> None:
        if self._outcome is None:
            self._outcome = outcome
        if dispatch is not None:
            dispatch.result = outcome
        if (outcome.success and self._peer_commit is not None and not self.peer_committed
                and dispatch is not None
                and delivery_parts.components(outcome, dispatch.parts, dispatch.kinds)):
            self._peer_commit()
            self.peer_committed = True

    def _record_result(self, value: Any, dispatch) -> None:
        onebot = str(_safe_call(self._event(), "get_platform_name", "")).lower() == "aiocqhttp"
        self._record(_as_send_result(value, onebot=onebot), dispatch)

    def _record_exception(self, exc: BaseException, dispatch) -> None:
        receipt = getattr(exc, "onebot_dispatch_receipt", None)
        if receipt:
            self._record(_as_send_result(receipt, onebot=True), dispatch)
            return
        attached = getattr(exc, "sovereign_send_result", None)
        if isinstance(attached, SendResult):
            self._record(attached, dispatch)
            return
        # Keep the original exception outcome for callers of guard.outcome.
        # The aggregate cannot tell if the transport accepted an interrupted send.
        if dispatch is not None:
            dispatch.interrupted = True
        self._record(SendResult(False, error=str(exc) or type(exc).__name__), dispatch)

    def _mark_cancelled_if_stale(self) -> None:
        if not self._current_now():
            self._cancelled = True

    def _strip_automatic_quote(self, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        if self._strip_automatic_quote_to is None:
            return
        candidate = self._call_message(args, kwargs)
        chain = self._read_attr(candidate, "chain")
        if not isinstance(chain, list):
            return
        removed = {
            id(component)
            for component in chain
            if id(component) not in self._component_ids
            and _comp_type_name(component).lower() == "reply"
            and str(getattr(component, "id", "") or "") == self._strip_automatic_quote_to
        }
        if removed:
            chain[:] = [component for component in chain if id(component) not in removed]
            result_chain = self._read_attr(self._result, "chain")
            if isinstance(result_chain, list) and result_chain is not chain:
                result_chain[:] = [component for component in result_chain if id(component) not in removed]

    def _capture_working_text(self, args, kwargs) -> None:
        # A multi-send reply cannot establish a single-message commitment.
        self.working_text = "" if self._started else short_plain_text(self._call_message(args, kwargs))

    def _duplicate_media(self, args, kwargs):
        if self.media_component is None:
            return False
        message = self._call_message(args, kwargs)
        chain = getattr(message, "chain", message)
        if not isinstance(chain, (list, tuple)) or not any(
                item is self.media_component for item in chain):
            return False
        if self._media_started:
            return True
        self._media_started = True
        return False

    def _prepare_bound(self, args, kwargs):
        first = not self._started
        self._capture_working_text(args, kwargs)
        self._started = True
        self._strip_automatic_quote(args, kwargs)
        self.addressing = target_handoff.addressing(
            self._event(), self._call_message(args, kwargs)) if first else None
        message = self._call_message(args, kwargs)
        parts = _visible_parts(message)
        dispatch = _Dispatch(parts, _kinds(message, parts))
        self._dispatches.append(dispatch)
        return dispatch

    def _make_wrapper(self, original_send: Callable[..., Any]) -> Callable[..., Any]:
        if inspect.iscoroutinefunction(original_send):

            @functools.wraps(original_send)
            async def wrapped_async(*args: Any, **kwargs: Any) -> Any:
                if not self._is_bound_send(args, kwargs) or self._bypass_now():
                    return await self._await_original(original_send, *args, **kwargs)
                if self._peer_lock is None:
                    return await send_bound(*args, **kwargs)
                # Serialize only a marked peer's native send with plugin-owned
                # sends. Recheck the limit after waiting, commit on receipt.
                async with self._peer_lock:
                    return await send_bound(*args, **kwargs)

            async def send_bound(*args: Any, **kwargs: Any) -> Any:
                check = self.media_check
                message = self._call_message(args, kwargs)
                if check and check.present(message):
                    if not self._current_now():
                        self._cancelled = True
                        self._record(SendResult(False))
                        return None
                    if not await check.approve(self._event(), message):
                        return None
                if self._duplicate_media(args, kwargs):
                    return None
                if not self._current_now():
                    self._cancelled = True
                    self._record(SendResult(False))
                    return None
                dispatch = None
                try:
                    dispatch = self._prepare_bound(args, kwargs)
                    event = self._event()
                    from .platform_bridge import _uses_native_aiocqhttp_send, send_native_onebot
                    if (_uses_native_aiocqhttp_send(event)
                            and getattr(original_send, "__func__", None) is type(event).send):
                        async def current():
                            # Conversion may await file IO after decoration. Recheck at the transport.
                            if not self._current_now():
                                return False
                            if check and check.present(message):
                                from .sovereign.media_access import allowed
                                if not await allowed(check.core, event, check.budget, check.choice):
                                    return False
                            return self._current_now() and event.get_result() is self._result
                        raw = await send_native_onebot(event, self._call_message(args, kwargs),
                                                       before_dispatch=current)
                        self._record(_as_send_result(raw, onebot=True), dispatch)
                        self._mark_cancelled_if_stale()
                        return None  # preserve AstrMessageEvent.send's void contract
                    value = await self._await_original(original_send, *args, **kwargs)
                except BaseException as exc:
                    self._record_exception(exc, dispatch)
                    raise
                self._record_result(value, dispatch)
                self._mark_cancelled_if_stale()
                return value

            return wrapped_async

        @functools.wraps(original_send)
        def wrapped_sync(*args: Any, **kwargs: Any) -> Any:
            if not self._is_bound_send(args, kwargs) or self._bypass_now():
                return original_send(*args, **kwargs)
            check = self.media_check
            message = self._call_message(args, kwargs)
            if check and check.present(message):
                if check.claimed:
                    return None
                check.claimed = True
                if not check.fallback(message):
                    return None
            if self._duplicate_media(args, kwargs):
                return None
            if not self._current_now():
                self._cancelled = True
                self._record(SendResult(False))
                return None
            dispatch = None
            try:
                dispatch = self._prepare_bound(args, kwargs)
                value = original_send(*args, **kwargs)
            except BaseException as exc:
                self._record_exception(exc, dispatch)
                raise
            if inspect.isawaitable(value):
                return self._finish_awaitable(value, dispatch)
            self._record_result(value, dispatch)
            self._mark_cancelled_if_stale()
            return value

        return wrapped_sync

    async def _await_original(
        self,
        original_send: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        value = original_send(*args, **kwargs)
        if inspect.isawaitable(value):
            return await value
        return value

    async def _finish_awaitable(self, value: Any, dispatch) -> Any:
        try:
            value = await value
        except BaseException as exc:
            self._record_exception(exc, dispatch)
            raise
        self._record_result(value, dispatch)
        self._mark_cancelled_if_stale()
        return value


@dataclass
class _NativeEventContext:
    """Delivery state retained until the host completes one native result."""

    event: Any = None
    trigger_node: Any = None
    vibe_mode: Any = None
    guard: Optional[NativeDeliveryGuard] = None
    result: Any = None
    fragments: tuple[str, ...] = ()
    epoch: int = 0
    owner_user_id: str = ""
    owner_revision: int = 0
    platform_message_id: Optional[str] = None
    installed: bool = False
    streamed: bool = False
    gate: Any = None
    source_ids: tuple[str, ...] = ()
    settling: bool = False


async def after_message_sent(host, event: AstrMessageEvent) -> None:
    if host._shutting_down or host.shadow_mode:
        return
    if host._is_command_event(event):
        return
    session_key = host._event_in_scope(event)
    if not session_key:
        return
    if host._is_owned_send(event, session_key):
        return
    host._track_hook_task(session_key)
    runtime = host._sessions.get(session_key)
    if runtime is None or uses_persona(host, runtime) or runtime.dag is None:
        return
    context_key = (session_key, id(event))
    native_context = host._native_context_by_event.get(context_key)
    # A native result must have an installed guard and an observed host
    # outcome before it can mutate DAG, sent IDs, arbiter state, or tails.
    # This also makes an unsupported event.send wrapper fail open for the
    # host while keeping this plugin's bookkeeping side-effect free.
    if native_context is None:
        return
    if not native_context.streamed and (not native_context.installed or native_context.guard is None):
        host._drop_native_context(context_key)
        return
    guard = native_context.guard
    # STREAMING_FINISH is emitted after the host has already delivered the
    # stream. RespondStage does not call event.send/after_message_sent for it.
    if native_context.settling:
        return
    native_context.settling = True
    if native_context.streamed:
        outcome = SendResult(True)
        text = "".join(_visible_parts(native_context.result))
    else:
        outcome, text = guard.delivery()
    from .sovereign import slang_receipt
    from .sovereign.budget import attached

    def mark(status):
        turn = attached(event)
        if turn is not None and turn.umo == session_key:
            turn.panel.mark("delivery", status)

    cancelled = bool(guard is not None and guard.cancelled)
    if outcome is None or not outcome.success:
        if not cancelled:
            unknown = outcome is None or outcome.delivery_uncertain
            host._metric("send_unconfirmed" if unknown else "send_failed")
            mark("unconfirmed" if unknown else "failed")
            slang_receipt.settle(event, "", uncertain=unknown)
        host._drop_native_context(context_key)
        return

    # A reset/cool changes the session epoch and must discard even a
    # successful late native callback.  A member stop only changes the
    # owner revision, so a first segment that already entered send() is
    # retained below while its unsent tail is suppressed.
    event_epoch = getattr(event, "_sovereign_epoch", None)
    try:
        stale_epoch = (
            event_epoch is not None and int(event_epoch) != runtime.epoch
        ) or native_context.epoch != runtime.epoch
    except (TypeError, ValueError):
        stale_epoch = True
    if stale_epoch:
        host._metric("stale_hook_ignored")
        host._drop_native_context(context_key)
        return

    text = host._bounded_text(text.strip(), _MAX_TURN_CHARS)
    observed_text = getattr(guard, "working_text", "")
    bot_node = None
    batch: Optional[FollowupBatch] = None
    rest: list[str] = []
    delivery_token = 0
    previous_bot_msg_id: Optional[str] = None
    try:
        async with runtime.state_lock:
            if (host._sessions.get(session_key) is not runtime or runtime.epoch != native_context.epoch
                    or host._native_context_by_event.get(context_key) is not native_context):
                host._metric("stale_hook_ignored")
                return

            trigger_node = native_context.trigger_node or runtime.native_trigger_node
            cancelled = cancelled or any(runtime.is_recalled(mid) for mid in native_context.source_ids)
            # Completed streams bypass event.send. Retain source-based dedup
            # for the first segment and any later plugin-owned fragments.
            if (getattr(guard, "peer_committed", False) is not True
                    and native_context.owner_user_id in host._runtime_config.peer_bot_ids):
                host._peer_reply_allowed(runtime, event, delivered=True)
            platform_msg_id = outcome.message_id or native_context.platform_message_id
            groups = getattr(guard, "confirmed_groups", ())
            media = getattr(guard, "confirmed_media", ())

            def unavailable(mid):
                return runtime.is_recalled(mid) or mid in runtime.sent_id_set

            if groups:
                kept = delivery_parts.without(groups, unavailable)
                if kept != groups:
                    groups = kept
                    media = tuple((ids, kind) for ids, kind in media if not any(map(unavailable, ids)))
                    text = delivery_parts.render(groups)
                    cancelled = True
                    observed_text = ""
                retained = delivery_parts.identities(groups)
                platform_msg_id = retained[-1] if retained else None
                outcome = replace(outcome, message_id=platform_msg_id, message_ids=retained)
            elif platform_msg_id and unavailable(platform_msg_id):
                return
            if not text and not media:
                return
            # A cancelled or recalled draft must not become a successful slang trial.
            if not cancelled:
                slang_receipt.settle(event, text, uncertain=bool(outcome.delivery_uncertain or outcome.error))
            text_ids = tuple(dict.fromkeys(mid for group in groups for ids, body in group
                                           if body.strip() for mid in ids))
            text_id = text_ids[-1] if text_ids else (None if media else platform_msg_id)
            if text:
                panel_expression.record_delivery(host, event, session_key, outcome, observed_text)
            if not native_context.streamed and not cancelled:
                target_handoff.receipt(getattr(host, "sovereign", None), event,
                                       getattr(guard, "addressing", None), outcome)
            for mid in outcome.message_ids:
                host._remember_sent_id(session_key, mid)
            if text or media:
                bot_msg_id = platform_msg_id or host._next_outgoing_id()
                trigger = trigger_node
                bot_node = runtime.dag.add_message(
                    msg_id=bot_msg_id,
                    user_id=runtime.bot_id or "bot",
                    text=host._bounded_text(text.strip()),
                    timestamp=host.time_service.time(),
                    reply_to_id=trigger.msg_id if trigger is not None else None,
                    metadata={"platform_message_id": bool(platform_msg_id),
                              "receipt_ids": delivery_parts.identities(groups),
                              "media_receipts": media,
                              "trigger_user_id": getattr(trigger, "user_id", "") or native_context.owner_user_id,
                              "dialogue_delivered": True},
                )
                bot_node.metadata["platform_message_id"] = bool(platform_msg_id)
                host._observe_routed_bot(runtime, bot_node)
                runtime.last_bot_node = bot_node
                runtime.touch(host.time_service.time())
                host._last_bot_nodes[session_key] = bot_node
                host._remember_sent_id(session_key, bot_msg_id)
                host._metric("send_succeeded")
                if text:
                    host._schedule_neural_embed(session_key, bot_node)
                host.arbiter.record_bot_spoke(
                    session_key,
                    timestamp=host.time_service.time(),
                    user_id=trigger.user_id if trigger is not None else None,
                    topic_id=str(getattr(runtime.routing_state, "last_bot_topic_id", "") or ""),
                    msg_id=str(getattr(bot_node, "msg_id", "") or ""),
                )
                gate = native_context.gate
                if gate is not None:
                    try:
                        host.decision_gate.note_spoke(
                            session_key, skin=gate.skin, proactive=gate.proactive, rhythm=gate.rhythm)
                    except Exception as exc:
                        logger.warning("[Sovereign] Gate receipt failed: %s", type(exc).__name__)
                core = getattr(host, "sovereign", None)
                if core is not None and callable(getattr(core, "after_host_send", None)):
                    try:
                        core.after_host_send(event, delivered_text=text, session_key=session_key,
                                             receipt_groups=groups, **({"media_receipts": media} if media else {}))
                    except Exception as exc:
                        logger.warning("[Sovereign] Ledger receipt failed: %s", type(exc).__name__)
                if outcome.delivery_uncertain or outcome.error:
                    mark("partial")
                if text and not cancelled:
                    from .sovereign import horizons_receipt
                    horizons_receipt.delivered(host, runtime, event, text,
                                                message_id=text_id, message_ids=text_ids)
                previous_bot_msg_id = bot_msg_id
                # The guard owns the actual delivery receipt. A generated result may
                # have no platform ID, or contain parts that never reached the group.
                try:
                    extra = getattr(event, "get_extra", None)
                    item = extra("sovereign_learning_turn") if callable(extra) else None
                    if text and item is not None and extra("sovereign_learning_session") == session_key:
                        from .integrations import dynamics_learning
                        dynamics_learning.delivered(runtime, item, text_id, text)
                except Exception as exc:
                    logger.warning("[Sovereign] Learning delivery unavailable: %s", type(exc).__name__)

            owner_current = host._user_revision_is_current(
                runtime,
                native_context.owner_user_id,
                native_context.owner_revision,
            )
            if (owner_current and not cancelled and bot_node is not None and observed_text
                    and len(native_context.fragments) >= 1 and native_context.fragments[0].strip() == observed_text
                    and bot_node.text == observed_text == text.strip() and native_context.trigger_node is not None):
                runtime.record_working_delivery(bot_node, native_context.trigger_node, outcome,
                                                now=host.time_service.time())
            # ``cancelled`` covers a stop/reset that raced an in-flight
            # host send.  The successful first segment is already real;
            # only its not-yet-sent tail is invalid in that case.
            if (owner_current and not cancelled and text and not outcome.error
                    and not outcome.delivery_uncertain and len(native_context.fragments) > 1):
                fragments = native_context.fragments[1:]
                queue_full = (
                    runtime.followup_queue.maxlen is not None
                    and len(runtime.followup_queue) >= runtime.followup_queue.maxlen
                )
                followup = FollowupBatch(
                    fragments=deque(fragments),
                    epoch=runtime.epoch,
                    trigger_node=trigger_node,
                    vibe_mode=native_context.vibe_mode,
                    event_id=id(event),
                    batch_id=f"native_{int(host.time_service.time() * 1000)}_{id(event)}",
                    sent_count=1,
                    trigger_user_id=native_context.owner_user_id,
                    delivery_token=runtime.next_followup_delivery_token(),
                )
                runtime.followup_queue.append(followup)
                if queue_full:
                    host._metric("followup_dropped")

            if not runtime.followup_queue and not any(
                key[0] == session_key and key != context_key
                for key in host._native_context_by_event
            ):
                runtime.native_trigger_node = None
                runtime.native_vibe_mode = None

            # A user stop may have arrived after the first send completed.
            # It must preserve the first node but prevent all tail work.
            if not owner_current or cancelled:
                for candidate in list(runtime.followup_queue):
                    if candidate.event_id == id(event):
                        candidate.invalidate()
                runtime.followup_queue = deque(
                    (
                        candidate
                        for candidate in runtime.followup_queue
                        if candidate.event_id != id(event)
                    ),
                    maxlen=runtime.followup_queue.maxlen,
                )

        if not owner_current or cancelled:
            return
        candidate_index = next(
            (
                index
                for index, candidate in enumerate(runtime.followup_queue)
                if candidate.event_id == id(event)
            ),
            None,
        )
        if candidate_index is not None:
            candidate = runtime.followup_queue[candidate_index]
            del runtime.followup_queue[candidate_index]
            if candidate.epoch == runtime.epoch and not candidate.invalidated:
                batch = candidate
                rest = batch.remaining()
                delivery_token = runtime.register_active_followup_batch(batch)
            else:
                host._metric("stale_followup_dropped")
    finally:
        # Restore the exact event.send callable before delivering any
        # plugin-owned tail; _send_owned has its own explicit bypass.
        if host._native_context_by_event.get(context_key) is native_context:
            host._drop_native_context(context_key)
    if batch is None or not rest:
        if batch is not None:
            batch.fragments.clear()
            if delivery_token:
                runtime.unregister_active_followup_batch(delivery_token, batch)
        return
    current_task = asyncio.current_task()
    if current_task is not None:
        def cleanup_cancelled_followup(_done: asyncio.Task) -> None:
            batch.fragments.clear()
            runtime.unregister_active_followup_batch(delivery_token, batch)

        current_task.add_done_callback(cleanup_cancelled_followup)
    async with runtime.send_lock:
        try:
            for fragment in rest:
                if (
                    host._shutting_down
                    or runtime.active_followup_batches.get(delivery_token) is not batch
                    or batch.invalidated
                    or any(runtime.is_recalled(mid) for mid in native_context.source_ids)
                    or batch.delivery_token != delivery_token
                    or batch.epoch != runtime.epoch
                ):
                    host._metric("followup_dropped")
                    return
                from .reply_timing import wait_for_fragment
                await wait_for_fragment(host, runtime, batch.trigger_node, fragment,
                                        batch.vibe_mode or runtime.native_vibe_mode or GroupChatMode.CHILL_FADE)
                if (
                    host._shutting_down
                    or runtime.active_followup_batches.get(delivery_token) is not batch
                    or batch.invalidated
                    or any(runtime.is_recalled(mid) for mid in native_context.source_ids)
                    or batch.delivery_token != delivery_token
                    or batch.epoch != runtime.epoch
                ):
                    host._metric("followup_dropped")
                    return
                send_result = await host._send_owned(runtime, event, fragment)
                if (not send_result.success or getattr(send_result, "delivery_uncertain", False)
                        or getattr(send_result, "error", None)):
                    host._metric("send_failed")
                    logger.error(
                        "[Sovereign] Native follow-up send failed for session %s (send_failed)",
                        host._session_label(session_key),
                    )
                    return
                host._metric("send_succeeded")
                batch.sent_count += 1
                platform_msg_id = send_result.message_id
                bot_msg_id = platform_msg_id or host._next_outgoing_id()
                # Delivery already happened, so this identity is real no
                # matter what the guards below decide. Recording it after
                # the guard let an invalidated tail leave the platform echo
                # of a delivered message unrecognized, which is exactly the
                # input the reboot-loop defence is supposed to catch.
                host._remember_sent_id(session_key, bot_msg_id)
                async with runtime.state_lock:
                    if (
                        host._shutting_down
                        or batch.epoch != runtime.epoch
                        or host._sessions.get(session_key) is not runtime
                    ):
                        host._metric("followup_dropped")
                        return
                    panel_expression.record_delivery(host, event, session_key, send_result, fragment)
                    bot_node = runtime.dag.add_message(
                        msg_id=bot_msg_id,
                        user_id=runtime.bot_id or "bot",
                        text=host._bounded_text(fragment),
                        timestamp=host.time_service.time(),
                        reply_to_id=previous_bot_msg_id,
                        metadata={"platform_message_id": bool(platform_msg_id),
                                  "trigger_user_id": (getattr(batch.trigger_node,
                                                       "user_id", "")
                                                       or batch.trigger_user_id)},
                    )
                    bot_node.metadata["platform_message_id"] = bool(platform_msg_id)
                    host._observe_routed_bot(runtime, bot_node)
                    runtime.last_bot_node = bot_node
                    if not batch.invalidated and bot_node.text == fragment:
                        runtime.record_working_delivery(
                            bot_node, batch.trigger_node, send_result, now=host.time_service.time())
                    runtime.touch(host.time_service.time())
                    host._last_bot_nodes[session_key] = bot_node
                    host._schedule_neural_embed(session_key, bot_node)
                    previous_bot_msg_id = bot_msg_id
        finally:
            batch.fragments.clear()
            runtime.unregister_active_followup_batch(delivery_token, batch)
