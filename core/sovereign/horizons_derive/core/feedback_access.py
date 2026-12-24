"""Per-feedback authority. A task may only lose rights while awaiting work."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
import weakref
import threading


from ..series_panels import is_series_group_excluded
from .contract import normalize_identity, unpack_identity


_grants_lock = threading.Lock()


class Revoked(Exception):
    """Terminal for this job, not a transport failure and never retryable."""


_current = ContextVar("horizons_feedback_grant", default=None)


def sources(data):
    return frozenset(
        str(mid)
        for mid in (
            data.get("source_message_id"),
            data.get("message_id"),
            data.get("reply_to_message_id"),
            (data.get("reply") or {}).get("message_id") if isinstance(data.get("reply"), dict) else None,
            *(data.get("reply_message_ids") or ()),
        )
        if mid
    )


def _owner(engine):
    ref = getattr(engine, "_feedback_owner", None)
    if ref is not None:
        core = ref()
        if core is None or getattr(core, "_closing", False):
            raise Revoked
        service = core.internal_horizons
        if service is None or service.engine is not engine or service.closed:
            raise Revoked
        return core
    return None


def _allowed(engine, umo, member, identity, ids):
    if (
        not umo
        or not member
        or not identity
        or getattr(engine, "_feedback_fault", False)
        or getattr(engine, "closed", False)
        or not engine.is_session_allowed(umo)
        or is_series_group_excluded(getattr(engine, "context", None), umo=umo)
    ):
        return False
    projection = getattr(engine, "projection", None)
    bound = projection.resolve_identity(umo=umo) if projection is not None else None
    if bound and normalize_identity(bound) != normalize_identity(identity):
        return False
    core = _owner(engine)
    if core is None:
        return True
    host = core.expression_host
    if (
        not host
        or host.sovereign is not core
        or not core._group_active(umo)
        or core.cfg.get("mode") != "takeover"
        or core.cfg.get("dry_run")
    ):
        return False
    persona = str(core.cfg.get("persona_id") or "").strip()
    if persona and unpack_identity(identity)[0] != persona:
        return False
    if host.get_series_privacy_muted(umo, member, "horizons").get("muted"):
        return False
    from .... import member_boundary

    policy, _, state = member_boundary.peek(host, None, member, scope={"umo": umo, "platform": umo.rsplit(":", 2)[0]})
    if (
        not state.available
        and (state.required or state.service is not None)
        or member_boundary.blocked(policy, purpose="tool")
    ):
        return False
    rt = host._sessions.get(umo)
    return not rt or not any(rt.is_recalled(mid) for mid in ids)


@dataclass(eq=False)
class Grant:
    engine: object
    umo: str
    member: str
    identity: str
    ids: frozenset
    invalid: bool = False
    parents: list = field(default_factory=list)

    def check(self):
        if not self.invalid:
            try:
                self.invalid = not _allowed(self.engine, self.umo, self.member, self.identity, self.ids)
                for parent in self.parents:
                    parent.check()
            except Exception:
                self.invalid = True
        if self.invalid:
            raise Revoked

    @contextmanager
    def bind(self):
        token = _current.set(self)
        try:
            self.check()
            yield
        finally:
            _current.reset(token)


def capture(engine, umo, member, identity, data):
    grant = Grant(engine, umo, member, identity, sources(data))
    with _grants_lock:
        if not hasattr(engine, "_feedback_grants"):
            engine._feedback_grants = weakref.WeakSet()
        engine._feedback_grants.add(grant)
    grant.check()
    return grant


def check():
    grant = _current.get()
    if grant is not None:
        grant.check()


def guarded(fn, *args, **kwargs):
    check()
    return fn(*args, **kwargs)


def retire(store, event_id):
    # Do not let a late retry, a re-enable or startup recovery revive this row.
    with store.lock, store.db:
        store.db.execute(
            "UPDATE feedback_jobs SET status='revoked' WHERE event_id=? AND status IN ('pending','held','running')",
            (event_id,),
        )


def invalidate(engine, *, umo="", member="", message="", identity_changed=False):
    """Revoke in-flight grants before synchronously fencing persistent work.

    Called on policy changes, never on ordinary model iterations. Keep other
    groups' work, including a different member's unconnected conversation.
    """
    if engine is None:
        return

    def affected(scope, actor, ids):
        if umo and scope != umo or member and actor != member:
            return False
        if message:
            return message in ids
        if member or identity_changed or not engine.is_session_allowed(scope):
            return True
        core = _owner(engine)
        return core is not None and (
            not core._group_active(scope) or core.cfg.get("mode") != "takeover" or core.cfg.get("dry_run")
        )

    with _grants_lock:
        grants = list(getattr(engine, "_feedback_grants", ()))
    for grant in grants:
        if affected(grant.umo, grant.member, grant.ids):
            grant.invalid = True
    store = getattr(engine, "store", None)
    if store is None or not hasattr(store, "db"):
        return
    with store.lock, store.db:
        # Prior deliveries stay historical facts. Invalidate their authorization
        # as opening evidence separately, including dependent discussion jobs.
        sql = (
            "SELECT event_id,umo,member_id,payload_json FROM feedback_jobs "
            "WHERE status IN ('pending','running','held','done')"
        )
        rows = store.db.execute(sql + " AND umo=?", (umo,)) if umo else store.db.execute(sql)
        revoked = set()
        children = []
        for key, scope, actor, raw in rows:
            try:
                data = json.loads(raw)
                if affected(scope, actor, sources(data)):
                    revoked.add(key)
                if data.get("opening_event_ids"):
                    children.append((key, data["opening_event_ids"]))
            except (ValueError, TypeError, AttributeError):
                revoked.add(key)
        revoked.update(key for key, parents in children if revoked.intersection(parents))
        store.db.executemany(
            "UPDATE feedback_jobs SET status='revoked' WHERE event_id=? AND status!='done'", [(key,) for key in revoked]
        )
        store.db.executemany(
            "UPDATE feedback_jobs SET payload_json=json_set(payload_json,'$.authorization_revoked',1) "
            "WHERE event_id=? AND status='done' AND json_valid(payload_json)",
            [(key,) for key in revoked],
        )


def open_job(engine, row, data):
    if (
        not isinstance(data, dict)
        or data.get("authorization_revoked")
        or data.get("kind") not in {"delivery", "discussion_reply"}
        or not (data.get("source_message_id") or data.get("turn_id"))
    ):
        raise Revoked
    grant = capture(engine, row["umo"], row["member_id"], row["identity"], data)
    store = engine.store
    with store.lock:
        live = store.db.execute("SELECT status FROM feedback_jobs WHERE event_id=?", (row["event_id"],)).fetchone()
        if not live or live[0] != "pending":
            raise Revoked
        for key in data.get("opening_event_ids", ()):
            parent = store.db.execute(
                "SELECT member_id,payload_json,status FROM feedback_jobs WHERE event_id=? AND identity=? AND umo=?",
                (key, row["identity"], row["umo"]),
            ).fetchone()
            if not parent or parent[2] not in ("pending", "done"):
                raise Revoked
            opening = json.loads(parent[1])
            if opening.get("authorization_revoked"):
                raise Revoked
            grant.parents.append(capture(engine, row["umo"], parent[0], row["identity"], opening))
    return grant


def revoke_for_host(host, umo, *, message="", member=""):
    """Called after the host has resolved an exact scope, before subsequent work."""
    core = getattr(host, "sovereign", None)
    sub = getattr(core, "internal_horizons", None)
    engine = getattr(sub, "engine", None)
    if engine is not None and umo and (message or member):
        try:
            invalidate(engine, umo=umo, message=str(message or ""), member=str(member or ""))
        except Exception as exc:
            # Preserve the host's own recall even if this optional store failed.
            # Fail closed until restart; do not put message IDs or SQL in logs.
            engine._feedback_fault = True
            from astrbot.api import logger

            logger.error("[Horizons] feedback invalidation failed; suspended (%s)", type(exc).__name__)
