"""Opt-in early text for the retired SDK builder contract only."""
from __future__ import annotations

import json
from dataclasses import dataclass

from .bridge_tools import BridgeTools, group_scope

from .agent_history import AgentOutput
from .member_boundary import BoundaryCancelled
from .reply_request_prompt import internal_reply


POKE_BLOCKED = ("get_dynamics_world_state", "capture_cabin_postcard")


def _social_request(event):
    try:
        planning = json.loads(event.message_obj.message[0].text)
    except (ValueError, TypeError, AttributeError, IndexError, KeyError, RecursionError):
        return False
    if not isinstance(planning, dict):
        return False
    signals = planning.get("turn_signals")
    intent = signals.get("intent") if isinstance(signals, dict) else None
    if not isinstance(intent, str):
        understanding = planning.get("interaction_understanding")
        communication = understanding.get("communication_intent") if isinstance(understanding, dict) else None
        intent = communication.get("choice") if isinstance(communication, dict) else None
    plan = planning.get("response_plan")
    return ((isinstance(plan, dict) and plan.get("action") in ("acknowledge", "close"))
            or intent in ("sharing", "venting", "support", "banter", "affection"))


@dataclass(frozen=True, init=False)
class LegacyGroupTools(BridgeTools):
    """Only constructed inside a verified deferred builder for an opted-in group."""
    scope: str

    def __init__(self, scope):
        super().__init__(False, True)
        object.__setattr__(self, "scope", scope)

    def configure(self, event, values, field_names):
        # In 4.29.4 reset(skills_like) returns before binding user history if
        # hooks or poke filtering leave zero tools. Choose once before build.
        values["provider_settings"] = dict(values["provider_settings"], tool_schema_mode="full")
        if "tool_schema_mode" in field_names:
            values["tool_schema_mode"] = "full"

    def start(self, request, runner, event, source, **conditions):
        if getattr(event, "unified_msg_origin", None) != self.scope:
            return None
        return LegacyBridgeStream.start(self, request, runner, event, source, **conditions)


class LegacyBridgeStream:
    """One request, one callback, one confirmed prefix or ordinary final delivery."""

    @classmethod
    def start(cls, policy, request, runner, event, source, **conditions):
        scope = getattr(source, "unified_msg_origin", "")
        if (not group_scope(scope)
                or scope != getattr(event, "unified_msg_origin", None)):
            return None
        stream = policy.begin_stream(request, runner, event, **conditions)
        if stream is None:
            return None
        return cls(policy, request, runner, event, source, scope, stream, conditions)

    def __init__(self, policy, request, runner, event, source, scope, stream, conditions):
        self.policy, self.request, self.runner = policy, request, runner
        self.event, self.source, self.scope = event, source, scope
        self.stream, self.conditions = stream, conditions
        self.partial = None

    def _allowed(self):
        # A deferred reset may replace the request, restore discovery tools or
        # populate media. Never assume that the pre-reset empty lists survived.
        req, runner = self.request, self.runner
        return (not self.stream.disabled
                and not internal_reply(self.event)
                and self.scope == getattr(self.event, "unified_msg_origin", None)
                and self.scope == getattr(self.source, "unified_msg_origin", None)
                and all(getattr(runner, key, None) is None or getattr(runner, key) is req
                        for key in ("req", "request"))
                and not any(getattr(req, key, None) for key in ("image_urls", "audio_urls", "tool_calls_result"))
                and self.policy.stream_allowed(req, runner, self.event, **self.conditions))

    def after_reset(self):
        self.runner.streaming = self._allowed()
        return self.runner.streaming

    async def observe(self, item, *, current, persona, native, boundary, registry, base_history, user_text):
        from .agent_bridge import AgentBridgeUnavailable, PersonaChanged

        if self.stream.disabled:
            return
        if item.type in ("tool_direct_result", "tool_call", "tool_result") or not self._allowed():
            self.stream.disabled = True
            return
        if item.type != "streaming_delta" or self.partial is not None:
            return
        prefix = self.stream.feed(item.data.get("chain"))
        if not prefix:
            return

        async def validate():
            if not await current(self.source, persona):
                raise PersonaChanged()
            if native is not None and await native() is not True:
                raise BoundaryCancelled("native_memory_source_invalidated")
            await boundary()
            for event in (self.event, self.source):
                stopped = getattr(event, "is_stopped", False)
                if (stopped() if callable(stopped) else stopped) is True:
                    raise BoundaryCancelled("stream_request_stopped")
            return self._allowed()

        async def receipt_current():
            try:
                return await validate()
            except (BoundaryCancelled, PersonaChanged):
                return False

        if not await validate():
            self.stream.disabled = True
            return
        history = json.loads(base_history or "[]")
        if not isinstance(history, list):
            raise AgentBridgeUnavailable("invalid_stream_history")
        history.append({"role": "user", "content": user_text})
        self.partial = AgentOutput(
            prefix, str(self.request.conversation.cid), base_history, history, turn_start=len(history),
            native_memory_validator=receipt_current, native_memory_event=self.source, stream_prefix=prefix,
        )
        if registry is not None:
            registry.seal()
        await self.conditions["partial"](self.partial)

    def finalize(self, output):
        from .agent_bridge import AgentBridgeUnavailable

        partial = self.partial
        if partial is None:
            return output
        start = output.turn_start if output.turn_start is not None else 0
        if (not self._allowed() or output.chains or any(m.get("tool_calls") for m in output.history[start:])
                or output.conversation_id != partial.conversation_id
                or not output.text.startswith(partial.stream_prefix)):
            raise AgentBridgeUnavailable("stream_final_changed")
        # Preserve the object already handed to the delivery task, including
        # its completion future. Carry the final source guard along as well.
        initial_check = partial.native_memory_validator

        async def current():
            return await output.native_sources_current(self.source) and await initial_check()

        partial.native_memory_validator = current
        for key in ("text", "history", "turn_start", "tool_count", "media_events", "llm_response",
                    "reply_mode", "requested_reply_mode", "reply_reason", "narration", "poke_target_uid"):
            setattr(partial, key, getattr(output, key))
        return partial
