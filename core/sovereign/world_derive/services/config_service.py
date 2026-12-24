"""Live config management via vendored SDK `ConfigSchemaManager` (horizons templates excluded)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from ..sdk import ConfigSchemaManager
from ..store import WorldSQLiteStore

PKG_ROOT = Path(__file__).resolve().parent.parent
CONFIG_SCHEMA_PATH = PKG_ROOT / "config_schema.json"
LEGACY_CONF_SCHEMA_PATH = PKG_ROOT / "_conf_schema.json"


def _load_legacy_schema() -> dict[str, Any]:
    if not LEGACY_CONF_SCHEMA_PATH.is_file():
        return {}
    return json.loads(LEGACY_CONF_SCHEMA_PATH.read_text(encoding="utf-8-sig"))


class WorldConfigService:
    """Schema-driven config manager backed by the vendored `ConfigSchemaManager` & SQLite."""

    def __init__(
        self,
        store: WorldSQLiteStore,
        initial_config: dict[str, Any] | None = None,
        on_apply: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.store = store
        self.manager = ConfigSchemaManager.from_file(CONFIG_SCHEMA_PATH)
        self.legacy_schema = _load_legacy_schema()
        self.defaults = self.manager.defaults()
        self._on_apply = on_apply
        self._base = self.manager.normalize(dict(initial_config or {}))

    def effective(self) -> dict[str, Any]:
        stored = self.store.get_config_overrides()
        return self.manager.normalize({**self._base, **stored}, existing=self._base)

    def payload(self) -> dict[str, Any]:
        api_data = self.manager.to_api_payload(self.effective())
        api_data["schema"] = self.legacy_schema
        return api_data

    def update(self, incoming: dict[str, Any]) -> dict[str, Any]:
        cur = self.effective()
        if "timezone" in incoming and str(incoming["timezone"] or "").strip():
            ZoneInfo(str(incoming["timezone"]).strip())
        merged = self.manager.merge_patch(cur, incoming)
        self.store.save_config_overrides(merged)
        if self._on_apply is not None:
            self._on_apply(merged)
        return self.payload()

    def reset(self, group_id: str | None = None) -> dict[str, Any]:
        cur = self.effective()
        updated = self.manager.reset_group(cur, group_id or None)
        if not group_id:
            self._base = self.manager.defaults()
            self.store.save_config_overrides({})
        else:
            self.store.save_config_overrides(updated)
        if self._on_apply is not None:
            self._on_apply(updated)
        return self.payload()