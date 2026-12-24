"""Read applied control switches without creating a session or invoking a gate."""
from __future__ import annotations

import inspect
import re

from .group_profiles import resolve_effective_group_profile
from .outcome_recorder import read_outcome


def turn_evidence(node):
    meta = getattr(node, "metadata", None) or {}
    if not isinstance(meta, dict) or not meta or meta.get("recalled"):
        return {}
    trace = meta.get("decision_trace") or {}
    if not isinstance(trace, dict):
        return {}
    admission = trace.get("participation")
    allowed = admission.get("should_reply") if isinstance(admission, dict) else None
    if trace.get("decision_finalized") is not True or type(allowed) is not bool:
        allowed = None
    outcome = read_outcome(meta) or read_outcome(trace)

    def code(value):
        if isinstance(value, str):
            value = value.split(": ", 1)[0]
        return value if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_:.\-]{1,96}", value) else ""

    return {"admitted": allowed, "branch": code(trace.get("decision_branch")) if allowed is not None else "",
            "outcome": code(outcome.get("final_outcome")), "reason": code(outcome.get("suppression_reason"))}


def control_state(plugin, session_key=""):
    core = getattr(plugin, "sovereign", None)
    cfg = getattr(core, "cfg", {}) or {}
    gate = getattr(getattr(core, "rt", None), "cfg", {}) or {}
    mode = cfg.get("mode", "unavailable")
    if mode not in ("off", "shadow", "takeover"):
        mode = "unavailable"
    active = mode == "takeover" and gate.get("mode") == mode
    runtime = getattr(plugin, "_sessions", {}).get(session_key)
    scope = getattr(runtime, "umo", "") or session_key
    group = getattr(runtime, "group_id", "") or scope.rsplit(":", 1)[-1]
    profile = resolve_effective_group_profile(plugin, session_key, group_id=group)
    global_shadow = profile["defaults"]["shadow_mode"]
    override = profile["overrides"].get("shadow_mode")
    legacy = getattr(plugin, "decision_mode", "legacy")
    blocks = []
    if not getattr(plugin, "enabled", False) or getattr(plugin, "_shutting_down", False):
        blocks.append("主插件未运行")
    if getattr(plugin, "_sovereign_start_failed", False):
        blocks.append("统御初始化失败")
    if global_shadow:
        blocks.append("全局观察")
    if not active:
        blocks.append({"off": "统御关闭", "shadow": "统御观察", "takeover": "裁决层模式未确认"}.get(mode, "统御不可用"))
    if cfg.get("dry_run") is not False:
        blocks.append("统御彩排" if cfg.get("dry_run") else "彩排状态未知")
    group_enabled = None
    if session_key:
        checker = getattr(plugin, "is_group_takeover_enabled", None)
        group_enabled = bool(callable(checker) and checker(group))
        if not group_enabled:
            blocks.append("本群不在接管范围")
        if override is True:
            blocks.append("本群观察")
        permitted = getattr(core, "_permitted", None)
        if active and (not callable(permitted) or not permitted(scope)):
            blocks.append("统御群范围未放行")
        if scope in getattr(getattr(plugin, "_runtime_config", None), "peer_shadow_sessions", ()):
            blocks.append("会话观察")
    summary = f"全局观察{'开' if global_shadow else '关'} · 统御 {mode}"
    if session_key:
        summary += " · 本群观察" + {None: "继承", True: "开", False: "关"}[override]
    summary += " · " + ("、".join(blocks) if blocks else (
        "配置允许参与，仍需逐轮裁决" if session_key else "需按群核对范围与逐轮裁决"))
    return {"mode": mode, "takeover": active, "dry_run": cfg.get("dry_run"),
            "global_shadow": global_shadow, "group_shadow": override, "group_enabled": group_enabled,
            "configuration_allows": bool(session_key and not blocks), "blockers": blocks, "summary": summary,
            "legacy_decision_mode": legacy, "legacy_history_scope": "仅旧决策样本，非统御发送回执",
            "legacy_models": mode == "off" and legacy == "persona_model",
            "stages": [stage for stage, enabled in (
                ("jev", cfg.get("jev_backend") == "model"), ("planner", cfg.get("planner_enabled")),
                ("logic", True)) if active and enabled]}


async def exit_observation(plugin, *, session_key=None):
    """The caller authorizes the operation. Never promote a blank group to global."""
    if session_key is None:
        panel = await plugin.save_config_values({"shadow_mode": False})
        state = control_state(plugin)
        return {"scope": "global", "shadow_mode": state["global_shadow"], "control": state,
                "effective": panel.get("effective", {})}
    if not isinstance(session_key, str) or not session_key.strip():
        raise ValueError("session_key is required")
    session_key = session_key.strip()
    group = getattr(getattr(plugin, "_sessions", {}).get(session_key), "group_id", "") or session_key.rsplit(":", 1)[-1]
    existing = resolve_effective_group_profile(plugin, session_key, group_id=group)["overrides"]
    saved = plugin.set_group_profile(session_key, {**existing, "shadow_mode": False})
    if inspect.isawaitable(saved):
        saved = await saved
    state = control_state(plugin, session_key)
    return {"scope": "group", "session_key": session_key, "shadow_mode": state["group_shadow"],
            "profile": saved, "control": state}
