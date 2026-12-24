"""Short mood/topic tags per (umo, peer) with decay. No long raw text, no cross-group."""

from __future__ import annotations

from astrbot.api import logger
import asyncio
import math
import re
import time
from copy import deepcopy
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .persist import atomic_write_json, read_umo_json, safe_umo


_BLOCKED_TAGS = {"conflict", "romance", "恋爱", "冲突", "吵架", "暧昧"}
_TAG_RE = re.compile(r"^[\w\u4e00-\u9fff\-·]{1,24}$")

# The JSON file is the authority, so eviction only costs one re-read.
_CACHE_LIMIT = 256
# Same bound as the notebook: a mute must not be able to become permanent.
_MAX_MUTE_HOURS = 720.0


def _finite_hours(value: Any, default: float = 10.0) -> float:
    try:
        hours = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(hours):
        logger.warning("non-finite mute duration rejected; using %.1fh", default)
        return default
    return min(_MAX_MUTE_HOURS, max(1.0, hours))


def _safe_umo(umo: str) -> str:
    return safe_umo(umo)


class MoodMemoryStore:
    """Local, group-scoped mood tags with explicit forget and mute controls."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.enabled = False
        self._cache: Dict[str, Dict[str, Any]] = {}
        # A group has at most one current disk read, even with several speakers.
        self._loading: Dict[str, object] = {}

    def configure(self, *, enabled: bool) -> None:
        self.enabled = bool(enabled)

    def _path(self, umo: str) -> Path:
        return self.data_dir / f"mood_{_safe_umo(umo)}.json"

    def _cache_put(self, key: str, data: Dict[str, Any]) -> None:
        if key not in self._cache and len(self._cache) >= _CACHE_LIMIT:
            for oldest in list(self._cache)[: max(1, _CACHE_LIMIT // 4)]:
                self._cache.pop(oldest, None)
        self._cache[key] = data

    @staticmethod
    def _snapshot(data: Dict[str, Any]) -> Dict[str, Any]:
        # Normalize partial snapshots identically before first use and after restart.
        return {"peers": {}, "forgotten": {}, "mute_until": 0.0, **data}

    def _load(self, umo: str) -> Dict[str, Any]:
        key = _safe_umo(umo)
        if key in self._cache:
            return deepcopy(self._cache[key])
        data = self._snapshot(read_umo_json(self.data_dir, "mood", umo))
        self._cache_put(key, data)
        return deepcopy(data)

    def _save(self, umo: str, data: Dict[str, Any]) -> None:
        data = self._snapshot(deepcopy(data))
        data["umo"] = str(umo or "")
        key = _safe_umo(umo)
        path = self._path(umo)
        try:
            # Keep storage small: cap peers.
            peers = data.get("peers") if isinstance(data.get("peers"), dict) else {}
            if len(peers) > 200:
                # Drop oldest by last_seen.
                ordered = sorted(
                    peers.items(),
                    key=lambda kv: float((kv[1] or {}).get("last_seen") or 0.0),
                )
                data["peers"] = dict(ordered[-200:])
            atomic_write_json(path, data)
        except Exception as exc:  # noqa: BLE001
            logger.warning("mood save failed for one session type=%s", type(exc).__name__)
            raise
        self._loading.pop(key, None)
        self._cache_put(key, data)

    def mute_tonight(self, umo: str, *, hours: float = 10.0, now: Optional[float] = None) -> float:
        stamp = time.time() if now is None else float(now)
        data = self._load(umo)
        clear = False
        try:
            clear = float(hours) <= 0.0
        except (TypeError, ValueError):
            clear = False
        until = stamp if clear else stamp + _finite_hours(hours) * 3600.0
        data["mute_until"] = until
        self._save(umo, data)
        return until

    def forget(self, umo: str, peer_id: str = "", *, tag: str = "") -> bool:
        data = self._load(umo)
        peers = data.setdefault("peers", {})
        forgotten = data.setdefault("forgotten", {})
        if peer_id and tag:
            key = f"{peer_id}::{tag}"
            forgotten[key] = time.time()
            peer = peers.get(peer_id) or {}
            tags = [t for t in peer.get("tags", []) if t.get("tag") != tag]
            peer["tags"] = tags
            peers[peer_id] = peer
            self._save(umo, data)
            return True
        if peer_id:
            peers.pop(peer_id, None)
            # Mark all tags for peer forgotten.
            forgotten[f"{peer_id}::*"] = time.time()
            self._save(umo, data)
            return True
        data["peers"] = {}
        data["forgotten"] = {"*": time.time()}
        self._save(umo, data)
        return True

    # Only explicit local writes can seed the store.
    def remember(
        self,
        umo: str,
        peer_id: str,
        tags: Sequence[str],
        *,
        now: Optional[float] = None,
        half_life_hours: float = 72.0,
    ) -> None:
        if not self.enabled or not peer_id:
            return
        stamp = time.time() if now is None else float(now)
        data = self._load(umo)
        if float(data.get("mute_until") or 0) > stamp:
            return
        forgotten = data.get("forgotten") or {}
        if forgotten.get(f"{peer_id}::*") or forgotten.get("*"):
            return
        peer = data.setdefault("peers", {}).setdefault(peer_id, {"tags": [], "last_seen": stamp})
        existing = {t["tag"]: t for t in peer.get("tags", []) if isinstance(t, dict) and "tag" in t}
        for raw in tags:
            tag = self._normalize_tag(raw)
            if not tag or tag in _BLOCKED_TAGS:
                continue
            if forgotten.get(f"{peer_id}::{tag}"):
                continue
            existing[tag] = {
                "tag": tag,
                "weight": 1.0,
                "updated_at": stamp,
                "half_life_hours": half_life_hours,
            }
        peer["tags"] = list(existing.values())[-12:]
        peer["last_seen"] = stamp
        self._save(umo, data)

    def recall(
        self,
        umo: str,
        peer_id: str,
        *,
        now: Optional[float] = None,
        limit: int = 3,
    ) -> List[Dict[str, Any]]:
        """Read local data on a miss. Request hooks must use cached_recall."""
        if not self.enabled:
            return []
        key = _safe_umo(umo)
        data = self._cache.get(key)
        if data is None:
            data = self._load(umo)
        return self._local_tags(data, peer_id, now, limit)

    def cached_recall(self, umo: str, peer_id: str, *, limit: int = 3) -> List[Dict[str, Any]]:
        """Read the committed group snapshot without touching disk."""
        data = self._cache.get(_safe_umo(umo)) if self.enabled else None
        return self._local_tags(data, peer_id, None, limit) if data is not None else []

    def recall_is_fresh(self, umo: str, peer_id: str) -> bool:
        return self.enabled and _safe_umo(umo) in self._cache

    async def refresh_async(self, umo: str, peer_id: str, *, limit: int = 3) -> List[Dict[str, Any]]:
        """Load one group off-loop. A concurrent forget, mute or edit always wins."""
        if not self.enabled:
            return []
        key = _safe_umo(umo)
        if key not in self._cache and key not in self._loading:
            token = self._loading[key] = object()
            try:
                data = await asyncio.to_thread(read_umo_json, self.data_dir, "mood", umo)
                if self.enabled and self._loading.get(key) is token and key not in self._cache:
                    self._cache_put(key, self._snapshot(data))
            finally:
                if self._loading.get(key) is token:
                    self._loading.pop(key)
        return self.cached_recall(umo, peer_id, limit=limit)

    def _local_tags(
        self, data: Dict[str, Any], peer_id: str, now: Optional[float], limit: int,
    ) -> List[Dict[str, Any]]:
        stamp = time.time() if now is None else float(now)
        if float(data.get("mute_until") or 0) > stamp:
            return []
        forgotten = data.get("forgotten") or {}
        if forgotten.get(f"{peer_id}::*") or forgotten.get("*"):
            return []

        peer = (data.get("peers") or {}).get(peer_id) or {}
        rows: List[Dict[str, Any]] = []
        for item in peer.get("tags") or []:
            if not isinstance(item, dict):
                continue
            tag = self._normalize_tag(str(item.get("tag") or ""))
            if not tag or tag in _BLOCKED_TAGS:
                continue
            if forgotten.get(f"{peer_id}::{tag}"):
                continue
            try:
                updated = float(item.get("updated_at", stamp))
                half = float(item.get("half_life_hours", 72.0))
                initial = float(item.get("weight", 1.0))
            except (TypeError, ValueError, OverflowError):
                continue
            if not all(math.isfinite(value) for value in (updated, half, initial)) or initial <= 0:
                continue
            age_h = max(0.0, (stamp - updated) / 3600.0)
            weight = min(1.0, initial) * (0.5 ** (age_h / max(1.0, half)))
            if weight < 0.15:
                continue
            rows.append({"tag": tag, "weight": round(weight, 3), "source": "local"})
        rows.sort(key=lambda r: r["weight"], reverse=True)
        return rows[: max(0, int(limit))]

    @staticmethod
    def _normalize_tag(raw: str) -> str:
        tag = (raw or "").strip().replace("\n", " ")
        if len(tag) > 24:
            tag = tag[:24]
        if not tag or not _TAG_RE.match(tag):
            # Soft cleanup: keep CJK/alnum only.
            tag = re.sub(r"[^\w\u4e00-\u9fff\-·]", "", tag)[:24]
        if tag.lower() in _BLOCKED_TAGS or tag in _BLOCKED_TAGS:
            return ""
        return tag
