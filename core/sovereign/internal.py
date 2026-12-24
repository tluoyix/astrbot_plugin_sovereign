"""Fresh, local ownership checks for the three embedded subsystems."""

from __future__ import annotations


def owner(context):
    """Resolve only the registered Sovereign host, never a role-compatible peer."""
    from ...series_panels import SOVEREIGN_ID, find_plugin_owner

    try:
        plugin = find_plugin_owner(context, SOVEREIGN_ID)
        return None if getattr(plugin, "_shutting_down", False) else plugin
    except Exception:
        return None


def _ready(plugin):
    return (getattr(plugin, "ready", False) is True and not getattr(plugin, "closed", True)
            and getattr(plugin, "config", {}).get("enabled", True) is True)


def learning(core):
    learner = getattr(core, "internal_learning", None)
    engine = getattr(learner, "engine", None)
    if (engine is not None and not getattr(engine, "closed", False) and _ready(learner)
            and callable(getattr(learner, "get_learning_context", None))):
        return learner
    return None


def world(core):
    current = getattr(core, "internal_world", None)
    if (_ready(current) and getattr(current, "world", None) is not None
            and callable(getattr(current, "get_character_context", None))
            and callable(getattr(current, "get_snapshot", None))):
        return current
    return None
