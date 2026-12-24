"""统御核心 · hint 契约。

逻辑区接收开口约束卡。设计要点：

* 四字段固定，缺一不可（缺了按默认降级，不整块丢弃）。
* 长度硬上限，超了截断不拼接——拼接会产生模型自己都读不懂的混合句。
* 只出自然语言，不出任何内部数值（数值型状态一律转标签再进来）。
* 渲染时前缀一句硬约束，且永远排在 system_prompt 最末。
"""

from __future__ import annotations

from dataclasses import dataclass, field

TIMING_DIRECT = "direct"
TIMING_LIGHT = "light"
TIMING_CONTINUE = "continue"
TIMING_LABEL = {
    TIMING_DIRECT: "直答（有人明确找你说这件事，先把这一句接住）",
    TIMING_LIGHT: "轻插（群里自己在转，别抢，插一句就走）",
    TIMING_CONTINUE: "接续（顺着刚才那条线往下说，别重新起头）",
}

MAX_STANCE = 40
MAX_FORBIDDEN_ITEM = 20
MAX_FORBIDDEN_COUNT = 5
MAX_TARGET = 40

HEADER = "【本轮开口约束｜只限定对象、时序、态度和禁说项，不预设回复或查证结果】"


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    return text[:limit].rstrip()


@dataclass
class Hint:
    timing: str = TIMING_DIRECT
    target: str = ""
    stance: str = ""
    forbidden: list = field(default_factory=list)
    degraded: list = field(default_factory=list)   # 被裁剪/丢弃的字段名，便于观测

    @classmethod
    def from_payload(cls, payload: dict) -> "Hint":
        """从 planner 输出构造。任何字段缺失或非法都降级，绝不抛。"""
        hint = cls()
        if not isinstance(payload, dict):
            hint.degraded.append("payload")
            return hint

        timing = str(payload.get("timing", "") or "").strip().lower()
        if timing in TIMING_LABEL:
            hint.timing = timing
        elif timing:
            hint.degraded.append("timing")
        else:
            hint.degraded.append("timing")

        target = _clip(payload.get("target", ""), MAX_TARGET)
        hint.target = target or "群里所有人"

        stance_raw = str(payload.get("stance", "") or "")
        hint.stance = _clip(stance_raw, MAX_STANCE)
        if stance_raw and len(hint.stance) < len(" ".join(stance_raw.split())):
            hint.degraded.append("stance")

        raw_forbidden = payload.get("forbidden") or []
        if isinstance(raw_forbidden, str):
            raw_forbidden = [raw_forbidden]
        if isinstance(raw_forbidden, (list, tuple)):
            items = []
            for item in raw_forbidden:
                clipped = _clip(item, MAX_FORBIDDEN_ITEM)
                if clipped:
                    items.append(clipped)
            if len(items) > MAX_FORBIDDEN_COUNT:
                items = items[:MAX_FORBIDDEN_COUNT]
                hint.degraded.append("forbidden_overflow")
            hint.forbidden = items
        else:
            hint.degraded.append("forbidden")
        return hint

    def is_empty(self) -> bool:
        """除了默认值之外什么都没给，说明 planner 没产出可用意图。"""
        return not self.stance and not self.forbidden

    def render(self) -> str:
        lines = [HEADER, f"时序：{TIMING_LABEL[self.timing]}"]
        if self.target:
            lines.append(f"对象：{self.target}")
        if self.stance:
            lines.append(f"态度：{self.stance}")
        if self.forbidden:
            lines.append("禁说：" + "；".join(self.forbidden))
        return "\n".join(lines)

    def merge_no_tool(self, reason: str = "") -> None:
        """工具失败后的降级：把「未查证」写进禁说项，防止编造结果。

        reason 是结构化错误码，必须完整保留、不能截断 —— 截了以后日志里
        只剩 ``planner_error:Runtim``，追不到是哪一次失败。所以这里不走
        ``_clip``，只压掉空白。
        """
        note = "未查证的内容，不得声称查过"
        code = " ".join(str(reason or "").split())
        if code:
            note = f"{note}（{code}）"
        if note not in self.forbidden:
            self.forbidden = ([note] + self.forbidden)[:MAX_FORBIDDEN_COUNT]


# ---------------------------------------------------------------- 自测
if __name__ == "__main__":
    # 1) 完整输入
    h = Hint.from_payload(
        {
            "timing": "light",
            "target": "群",
            "stance": "不站队，只描述看到的事实",
            "entry": "从他说的一半开始接",
            "forbidden": ["别提上周那次争论", "别用'我理解你'开头"],
        }
    )
    assert h.timing == TIMING_LIGHT
    assert h.target == "群"
    assert h.stance == "不站队，只描述看到的事实"
    assert h.forbidden == ["别提上周那次争论", "别用'我理解你'开头"]
    assert h.degraded == []
    block = h.render()
    assert block.startswith(HEADER)
    assert "轻插" in block and "禁说：" in block

    # 2) 空输入 → 全默认，不抛
    empty = Hint.from_payload({})
    assert empty.timing == TIMING_DIRECT
    assert empty.target == "群里所有人"
    assert empty.is_empty() is True
    assert "timing" in empty.degraded

    # 3) 非 dict → 降级
    bad = Hint.from_payload(None)
    assert bad.degraded == ["payload"]
    assert bad.is_empty() is True

    # 4) 超长截断（不拼接）
    long_raw = "啊" * 200
    clipped = Hint.from_payload({"stance": long_raw, "entry": long_raw})
    assert len(clipped.stance) == MAX_STANCE
    assert "切入" not in clipped.render() and not hasattr(clipped, "entry")
    assert "stance" in clipped.degraded

    # 5) 禁说项超量裁剪
    many = Hint.from_payload({"forbidden": [f"禁{i}" for i in range(12)]})
    assert len(many.forbidden) == MAX_FORBIDDEN_COUNT
    assert "forbidden_overflow" in many.degraded

    # 6) 禁说项传字符串也要能吃
    single = Hint.from_payload({"forbidden": "别说累"})
    assert single.forbidden == ["别说累"]

    # 7) 非法 timing 降级但不丢整块
    odd = Hint.from_payload({"timing": "骂人", "stance": "随便聊聊"})
    assert odd.timing == TIMING_DIRECT
    assert "timing" in odd.degraded
    assert odd.stance == "随便聊聊"

    # 8) 工具失败降级
    tool_fail = Hint.from_payload({"stance": "回答天气"})
    tool_fail.merge_no_tool("entity_not_found")
    assert any("未经查证" in item or "未查证" in item for item in tool_fail.forbidden)
    assert "entity_not_found" in tool_fail.render()

    # 8b) 长错误码必须完整保留，不能被 MAX_FORBIDDEN_ITEM 截断
    long_code = "planner_error:APIConnectionError"
    tf = Hint.from_payload({"stance": "x"})
    tf.merge_no_tool(long_code)
    assert long_code in tf.render(), tf.render()
    assert len(long_code) > MAX_FORBIDDEN_ITEM

    # 9) 渲染块必须短：四字段各在上限时仍可控
    worst = Hint.from_payload(
        {
            "timing": "continue",
            "target": "x" * 100,
            "stance": "s" * 100,
            "entry": "e" * 100,
            "forbidden": ["f" * 100] * 10,
        }
    )
    assert len(worst.render()) < 400, len(worst.render())

    print("hint_schema: all assertions passed")
