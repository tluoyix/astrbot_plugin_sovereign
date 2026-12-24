"""Swappable strategy slots with explicit opt-in and circuit-breaker fallback."""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from typing import Any

from .types import BUILTIN_PROVIDER_ID, OFFICIAL_SLOTS, SlotCandidate, SlotHealth, SlotSpec

logger = logging.getLogger("sovereign.sdk.slots")


async def _call(handler: Any, args: tuple[Any, ...], kwargs: dict[str, Any], timeout: float) -> Any:
    res = handler(*args, **kwargs)
    return await asyncio.wait_for(res, timeout=timeout) if inspect.isawaitable(res) else res


class SlotRegistry:
    """Manage only the slots declared by the embedded SDK."""

    def __init__(self, *, max_failures: int = 3, cooldown_seconds: float = 60.0, default_timeout: float = 10.0) -> None:
        self._max_failures = max(1, max_failures)
        self._cooldown = max(0.0, cooldown_seconds)
        self._timeout = default_timeout
        self._specs: dict[str, SlotSpec] = dict(OFFICIAL_SLOTS)
        self._cands: dict[str, dict[str, SlotCandidate]] = {s: {} for s in self._specs}
        self._health: dict[tuple[str, str], SlotHealth] = {}
        self._single: dict[str, str] = {s: BUILTIN_PROVIDER_ID for s, sp in self._specs.items() if sp.mode == "single"}
        self._multi: dict[str, list[str]] = {s: [] for s, sp in self._specs.items() if sp.mode == "multi"}

    def _spec(self, slot_id: str) -> SlotSpec:
        if slot_id not in self._specs:
            raise KeyError(f"Unknown slot '{slot_id}'.")
        return self._specs[slot_id]

    def register(
        self,
        slot_id: str,
        provider_id: str,
        plugin_id: str,
        handler: Any,
        *,
        label: str = "",
        description: str = "",
        priority: int = 100,
        is_builtin: bool | None = None,
    ) -> SlotCandidate:
        spec = self._spec(slot_id)
        if (existing := self._cands[slot_id].get(provider_id)) is not None and existing.plugin_id != plugin_id:
            raise ValueError(f"Provider '{provider_id}' for slot '{slot_id}' is already owned by '{existing.plugin_id}'.")
        builtin_prefix = provider_id == BUILTIN_PROVIDER_ID or provider_id.startswith(f"{BUILTIN_PROVIDER_ID}:")
        builtin = builtin_prefix if is_builtin is None else bool(is_builtin)
        if (builtin_prefix or builtin) and spec.owner and plugin_id != spec.owner:
            raise ValueError(f"Only slot owner '{spec.owner}' may register builtin providers for '{slot_id}'.")
        default_label = "内置默认" if provider_id == BUILTIN_PROVIDER_ID else provider_id
        cand = SlotCandidate(slot_id, provider_id, plugin_id, handler, label or default_label, description, priority, builtin)
        self._cands[slot_id][provider_id] = cand
        self._health.setdefault((slot_id, provider_id), SlotHealth())
        if spec.mode == "multi" and builtin and provider_id not in self._multi[slot_id]:
            self._multi[slot_id].append(provider_id)
        return cand

    def set_active(self, slot_id: str, active: str | list[str]) -> dict[str, Any]:
        spec, cands = self._spec(slot_id), self._cands[slot_id]
        if spec.mode == "single":
            if not isinstance(active, str):
                raise ValueError(f"Single slot '{slot_id}' requires a provider_id string.")
            if active != BUILTIN_PROVIDER_ID and active not in cands:
                raise KeyError(f"Provider '{active}' not registered for slot '{slot_id}'.")
            self._single[slot_id] = active
            self._health[(slot_id, active)] = SlotHealth()
        else:
            if not isinstance(active, list) or not all(isinstance(p, str) for p in active):
                raise ValueError(f"Multi slot '{slot_id}' requires a list of provider_ids.")
            chosen: list[str] = []
            for pid in active:
                if pid not in cands:
                    raise KeyError(f"Provider '{pid}' not registered for slot '{slot_id}'.")
                if pid not in chosen:
                    chosen.append(pid)
                    self._health[(slot_id, pid)] = SlotHealth()
            self._multi[slot_id] = chosen
        return self.slot_snapshot(slot_id)

    def get_active(self, slot_id: str) -> str | list[str]:
        return self._single[slot_id] if self._spec(slot_id).mode == "single" else list(self._multi[slot_id])

    def is_circuit_open(self, slot_id: str, provider_id: str) -> bool:
        h = self._health.get((slot_id, provider_id))
        return bool(h and h.circuit_open_until > time.time())

    def record_success(self, slot_id: str, provider_id: str) -> None:
        self._health[(slot_id, provider_id)] = SlotHealth()

    def record_failure(self, slot_id: str, provider_id: str, error: BaseException | str) -> SlotHealth:
        h = self._health.setdefault((slot_id, provider_id), SlotHealth())
        now = time.time()
        h.error_count += 1
        h.last_error = f"{type(error).__name__}: {error}" if isinstance(error, BaseException) else str(error)
        h.last_error_at = now
        if h.error_count >= self._max_failures:
            h.circuit_open_until = now + self._cooldown
        return h

    def get_active_candidates(self, slot_id: str) -> list[SlotCandidate]:
        spec, cands = self._spec(slot_id), self._cands[slot_id]
        if spec.mode == "single":
            pid = self._single[slot_id]
            if pid != BUILTIN_PROVIDER_ID and pid in cands and not self.is_circuit_open(slot_id, pid):
                return [cands[pid]]
            return [cands[BUILTIN_PROVIDER_ID]] if BUILTIN_PROVIDER_ID in cands else []
        return [cands[p] for p in self._multi[slot_id] if p in cands and not self.is_circuit_open(slot_id, p)]

    async def invoke(self, slot_id: str, *args: Any, timeout: float | None = None, **kwargs: Any) -> Any:
        if self._spec(slot_id).mode != "single":
            raise ValueError(f"Slot '{slot_id}' is multi-select; use invoke_all().")
        limit, cands, pid = (self._timeout if timeout is None else timeout), self._cands[slot_id], self._single[slot_id]
        if pid != BUILTIN_PROVIDER_ID and pid in cands and not self.is_circuit_open(slot_id, pid):
            try:
                res = await _call(cands[pid].handler, args, kwargs, limit)
                self.record_success(slot_id, pid)
                return res
            except Exception as exc:
                self.record_failure(slot_id, pid, exc)
                logger.warning("Slot '%s' provider '%s' failed (%s); falling back to builtin.", slot_id, pid, exc)
        if (builtin := cands.get(BUILTIN_PROVIDER_ID)) is None:
            raise LookupError(f"No '{BUILTIN_PROVIDER_ID}' provider registered for slot '{slot_id}'.")
        return await _call(builtin.handler, args, kwargs, limit)

    async def invoke_all(self, slot_id: str, *args: Any, timeout: float | None = None, **kwargs: Any) -> dict[str, Any]:
        if self._spec(slot_id).mode != "multi":
            raise ValueError(f"Slot '{slot_id}' is single-select; use invoke().")
        limit, out = (self._timeout if timeout is None else timeout), {}
        for cand in self.get_active_candidates(slot_id):
            try:
                out[cand.provider_id] = await _call(cand.handler, args, kwargs, limit)
                self.record_success(slot_id, cand.provider_id)
            except Exception as exc:
                self.record_failure(slot_id, cand.provider_id, exc)
                logger.warning("Multi-slot '%s' provider '%s' failed: %s", slot_id, cand.provider_id, exc)
        return out

    def remove_plugin(self, plugin_id: str) -> None:
        for sid, spec in self._specs.items():
            gone = [p for p, c in self._cands[sid].items() if c.plugin_id == plugin_id]
            for pid in gone:
                self._cands[sid].pop(pid, None)
                self._health.pop((sid, pid), None)
            if spec.mode == "single" and self._single[sid] in gone:
                self._single[sid] = BUILTIN_PROVIDER_ID
            elif spec.mode == "multi":
                self._multi[sid] = [p for p in self._multi[sid] if p not in gone]

    def slot_snapshot(self, slot_id: str) -> dict[str, Any]:
        spec, now = self._spec(slot_id), time.time()
        cands = sorted(self._cands[slot_id].values(), key=lambda c: (not c.is_builtin, c.priority, c.provider_id))
        return {
            "slot_id": spec.slot_id, "title": spec.title, "description": spec.description,
            "owner": spec.owner, "mode": spec.mode, "active": self.get_active(slot_id),
            "candidates": [
                {
                    "provider_id": c.provider_id, "plugin_id": c.plugin_id, "label": c.label,
                    "description": c.description, "is_builtin": c.is_builtin,
                    "healthy": (h := self._health.get((slot_id, c.provider_id), SlotHealth())).circuit_open_until <= now and h.error_count == 0,
                    "circuit_open": h.circuit_open_until > now, "error_count": h.error_count, "last_error": h.last_error,
                }
                for c in cands
            ],
        }

    def snapshot(self) -> dict[str, Any]:
        return {"slots": [self.slot_snapshot(sid) for sid in self._specs]}

    def slots_for_plugin(self, plugin_id: str) -> list[str]:
        return [f"{s}:{p}" for s, m in self._cands.items() for p, c in m.items() if c.plugin_id == plugin_id]
