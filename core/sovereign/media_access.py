"""Revalidate staged media against the same provider and SDK authority at dispatch."""

from __future__ import annotations

import asyncio
import copy
from types import SimpleNamespace

from .budget import attached
from .turn_authority import persona_key, policy


class Permit:
    """Keep only this asset's grant, never the original event or its whole turn."""

    def __init__(self, authority, name):
        self.name = name
        self.context = authority.ctx
        self.generation = authority.generation
        self.sender = authority.sender
        self.message = authority.mid
        self.manager = authority.manager
        self.policy = authority.policy
        self.persona = authority.persona
        self.row = authority.tools.get(name)
        self.voice = None
        self.settings = None
        if not name:
            self.settings = copy.deepcopy(
                self.context.get_config(umo=authority.umo).get("provider_tts_settings") or {}
            )

    def live(self, core, event, budget, choice):
        if (getattr(core, "_closing", False) or core.context is not self.context
                or attached(event) is not budget or budget.media is not choice
                or budget.panel.owner is not core._turns.panel.owner
                or not budget.issued or not budget.language_ticket or not budget.panel.language_succeeded()
                or choice.trace != budget.language_ticket[0] or event.get_extra("sovereign_trace") != choice.trace
                or event.unified_msg_origin != budget.umo or event.get_sender_id() != self.sender
                or getattr(event.message_obj, "message_id", None) != self.message
                or getattr(core, "_persona_generation", None) != self.generation
                or getattr(event, "_sovereign_boundary_silence", False) or event.is_stopped()
                or self.context.get_llm_tool_manager() is not self.manager
                or not self.policy[0] or policy(self.context, event, budget.umo) != self.policy):
            return False
        if not self.name:
            return (self.settings.get("enable") is True
                    and self.context.get_config(umo=budget.umo).get("provider_tts_settings") == self.settings)
        if not self.row or not self.row[4]:
            return False
        from .turn_authority import tools_current
        return tools_current(core, self.manager, event, {self.name: self.row})

    async def check(self, core, event, budget, choice):
        if not self.live(core, event, budget, choice):
            return False
        if self.name:
            ctx = SimpleNamespace(context=SimpleNamespace(event=event))
            if await self.manager._check_tool_permission(self.name, ctx, self.row[5]) is not None:
                return False
        else:
            voice = await self.context.get_using_tts_provider_async(budget.umo)
            if voice is None or self.voice is not None and self.voice is not voice:
                return False
            self.voice = voice
        resolved = await self.context.persona_manager.resolve_selected_persona(
            umo=budget.umo, platform_name=event.get_platform_name()
        )
        return persona_key(resolved) == self.persona and self.live(core, event, budget, choice)


async def allowed(core, event, budget, choice):
    if choice is None or choice.permit is None:
        return False
    try:
        return await asyncio.wait_for(choice.permit.check(core, event, budget, choice), timeout=3)
    except Exception:
        return False


class FinalCheck:
    """A last check under the send lock. Do not retry, split, or re-execute a tool."""

    def __init__(self, core, event, prepared):
        self.core = core
        self.budget = attached(event)
        self.choice = self.budget.media
        self.result = event.get_result()
        self.before, self.component = prepared
        self.file = getattr(self.component, "file", None)
        self.claimed = False

    def matches(self, part):
        return (part is self.component or
                (bool(self.file) and type(part) is type(self.component) and getattr(part, "file", None) == self.file))

    def present(self, message):
        chain = getattr(message, "chain", message)
        return isinstance(chain, (list, tuple)) and any(self.matches(part) for part in chain)

    def fallback(self, message):
        chain = getattr(message, "chain", message)
        if not isinstance(chain, list):
            return False
        kept = [part for part in chain if not self.matches(part)]
        if self.choice.mode != "append" and len(kept) == 0:
            kept = self.before
        self.budget.panel.logic["media"] = "text_fallback"
        chain[:] = kept
        from astrbot.core.message.components import Plain
        return any(isinstance(part, Plain) and part.text.strip() for part in kept)

    async def approve(self, event, message):
        if self.claimed:
            return False
        self.claimed = True
        ok = await allowed(self.core, event, self.budget, self.choice)
        if (event.get_result() is not self.result or attached(event) is not self.budget
                or self.budget.media is not self.choice or event.is_stopped()
                or event.get_extra("sovereign_trace") != self.choice.trace):
            return False
        if not ok:
            return self.fallback(message)
        chain = getattr(message, "chain", message)
        return (isinstance(chain, (tuple, list))
                and sum(self.matches(part) for part in chain) == 1
                and getattr(self.component, "file", None) == self.file)
