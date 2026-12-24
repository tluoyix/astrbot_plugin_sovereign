"""统御核心 · 参与否决（小模型细判）。

本地门控放宽做粗筛后，这里做细判：带心情+记忆判「这一轮是否想开口」。
MaiBot 风味的自主参与判断——不是统御核心那种受限枚举问卷，模型自由判想不想。

权力边界（B0）：只降级，不授权。只能把门控已放行的轮否成沉默，
绝不能把门控拒绝的轮复活。最终授权权永远在本地门控。

失败取向：超时/异常/返回不合法 → 不否决（放行，门控判决照旧）。
这是参与细判不是安全闸——安全由隐私/冷却/能量底线硬否决兜（它们 fail-closed）。
细判模型挂了不该让当前角色静默，门控已授权就照说。

真正调 LLM 的活交给注入进来的 ``call``，本模块不 import astrbot，可脱框架单测。
"""

from __future__ import annotations

import asyncio
import json
import re

PROMPT_SYSTEM = (
    "你是当前角色的参与判断器。只判这一轮你想不想开口，不管怎么说、不写回复。\n"
    "看你的心情、记得的事、群里最近聊的，自主判断：这一轮值得你接吗？\n"
    "没什么可补的、纯附和、不想掺和 → 不开口。有真实观点、新角度、想接的话 → 开口。\n"
    '只输出一个 JSON 对象，不要解释、不要 markdown 围栏：\n'
    '{"speak": true 或 false, "reason": "一句话理由，不超过30字"}'
)

MAX_RECENT_LINES = 12
MAX_LINE_CHARS = 120


def build_user_prompt(
    *,
    state_lines: list[str],
    recent_lines: list[str],
    trigger: str = "",
    self_name: str = "",
    members: list[str] | None = None,
    memory_hint: str = "",
) -> str:
    parts: list[str] = []
    if self_name:
        parts.append(f"你的名字：{self_name}")
    if state_lines:
        parts.append("你此刻的心情：\n" + "\n".join(f"- {x}" for x in state_lines))
    if memory_hint:
        parts.append(f"你记得的相关的事：{_clip(memory_hint, 200)}")
    if members:
        parts.append("在场的人：\n" + "\n".join(f"- {x}" for x in members))
    if trigger:
        parts.append(f"触发这一轮的消息：{_clip(trigger, MAX_LINE_CHARS)}")
    if recent_lines:
        tail = recent_lines[-MAX_RECENT_LINES:]
        parts.append("最近的群聊：\n" + "\n".join(f"- {_clip(x, MAX_LINE_CHARS)}" for x in tail))
    parts.append("只输出 JSON。")
    return "\n\n".join(parts)


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit].rstrip()


_JSON_OBJ = re.compile(r"\{.*\}", re.S)
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.I)


def extract_json(text: str) -> dict | None:
    if not text:
        return None
    raw = _FENCE.sub("", str(text).strip())
    match = _JSON_OBJ.search(raw)
    if not match:
        return None
    try:
        parsed = json.loads(match.group(0))
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


async def judge(
    call,
    *,
    state_lines: list[str] | None = None,
    recent_lines: list[str] | None = None,
    trigger: str = "",
    self_name: str = "",
    members: list[str] | None = None,
    memory_hint: str = "",
    max_tokens: int = 120,
    timeout: float = 6.0,
) -> tuple[bool, str]:
    """返回 (veto, reason)。veto=True 否成沉默；False 放行。

    任何失败 → (False, 'veto_<err>')：不否决，门控判决照旧（fail-open）。
    ``call`` 是 ``async (system, user, max_tokens) -> str``。
    """
    user = build_user_prompt(
        state_lines=list(state_lines or []),
        recent_lines=list(recent_lines or []),
        trigger=trigger,
        self_name=self_name,
        members=list(members or []),
        memory_hint=memory_hint,
    )
    if call is None:
        return False, "veto_unavailable"
    try:
        raw = await asyncio.wait_for(call(PROMPT_SYSTEM, user, max_tokens), timeout=timeout)
    except asyncio.TimeoutError:
        return False, "veto_timeout"
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        return False, f"veto_error:{type(exc).__name__}"

    payload = extract_json(raw)
    if payload is None or "speak" not in payload:
        return False, "veto_bad_json"
    speak = bool(payload.get("speak"))
    reason = str(payload.get("reason") or "")[:30]
    if not speak:
        return True, reason or "veto_silent"
    return False, reason or "veto_speak"
