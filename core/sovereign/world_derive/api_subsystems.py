"""REST API handlers for the absorbed World subsystems activity feed & command catalog.

Trimmed from Character World v2 `api_subsystems.py`: residents/ecology/keepsakes/
avatars cabin surfaces removed; registration happens on the sovereign host via
`api.WorldWebAPI` (no sdk ExtensionHandle coupling).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .services.commands_tools import WorldCommandService
from .services.subsystems import WorldSubsystemsService


def _merge(params: dict[str, Any] | None, body: dict[str, Any] | None, kwargs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    q = dict(params or kwargs.get("query") or {})
    b = dict(body or {})
    for k, v in kwargs.items():
        if k not in {"query", "request"} and k not in q:
            q[k] = v
    return q, b


class WorldSubsystemsAPIHandlers:
    """Handles the retained world activity feed and command/tool catalog endpoints."""

    def __init__(
        self,
        subsystems: WorldSubsystemsService,
        commands: WorldCommandService,
        *,
        resolve_persona_id: Callable[[dict[str, Any], dict[str, Any]], str],
    ) -> None:
        self.subsystems = subsystems
        self.commands = commands
        self._resolve_pid = resolve_persona_id

    async def get_activity(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge(params, body, kwargs)
        pid = self._resolve_pid(q, b)
        return {
            "ok": True,
            "data": self.subsystems.get_activity(
                pid,
                category=str(q.get("category") or "all"),
                query=str(q.get("q") or ""),
                limit=int(q.get("limit") or 30),
                offset=int(q.get("offset") or 0),
            ),
        }

    async def get_commands(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "data": self.commands.catalog()}