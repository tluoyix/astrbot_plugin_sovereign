"""One debit per local attempt or native Language handoff. Host retries are opaque."""

from __future__ import annotations

import time
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field

from . import panel_budget

LIMIT = 4


class BudgetExhausted(RuntimeError):
    is_local_policy_error = True


@dataclass
class TurnBudget:
    """All claims are synchronous on the host event loop. Failed calls stay spent."""

    umo: str
    account: tuple[str, str] | None = field(default=None, init=False, repr=False, compare=False)
    calls: list[str] = field(default_factory=list)
    entered: bool = False
    flush_claimed: bool = field(default=False, init=False, repr=False)
    evidence: object | None = field(default=None, init=False, repr=False, compare=False)
    merged_text: str = field(default="", init=False, repr=False, compare=False)
    jev_started: bool = field(default=False, init=False)
    discussion: object | None = field(default=None, init=False, repr=False, compare=False)
    veto_started: bool = False
    veto_result: tuple[bool, str] | None = None
    preparing: bool = False
    issued: bool = False
    closed: bool = False
    media: object | None = field(default=None, init=False, repr=False, compare=False)
    preparation_current: object | None = field(default=None, init=False, repr=False, compare=False)
    tool_slots: int = field(default=0, init=False, repr=False)
    language_ticket: tuple[str, float] | None = field(default=None, init=False, repr=False)
    _reply_target: dict | None = field(default=None, init=False, repr=False, compare=False)
    panel: panel_budget.Evidence = field(default_factory=panel_budget.Evidence, init=False, repr=False, compare=False)

    @property
    def remaining(self) -> int:
        return 0 if self.closed else LIMIT + self.tool_slots - len(self.calls)

    def check_preparation(self):
        if self.preparation_current is None:
            return
        try:
            current = self.preparation_current()
        except Exception:
            current = False
        if not current:
            self.closed = True
            self.media = None
            raise BudgetExhausted("preparation_revoked")

    def charge(self, stage: str, *, reserve: int = 0, handoff: bool = False) -> None:
        self.check_preparation()
        if self.remaining <= max(0, reserve) or (self.issued and stage != "language"):
            reason = "reserve" if self.remaining else "limit"
            if self.closed:
                reason = "closed"
            elif self.issued and stage != "language":
                reason = "issued"
            self.closed = True
            self.panel.reject(stage, reserve, reason)
            raise BudgetExhausted(stage)
        self.calls.append(stage)
        if stage == "language":
            self.closed = True
        self.panel.debit(stage, reserve, handoff)

    def attempt(self, stage, *, reserve):
        self.charge(stage, reserve=reserve)
        return self.panel.measure()

    def bind(self, stage, call):
        """Count the transport callback, never prompt assembly or token reports."""
        if call is None:
            return None

        async def counted(*args, **kwargs):
            with self.attempt(stage, reserve=2):
                try:
                    return await call(*args, **kwargs)
                except BaseException as exc:
                    if getattr(exc, "is_provider_budget_busy", False) or getattr(exc, "admission_cancelled", False):
                        # A queue refusal must not become a positive veto fallback.
                        self.closed = True
                        self.panel.reject(stage, 2, "provider_busy")
                    raise

        return counted

    def __deepcopy__(self, memo):
        # SDK/media event copies must share the one-shot claim.
        return self

    def begin_jev(self) -> bool:
        # Claim before persona resolution can yield. No retry after failed
        # assembly or cancellation, and no prompt/answer cache across events.
        if (self.jev_started or "jev" in self.calls or self.closed or self.preparing
                or self.issued or self.veto_started):
            return False
        self.jev_started = True
        return True

    def begin_reply(self) -> bool:
        if self.preparing or self.remaining < 2 or (self.veto_started and not self.veto_result):
            return False
        self.preparing = True
        return True

    def matches_language(self, trace, request) -> bool:
        if not self.issued or not self.panel.trace or trace != self.panel.trace:
            return False
        # The legacy claim without a request still requires the finalization timestamp.
        return request is None or (getattr(request, "_sovereign_language", False) is True
                                   and getattr(request, "_sovereign_trace", None) == trace)

    def claim_language(self, trace, request, started) -> None:
        """Only the issued, finalized request may spend the last slot, including across copies."""
        if self.closed:
            raise BudgetExhausted("language")
        if type(started) not in (float, int) or not self.matches_language(trace, request):
            raise ValueError("invalid_language_handoff")
        self.charge("language", handoff=True)
        self.language_ticket = (trace, started)


