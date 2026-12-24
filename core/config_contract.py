"""Validation for edited keys; previously stored, unrelated fields remain untouched."""
from __future__ import annotations

import math
from typing import Any

# Supplement the public slider ranges. Parsing old configuration stays permissive.
BOUNDS = {
    "decision_llm_timeout": (1, 30), "decision_timeout": (1, 30),
    "reply_timeout": (5, 300), "tool_agent_timeout": (5, 600),
    "discussion_llm_timeout": (0.1, 30), "discussion_rerank_threshold": (0, 1),
    "discussion_rerank_margin": (0, 1),
    "narrative_context_retention_days": (1, 90), "narrative_rpc_timeout_seconds": (1, 60),
    "narrative_evidence_timeout_seconds": (1, 120),
    "rhythm_distract_min_seconds": (5, 1800), "rhythm_distract_max_seconds": (5, 3600),
    "rhythm_afterthought_min_seconds": (5, 1800), "rhythm_afterthought_max_seconds": (5, 3600),
    "rhythm_afterthought_cooldown_seconds": (0, 14400),
    "peer_bot_max_rounds": (1, 100), "peer_bot_reset_seconds": (60, 86400),
    "sovereign_prompt_snapshot_keep": (1, 200), "sovereign_tick_interval": (5, None),
    "sovereign_tick_idle_seconds": (0, None), "sovereign_tick_alive_seconds": (0, None),
    "sovereign_tick_prior": (0, 1), "sovereign_tool_followups": (0, 2),
    "sovereign_logic_max_steps": (1, 16), "sovereign_logic_timeout": (0.1, 120),
    "sovereign_max_bubbles": (1, None), "sovereign_bubble_delay": (0, None),
    "sovereign_energy_floor": (0, 100), "sovereign_min_gap_seconds": (0, None),
    "sovereign_addressed_gap_seconds": (0, None), "sovereign_interject_probability_cap": (0, 1),
    "sovereign_interject_probability_floor": (0, 1), "sovereign_inject_max_chars": (0, None),
    "sovereign_inject_max_parts": (0, None), "sovereign_jev_max_tokens": (1, None),
    "sovereign_jev_min_confidence": (0, 1),
}
POSITIVE = {"sovereign_jev_timeout", "sovereign_planner_timeout",
            "sovereign_reply_timeout", "sovereign_veto_timeout"}
TOPIC = {"topic_commit_threshold", "topic_ambiguity_threshold"}
PAIRS = (
    ("rhythm_distract_min_seconds", "rhythm_distract_max_seconds", "暂离时长"),
    ("rhythm_afterthought_min_seconds", "rhythm_afterthought_max_seconds", "补话等待"),
    ("sovereign_tick_idle_seconds", "sovereign_tick_alive_seconds", "群消息静默与活跃时窗"),
    ("sovereign_interject_probability_floor", "sovereign_interject_probability_cap", "插话概率"),
    ("safe_hover_threshold", "strong_addressivity_threshold", "消息指向性"),
    ("chill_fade_enter_mpm", "fast_banter_enter_mpm", "冷场与活跃门槛"),
)


def validate_value(key, value, field):
    options = field.get("options")
    if options and value not in options:
        raise ValueError(f"{key} 不是可用选项")
    if field.get("type") not in ("int", "float"):
        return
    label = field.get("description", key)
    if not math.isfinite(value):
        raise ValueError(f"{key} 必须为有限数值")
    if key in TOPIC:
        if value != 0 and not 0.30 <= value <= 0.95:
            raise ValueError(f"{key} 须为 0（继承），或介于 0.30 和 0.95 之间")
        return
    if key in POSITIVE:
        if value <= 0:
            raise ValueError(f"{label} 必须大于 0")
        return
    slider = field.get("slider", {})
    low, high = BOUNDS.get(key, (slider.get("min"), slider.get("max")))
    if low is not None and value < low or high is not None and value > high:
        detail = f"{low} 到 {high}" if high is not None else f"不小于 {low}"
        raise ValueError(f"{label}（{key}）范围为 {detail}")


def validate_edit(raw: dict[str, Any], changed, schema, parsed):
    """Validate against the merged candidate, never a half-edited form."""
    def number(key):
        value = raw.get(key, schema[key]["default"])
        try:
            parsed_number = float(value)
        except (ValueError, TypeError, OverflowError):
            raise ValueError(f"请同时检查 {key}") from None
        if not math.isfinite(parsed_number):
            raise ValueError(f"请同时检查 {key}")
        return parsed_number

    for low, high, label in PAIRS:
        if not {low, high}.intersection(changed):
            continue
        left, right = number(low), number(high)
        strict = low in ("safe_hover_threshold", "chill_fade_enter_mpm")
        if left > right or (strict and left == right):
            raise ValueError(f"{label} 请将 {low} 设为{'小于' if strict else '不大于'} {high}")
    if {"history_cache_high_rounds", "history_cache_low_rounds"}.intersection(changed):
        hi, lo = number("history_cache_high_rounds"), number("history_cache_low_rounds")
        if hi and not 0 < lo < hi:
            raise ValueError("启用历史裁剪时，保留轮数须大于 0 且小于触发轮数")
    if {"debounce_base_cooldown", "debounce_extended_cooldown", "debounce_max_cap"}.intersection(changed):
        delay = number("debounce_extended_cooldown")
        if not min(number("debounce_base_cooldown"), .25) <= delay <= number("debounce_max_cap"):
            raise ValueError("补充等待时间须达到首段合并窗口，且不能超过合并总上限")
    for key in changed:
        if schema.get(key, {}).get("type") in ("int", "float") and not key.startswith("sovereign_"):
            if getattr(parsed, key) != raw[key]:
                raise ValueError(f"{key} 会被运行配置自动修正，请检查关联参数后再保存")


def topic_projection(config):
    """Read-only, idempotent expansion of the historical topic threshold."""
    from .thread_router import TOPIC_JOIN_THRESHOLD
    old = getattr(config, "topic_join_threshold", 0.48)
    commit = max(TOPIC_JOIN_THRESHOLD, old + 0.10) if old < TOPIC_JOIN_THRESHOLD else old
    return {
        "topic_commit_threshold": getattr(config, "topic_commit_threshold", 0) or commit,
        "topic_ambiguity_threshold": getattr(config, "topic_ambiguity_threshold", 0) or old,
    }
