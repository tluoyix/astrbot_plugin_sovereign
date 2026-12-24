"""Read fixed persona axes for traces. The live path never calls a projection model."""
from __future__ import annotations

from typing import Any

SCHEMA_VERSION = 1
CACHE_KEY = "chat_dynamics_persona_axes_v1"
MAX_CACHE_ENTRIES = 128
MAX_IN_FLIGHT = 4
AXIS_NAMES = ("chattiness", "warmth", "formality", "humour", "initiative", "boundary")


def validated_axes(data: Any) -> dict[str, int] | None:
    """Select bounded numeric values only. Do not serialize unrelated user data."""
    if not isinstance(data, dict):
        return None
    out: dict[str, int] = {}
    for name in AXIS_NAMES:
        value = data.get(name)
        if isinstance(value, bool):
            continue
        if isinstance(value, (int, float)) and 0 <= value <= 4:
            out[name] = int(round(float(value)))
    return out or None


async def load_cached(backend: Any, fingerprint: str) -> dict[str, int] | None:
    """Read the existing fingerprint entry without modifying shared storage."""
    if not fingerprint:
        return None
    cache = await backend.get_kv_data(CACHE_KEY, {})
    if not isinstance(cache, dict):
        return None
    hit = cache.get(fingerprint)
    if not isinstance(hit, dict):
        return None
    schema = hit.get("schema", SCHEMA_VERSION)
    if type(schema) is not int or schema != SCHEMA_VERSION:
        return None
    return validated_axes(hit.get("axes"))
