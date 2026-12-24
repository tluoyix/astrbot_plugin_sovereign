"""统御核心 · 入场判定。

gate 管「有没有劲」，本模块管「该不该接」。两件事必须分开：前者是资源，后者是礼貌。
只靠能量的话，劲儿一上来它就会对着每句话都想插嘴——群里最招人烦的就是这种。

这一层**不调 LLM**。planner 已经要调一次了，入场判定再调一次等于每句话烧两份钱，
而且它要判的是很粗的东西：有没有人找我、这句话是不是空话、我是不是在自说自话。
这些用规则就够，还快、还稳、还能单测。

判出来的 ``act`` 四档：

    silent  不理。不该回，或者回了就是抢话
    light   轻插。群里在转，可以说一句就走
    reply   直答。有人明确找你说这件事
    deep    认真接。值得多花两句的那种

``weight`` 是给 gate 的先验：同样一份能量，直答比轻插更容易真的开口。

接上统御核心的 jev 模型之后（见 jev_bridge），本模块退到两个位置：一是免费预否决，
纯图片、附和词、自说自话这些不值得花钱问模型；二是模型不可用时的兜底。
四档词汇和 weight 的语义不变，模型判决也映射到同一套上，这样下游只认一种 Intent。
"""

from __future__ import annotations

from dataclasses import dataclass

from ..peer_relations import pure_reaction

ACT_SILENT = "silent"
ACT_LIGHT = "light"
ACT_REPLY = "reply"
ACT_DEEP = "deep"
ACTS = (ACT_SILENT, ACT_LIGHT, ACT_REPLY, ACT_DEEP)

# 问句判据。宁可漏判成轻插，也别把陈述句当问句——反过来会让它对着空气解释
QUESTION_HINTS = ("？", "?", "吗", "呢", "怎么", "为什么", "为啥", "咋", "是不是", "能不能", "有没有")
# 纯附和/语气词，这类单独出现不值得接
FILLERS = {
    "嗯", "嗯嗯", "哦", "哦哦", "啊", "哈", "哈哈", "草", "笑死", "行", "好", "好的",
    "收到", "1", "。。。", "...", "……", "在", "在吗",
}
# 群里常见的无内容消息
MEDIA_PLACEHOLDERS = ("[图片]", "[表情]", "[语音]", "[视频]", "[文件]", "[ComponentType.Poke]")

DEFAULT_TARGET = "群里所有人"
MIN_TEXT_LEN = 2          # 短于这个字数的非问句不值得接
LONG_TEXT_LEN = 80        # 到这个长度算长段，值得认真接
SELF_STREAK_LIMIT = 2     # 自己连着说几句还没人接就别再说了


@dataclass
class Intent:
    act: str = ACT_SILENT
    reason: str = ""
    target: str = DEFAULT_TARGET
    weight: float = 0.0
    length: int = 0
    # 下面四个只有模型判决会填。规则层判不出「用什么状态、说多长、要达成什么」，
    # 留着空串，planner 那边按缺席处理。source 是为了写账时能分清这一轮是谁判的。
    state: str = ""
    reply_length: str = ""
    goal: str = ""
    source: str = "rules"

    @property
    def wants_floor(self) -> bool:
        """要不要走能量门槛。silent 直接掐掉，不必浪费后面两步。"""
        return self.act in (ACT_REPLY, ACT_DEEP)

    @property
    def silent(self) -> bool:
        return self.act == ACT_SILENT

    def one_line(self) -> str:
        return (
            f"act={self.act} reason={self.reason} target={self.target!r} "
            f"w={self.weight:.2f} src={self.source}"
        )


def _norm(text: str) -> str:
    return " ".join(str(text or "").split())


def _is_media_only(text: str) -> bool:
    stripped = text
    for token in MEDIA_PLACEHOLDERS:
        stripped = stripped.replace(token, "")
    return not stripped.strip() and text.strip() != ""


def _is_question(text: str) -> bool:
    return any(hint in text for hint in QUESTION_HINTS)


def _is_filler(text: str) -> bool:
    return text.strip() in FILLERS


def _resolve_target(history: list, text: str) -> str:
    """谁在被说。文本里出现过的最近发言者的名字优先，否则算对所有人。"""
    for line in reversed(history or []):
        if getattr(line, "is_self", False):
            continue
        name = str(getattr(line, "sender_name", "") or "").strip()
        if name and name in text:
            return name
    return DEFAULT_TARGET


def judge(
    history: list,
    *,
    text: str,
    addressed: bool = False,
    thread=None,
    self_streak_limit: int = SELF_STREAK_LIMIT,
    min_len: int = MIN_TEXT_LEN,
    long_len: int = LONG_TEXT_LEN,
) -> Intent:
    """判这一轮该不该接。纯函数，不碰网络、不碰状态。"""
    body = _norm(text)
    length = len(body)

    # 1) 被点名：没得选，也不该躲
    if addressed:
        return Intent(ACT_REPLY, "addressed", _resolve_target(history, body), 1.0, length)

    # 2) 空消息
    if not length:
        return Intent(ACT_SILENT, "empty", DEFAULT_TARGET, 0.0, 0)

    # 3) 纯图片/表情/戳一戳
    if _is_media_only(body):
        return Intent(ACT_SILENT, "media_only", DEFAULT_TARGET, 0.0, length)

    question = _is_question(body)

    # 4) 自己连着说还没人接，就闭嘴。这条最要紧——自说自话比不说话难看得多
    streak = 0
    for line in reversed(history or []):
        if getattr(line, "is_self", False):
            streak += 1
        else:
            break
    if streak >= max(1, int(self_streak_limit)) and not question:
        return Intent(ACT_SILENT, "talking_to_myself", _resolve_target(history, body), 0.0, length)

    # 5) 附和词单独出现，不接
    if (_is_filler(body) or (pure_reaction(body) and not any(
            getattr(line, "is_self", False) for line in (history or [])[-3:]))) and not question:
        return Intent(ACT_SILENT, "filler", DEFAULT_TARGET, 0.0, length)

    # 6) 太短的陈述句，除非它在问
    if length < max(1, int(min_len)) and not question:
        return Intent(ACT_SILENT, "too_short", DEFAULT_TARGET, 0.0, length)

    target = _resolve_target(history, body)

    # 7) 问句：该答
    if question:
        weight = 0.9 if length <= long_len else 0.8
        reason = "question"
        if getattr(thread, "foreign", False):
            # 别人在互相问，我插进去也要克制，不能因为是个问号就当在问我
            weight *= 0.4
            reason = "question_but_foreign"
        return Intent(ACT_REPLY, reason, target, weight, length)

    # 8) 长段：有人认真说了件事，值得认真接
    if length >= max(1, int(long_len)):
        return Intent(ACT_DEEP, "long_turn", target, 0.7, length)

    # 9) 其余：群里在转，可以轻插
    if getattr(thread, "foreign", False):
        pair = "|".join(getattr(thread, "pair", ()) or ())
        return Intent(ACT_LIGHT, f"foreign_thread:{pair}", target, 0.2, length)
    return Intent(ACT_LIGHT, "ambient", target, 0.5, length)
