"""Fail-open Event Bus and Pipeline Middleware for Sovereign SDK v2."""

from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, TypeVar

logger = logging.getLogger("sovereign.sdk.bus")
EVENT_NAMES = ("on_turn_ingested", "after_reply_sent", "on_idle_tick", "on_persona_changed")
MIDDLEWARE_NAMES = ("before_reply_context", "after_reply_draft")
T = TypeVar("T")


@dataclass(slots=True)
class _Hook:
    plugin_id: str
    handler: Callable[..., Any]
    priority: int
    seq: int


async def _call(handler: Callable[..., Any], arg: Any, timeout: float) -> Any:
    res = handler(arg)
    return await asyncio.wait_for(res, timeout=timeout) if inspect.isawaitable(res) else res


class EventBus:
    """Ordered, fail-open lifecycle event bus and reply pipeline middleware."""

    def __init__(self, default_timeout: float = 5.0) -> None:
        self._timeout = default_timeout
        self._seq = 0
        self._events: dict[str, list[_Hook]] = {k: [] for k in EVENT_NAMES}
        self._mw: dict[str, list[_Hook]] = {k: [] for k in MIDDLEWARE_NAMES}

    def _add(self, buckets: dict[str, list[_Hook]], name: str, plugin_id: str, handler: Callable[..., Any], priority: int) -> Callable[[], None]:
        if name not in buckets:
            raise ValueError(f"Unknown hook '{name}'. Expected one of {tuple(buckets)}.")
        self._seq += 1
        hook = _Hook(plugin_id, handler, priority, self._seq)
        bucket = buckets[name]
        bucket.append(hook)
        bucket.sort(key=lambda h: (h.priority, h.seq))
        return lambda: bucket.remove(hook) if hook in bucket else None

    def subscribe(self, event_name: str, plugin_id: str, handler: Callable[..., Any], *, priority: int = 100) -> Callable[[], None]:
        return self._add(self._events, event_name, plugin_id, handler, priority)

    def use(self, stage: str, plugin_id: str, handler: Callable[..., Any], *, priority: int = 100) -> Callable[[], None]:
        return self._add(self._mw, stage, plugin_id, handler, priority)

    async def emit(self, event_name: str, payload: Any, *, timeout: float | None = None) -> list[tuple[str, str]]:
        if event_name not in self._events:
            raise ValueError(f"Unknown event '{event_name}'.")
        limit = self._timeout if timeout is None else timeout
        errors: list[tuple[str, str]] = []
        for hook in list(self._events[event_name]):
            try:
                await _call(hook.handler, payload, limit)
            except Exception as exc:
                msg = f"{type(exc).__name__}: {exc}"
                logger.warning("Event '%s' from '%s' failed: %s", event_name, hook.plugin_id, msg)
                errors.append((hook.plugin_id, msg))
        return errors

    async def run_middleware(self, stage: str, value: T, *, timeout: float | None = None) -> T:
        if stage not in self._mw:
            raise ValueError(f"Unknown middleware stage '{stage}'.")
        limit = self._timeout if timeout is None else timeout
        current: Any = value
        for hook in list(self._mw[stage]):
            try:
                if (updated := await _call(hook.handler, current, limit)) is not None:
                    current = updated
            except Exception as exc:
                logger.warning("Middleware '%s' from '%s' failed: %s", stage, hook.plugin_id, exc)
        return current

    def remove_plugin(self, plugin_id: str) -> None:
        for bucket in (*self._events.values(), *self._mw.values()):
            bucket[:] = [h for h in bucket if h.plugin_id != plugin_id]
