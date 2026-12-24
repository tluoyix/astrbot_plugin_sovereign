"""Integration ownership for the deployed four-plugin installation."""
from __future__ import annotations

from .catalog import companion_access, companion_snapshot, find_companion


class IntegrationRegistry:
    def __init__(self, context=None, *, owner=None):
        self.context = context
        self.owner = owner

    def allows_notification(self, name, scope):
        if name != "livingmemory":
            return True
        if getattr(self.owner, "_shutting_down", False) or not isinstance(scope, dict):
            return None
        return companion_access(self.context, name, scope.get("umo"))

    def narrative_provider(self, name: str):
        # Old journal labels identify a protocol, never a plugin to auto-discover.
        if name == "livingmemory":
            return find_companion(self.context, name)
        if self.owner is None or getattr(self.owner, "_shutting_down", False):
            return None
        if name == "dynamics_horizons":
            from .dynamics_horizons import provider
            return provider(self.owner)
        # The built-in clock does not implement advance/ingest_events. Do not
        # enable the legacy managed dialogue or dispatch historical writes to it.
        if name not in ("worldbook", "self_learning"):
            return None
        attr = "internal_world" if name == "worldbook" else "internal_learning"
        instance = getattr(getattr(self.owner, "sovereign", None), attr, None)
        if instance is None:
            return None
        try:
            data = instance.get_dynamics_capabilities()
            role = "character" if name == "worldbook" else "social"
            version = data["capabilities"][role]
            if (type(data["schema_version"]) is int and data["schema_version"] == 1
                    and type(version) is int and version == 1
                    and data["enabled"] is True and data["ready"] is True):
                return instance
        except Exception:
            pass
        return None

    def plugin_inventory(self):
        data = companion_snapshot(self.context)
        core = getattr(self.owner, "sovereign", None)
        internal = []
        for key, label in (("learning", "学习"), ("horizons", "见闻"), ("world", "世界")):
            module = getattr(core, "internal_" + key, None)
            state = "missing" if module is None else "loading"
            if module is not None:
                if getattr(module, "closed", False) or getattr(module, "config", {}).get("enabled", True) is False:
                    state = "disabled"
                elif getattr(module, "ready", False) is True:
                    state = "ready"
            internal.append({"id": key, "name": label, "state": state})
        data["internal"] = internal
        return data
