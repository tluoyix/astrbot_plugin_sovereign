"""将已获本地准入的歧义请求映射为 JEV 问卷，并校验答复。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from . import jev

# 统御核心的 action 词汇 → 统御的四档。reply 还要看 length 才知道是不是「认真接」。
ACT_BY_ACTION = {
    "ignore": jev.ACT_SILENT,
    "acknowledge": jev.ACT_LIGHT,
    "close": jev.ACT_LIGHT,
    "clarify": jev.ACT_REPLY,
    "reply": jev.ACT_REPLY,
}

# 两人转里模型意见也要克制。规则层对问句压 0.4，这里沿用同一个系数，
# 免得换成模型之后 foreign 反而比原来更容易插进去。
FOREIGN_SCALE = 0.4

BACKGROUND_LIMIT = 12
TRIGGER_ID = "cur"


@dataclass
class ModelIntent:
    """一次问卷的全部产物。decision/answers 留着是为了写账和喂 planner。"""

    intent: jev.Intent
    action: str = ""
    confidence: float = 0.0
    join: float | None = None
    state: str = ""
    length: str = ""
    reason_code: str = ""

    def one_line(self) -> str:
        join = "-" if self.join is None else f"{self.join:.2f}"
        return (
            f"action={self.action} conf={self.confidence:.2f} join={join} "
            f"state={self.state} len={self.length} reason={self.reason_code}"
        )


def platform_quote(event):
    """Only an unambiguous platform Reply can supply a quoted author."""
    try:
        replies = [part for part in event.get_messages() if type(part).__name__ == "Reply"]
        if len(replies) == 1:
            part = replies[0]
            mid = str(getattr(part, "id", "") or "").strip()
            uid = str(getattr(part, "sender_id", "") or "").strip()
            if mid and uid:
                return mid, uid
    except (AttributeError, TypeError, ValueError):
        pass
    return None


def build_turn(
    history: list,
    *,
    text: str,
    author: str,
    author_name: str = "",
    session_key: str,
    bot_id: str = "",
    addressed: bool = False,
    now: float,
    mentions: tuple = (),
    message_id: str = "",
    quote: tuple[str, str] | None = None,
    background_limit: int = BACKGROUND_LIMIT,
):
    """用统御的台账造一个统御核心问卷认得的 TurnContext。

    优先沿用平台消息 ID。只有本条的真实 Reply 和 At 提供对象证据，
    不把台账的昵称当 ID，不根据正文猜测，也不由问卷决定发送目标。
    """
    from ..message_semantics import MessageSemantics
    from ..turn_decision import MessageSnapshot, TurnContext

    def snapshot(line, message_id: str) -> MessageSnapshot:
        return MessageSnapshot(
            message_id=message_id,
            author=str(getattr(line, "sender_id", "") or ""),
            text=str(getattr(line, "text", "") or ""),
            timestamp=getattr(line, "ts", None),
            author_name=str(getattr(line, "sender_name", "") or ""),
        )

    tail = list(history or ())[-max(1, int(background_limit)) :]
    trigger_id = str(message_id or "").strip() or TRIGGER_ID
    background = tuple(
        snapshot(line, str(getattr(line, "message_id", "") or "").strip() or f"bg{index}")
        for index, line in enumerate(tail)
    )
    semantics = None
    if quote and quote[0] != trigger_id:
        mid, uid = quote
        semantics = MessageSemantics(
            sender_id=author, sender_is_bot=bool(bot_id and author == bot_id),
            recipient_ids=mentions or (uid,), basis="mention" if mentions else "reply",
            certainty="explicit", evidence_message_id=mid, mentioned_user_ids=mentions,
            scenes=(), emotions=(), intent="", quoted_message_id=mid, quoted_author_id=uid,
        )
    trigger = MessageSnapshot(
        message_id=trigger_id,
        reply_to=semantics.quoted_message_id if semantics else "",
        semantics=semantics,
        author=str(author or ""),
        text=str(text or ""),
        timestamp=now,
        author_name=str(author_name or ""),
        mentioned_users=tuple(str(item) for item in (mentions or ()) if str(item)),
    )
    return TurnContext(
        session_key=str(session_key or ""),
        author=str(author or ""),
        text=str(text or ""),
        messages=(trigger,),
        background=background,
        epoch=0,
        revision=0,
        started_at=now,
        explicit=bool(addressed),
        wake_kind="at" if addressed else "legacy",
        bot_id=str(bot_id or ""),
        snapshot_at=now,
    )


async def ask(
    call,
    turn,
    *,
    persona_prompt: str = "",
    presence: str = "sensible",
    previous_state: str = "observing",
    observations: dict | None = None,
    min_confidence: float = 0.6,
    join_floor: float = 0.7,
    timeout: float = 10.0,
    discussion=None,
):
    """问一次统御核心问卷。返回 (decision, answers)；任何失败返回 None，由调用方兜底。

    ``call(system, user)`` 是注入的传输层，和 planner 一样——这样离线单测不必有 astrbot。
    """
    from .. import jev_decision as jd
    from ..llm_decision import parse_answers, split_decision_payload

    state = jd.build_state(
        turn,
        persona_prompt=persona_prompt,
        presence=presence,
        previous_state=previous_state,
        observations=observations,
    )
    questions = jd.build_questions(turn)
    state = jd.bound_request_state(state, questions)
    if discussion is not None:
        state, questions = discussion.extend(state, questions)
    system_prompt, prompt = split_decision_payload(state, questions)
    output = await asyncio.wait_for(call(system_prompt, prompt), timeout)
    answers = parse_answers(output, questions)
    decision = jd.decision_from_answers(
        turn,
        answers,
        min_confidence=float(min_confidence),
        join_floor=float(join_floor),
    )
    if discussion is not None:
        discussion.resolve(answers)
    return decision, answers


def _answer_float(answers: dict, key: str, field: str) -> float | None:
    raw = answers.get(key)
    if not isinstance(raw, dict):
        return None
    value = raw.get(field)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if value != value or not 0.0 <= value <= 1.0:
        return None
    return value


def map_intent(decision, answers: dict, *, thread=None, fallback=None, text_len: int = 0) -> ModelIntent:
    """统御核心判决 → 统御 Intent。纯函数，不碰网络也不碰状态。

    weight 只缩放概率墙，不改硬门槛——这条是 gate 的既有契约，模型意见也不能例外。
    「值不值得接」不该把「有没有劲」推翻。
    """
    answers = answers if isinstance(answers, dict) else {}
    action = str(getattr(decision, "action", "") or "")
    length = str(getattr(decision, "length", "") or "")
    reason_code = str(getattr(decision, "reason_code", "") or "")
    state = str(getattr(decision, "state", "") or "")
    goal = str(getattr(decision, "response_goal", "") or "")

    confidence = _answer_float(answers, "action", "confidence") or 0.0
    join = _answer_float(answers, "join", "noul")

    act = ACT_BY_ACTION.get(action, jev.ACT_SILENT)
    if act == jev.ACT_REPLY and length == "detailed":
        act = jev.ACT_DEEP

    if act == jev.ACT_SILENT:
        weight = 0.0
    else:
        # 软唤醒路径不问 join，那时只有 action 置信度可用
        weight = confidence if join is None else confidence * join
        if thread is not None and getattr(thread, "foreign", False):
            weight *= FOREIGN_SCALE
        weight = max(0.0, min(1.0, weight))

    target = getattr(fallback, "target", "") or jev.DEFAULT_TARGET
    intent = jev.Intent(
        act=act,
        reason=reason_code or f"model_{action or 'unknown'}",
        target=target,
        weight=weight,
        length=int(text_len),
        state=state,
        reply_length=length,
        goal=goal,
        source="model",
    )
    return ModelIntent(
        intent=intent,
        action=action,
        confidence=confidence,
        join=join,
        state=state,
        length=length,
        reason_code=reason_code,
    )