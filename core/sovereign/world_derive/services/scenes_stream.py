"""In-memory SSE WorldEventBus stream (cabin SceneService excluded in Phase 2c absorption)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from typing import Any


class WorldEventBus:
    """In-memory pub/sub with bounded ring buffer for incremental polling (`since_seq`) and SSE delta streaming."""

    def __init__(self, *, max_subscribers: int = 24, max_history: int = 100) -> None:
        self._max = max(1, max_subscribers)
        self._max_history = max(10, max_history)
        self._seq: dict[str, int] = {}
        self._history: dict[str, list[dict[str, Any]]] = {}
        self._subs: dict[str, list[asyncio.Queue[dict[str, Any]]]] = {}

    def latest_seq(self, persona_id: str) -> int:
        return self._seq.get(persona_id, 0)

    def poll_events(self, persona_id: str, *, since_seq: int = 0) -> tuple[int, list[dict[str, Any]]]:
        cur_seq = self._seq.get(persona_id, 0)
        events = [e for e in self._history.get(persona_id, []) if int(e["seq"]) > int(since_seq)]
        return cur_seq, events

    def publish(self, persona_id: str, event_type: str, payload: dict[str, Any]) -> dict[str, Any]:
        seq = self._seq.get(persona_id, 0) + 1
        self._seq[persona_id] = seq
        msg = {"seq": seq, "type": event_type, "persona_id": persona_id, "ts": time.time(), "data": payload}
        hist = self._history.setdefault(persona_id, [])
        hist.append(msg)
        if len(hist) > self._max_history:
            del hist[: len(hist) - self._max_history]
        for q in list(self._subs.get(persona_id, [])):
            if q.full():
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                q.put_nowait(msg)
            except asyncio.QueueFull:
                pass
        return msg

    async def subscribe(self, persona_id: str, *, max_events: int | None = None, heartbeat_seconds: float = 18.0) -> AsyncIterator[str]:
        bucket = self._subs.setdefault(persona_id, [])
        if len(bucket) >= self._max:
            raise RuntimeError("World stream subscriber limit reached")
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=32)
        bucket.append(q)
        sent = 0
        try:
            yield f"event: hello\ndata: {json.dumps({'persona_id': persona_id, 'ts': time.time()})}\n\n"
            while max_events is None or sent < max_events:
                try:
                    msg = await asyncio.wait_for(q.get(), timeout=heartbeat_seconds)
                    sent += 1
                    yield f"event: {msg['type']}\ndata: {json.dumps(msg, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield f": heartbeat {int(time.time())}\n\n"
        finally:
            if q in bucket:
                bucket.remove(q)