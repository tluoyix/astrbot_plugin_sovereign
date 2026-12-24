"""Opt-in direct messages share the Agent, never the group admission pipeline."""
from dataclasses import replace

from astrbot.api import logger

from .debounce import DebounceResult
from .persona_engine import snapshot_turn
from .platform_bridge import parse_group_event
from .turn_limits import MAX_INPUT_CHARS as _MAX_INPUT_CHARS, MAX_TURN_CHARS as _MAX_TURN_CHARS


def prepare_private_turn_locked(host, result: DebounceResult):
    """Build a private direct-reply turn without group routing or Jev state."""
    if not host._persona_mode() or not host.debounce.is_result_current(result):
        return None
    raw_events = tuple(result.raw_events or ())
    if not raw_events:
        return None
    session_id = str(result.session_id)
    runtime = host._sessions.get(session_id)
    parsed_events = tuple(parse_group_event(event) for event in raw_events)
    if (runtime is None or runtime.scope_kind != "private"
            or runtime.umo != session_id or host.shadow_mode
            or not host.private_chat_enabled or not host.is_runtime_scope_enabled(runtime)
            or len(parsed_events) != len(result.messages)):
        return None
    # A batch is indivisible. Filtering a single event would leave its text in
    # consolidated_text and its attachments on the Agent request.
    for parsed in parsed_events:
        if (parsed.group_id or str(parsed.unified_msg_origin or "").strip() != session_id
                or not parsed.sender_id or parsed.sender_id != result.user_id
                or parsed.sender_id in (parsed.self_id, runtime.bot_id)
                or (runtime.bot_id and parsed.self_id and runtime.bot_id != parsed.self_id)
                or any(runtime.is_recalled(mid) for mid in (parsed.message_id, parsed.reply_to_id) if mid)):
            host._metric("stale_turn_ignored")
            return None
    if any(getattr(event, "_sovereign_epoch", runtime.epoch) != runtime.epoch
           for event in raw_events):
        host._metric("stale_turn_ignored")
        return None

    # Recheck member policy after debounce: a queued private message can outlive
    # a boundary change. Private turns do not contribute group learning rows.
    from . import member_boundary
    silence_seen = False
    for event, parsed in zip(raw_events, parsed_events):
        state = member_boundary.resolve_state(host, event)
        if not state.available and member_boundary.fail_closed(state):
            logger.warning(
                "[Sovereign] boundary fail-closed session=%s message_id=%s reason=boundary_service_unavailable mode=private",
                session_id, str(getattr(parsed, "message_id", "") or ""),
            )
            host._stop_boundary_event(event)
            host._metric("boundary_unavailable")
            return None
        policy, token, state = member_boundary.peek(host, event, parsed.sender_id)
        if not state.available and member_boundary.fail_closed(state):
            logger.warning(
                "[Sovereign] boundary fail-closed session=%s message_id=%s reason=boundary_service_unavailable mode=private",
                session_id, str(getattr(parsed, "message_id", "") or ""),
            )
            host._stop_boundary_event(event)
            host._metric("boundary_unavailable")
            return None
        if member_boundary.blocked(policy, purpose="reply"):
            if str((policy or {}).get("mode", "")).lower() == "shield":
                host._stop_boundary_event(event)
                host._metric("boundary_shield_queued_turn")
                return None
            silence_seen = True
        captured = getattr(event, "_sovereign_boundary_token", None)
        if captured is not None and token != captured:
            host._metric("stale_turn_ignored")
            return None

    media_types = [kind for parsed in parsed_events
                   for kind in (getattr(parsed, "media_component_types", ()) or ())]
    has_media = any(bool(getattr(parsed, "has_media", False)) for parsed in parsed_events)
    runtime.request_media_understand = False
    if has_media:
        try:
            verdict = host.decision_gate.media.evaluate(
                text=host._bounded_text(result.consolidated_text, _MAX_TURN_CHARS),
                has_media=True, media_component_types=media_types,
                outline=" ".join(str(getattr(parsed, "outline", "") or "") for parsed in parsed_events),
                explicit=True, quoted_bot=any(bool(getattr(parsed, "reply_to_id", "")) for parsed in parsed_events),
                media_privacy_strict=host._runtime_config.media_privacy_strict,
                media_image_gate_enabled=host._runtime_config.media_image_gate_enabled,
                media_voice_gate_enabled=host._runtime_config.media_voice_gate_enabled,
                media_understand_reply_enabled=host._runtime_config.media_understand_reply_enabled,
            )
            runtime.last_media_gate = verdict.as_dict()
            runtime.request_media_understand = bool(verdict.request_understand)
            if verdict.privacy_hit:
                host._metric("private_media_privacy_blocked")
                return None
        except Exception as exc:
            host._metric("private_media_gate_unavailable")
            logger.warning("private media gate unavailable code=CD_PRIVATE_MEDIA_GATE type=%s",
                           type(exc).__name__)
            return None

    dag = runtime.dag
    if dag is None:
        raise RuntimeError("private session DAG is unavailable")
    runtime.touch(host.time_service.time())
    runtime.turn_sequence += 1
    turn_id = f"private_{runtime.turn_sequence}_{result.user_id}"
    turn_nodes = []
    previous = None
    for index, (parsed, item) in enumerate(zip(parsed_events, result.messages)):
        text = host._bounded_text(getattr(item, "text", "") or parsed.text or "", _MAX_INPUT_CHARS)
        msg_id = parsed.message_id or getattr(item, "node_id", "") or f"{turn_id}_{index}"
        item.node_id = msg_id
        node = dag.add_message(
            msg_id=msg_id, user_id=parsed.sender_id or result.user_id, text=text,
            timestamp=float(getattr(item, "timestamp", host.time_service.time()) or host.time_service.time()),
            reply_to_id=parsed.reply_to_id, mentioned_users=list(dict.fromkeys(parsed.platform_mentions)),
            metadata={
                "turn_id": turn_id, "turn_index": index, "topic_source_text": parsed.text or "",
                "message_count": result.message_count, "is_wake": False,
                "actual_mentions": list(dict.fromkeys(parsed.platform_mentions)),
                "quoted_author_id": parsed.reply_sender_id, "quoted_author_name": parsed.reply_sender_name,
                "sender_name": parsed.sender_name, "sender_platform": parsed.platform,
                "platform_message_id": bool(parsed.message_id), "scope_kind": "private",
                "decision_source": "private_direct",
                "wall_timestamp": host.time_service.wall_time(),
            },
        )
        if previous is not None and not parsed.reply_to_id:
            dag.link_related(node.msg_id, previous.msg_id)
        turn_nodes.append(node)
        previous = node
    if not turn_nodes:
        return None
    node = turn_nodes[-1]
    node.metadata["consolidated_text"] = host._bounded_text(result.consolidated_text, _MAX_TURN_CHARS)
    host._mark_panel_runtime_dirty()
    rhythm_ctrl = getattr(host, "natural_rhythm", None)
    if rhythm_ctrl is not None and not host.shadow_mode:
        rhythm_ctrl.on_user_message_observed(
            runtime,
            msg_id=node.msg_id,
            user_id=result.user_id,
            text=result.consolidated_text,
            reply_to_id=str(node.reply_to_id or ""),
            directed=True,
            private_direct=True,
        )
    if silence_seen:
        host._metric("boundary_silence_observed")
        return None
    for turn_node, source_event in zip(turn_nodes, raw_events):
        runtime.observe_working_message(turn_node, now=host.time_service.time(), event=source_event)
    if not host.shadow_mode:
        host._schedule_mood_recall(session_id, result.user_id)
    item = snapshot_turn(
        runtime, result, [turn_node.msg_id for turn_node in turn_nodes], parsed_events,
        True, {"scope": "private", "decision_source": "direct"}, host.shadow_mode,
        wake_kind="private", boundary_host=host,
    )
    return replace(item, private_direct=True) if item is not None else None
