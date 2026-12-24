"""A short-lived guard for group admission, including detached shadow work."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from .. import member_boundary, peer_precheck

_active = ContextVar("sovereign_ingress", default=None)
_preparing = ContextVar("sovereign_preparation", default=None)


@contextmanager
def preparing(core, umo, check):
    """Bind the eligibility predicate to this await, not to the shared provider."""
    token = _preparing.set((core, umo, check))
    try:
        yield
    finally:
        _preparing.reset(token)


@dataclass(frozen=True)
class Admission:
    host: object
    core: object
    session: object
    parsed: object
    event: object
    snapshot: object
    epoch: int
    stop: int
    mode: str
    generation: int

    def current(self):
        host, core, session, parsed = self.host, self.core, self.session, self.parsed
        uid = parsed.sender_id
        if (
            host._shutting_down
            or host.sovereign is not core
            or getattr(core, "_closing", False)
            or host._sessions.get(session.session_key) is not session
            or session.epoch != self.epoch
            or session.topic_stop_revisions.get(uid, 0) != self.stop
            or session.is_recalled(parsed.message_id)
            or not host.is_group_takeover_enabled(parsed.group_id)
            or getattr(self.event, "unified_msg_origin", None) != session.umo
            or getattr(core, "_mode_generation", 0) != self.generation
            or (getattr(core, "cfg", {}) or {}).get("mode") != self.mode
            or peer_precheck.independent(host, parsed)
            or getattr(self.event, "_sovereign_boundary_silence", False)
        ):
            return False
        return not uid or member_boundary.dispatch_targets_current(host, self.event, (uid,), self.snapshot)


@contextmanager
def bind(host, session, parsed, event, snapshot, epoch, stop):
    core = host.sovereign
    check = Admission(
        host,
        core,
        session,
        parsed,
        event,
        snapshot,
        epoch,
        stop,
        (getattr(core, "cfg", {}) or {}).get("mode"),
        getattr(core, "_mode_generation", 0),
    )
    token = _active.set(check)
    try:
        yield check
    finally:
        _active.reset(token)


def live(core, event):
    check = _active.get()
    if (check is not None and check.core is core and check.event is event
            and check.mode == "takeover" and not core.cfg.get("dry_run") and not check.host.shadow_mode):
        return check
    return None


def current(core, umo):
    if getattr(core, "_closing", False):
        return False
    owner = _preparing.get()
    if owner is not None and owner[0] is core and (owner[1] != umo or not owner[2]()):
        return False
    check = _active.get()
    if check is None or check.core is not core:
        return True
    return check.session.umo == umo and check.current() and core._permitted(umo)


def admin(event):
    """Manual command dispatch must also enforce host administrator rights."""
    try:
        return event.is_admin() is True
    except Exception:
        return False
