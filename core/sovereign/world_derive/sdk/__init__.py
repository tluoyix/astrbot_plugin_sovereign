"""AstrBot Sovereign SDK v2 public interface."""

from __future__ import annotations

import sys

from .bus import EVENT_NAMES, MIDDLEWARE_NAMES, EventBus
from .config_schema import SECRET_MASK, ConfigSchemaManager
from .gateway import LLMGateway, TokenUsageRecord, estimate_tokens, extract_or_estimate_usage
from .hub import DynamicsHub, ExtensionHandle, get_hub, register_extension, reset_hub
from .panel import PanelRouter
from .slots import SlotRegistry
from .store import SQLiteStore
from .types import (
    BUILTIN_PROVIDER_ID,
    OFFICIAL_SLOTS,
    SDK_API_VERSION,
    ApiRoute,
    CapabilityInfo,
    IdleTickEvent,
    PersonaChangedEvent,
    ReplyContext,
    ReplyDraft,
    ReplySentEvent,
    SlotCandidate,
    SlotHealth,
    SlotSpec,
    TabSpec,
    TurnEvent,
)

if __name__ != "chat_dynamics.sdk":
    import types as _types

    _parent = sys.modules.setdefault("chat_dynamics", _types.ModuleType("chat_dynamics"))
    sys.modules["chat_dynamics.sdk"] = sys.modules[__name__]
    _parent.sdk = sys.modules[__name__]  # type: ignore[attr-defined]
    for _sub in ("types", "bus", "slots", "store", "gateway", "panel", "hub", "config_schema"):
        if (_mod := sys.modules.get(f"{__name__}.{_sub}")) is not None:
            sys.modules[f"chat_dynamics.sdk.{_sub}"] = _mod

__all__ = [
    "BUILTIN_PROVIDER_ID", "EVENT_NAMES", "MIDDLEWARE_NAMES", "OFFICIAL_SLOTS", "SDK_API_VERSION", "SECRET_MASK",
    "ApiRoute", "CapabilityInfo", "ConfigSchemaManager", "DynamicsHub", "EventBus", "ExtensionHandle", "IdleTickEvent",
    "LLMGateway", "PanelRouter", "PersonaChangedEvent", "ReplyContext", "ReplyDraft", "ReplySentEvent",
    "SQLiteStore", "SlotCandidate", "SlotHealth", "SlotRegistry", "SlotSpec", "TabSpec", "TokenUsageRecord",
    "TurnEvent", "estimate_tokens", "extract_or_estimate_usage", "get_hub", "register_extension", "reset_hub",
]
