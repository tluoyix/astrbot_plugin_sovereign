"""Per-consumer delivery cursors for immutable narrative notifications."""
from __future__ import annotations

import asyncio
import time

from astrbot.api import logger


def sources(event):
    data = event.get("data") or {}
    return tuple(str(mid) for mid in (*event.get("source_ids", ()), data.get("quoted_message_id"),
                                      data.get("message_id")) if mid)


def authorized(manager, event, recipient):
    host = manager.plugin
    scope = event.get("scope") or {}
    umo = scope.get("umo", "")
    parts = umo.rsplit(":", 2)
    if (host._shutting_down or getattr(host, "shadow_mode", False) or getattr(host, "enabled", True) is False
            or len(parts) != 3 or not all(parts) or scope.get("platform") != parts[0]
            or not scope.get("persona_id") or not scope.get("instance_id")
            or not manager.enabled(umo)):
        return False
    if callable(getattr(host, "is_group_takeover_enabled", None)) and not manager._takeover_enabled(umo):
        return False
    if parts[1] == "GroupMessage":
        shadow = getattr(host, "is_session_shadow_mode", None)
        if callable(shadow) and shadow(umo, group_id=parts[2]):
            return False
    runtime = getattr(host, "_sessions", {}).get(umo)
    if runtime is not None:
        if getattr(runtime, "umo", umo) != umo or any(runtime.is_recalled(i) for i in sources(event)):
            return False
        account = event.get("data", {}).get("account_id")
        if account and str(account) != str(runtime.bot_id):
            return False
    bundle = getattr(manager, "_bundles", {}).get(umo)
    if bundle is not None:
        current = bundle.scope
        if any(current.get(k) != scope.get(k) for k in ("platform", "umo", "persona_id", "instance_id")):
            return False
    member = event.get("actor_id", "")
    muted = getattr(host, "get_series_privacy_muted", None)
    if member and member != "bot" and callable(muted):
        channel = "learning" if recipient == "self_learning" else "memory"
        if muted(umo, member, channel).get("muted"):
            return False
    return True


def disposition(result, event_id):
    if not isinstance(result, dict) or result.get("schema_version", 1) != 1:
        return "unknown"
    if result.get("event_id", event_id) != event_id or result.get("uncertain") or result.get("pending"):
        return "unknown"
    if any(result.get(k) is False for k in ("available", "ok", "success", "accepted")):
        return "retry"
    if result.get("disabled") or result.get("error") or result.get("rejected"):
        return "retry"
    accepted = result.get("accepted")
    if accepted is True or type(accepted) is int and accepted == 1:
        return "confirmed"
    if accepted == 0:
        return "retry"
    if accepted is None and any(result.get(k) is True for k in ("ok", "success", "duplicate")):
        return "confirmed"
    return "unknown"


async def consume(manager, recipient):
    journal, io, host = manager.journal, manager._io, manager.plugin
    deadline = time.monotonic() + 10
    try:
        for event in await asyncio.to_thread(journal.pending_for, recipient, 100):
            if time.monotonic() >= deadline or host._shutting_down:
                break
            eid = event["event_id"]
            umo = event["scope"]["umo"]
            async def current():
                revoked = await io.call("notification_check", journal.notification_withdrawn, umo, sources(event))
                return not revoked and authorized(manager, event, recipient)

            # Cold startup can precede account binding. Leave the original cursor
            # untouched until the host can establish the identity for this UMO.
            if (event.get("data", {}).get("account_id") and not getattr(
                    getattr(host, "_sessions", {}).get(umo), "bot_id", None)):
                break
            if not await current():
                await io.call("notification_invalid", journal.ack, eid, recipient, "invalidated")
                continue
            allows = getattr(host.integrations, "allows_notification", None)
            access = allows(recipient, event["scope"]) if callable(allows) else True
            if access is False:
                # A later re-enable does not resurrect a revoked notification.
                await io.call("notification_invalid", journal.ack, eid, recipient, "invalidated")
                continue
            if access is not True:
                break
            method = "observe_events" if recipient == "self_learning" else "ingest_events"
            partner = host.integrations.narrative_provider(recipient)
            if not callable(getattr(partner, method, None)):
                break
            if not await io.call("notification_claim", journal.claim_notification, eid, recipient):
                break
            if not await current():
                await io.call("notification_invalid", journal.ack, eid, recipient, "invalidated")
                continue
            access = allows(recipient, event["scope"]) if callable(allows) else True
            if access is False:
                await io.call("notification_invalid", journal.ack, eid, recipient, "invalidated")
                continue
            if (access is not True
                    or (event.get("data", {}).get("account_id") and not getattr(
                        getattr(host, "_sessions", {}).get(umo), "bot_id", None))
                    or partner is not host.integrations.narrative_provider(recipient)):
                await io.call("notification_release", journal.retry_notification, eid, recipient)
                break
            result = await manager.call(recipient, method, [event])
            if not await current():
                await io.call("notification_invalid", journal.ack, eid, recipient, "invalidated")
                continue
            state = disposition(result, eid)
            if state == "confirmed":
                await io.call("event_ack", journal.ack, eid, recipient)
                continue
            if state == "retry":
                await io.call("notification_retry", journal.retry_notification, eid, recipient)
            break
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning("[Narrative] Consumer paused type=%s", type(exc).__name__)
