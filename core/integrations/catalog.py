"""Read-only inventory for the three companions of Sovereign."""
from __future__ import annotations

from dataclasses import dataclass
from inspect import isawaitable, iscoroutine
from typing import Any


@dataclass(frozen=True)
class Companion:
    key: str
    title: str
    role: str
    settings: str
    methods: tuple[str, ...]
    config_group: str


COMPANIONS = (
    Companion("fish_heart", "鱼的心", "公开情绪和作息快照",
              "在鱼的心设置情绪与作息，在统御核心选择是否参考公开状态。",
              ("emotion_snapshot", "sleep_snapshot"), "narrative"),
    Companion("livingmemory", "LivingMemory", "长期记忆召回与反思",
              "在 LivingMemory 管理长期记忆、模型与存储。由宿主分发原生钩子。",
              ("handle_memory_recall", "handle_memory_reflection"), "memory"),
    Companion("visual_media", "视觉工坊", "表情、图片与生图",
              "在视觉工坊管理图库和生成服务。逻辑区通过宿主授权的标准工具按需调用。",
              (), "media"),
)


def _value(item: Any, key: str, default: Any = None) -> Any:
    return item.get(key, default) if isinstance(item, dict) else getattr(item, key, default)


def _entries(context):
    getter = getattr(context, "get_all_stars", None)
    if not callable(getter):
        return []
    stars = getter()
    if isawaitable(stars):
        if iscoroutine(stars):
            stars.close()
        raise TypeError("expected synchronous registration metadata")
    return list(stars.items()) if isinstance(stars, dict) else [("", star) for star in (stars or ())]


def _matches(key, item, name):
    expected = "astrbot_plugin_" + name
    # AstrBot may also register an uninstantiated Star base class in the same module.
    if (_value(item, "star_cls_type") is not None and not _value(item, "name")
            and not _value(item, "root_dir_name") and _value(item, "module") is None
            and all(_value(item, field) is None for field in ("star_cls", "star", "plugin"))):
        return False
    names = (key, _value(item, "name"), _value(item, "root_dir_name"), _value(item, "module_path"))
    return any(isinstance(value, str) and expected in value.split(".") for value in names)


def _resolve(entries, spec):
    matches = [(k, item) for k, item in entries if _matches(k, item, spec.key)]
    active = {}
    for _, item in matches:
        if _value(item, "activated", True) is not True or _value(item, "enabled", True) is not True:
            continue
        obj = next((value for field in ("star_cls", "star", "plugin")
                    if (value := _value(item, field)) is not None and not isinstance(value, type)), None)
        active[id(obj) if obj is not None else id(item)] = (item, obj)
    if len(active) != 1:
        state = "conflict" if active else "disabled" if matches else "missing"
        return None, state, "", []
    item, obj = next(iter(active.values()))
    version = _value(item, "version", "")
    version = version[:80] if isinstance(version, str) else ""
    if obj is not None and getattr(obj, "enabled", True) is False:
        return None, "disabled", version, []
    if obj is None or any(getattr(obj, k, False) is True for k in ("_terminating", "_shutting_down", "_closed", "closed")):
        return None, "loading", version, []
    if getattr(getattr(obj, "initializer", None), "is_initialized", True) is False:
        return None, "loading", version, []
    missing = [m for m in spec.methods if not callable(getattr(obj, m, None))]
    return obj, "partial" if missing else "ready", version, missing


def find_companion(context, name):
    """Resolve only an exact, enabled owner. Do not retain objects across reloads."""
    spec = next((s for s in COMPANIONS if s.key == name), None)
    if spec is None:
        return None
    try:
        instance, status, _, _ = _resolve(_entries(context), spec)
        return instance if status == "ready" else None
    except Exception:
        return None


def companion_snapshot(context):
    """Inspect declared interfaces without calling recall, generation or emotion reads."""
    try:
        entries = _entries(context)
    except Exception:
        entries = None
    rows = []
    for spec in COMPANIONS:
        try:
            _, state, version, missing = _resolve(entries, spec) if entries is not None else (None, "error", "", [])
        except Exception:
            state, version, missing = "error", "", []
        name = "astrbot_plugin_" + spec.key
        rows.append(dict(id=spec.key, name=spec.title, plugin=name,
                         providers=[name] if state not in ("missing", "error") else [],
                         version=version, state=state, required=False, role=spec.role, settings=spec.settings,
                         config_group=spec.config_group, missing_methods=missing))
    return dict(schema_version=1, companions=rows, blocking=[])


def companion_access(context, key, umo):
    """True for an authorized session, False for a denial, None when unavailable."""
    if not isinstance(umo, str) or not umo.strip():
        return False
    name = "astrbot_plugin_" + key
    try:
        cfg = context.get_config(umo=umo)
        if isawaitable(cfg):
            if iscoroutine(cfg):
                cfg.close()
            return None
        allowed = cfg.get("plugin_set", ["*"])
        denied = cfg.get("disabled_plugins", [])
        if not isinstance(allowed, (list, tuple)) or not isinstance(denied, (list, tuple)):
            return None
        return (list(allowed) == ["*"] or name in allowed) and name not in denied
    except Exception:
        return None