def event_account(event):
    """Bind both the SDK account and the raw account without retaining the event."""
    msg = getattr(event, "message_obj", None)
    raw = str(getattr(msg, "self_id", "") or "")
    getter = getattr(event, "get_self_id", None)
    try:
        return (raw, str(getter() or "") if callable(getter) else raw)
    except Exception:
        return (raw, "")


def attached(event) -> TurnBudget | None:
    turn = getattr(event, "_sovereign_budget", None)
    if isinstance(turn, TurnBudget) and turn.umo == getattr(event, "unified_msg_origin", None):
        if turn.account is not None and event_account(event) != turn.account:
            turn.closed = True
            turn.media = None
            turn.panel.hidden = True
            return None
        return turn
    return None


def language_blocked(event, request, reason):
    # A foreign request or an incomplete event must never interrupt the host's stop path.
    try:
        turn = attached(event)
        if (turn and not turn.closed and request is not None
                and turn.matches_language(str(event.get_extra("sovereign_trace")), request)):
            turn.closed = True
            turn.media = None
            turn.panel.close("blocked")
            turn._reply_target = None
            turn.panel.language = "blocked"
            turn.panel.language_block = reason
            event.set_extra("sovereign_language_started", None)
    except Exception:
        pass


class TurnRegistry:
    """Keep replay keys and detached observations. Never cache events or prompts."""

    def __init__(self):
        self._seen: OrderedDict[tuple[str, str], float] = OrderedDict()
        self.panel = panel_budget.History(LIMIT)

    def get(self, event, umo: str) -> TurnBudget:
        turn = attached(event)
        if turn is not None and turn.umo == umo:
            if turn.panel.owner is not self.panel.owner:
                turn.panel.hidden = True
            return turn
        if (not umo or getattr(event, "unified_msg_origin", None) != umo
                or hasattr(event, "_sovereign_budget") or getattr(event, "_sovereign_budget_bound", False)):
            return TurnBudget(umo, closed=True)
        turn = TurnBudget(umo)
        turn.account = event_account(event)
        msg = getattr(event, "message_obj", None)
        mid = str(getattr(event, "message_id", "") or getattr(msg, "message_id", "") or "")
        if mid:
            now = time.monotonic()
            while self._seen and next(iter(self._seen.values())) <= now:
                self._seen.popitem(last=False)
            key = (umo, mid)
            if key in self._seen:
                turn.closed = True
            else:
                self._seen[key] = now + 600
                if len(self._seen) > 4096:
                    self._seen.popitem(last=False)
        event._sovereign_budget = turn
        event._sovereign_budget_bound = True
        if not turn.closed:
            try:
                turn.panel.identify(event.get_extra("sovereign_trace"))
            except Exception:
                pass
            self.panel.add(umo, turn.panel, mid)
        return turn

    def standalone(self, umo):
        turn = TurnBudget(umo)
        self.panel.add(umo, turn.panel)
        return turn


# Only inline, pre-gate ranking belongs to this chain. Background enrichment
# and unrelated sessions must never borrow a mutable global "current turn".
_routing: ContextVar[TurnBudget | None] = ContextVar("sovereign_routing", default=None)


@contextmanager
def routing_scope(event, core=None, *, sources=()):
    turn = attached(event)
    # Some admitted turns bypass the early Jev path. Bind before their
    # first inline rank, not after it when the speaking gate has passed.
    registry = getattr(core, "_turns", None)
    if (turn is None and isinstance(registry, TurnRegistry) and core.cfg.get("mode") == "takeover"
            and not core.cfg.get("dry_run") and event is not None):
        turn = registry.get(event, str(getattr(event, "unified_msg_origin", "") or ""))
    if turn is not None:
        try:
            for source in sources or ():
                if getattr(source, "unified_msg_origin", None) == turn.umo:
                    msg = getattr(source, "message_obj", None)
                    mid = str(getattr(source, "message_id", "") or getattr(msg, "message_id", "") or "")
                    turn.panel.source(mid)
        except Exception:
            turn.panel.hidden = True
    token = _routing.set(turn)
    try:
        yield
    finally:
        _routing.reset(token)


def charge_routing(stage: str) -> bool:
    turn = _routing.get()
    if turn is None:
        return False
    turn.charge(stage, reserve=2)
    return True


def routing_attempt(stage):
    """Claim at dispatch as before. A background invocation has no observation context."""
    turn = _routing.get()
    return turn.attempt(stage, reserve=2) if turn is not None else None
