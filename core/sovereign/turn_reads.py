"""Short-lived reads shared by one admitted turn. Never attached to model requests."""

from __future__ import annotations

import asyncio


class TurnReads:
    """Only the caller's stack owns this cache. A write or reset invalidates it."""

    def __init__(self):
        self._ledger = self._last = self._scope = None
        self._recent = self._hit = None
        self._revision = ()

    def _sync(self, ledger, umo):
        # Appends, recalls and resets change the tail identity. Compare objects, not
        # length/timestamp: a full deque can rotate twice in one clock tick.
        last = ledger.tail(umo)
        revision = tuple(id(row) for row in ledger.lines(umo))
        if (ledger is not self._ledger or umo != self._scope or last is not self._last
                or self._revision != revision):
            self._revision = revision
            self._ledger, self._scope, self._last = ledger, umo, last
            self._recent = self._hit = None

    def before_event(self, ledger, umo, event):
        """Anchor the history window to the real trigger even if another speaker arrived."""
        if event is None:
            return self.recent(ledger, umo, drop_last=0)
        mid = str(getattr(getattr(event, "message_obj", None), "message_id", "") or
                  getattr(event, "message_id", "") or "").strip()
        if not mid:
            return self.recent(ledger, umo, drop_last=1)
        rows = ledger.lines(umo)
        # An absent identified trigger cannot safely borrow another message as its anchor.
        for offset, row in enumerate(reversed(rows), 1):
            if row.message_id == mid and not row.is_self:
                return self.recent(ledger, umo, drop_last=offset)
        return []

    def recent(self, ledger, umo, *, drop_last):
        self._sync(ledger, umo)
        if self._recent is None or self._recent[0] != drop_last:
            self._recent = drop_last, tuple(ledger.recent(umo, 12, drop_last=drop_last))
        return list(self._recent[1])

    async def recall(self, ledger, umo, toolbox, keyword):
        """Veto and Planner use different keywords. Reuse only an exact hit."""
        self._sync(ledger, umo)
        if self._hit and self._hit[0] is toolbox and self._hit[1] == keyword:
            return self._hit[2]
        before = self._revision
        try:
            hit = await asyncio.wait_for(toolbox.call("recall", umo=umo, keyword=keyword), timeout=2.0)
        except Exception:
            return ""
        if not getattr(hit, "ok", False) or not getattr(hit, "text", ""):
            return ""
        self._sync(ledger, umo)
        if before != self._revision:
            return ""
        hint = f"翻到之前提过：{hit.text}"
        self._hit = toolbox, keyword, hint
        return hint
