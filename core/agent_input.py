"""Isolate the per-request event before any provider or host builder sees it."""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any

from .agent_timings import TimedHookTrace
from .platform_bridge import iter_message_components
from .private_original_input import build_original_input_resolver, is_private_message_event
from .reply_adaptation import split_prompt
from .reply_request_prompt import internal_reply

_SKIP_MEDIA_COPY = frozenset({"plain", "text", "at", "atall", "markdown", "mention"})


@dataclass(frozen=True)
class OwnedInput:
    event: Any
    private: bool
    managed: bool
    internal: bool
    poke_supported: bool
    hook_trace: TimedHookTrace | None
    captured_chains: list[Any]
    prompt: str
    adaptation_input: Any
    learning_packet: Any
    media_understand: bool
    context_images: tuple[Any, ...]
    visual_context: tuple[dict[str, Any], ...] = ()


def prepare_owned_input(
    event: Any, events: tuple[Any, ...], prompt: str, *,
    media_understand: bool = False, context_images: tuple[Any, ...] = (),
    deferred_reply_media: Any = None, on_stage: Any = None,
) -> OwnedInput:
    from astrbot.core.message.components import Plain

    if getattr(event, "_sovereign_strip_quote_media", False):
        media_understand = False
        context_images = ()
    private_owned = is_private_message_event(event)
    event_extras_src = getattr(event, "_extras", None)
    event_managed = bool(
        isinstance(event_extras_src, dict) and event_extras_src.get("_narrative_managed_v1")
    )
    # Copy the host event; building an agent must not mutate an event still used by other plugins.
    agent_event = copy.copy(event)
    # AstrMessageEvent stores per-event requests and flags in _extras.
    if hasattr(event, "_extras"):
        agent_event._extras = dict(event_extras_src or {})
        agent_event._extras.pop("provider_request", None)
        agent_event._extras.pop("visual_media_policy_v1", None)
    hook_trace = None
    if on_stage is not None and callable(getattr(getattr(agent_event, "trace", None), "record", None)):
        original_trace = agent_event.trace
        hook_trace = TimedHookTrace(original_trace, on_stage)
        agent_event.trace = hook_trace
        if getattr(agent_event, "span", None) is original_trace:
            agent_event.span = hook_trace
    if hasattr(event, "_temporary_local_files"):
        agent_event._temporary_local_files = []
    internal = internal_reply(event)
    agent_event._sovereign_owned_request = True
    agent_event._cd_reply_modes_v1 = True
    try:
        sender_id = str(event.get_sender_id() or "")
        group_id = str(event.get_group_id() or "")
        poke_supported = (
            not internal
            and event.get_platform_name() == "aiocqhttp"
            and sender_id.isascii()
            and sender_id.isdigit()
            and sender_id != str(event.get_self_id())
            and (not group_id or group_id.isascii() and group_id.isdigit())
            and callable(getattr(getattr(event, "bot", None), "call_action", None))
        )
    except (AttributeError, TypeError, ValueError):
        poke_supported = False
    agent_event._cd_reply_poke_supported_v1 = poke_supported

    def source_failure_sink():
        try:
            setattr(event, "_cd_native_memory_source_invalidated_v1", True)
        except Exception:
            pass

    agent_event._cd_native_memory_source_failure_sink_v1 = source_failure_sink
    agent_event.message_obj = copy.copy(event.message_obj)
    # A copied event must never inherit a self-asserted original-input
    # capability. Bind a fresh resolver to this exact private clone before
    # replacing its message with the planning prompt.
    for attr in (
        "_cd_owned_original_input_v1",
        "_cd_original_input_resolver_v1",
        "_dynamics_learning_private_scope_v1",
    ):
        try:
            delattr(agent_event, attr)
        except AttributeError:
            pass
    if private_owned and not event_managed:
        resolver = build_original_input_resolver(
            clone_event=agent_event,
            trigger_event=event,
            source_events=events,
        )
        agent_event._cd_owned_original_input_v1 = True
        if resolver is not None:
            agent_event._cd_original_input_resolver_v1 = resolver
    prompt, adaptation_input, learning_packet = split_prompt(prompt)
    visual_context = []
    if context_images:
        visual_context = [{
            "source_message_id": source.node.msg_id,
            "author_uid": source.node.user_id,
            "image_count": len(iter_message_components(source.event)),
        } for source in context_images]
        try:
            payload = json.loads(prompt)
        except (ValueError, TypeError):
            payload = {"request": prompt}
        if not isinstance(payload, dict):
            payload = {"request": prompt}
        payload["recent_image_context"] = visual_context
        prompt = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    agent_event.message_obj.message = [Plain(prompt)]
    # Strong-address / L2 understand: copy image/voice/file onto the owned agent event
    # so the host builder can fill image_urls / audio_urls.
    if media_understand:
        for raw in events or (event,):
            if getattr(raw, "_sovereign_strip_quote_media", False):
                continue
            for component in iter_message_components(raw):
                if type(component).__name__.lower() in _SKIP_MEDIA_COPY:
                    continue
                agent_event.message_obj.message.append(component)
    for source in context_images:
        agent_event.message_obj.message.extend(iter_message_components(source.event))
    media_understand = media_understand or bool(context_images)
    agent_event.message_str = prompt
    agent_event._result = None  # exclusive stop belongs to the original event, not this owned agent
    agent_event.continue_event()
    # The original suppresses the host's duplicate default Agent. This
    # private clone still needs the SDK's normal media preprocessing.
    setter = getattr(agent_event, "should_call_llm", None)
    if callable(setter):
        setter(False)
    else:
        agent_event.call_llm = False
    captured_chains = []

    async def capture_send(message):
        captured_chains.append(message)

    agent_event.send = capture_send
    agent_event._cd_original_user_text_v1 = "\n".join(
        str(getattr(raw, "message_str", "") or "") for raw in (events or (event,))
    )[:4000]
    return OwnedInput(
        event=agent_event, private=private_owned, managed=event_managed,
        internal=internal, poke_supported=poke_supported, hook_trace=hook_trace,
        captured_chains=captured_chains, prompt=prompt, adaptation_input=adaptation_input,
        learning_packet=learning_packet, media_understand=media_understand,
        context_images=context_images, visual_context=tuple(visual_context),
    )
