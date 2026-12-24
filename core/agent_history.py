"""Owned reply history. The caller holds the host session lock through commit."""
from __future__ import annotations

import asyncio
import copy
import inspect
from dataclasses import dataclass, field
from typing import Any


@dataclass
class AgentOutput:
    text: str
    conversation_id: str
    base_history: str
    history: list[dict]
    tool_count: int = 0
    chains: list[Any] = field(default_factory=list)
    # Index immediately after the actual request, before tools can inject users.
    turn_start: int | None = None
    media_events: tuple[Any, ...] = ()
    native_memory_validator: Any = field(default=None, repr=False, compare=False)
    native_memory_event: Any = field(default=None, repr=False, compare=False)
    completion_task: Any = field(default=None, repr=False, compare=False)
    stream_prefix: str = field(default="", repr=False, compare=False)
    reply_mode: str = ""
    requested_reply_mode: str = ""
    reply_reason: str = ""
    narration: str = ""
    poke_target_uid: str = ""
    llm_response: Any = field(default=None, repr=False, compare=False)

    async def native_sources_current(self, candidate_event=None) -> bool:
        if (
            self.native_memory_event is not None
            and candidate_event is not None
            and candidate_event is not self.native_memory_event
        ):
            return False
        validator = self.native_memory_validator
        if validator is None:
            return True
        if not callable(validator):
            return False
        try:
            result = validator()
            if not inspect.isawaitable(result):
                return False
            return await result is True
        except asyncio.CancelledError:
            raise
        except Exception:
            return False


def _reasoning_parts(content: Any) -> list[dict]:
    """Think parts a Responses replay must keep. Unsent prose is not one of them."""
    if not isinstance(content, list):
        return []
    kept = []
    for part in content:
        if not isinstance(part, dict) or part.get("type") != "think":
            continue
        if part.get("encrypted") or str(part.get("think") or "").strip():
            kept.append(part)
    return kept


def history_with_delivered_reply(history: list[dict], delivered: str, *, turn_start: int | None = None) -> list[dict]:
    """Drop unsent assistant prose and keep the reasoning items the next call replays.

    A tool-call turn stores reasoning on that assistant message, beside the calls.
    The final visible reply keeps only the reasoning from the last non-tool draft.
    """
    history = copy.deepcopy(history)
    new_start = (
        turn_start
        if turn_start is not None
        else next(
            (i + 1 for i in range(len(history) - 1, -1, -1) if history[i].get("role") == "user"),
            len(history),
        )
    )
    final_reasoning: list[dict] = []
    for msg in history[new_start:]:
        if msg.get("role") != "assistant":
            continue
        reasoning = _reasoning_parts(msg.get("content"))
        if msg.get("tool_calls"):
            msg["content"] = reasoning if reasoning else ""
        else:
            if reasoning:
                final_reasoning = reasoning
            msg["content"] = None
    # Earlier turns may contain host-specific entries without content.
    history[new_start:] = [
        item for item in history[new_start:]
        if item.get("role") != "assistant" or item.get("tool_calls")
    ]
    if final_reasoning:
        history.append(
            {
                "role": "assistant",
                "content": [*final_reasoning, {"type": "text", "text": delivered}],
            }
        )
    else:
        history.append({"role": "assistant", "content": delivered})
    return history


async def commit_delivered_reply(manager: Any, umo: str, output: AgentOutput, delivered: str) -> bool:
    """Reject stale snapshots before retaining media or replacing host history."""
    cid = output.conversation_id
    if await manager.get_curr_conversation_id(umo) != cid:
        return False
    conversation = await manager.get_conversation(umo, cid)
    if not conversation or str(conversation.history) != output.base_history:
        return False
    history = history_with_delivered_reply(output.history, delivered, turn_start=output.turn_start)
    for raw in output.media_events:
        raw._sovereign_media_archive.retain(raw, umo, cid)
    await manager.update_conversation(umo, cid, history=history)
    return True
