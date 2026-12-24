"""Bounded local dispatch diagnostics. Never serialize request text or tool arguments."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from uuid import uuid4

from .zones import LANGUAGE_TASK

_TOKEN = "sovereign_snapshot_token"
_ALLOWED = {"prepared": ("cancelled", "dispatched"), "dispatched": ("delivered",)}
_MAX_KEEP = 200


def _summary(text):
    text = str(text or "")
    return {"chars": len(text), "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def _language(system, prompt):
    return {"system": _summary(system), "prompt": _summary(prompt)}


def _path(root, trace):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", trace or "") or trace == "-":
        return None
    return root / "prompt_snapshots" / (trace + ".json")


def _write(path, row):
    if path.parent.is_symlink() or path.is_symlink():
        raise ValueError("unsafe snapshot path")
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix("." + uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(row, ensure_ascii=False), encoding="utf8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _files(directory):
    if directory.is_symlink():
        return []
    return sorted((p for p in directory.glob("*.json") if not p.is_symlink() and p.is_file()),
                  key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)


def _limit(cfg):
    return max(1, min(_MAX_KEEP, int(cfg.get("prompt_snapshot_keep") or 20)))


def _prune(directory, keep, newest=()):
    files = _files(directory)
    # Coarse filesystem timestamps can tie for the entire batch.
    if newest:
        available = set(files)
        priority = dict.fromkeys(path for path in reversed(newest) if path in available)
        files = [*priority, *(path for path in files if path not in priority)]
    for old in files[keep:]:
        old.unlink(missing_ok=True)


def _digest(value):
    chars, digest = value["chars"], value["sha256"]
    if type(chars) is not int or chars < 0 or not re.fullmatch("[0-9a-f]{64}", digest):
        raise ValueError("invalid snapshot summary")
    return {"chars": chars, "sha256": digest}


def _load(path):
    """Validate v2 fields before displaying or rewriting a recovered snapshot."""
    if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf8"))
    if (data["version"] != 2 or data["trace"] != path.stem
            or not isinstance(data["umo"], str) or not isinstance(data["token"], str)
            or data["status"] not in ("prepared", "cancelled", "dispatched", "delivered")
            or type(data["persona_chars"]) is not int
            or not re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", data["ts"])):
        return None
    row = {key: data[key] for key in ("version", "trace", "umo", "token", "status", "ts", "persona_chars")}
    for field in ("logic", "scene", "idea"):
        row[field] = _digest(data[field])
    row["prepared"] = {key: _digest(data["prepared"][key]) for key in ("system", "prompt")}
    if row["status"] in ("dispatched", "delivered"):
        row["dispatched"] = {key: _digest(data["dispatched"][key]) for key in ("system", "prompt")}
        row["changed"] = row["prepared"] != row["dispatched"]
    return row


def _public(row):
    return {k: v for k, v in row.items() if k not in ("version", "token")}


def _advance(row, change):
    """Copy on write. A concurrent write must always see one complete state."""
    trace, umo, token, status, language = change
    if (not row or row["trace"] != trace or row["umo"] != umo or row["token"] != token
            or status not in _ALLOWED.get(row["status"], ())):
        return row
    updated = dict(row, status=status)
    if status == "dispatched":
        updated.update(dispatched=language, changed=row["prepared"] != language)
    return updated


def prepare(root, cfg, event, umo, trace, zones, persona, *, writer=None):
    try:
        path = _path(root, trace)
        if path is None or not isinstance(umo, str):
            return
        if event is not None and getattr(event, "unified_msg_origin", umo) != umo:
            return
        token = uuid4().hex
        if event is not None:
            event.set_extra(_TOKEN, token)
        row = dict(version=2, trace=trace, umo=umo, token=token, status="prepared",
                   ts=time.strftime("%Y-%m-%d %H:%M:%S"), persona_chars=len((persona or "").strip()),
                   logic=_summary(zones.system_prompt), scene=_summary(getattr(zones, "scene", "")),
                   idea=_summary(getattr(zones, "idea", "")), prepared=_language(LANGUAGE_TASK, zones.prompt))
        if writer is not None:
            writer.submit(path, _limit(cfg), row=row)
        else:
            # Standalone synchronous diagnostic scripts have no runtime to flush.
            _write(path, row)
            _prune(path.parent, _limit(cfg), [path])
    except Exception:
        # Diagnostics must not abort generation or log untrusted exception payloads.
        return


def advance(root, event, trace, status, request=None, *, writer=None, cfg=None):
    try:
        path = _path(root, trace)
        token = event.get_extra(_TOKEN)
        umo = event.unified_msg_origin
        if (path is None or not isinstance(umo, str) or not isinstance(token, str) or not token
                or status not in ("dispatched", "cancelled", "delivered")):
            return
        language = _language(request.system_prompt, request.prompt) if status == "dispatched" else None
        change = (trace, umo, token, status, language)
        if writer is not None:
            writer.submit(path, _limit(cfg or {}), change=change)
        else:
            previous = _load(path)
            row = _advance(previous, change)
            if row is not previous:
                _write(path, row)
    except Exception:
        return


def read(root, cfg):
    """Synchronous diagnostic reader. The web endpoint calls it on a worker."""
    out = {}
    try:
        files = _files(root / "prompt_snapshots")[:_limit(cfg)]
    except (OSError, ValueError, TypeError, OverflowError):
        return {}
    for path in files:
        try:
            row = _load(path)
            if row:
                out[path.stem] = _public(row)
        except (OSError, ValueError, KeyError, AttributeError, TypeError, RecursionError):
            continue
    return out


class SnapshotWriter:
    """One serial writer per runtime. The lock never covers any filesystem work.

    Each path holds its latest immutable row. Only a cold receipt (after restart
    or eviction) needs to replay transitions against a file on the worker.
    """

    def __init__(self, root, *, capacity=_MAX_KEEP):
        self.directory = root / "prompt_snapshots"
        self._capacity = max(1, min(capacity, _MAX_KEEP))
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._pending = OrderedDict()
        self._recent = OrderedDict()
        self._keep = 20
        self._prune_requested = False
        self._closed = False
        self._pool = None
        self._future = None
        self.dropped = self.failed = self.written = self.coalesced = 0

    def _schedule(self):
        if self._future is not None:
            return
        try:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="prompt-audit")
            self._wake.clear()
            self._future = self._pool.submit(self._drain)
        except RuntimeError:
            self.failed += 1
            self._pending.clear()
            self._prune_requested = False

    def _remember(self, path, row):
        self._recent[path] = row
        self._recent.move_to_end(path)
        while len(self._recent) > self._keep:
            self._recent.popitem(last=False)

    def submit(self, path, keep, *, row=None, change=None):
        with self._lock:
            if self._closed or path.parent != self.directory:
                return
            self._keep = keep
            changes = []
            if change is not None:
                queued, changes = self._pending.get(path, (None, []))
                previous = queued or self._recent.get(path)
                if previous is not None:
                    row = _advance(previous, change)
                    if row is previous:
                        return
                else:
                    # Bound even an invalid stream of stale receipts for one trace.
                    if len(changes) >= 8:
                        self.dropped += 1
                        return
                    changes.append(change)
            if row is not None:
                self._remember(path, row)
            if path in self._pending:
                self.coalesced += 1
            elif len(self._pending) >= self._capacity:
                old, _ = self._pending.popitem(last=False)
                self._recent.pop(old, None)
                self.dropped += 1
            self._pending[path] = (row, changes)
            self._pending.move_to_end(path)
            self._schedule()

    def _persist(self, path, row, changes):
        if changes:
            previous = row = _load(path)
            for change in changes:
                row = _advance(row, change)
            if row is previous:
                return False
        _write(path, row)
        if changes:
            with self._lock:
                # A newer prepare can arrive while the cold file is being read.
                if path not in self._recent and path not in self._pending:
                    self._remember(path, row)
        return True

    def _drain(self):
        # Briefly collect adjacent hooks. A flush/disable bypasses this delay.
        self._wake.wait(0.01)
        while True:
            with self._lock:
                if not self._pending and not self._prune_requested:
                    self._future = None
                    return
                count = len(self._pending)
            newest = []
            for _ in range(count):
                with self._lock:
                    path, (row, changes) = self._pending.popitem(last=False)
                try:
                    if self._persist(path, row, changes):
                        newest.append(path)
                        self.written += 1
                except Exception:
                    self.failed += 1
            with self._lock:
                prune, self._prune_requested = self._prune_requested, False
                keep = self._keep
            if newest or prune:
                try:
                    _prune(self.directory, keep, newest)
                except Exception:
                    self.failed += 1

    def configure(self, cfg):
        """Live switches cannot await. Stop admission at the caller and drain in place."""
        with self._lock:
            if self._closed:
                return
            if cfg.get("prompt_snapshot"):
                try:
                    self._keep = _limit(cfg)
                except (ValueError, TypeError, OverflowError):
                    return
                while len(self._recent) > self._keep:
                    self._recent.popitem(last=False)
                self._prune_requested = True
                self._schedule()
            elif self._pool is not None:
                # Already submitted work still drains. A later enable may start a new pool.
                self._pool.shutdown(wait=False)
                self._pool = None
            self._wake.set()

    def view(self, disk, cfg):
        with self._lock:
            rows = list(reversed(self._recent.values()))
        result = {row["trace"]: _public(row) for row in rows}
        for trace, row in disk.items():
            result.setdefault(trace, row)
        return deepcopy(dict(list(result.items())[:_limit(cfg)]))

    async def flush(self, *, close=False):
        """Await the current drain from any loop. Cancelling a waiter never cancels I/O."""
        with self._lock:
            if close:
                self._closed = True
            self._wake.set()
            future = self._future
            pool = self._pool
        if close and pool is not None:
            pool.shutdown(wait=False)
        if future is not None:
            await asyncio.shield(asyncio.wrap_future(future))
        with self._lock:
            if close:
                self._recent.clear()
            return dict(written=self.written, coalesced=self.coalesced, dropped=self.dropped, failed=self.failed)
