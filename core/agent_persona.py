"""Read the selected persona independently of the deferred agent builder."""
from __future__ import annotations

import hashlib
import json
from typing import Any, Callable

from .turn_decision import PersonaSnapshot


async def read_persona_snapshot(
    context: Any, event: Any, *, touch: Callable[[str, str, Any], None] | None = None,
) -> PersonaSnapshot:
    umo = event.unified_msg_origin
    mgr = context.conversation_manager
    cid = await mgr.get_curr_conversation_id(umo)
    conv = await mgr.get_conversation(umo, cid) if cid else None
    if touch is not None and conv is not None:
        touch(umo, cid, getattr(conv, "history", None))
    settings = context.get_config(umo=umo).get("provider_settings", {})
    resolver = getattr(context.persona_manager, "resolve_selected_persona", None)
    if callable(resolver):
        persona_id, persona, _, _ = await resolver(
            umo=umo,
            conversation_persona_id=getattr(conv, "persona_id", None),
            platform_name=event.get_platform_name(),
            provider_settings=settings,
        )
    else:
        # Mirror 4.16 host order: session force > conversation > default.
        # "[%None]" is an explicit empty persona, not a missing value.
        from astrbot.core import sp

        service = await sp.get_async(scope="umo", scope_id=umo, key="session_service_config", default={})
        persona_id = service.get("persona_id")
        if not persona_id:
            persona_id = getattr(conv, "persona_id", None) if conv else None
            if persona_id == "[%None]":
                pass
            elif persona_id is None:
                persona_id = settings.get("default_personality")
        persona = next((p for p in context.persona_manager.personas_v3 if p["name"] == persona_id), None)
    prompt = str(persona.get("prompt", "")) if persona else ""
    body = json.dumps(
        {"cid": cid or "", "persona_id": persona_id, "persona": persona},
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return PersonaSnapshot(hashlib.sha256(body.encode()).hexdigest(), str(cid or ""), str(persona_id or ""), prompt)
