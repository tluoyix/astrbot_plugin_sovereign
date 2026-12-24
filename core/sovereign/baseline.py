"""将鱼的心公开状态收窄为一次群回复可用的语气提示。"""

from __future__ import annotations

import time

from .. import member_boundary
from . import fish_heart_bridge


def _scope_allowed(core, umo: str) -> bool:
    """Only local, applied settings. Safe to check without an event or a service."""
    if (core.cfg.get("baseline_enabled") is not True or core.cfg.get("mode") != "takeover"
            or core.cfg.get("dry_run") or not core._permitted(umo)):
        return False
    host = core.expression_host  # existing owner reference, independent of learning
    group = umo.rsplit(":", 1)[-1]
    if (host is None or host.sovereign is not core or host._shutting_down or host.shadow_mode
            or umo in getattr(host._runtime_config, "peer_shadow_sessions", ())
            or not host.is_group_takeover_enabled(group)
            or host.is_session_shadow_mode(umo, group_id=group)):
        return False
    return True


def _allowed(core, event, umo: str) -> bool:
    # _sovereign_blocks_native is also set for every admitted takeover
    # to suppress the default agent. It is not a member-silence decision.
    if (event is None or event.unified_msg_origin != umo
            or getattr(event, "_sovereign_boundary_silence", False)
            or not _scope_allowed(core, umo)):
        return False
    sender = event.get_sender_id()
    captured = getattr(event, "_sovereign_boundary_policy_snapshot", None)
    return bool(sender and member_boundary.dispatch_targets_current(core.expression_host, event, [sender], captured))


def _persona(core) -> str:
    manager = getattr(core.context, "persona_manager", None)
    value = core.cfg.get("persona_id") or getattr(manager, "default_persona", "")
    return value.strip() if isinstance(value, str) else ""


def logic_lines(core, event, umo: str, now: float) -> list[str]:
    """Only the logic model sees this line. Its existing brief carries the tone to language."""
    state = core.rt.state(umo, now)
    lines = state.hint_lines(now)
    # SovereignState emits one energy line followed by affect.labels(now).
    local_count = max(0, len(lines) - 1)
    try:
        if not _allowed(core, event, umo):
            return lines
        persona = _persona(core)
        if not persona:
            return lines
        previous = None
        try:
            from . import panel_emotion

            source = panel_emotion.bind(core, event, umo, persona)
            previous = panel_emotion._current_turn(core, source)
            if source and previous is None and source.invalid(source.session()):
                source = None  # Keep the existing unbound reply path, without evidence.
        except Exception:
            source = None
        # 'now' can predate the planner's wait. Query timestamps use wall time.
        observed_at = time.time()
        fallback = None
        if previous is None:
            sample = fish_heart_bridge.Observation() if source else None
            tone = fish_heart_bridge.read(
                core.context, event, umo=umo, persona_id=persona, now=observed_at, observation=sample,
            )
        else:
            # The original frozen Tone is the only external prompt input. Never
            # poll again, renew its timestamps or infer a cue from panel fields.
            sample, tone = previous.sample, previous.tone
            fallback = previous.reuse_error(observed_at) or fish_heart_bridge.reuse_error(
                core.context, event, umo, sample, tone,
            )
            observed_at = previous.observed_at
        reused = previous is not None and fallback is None
        # Keep local reactions authoritative. When sleep and affect disagree
        # prefer a single quiet delivery cue and never infer a cause or target.
        cue = None if fallback else tone.rest or tone.mood
        if cue == "稍显轻快" and local_count:
            fallback = "local_affect"
        elif cue:
            if _persona(core) != persona or not _allowed(core, event, umo):
                return lines
            if source and (not source.same_turn(panel_emotion.bind(core, event, umo, persona))
                           or source.invalid(source.session())):
                return lines
            lines.append(f"仅供语气方向参考：{cue}，以本轮反应为准，不推断事实或对象")
        elif sample is not None:
            fallback = fallback or sample.reason or "no_tone_cue"
        if sample is not None:
            panel_emotion.record(core, event, source, sample, observed_at, fallback,
                                 tone=tone, local_affect_count=local_count, reused=reused)
    except Exception:
        # Configuration/permission changes must never break a normal reply.
        pass
    return lines
