"""Group-scoped notebook: anniversaries, one-shot reminders, slang trials."""

from __future__ import annotations

from astrbot.api import logger
import json
import math
import time
import uuid
from functools import wraps
from threading import RLock
from copy import deepcopy
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from .notebook_lock import notebook_lock
from .persist import atomic_write_json, read_umo_json, safe_umo


_SENSITIVE = ("黄", "赌", "毒", "裸", "色情", "政治", "习近")

# Bound the in-process view: the JSON file is the authority, so an evicted entry
# only costs one re-read. Without a cap the cache grows for every umo the web
# API is ever asked about.
_CACHE_LIMIT = 256
# Upper bound for a single mute, so a bad request can never silence a group
# forever (json parses Infinity, and stamp + inf stays inf through a round trip).
_MAX_MUTE_HOURS = 720.0


def _clears_mute(value: Any) -> bool:
    """True when the caller asked to end a mute rather than start one."""
    try:
        return float(value) <= 0.0
    except (TypeError, ValueError):
        return False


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


# All sections can replace the same JSON. Nested reads reuse the outer lock.
_NOTEBOOK_LOCK = RLock()


def _serialized(fn):
    @wraps(fn)
    def locked(self, umo, *args, **kwargs):
        with _NOTEBOOK_LOCK:
            if self._locked:
                return fn(self, umo, *args, **kwargs)
            with notebook_lock(self.data_dir):
                # A different process may have committed since our last read.
                self._cache.pop(_safe_umo(umo), None)
                self._locked = True
                try:
                    return fn(self, umo, *args, **kwargs)
                finally:
                    self._locked = False
    return locked


class SlangTrial(str):
    """String-compatible legacy return, with a single-use receipt identifier."""
    attempt: str

    def __new__(cls, phrase: str, attempt: str):
        result = super().__new__(cls, phrase)
        result.attempt = attempt
        return result


