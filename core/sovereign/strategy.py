"""Select the social strategy only after the live SDK has resolved its tools."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Strategy:
    mode: str
    reason: str


def select(*, enabled, sensitive, available, remaining, separate=False):
    if not enabled:
        return Strategy("none", "disabled")
    if not sensitive:
        return Strategy("none", "not_needed")
    # Standalone planning is still available for difficult cases. Never sell
    # a planning pass at the expense of a required logic/answer pair.
    if remaining < 3:
        return Strategy("integrated", "reserve_logic_language")
    if available and remaining < 4:
        return Strategy("integrated", "reserve_tool_followup")
    if available and not separate:
        return Strategy("integrated", "reuse_logic")
    return Strategy("separate", "complex")


async def prepare(core, stage, budget, tools, advice):
    sensitive = bool(getattr(budget, "_social_strategy", False))
    selected = select(
        enabled=bool(core.cfg.get("planner_enabled")),
        sensitive=sensitive,
        available=bool(tools),
        remaining=budget.remaining,
        separate=bool(core.cfg.get("planner_provider_id") or core._inject("persona_inject_planner")),
    )
    if selected.mode == "separate" and advice is not None:
        stage.scene += await advice()
        budget.panel.strategy = "separate"
    elif selected.mode == "integrated":
        budget.panel.plan("skipped", selected.reason)
        budget.panel.strategy = "integrated"
        stage.system_prompt += (
            "\n本轮同时处理关系策略。只按已有证据判断回应对象，先分清事实和推测，"
            "在冲突中避免替人站队或揣测动机，安慰时尊重当事人的边界。"
            "将立场与禁说项落实在原有摘要中，不新增字段，也不代替工具查证。"
        )
    else:
        budget.panel.strategy = "none"
        budget.panel.plan("skipped", selected.reason)
