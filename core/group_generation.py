"""Single worker for group turns that still require independent generation."""
from __future__ import annotations

import asyncio

from astrbot.api import logger

from .outcome_recorder import VALUE_IN_FLIGHT, mark_generation_failed, mark_in_flight, read_outcome
from .session_runtime import source_recalled, uses_persona


def can_dispatch(host, runtime, revision, epoch, owner, owner_revision, sources):
    if (host._shutting_down or runtime.scope_kind != "group"
            or host._sessions.get(runtime.session_key) is not runtime
            or epoch != runtime.epoch or revision != runtime.revision
            or not host._user_revision_is_current(runtime, owner, owner_revision)
            or not host.is_runtime_scope_enabled(runtime) or host._required_core_failed()
            or host.is_session_shadow_mode(runtime.umo, group_id=runtime.group_id)
            or uses_persona(host, runtime) or any(source_recalled(runtime, n) for n in sources)):
        return False
    core = host.sovereign
    return not (core is not None and core.cfg.get("mode") == "takeover"
                and core.merge_enabled() and core._permitted(runtime.umo))


async def run(host, runtime, pending):
    task = asyncio.current_task()
    if runtime.generation_task is not task:
        pending.release()
        return
    host._in_flight.add(runtime.session_key)
    current = pending
    try:
        while not host._shutting_down:
            async with runtime.state_lock:
                if runtime.generation_task is not task:
                    return
                if runtime.latest_pending is not None:
                    if current is not None:
                        current.release()
                    current, runtime.latest_pending = runtime.latest_pending, None
                if current is None or current.epoch != runtime.epoch:
                    return
                runtime.generation_level = current.addressivity_level
            mark_in_flight(current.node)
            try:
                await host._dispatch_bot_response(
                    runtime, current.node, current.vibe_mode, current.raw_event, current.revision,
                    epoch=current.epoch, owner_user_id=current.owner_user_id,
                    owner_revision=current.owner_revision, sources=current.sources, gate=current.gate,
                )
                if read_outcome(current.node).get("final_outcome") == VALUE_IN_FLIGHT:
                    mark_generation_failed(current.node, "no_reply_produced")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # An older provider failure must not discard an accepted replacement.
                logger.error("[Sovereign] Generation failed code=CD_GENERATION_FAILED type=%s",
                             type(exc).__name__)
                mark_generation_failed(current.node, f"generation_error:{type(exc).__name__}")
            finally:
                current.release()
                current = None
    finally:
        if current is not None:
            current.release()
        # No suspension between observing an empty queue and detaching. A reset
        # can already have installed a new owner while the old model was running.
        if runtime.generation_task is task:
            runtime.generation_task = None
            runtime.generation_level = None
            runtime.replace_pending()
            host._in_flight.discard(runtime.session_key)
        try:
            host._prune_idle_sessions_after_generation(host.time_service.time())
        except Exception as exc:
            logger.warning("[Sovereign] Generation-loop sweep failed code=CD_SESSION_SWEEP type=%s",
                           type(exc).__name__)
