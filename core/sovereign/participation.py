"""Group-specific Jev advice. Never changes who may speak or how replies are sent."""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..bot_identity import BotIdentityMatcher


@dataclass(frozen=True)
class Floor:
    wake: str
    baseline: float
    candidate: float | None = None
    mode: str = "global"

    @property
    def effective(self):
        return self.candidate if self.mode == "apply" else self.baseline

    def compare(self, turn, answers, decision, confidence):
        """Evaluate a second threshold on the same answer, never call a provider twice."""
        from ..jev_decision import decision_from_answers

        report = {"wake": self.wake, "mode": self.mode, "baseline": self.baseline,
                  "candidate": self.candidate, "effective": self.effective}
        if self.candidate is None:
            return report
        alternative = self.baseline if self.mode == "apply" else self.candidate
        other = decision_from_answers(turn, answers, min_confidence=confidence, join_floor=alternative)
        baseline, candidate = (other, decision) if self.mode == "apply" else (decision, other)
        report.update(baseline_join=baseline.action != "ignore", candidate_join=candidate.action != "ignore")
        return report


def parse_group_floors(rows):
    """Full session, wake, probability, mode. A missing mode can only observe."""
    if not isinstance(rows, list) or len(rows) > 512:
        raise ValueError("分群门槛须为最多 512 条的列表")
    parsed = {}
    for index, line in enumerate(rows, 1):
        fields = [part.strip() for part in line.split("|")] if isinstance(line, str) and len(line) <= 320 else []
        if len(fields) == 3:
            fields.append("shadow")
        if len(fields) != 4:
            raise ValueError(f"分群门槛第 {index} 行格式不正确")
        scope, wake, number, mode = fields
        if (len(scope) > 256 or scope.count(":GroupMessage:") != 1
                or not re.fullmatch(r"[^\s:|,，*]+(?::[^\s:|,，*]+)*:GroupMessage:[^\s:|,，*]+", scope)
                or any(not ch.isprintable() for ch in scope)
                or wake not in ("ambient", "quote", "name") or mode not in ("shadow", "apply")
                or not re.fullmatch(r"(?:0(?:\.[0-9]{1,6})?|1(?:\.0{1,6})?)", number)):
            raise ValueError(f"请检查分群门槛第 {index} 行的完整群会话、触发方式、0–1 概率和模式")
        if (scope, wake) in parsed:
            raise ValueError(f"分群门槛第 {index} 行与前面的群和触发方式重复")
        parsed[scope, wake] = (float(number), mode)
    return parsed


def baseline(value):
    if type(value) not in (int, float, str):
        return 0.7
    try:
        n = float(value)
    except (ValueError, OverflowError):
        return 0.7
    return n if 0 <= n <= 1 else 0.7


def select(cfg, turn, *, aliases=()):
    """Direct mentions and replies to self already skip the advisory questionnaire."""
    base = baseline(cfg.get("jev_join_floor"))
    message = turn.messages[-1]
    names = aliases or (cfg.get("self_name"),)
    if message.reply_to:
        wake = "quote"
    elif any(isinstance(name, str) and BotIdentityMatcher.wake_candidate(name, turn.text) for name in names):
        wake = "name"
    else:
        wake = "ambient"
    if turn.explicit or turn.wake_kind != "legacy":
        return Floor(wake, base)
    try:
        values = parse_group_floors(cfg.get("jev_group_floors", []))
    except ValueError:
        return Floor(wake, base, mode="invalid")
    return Floor(wake, base, *values.get((turn.session_key, wake), ()))