class GroupMemoryNotebook:
    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.enabled = True
        self.slang_enabled = False
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._locked = False

    def configure(self, *, enabled: bool = True, slang_enabled: bool = False) -> None:
        with _NOTEBOOK_LOCK:
            self.enabled = bool(enabled)
            self.slang_enabled = bool(slang_enabled)

    def _path(self, umo: str) -> Path:
        return self.data_dir / f"notebook_{_safe_umo(umo)}.json"

    def _cache_put(self, key: str, data: Dict[str, Any]) -> None:
        if key not in self._cache and len(self._cache) >= _CACHE_LIMIT:
            for oldest in list(self._cache)[: max(1, _CACHE_LIMIT // 4)]:
                self._cache.pop(oldest, None)
        self._cache[key] = data

    @_serialized
    def _load(self, umo: str) -> Dict[str, Any]:
        key = _safe_umo(umo)
        if key in self._cache:
            return deepcopy(self._cache[key])
        data: Dict[str, Any] = {
            "anniversaries": [],
            "reminders": [],
            "slang_trials": [],
            "mute_until": 0.0,
        }
        data.update(read_umo_json(self.data_dir, "notebook", umo))
        self._cache_put(key, data)
        return deepcopy(data)

    @_serialized
    def _save(self, umo: str, data: Dict[str, Any]) -> None:
        data["umo"] = str(umo or "")
        try:
            atomic_write_json(self._path(umo), data)
        except Exception as exc:  # noqa: BLE001
            # A lost write is user-visible state (anniversaries, reminders,
            # mute), so it must not be silent; DEBUG is below the default level.
            logger.warning("notebook save failed for one session type=%s", type(exc).__name__)
            raise
        # Publish only after persistence succeeds; never retain caller-owned rows.
        key = _safe_umo(umo)
        self._cache_put(key, deepcopy(data))

    def list_all(self, umo: str, *, review_status=False) -> Dict[str, Any]:
        data = self._load(umo)
        result = {
            "anniversaries": list(data.get("anniversaries") or []),
            "reminders": list(data.get("reminders") or []),
            "slang_trials": [{k: v for k, v in row.items() if k != "attempt"}
                             for row in data.get("slang_trials") or []],
            "mute_until": float(data.get("mute_until") or 0),
        }

        if review_status:
            for item in result["slang_trials"]:
                if not item.get("persona_id") and item.get("approved") is True:
                    item["legacy_review"] = ("recorded" if item.get("id") in data.get("slang_reviews", {})
                                             else "pending")
        return result

    @_serialized
    def mute_tonight(self, umo: str, *, hours: float = 10.0, now: Optional[float] = None) -> float:
        stamp = time.time() if now is None else float(now)
        data = self._load(umo)
        # A non-positive duration clears an active mute instead of clamping up
        # to an hour: moving the deadline to now is exactly what every reader
        # treats as "not muted", and the panel needs a way to end a ten-hour
        # silence early.
        until = stamp if _clears_mute(hours) else stamp + _finite_hours(hours) * 3600.0
        data["mute_until"] = until
        self._save(umo, data)
        return until

    # --- D1 anniversaries --------------------------------------------------

    @_serialized
    def add_anniversary(
        self,
        umo: str,
        *,
        title: str,
        month: int,
        day: int,
        note: str = "",
        public: bool = False,
    ) -> Dict[str, Any]:
        if not self.enabled:
            raise RuntimeError("group_memory_disabled")
        title = (title or "").strip()[:40]
        if not title:
            raise ValueError("title required")
        try:
            # A leap year allows recurring February 29 anniversaries.
            if (isinstance(month, bool) or isinstance(day, bool)
                    or not float(month).is_integer() or not float(day).is_integer()):
                raise ValueError("month and day must be integers")
            date(2000, int(month), int(day))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("invalid date") from exc
        item = {
            "id": uuid.uuid4().hex[:12],
            "title": title,
            "public": public is True,
            "month": int(month),
            "day": int(day),
            "note": (note or "").strip()[:80],
            "enabled": True,
        }
        data = self._load(umo)
        rows = list(data.get("anniversaries") or [])
        rows.append(item)
        data["anniversaries"] = rows[-50:]
        self._save(umo, data)
        return item

    @_serialized
    def remove_anniversary(self, umo: str, item_id: str) -> bool:
        data = self._load(umo)
        before = list(data.get("anniversaries") or [])
        after = [r for r in before if r.get("id") != item_id]
        data["anniversaries"] = after
        self._save(umo, data)
        return len(after) != len(before)

    def due_anniversaries(self, umo: str, *, now: Optional[float] = None) -> List[Dict[str, Any]]:
        if not self.enabled:
            return []
        stamp = time.time() if now is None else float(now)
        data = self._load(umo)
        if float(data.get("mute_until") or 0) > stamp:
            return []
        local = time.localtime(stamp)
        return [
            r
            for r in (data.get("anniversaries") or [])
            if r.get("enabled", True) and int(r.get("month") or 0) == local.tm_mon and int(r.get("day") or 0) == local.tm_mday
        ]

    # --- D2 reminders (one nudge then expire) ------------------------------

    @_serialized
    def add_reminder(
        self,
        umo: str,
        *,
        text: str,
        due_at: float,
        created_by: str = "",
        public: bool = False,
    ) -> Dict[str, Any]:
        if not self.enabled:
            raise RuntimeError("group_memory_disabled")
        text = (text or "").strip()[:80]
        if not text:
            raise ValueError("text required")
        item = {
            "id": uuid.uuid4().hex[:12],
            "text": text,
            "due_at": float(due_at),
            "public": public is True,
            "created_by": str(created_by or "")[:64],
            "nudged": False,
            "expired": False,
        }
        data = self._load(umo)
        rows = list(data.get("reminders") or [])
        rows.append(item)
        data["reminders"] = rows[-80:]
        self._save(umo, data)
        return item

    @_serialized
    def remove_reminder(self, umo: str, item_id: str) -> bool:
        data = self._load(umo)
        before = list(data.get("reminders") or [])
        after = [r for r in before if r.get("id") != item_id]
        data["reminders"] = after
        self._save(umo, data)
        return len(after) != len(before)

    @_serialized
    def pop_due_reminders(self, umo: str, *, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """Return due reminders once, then mark nudged/expired (one-shot)."""
        if not self.enabled:
            return []
        stamp = time.time() if now is None else float(now)
        data = self._load(umo)
        if float(data.get("mute_until") or 0) > stamp:
            return []
        due: List[Dict[str, Any]] = []
        changed = False
        rows = list(data.get("reminders") or [])
        for row in rows:
            if not isinstance(row, dict):
                continue
            if row.get("expired") or row.get("nudged") or row.get('delivery_state') in {'sending', 'uncertain', 'delivered'}:
                # Expire old nudged items after they were shown once.
                if row.get("nudged") and not row.get("expired"):
                    row["expired"] = True
                    changed = True
                continue
            raw_due = row.get("due_at")
            if raw_due is None or isinstance(raw_due, bool):
                continue
            try:
                due_at = float(raw_due)
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(due_at):
                continue
            if due_at <= stamp:
                row["nudged"] = True
                row["expired"] = True  # one nudge then expire
                due.append(dict(row))
                changed = True
        if changed:
            data["reminders"] = rows
            self._save(umo, data)
        return due

    def known_sessions(self) -> List[str]:
        """Recover owners after restart, including groups with no live runtime."""
        with _NOTEBOOK_LOCK:
            owners = {str(data.get("umo")) for data in self._cache.values() if data.get("umo")}
        for path in self.data_dir.glob("notebook_*.json"):
            try:
                if path.is_symlink():
                    continue
                data = json.loads(path.read_text(encoding="utf-8-sig"))
                umo = data.get("umo") if isinstance(data, dict) else None
                if isinstance(umo, str) and path == self._path(umo):
                    owners.add(umo)
            except (OSError, UnicodeError, ValueError):
                logger.warning("notebook discovery skipped an unreadable record")
        return sorted(owners)

    def due_reminders(self, umo: str, *, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """Read without consuming: successful platform delivery owns the ack."""
        stamp = time.time() if now is None else float(now)
        data = self._load(umo)
        if not self.enabled or float(data.get("mute_until") or 0) > stamp:
            return []
        due = []
        for row in data.get("reminders") or []:
            if (not isinstance(row, dict) or row.get("nudged") or row.get("expired")
                    or row.get('delivery_state') in {'sending', 'uncertain', 'delivered'}):
                continue
            raw = row.get("due_at")
            try:
                deadline = float(raw)
            except (TypeError, ValueError, OverflowError):
                continue
            if not isinstance(raw, bool) and math.isfinite(deadline) and deadline <= stamp:
                due.append(deepcopy(row))
        return due

    @_serialized
    def begin_reminder_send(self, umo: str, item_id: str, *, now=None) -> bool:
        """Publish an attempt before a platform can accept a one-shot reminder."""
        if not any(row['id'] == item_id for row in self.due_reminders(umo, now=now)):
            return False
        data = self._load(umo)
        for row in data.get('reminders') or []:
            if isinstance(row, dict) and row.get('id') == item_id:
                row.update(delivery_state='sending', attempt_at=time.time() if now is None else now)
                self._save(umo, data)
                return True
        return False

    @_serialized
    def finish_reminder_attempt(self, umo: str, item_id: str, *, rejected=False) -> None:
        data = self._load(umo)
        for row in data.get('reminders') or []:
            if isinstance(row, dict) and row.get('id') == item_id and row.get('delivery_state') == 'sending':
                row['delivery_state'] = 'pending' if rejected else 'uncertain'
                self._save(umo, data)
                return

    @_serialized
    def mark_reminder_sent(self, umo: str, item_id: str, *, now=None) -> None:
        data = self._load(umo)
        for row in data.get("reminders") or []:
            if isinstance(row, dict) and row.get("id") == item_id:
                row.update(nudged=True, expired=True, delivery_state='delivered',
                           sent_at=time.time() if now is None else now)
                self._save(umo, data)
                return

    def reminder_context(self, umo: str, *, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """Bounded notebook facts; reading them never consumes a reminder."""
        stamp = time.time() if now is None else float(now)
        data = self._load(umo)
        if not self.enabled or float(data.get("mute_until") or 0) > stamp:
            return []
        rows = []
        for row in data.get("reminders") or []:
            if not isinstance(row, dict):
                continue
            try:
                deadline = float(row.get("due_at"))
                sent_at = float(row.get("sent_at") or 0)
            except (TypeError, ValueError, OverflowError):
                continue
            sent = bool(row.get("nudged"))
            if (math.isfinite(deadline) and (not row.get("expired") and deadline <= stamp + 86400
                    or sent and 0 <= stamp - sent_at < 86400)):
                rows.append({"text": str(row.get("text") or "")[:80], "due_at": deadline,
                             "status": "delivered" if sent else 'delivery_uncertain'
                             if row.get('delivery_state') in {'sending', 'uncertain'} else "pending"})
        return sorted(rows, key=lambda row: row["due_at"], reverse=True)[:5]

    # --- D3 slang trials ---------------------------------------------------

    async def add_slang_trial_async(self, umo: str, *, phrase: str, approved: bool = False, persona_id: str = "") -> Dict[str, Any]:
        """Apply the same local approval and sensitivity checks as the sync entry."""
        return self.add_slang_trial(umo, phrase=phrase, approved=approved, persona_id=persona_id)

    @_serialized
    def add_slang_trial(
        self,
        umo: str,
        *,
        phrase: str,
        approved: bool = False,
        persona_id: str = "",
    ) -> Dict[str, Any]:
        if not self.slang_enabled:
            raise RuntimeError("slang_trial_disabled")
        phrase = (phrase or "").strip()
        if len(phrase) > 24:
            raise ValueError("phrase too long")
        if not phrase:
            raise ValueError("phrase required")
        if any(s in phrase for s in _SENSITIVE):
            raise ValueError("sensitive_blocked")
        if approved is not True:
            raise ValueError("unapproved_slang")
        item = {
            "id": uuid.uuid4().hex[:12],
            "phrase": phrase,
            "persona_id": persona_id.strip(),
            "uses": 0,
            "cold_retract": False,
            "approved": True,
        }
        data = self._load(umo)
        rows = list(data.get("slang_trials") or [])
        for row in rows:
            if row.get("phrase") == phrase and row.get("persona_id", "") == item["persona_id"]:
                return {k: v for k, v in row.items() if k != "attempt"}
        if len(rows) >= 40:
            raise ValueError("slang_trial_full")
        rows.append(item)
        data["slang_trials"] = rows
        self._save(umo, data)
        return item

    @_serialized
    def confirm_legacy_slang(self, umo: str, item_id: str, *, engine, phrase: str, **review):
        """Record an inert link. The existing learning entry owns the meaning.

        Only a trusted human review caller may invoke this API. No changes to
        trial permission, usage, retractions or learning data, even on replay.
        """
        from .sovereign.learning_derive.core.slang_review import checked_link

        data = self._load(umo)
        self._check_legacy_row(data, item_id, phrase)
        link = checked_link(engine, umo, phrase=phrase, **review)
        links = data.setdefault("slang_reviews", {})
        if item_id in links:
            if links[item_id] != link:
                raise ValueError("conflicting legacy review")
        else:
            links[item_id] = link
            self._save(umo, data)
        return dict(link)

    @_serialized
    def legacy_meaning(self, umo, item_id, *, engine, persona, persona_id):
        from .sovereign.learning_derive.core.slang_review import preview_meaning

        data = self._load(umo)
        if item_id in data.get("slang_reviews", {}):
            raise ValueError("already recorded")
        phrase = self._check_legacy_row(data, item_id)
        return preview_meaning(engine, umo, phrase, persona, persona_id)

    @staticmethod
    def _check_legacy_row(data, item_id, phrase=None):
        matches = [r for r in data["slang_trials"] if r.get("id") == item_id]
        if not item_id or len(matches) != 1:
            raise ValueError("ambiguous legacy record")
        row = matches[0]
        if phrase is None:
            phrase = row.get("phrase")
        if (row.get("persona_id", "") != "" or row.get("approved") is not True or row.get("attempt")
                or not isinstance(phrase, str) or phrase != row.get("phrase") or len(phrase) > 24
                or any(s in phrase for s in _SENSITIVE) or any(c in phrase for c in "\r\n[]{}<>")):
            raise ValueError("ineligible legacy record")
        return phrase

    @_serialized
    def remove_slang(self, umo: str, item_id: str) -> bool:
        data = self._load(umo)
        before = list(data.get("slang_trials") or [])
        after = [r for r in before if r.get("id") != item_id]
        data["slang_trials"] = after
        data.get("slang_reviews", {}).pop(item_id, None)
        self._save(umo, data)
        return len(after) != len(before)

    @_serialized
    def try_use_slang(self, umo: str, *, persona_id: str = "", now: Optional[float] = None) -> Optional[SlangTrial]:
        """Reserve once. Settle with finish_slang_trial only after a definite receipt.

        An unknown outcome stays in flight across restart. Never silently retry.
        Group records without a persona are only candidates for manual review.
        """
        if not self.enabled or not self.slang_enabled:
            return None
        stamp = time.time() if now is None else float(now)
        persona_id = persona_id.strip()
        if ":" in umo:
            parts = umo.rsplit(":", 2)
            if (len(parts) != 3 or parts[1] != "GroupMessage" or not all(parts)
                    or persona_id in {"", "__none__", "[%None]"}):
                return None
        data = self._load(umo)
        until = float(data.get("mute_until") or 0)
        if not math.isfinite(stamp) or not math.isfinite(until) or until > stamp:
            return None
        rows = [r for r in data.get("slang_trials", []) if r.get("persona_id", "") == persona_id]
        blocked = {r.get("phrase") for r in rows
                   if r.get("cold_retract") or r.get("uses") != 0 or r.get("attempt")}
        for row in rows:
            phrase = row.get("phrase")
            if (row.get("approved") is not True or not isinstance(phrase, str)
                    or not phrase.strip() or phrase in blocked or len(phrase) > 24
                    or any(s in phrase for s in _SENSITIVE)):
                continue
            attempt = uuid.uuid4().hex
            row["attempt"] = attempt
            self._save(umo, data)
            return SlangTrial(phrase, attempt)
        return None

    @_serialized
    def trial_current(self, umo: str, trial: SlangTrial, persona_id: str) -> bool:
        if not self.enabled or not self.slang_enabled or not persona_id or not trial:
            return False
        data = self._load(umo)
        if not float(data.get("mute_until") or 0) <= time.time():
            return False
        return any(row.get("attempt") == trial.attempt and row.get("phrase") == trial
                   and row.get("persona_id") == persona_id and row.get("approved") is True
                   and not row.get("cold_retract") and row.get("uses") == 0
                   for row in data.get("slang_trials", ()))

    @_serialized
    def finish_slang_trial(self, umo: str, attempt: str, *, delivered: bool, persona_id: str = "") -> bool:
        """Accept one exact receipt, including a late success after cold retraction."""
        if type(delivered) is not bool or not attempt:
            return False
        data = self._load(umo)
        for row in data.get("slang_trials", []):
            if row.get("attempt") != attempt or row.get("persona_id", "") != persona_id.strip():
                continue
            del row["attempt"]
            if delivered:
                row["uses"] = 1
            self._save(umo, data)
            return True
        return False

    @_serialized
    def retract_cold_slang(self, umo: str, phrase: str, *, persona_id: str = "") -> None:
        data = self._load(umo)
        for row in data.get("slang_trials") or []:
            if row.get("phrase") == phrase and row.get("persona_id", "") == persona_id.strip():
                row["cold_retract"] = True
        self._save(umo, data)
