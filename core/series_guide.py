"""Group-facing /核心菜单 feature card and /核心菜单 自检 health summary builders."""

from __future__ import annotations

import inspect
from typing import Any

from .series_hub import CORE_SERIES_PLUGINS, build_series_health

_INTERNAL_COMMANDS = (
    ("internal_learning", "群聊学习", "/我的印象 · /群黑话 · /纠正黑话 · /习惯纠偏 · /学习静音"),
    ("internal_horizons", "角色见闻", "/安利 · /共读进度 · /见闻退订 · /见闻恢复"),
    ("internal_world", "角色世界", "/世界手账 — 查看角色今日近况"),
)


def _scope_enabled(owner: Any, scope: str) -> bool | None:
    """Unknown group scope must not be displayed as an enabled group."""
    getter = getattr(owner, "get_series_scope_status", None)
    if not callable(getter) or inspect.iscoroutinefunction(getter):
        return None
    try:
        raw = getter(scope)
        if inspect.iscoroutine(raw):
            raw.close()
        if isinstance(raw, dict) and type(raw.get("enabled")) is bool:
            return raw["enabled"]
    except Exception:
        return None
    return None


def build_group_ecosystem_card(plugin: Any, *, umo: str = "", group_id: str = "", is_admin: bool = False) -> str:
    """Build the C-end /核心菜单 feature discovery card reflecting active modules in this group."""
    from .. import series_panels
    from .series_hub import SOVEREIGN_ID, _takeover_state_for_umo

    scope = umo or group_id
    enabled_sections = []
    paused_names = []
    independent = []
    enabled, _ = _takeover_state_for_umo(plugin, scope)
    if enabled:
        enabled_sections.append("【对话主控】\n  · /停止回复 — 立即停止尚未发给你的回复\n  · /核心菜单 — 查看本群功能")
        core = getattr(plugin, "sovereign", None)
        for key, label, commands in _INTERNAL_COMMANDS:
            owner = getattr(core, key, None)
            if not getattr(owner, "ready", False) or getattr(owner, "closed", False):
                continue
            if key == "internal_world":
                config = getattr(owner, "config", {}) or {}
                sessions = config.get("narrative_sessions") or ()
                available = config.get("enabled", True) and (not sessions or scope in sessions)
            else:
                available = _scope_enabled(owner, scope)
            if available:
                enabled_sections.append(f"【{label} · 内置】\n  · {commands}")
    else:
        paused_names.append("对话主控")
    for pid, label, _, _ in CORE_SERIES_PLUGINS:
        if pid == SOVEREIGN_ID:
            continue
        owner = series_panels.find_plugin_owner(getattr(plugin, "context", None), pid)
        if owner is None:
            continue
        active = _scope_enabled(owner, scope)
        if active is False:
            paused_names.append(label)
        elif active is None:
            independent.append(label)
        else:
            enabled_sections.append(f"【{label}】本群已启用")

    header = "✨ 【统御核心 · 本群功能】"
    parts = [header]
    if enabled_sections:
        parts.append("\n\n".join(enabled_sections))
    else:
        parts.append("本群目前尚未开启任何功能模块。")
        if is_admin:
            parts.append("管理员可发送 `/核心管理 on` 一键开启本群对话主控，或在 Web 面板「快速引导」中批量启用。")

    footer_bits: list[str] = []
    if paused_names:
        footer_bits.append(f"已安装但本群未启用：{'、'.join(paused_names)}")
    if independent:
        footer_bits.append(f"已加载，生效范围由插件管理：{'、'.join(independent)}")
    if is_admin:
        footer_bits.append("管理员可用：`/核心菜单 自检` · `/核心管理 status | why | on | off | presence`")
    if footer_bits:
        parts.append("—\n" + "\n".join(footer_bits))

    return "\n\n".join(parts)


def build_series_self_check_report(plugin: Any, *, scope: str = "") -> str:
    """Format build_series_health() into a concise admin chat diagnostics report."""
    health = build_series_health(plugin)
    summary = health.get("summary") or {}
    overall = str(health.get("status") or "unknown").upper()
    installed = int(summary.get("installed_count", 0))
    ready = int(summary.get("ready_count", 0))
    total = int(summary.get("total_core_plugins", len(CORE_SERIES_PLUGINS)))
    issue_count = int(summary.get("issue_count", 0))

    lines = [
        f"🩺 【统御核心自检报告】状态：{overall}",
        f"• 核心插件：已就绪 {ready}/{installed}（共 {total} 个系列模块）",
        f"• 需处理告警：{issue_count} 项",
    ]

    from .. import series_panels
    from .control_state import control_state

    core = getattr(plugin, "sovereign", None)
    lines.append("• " + control_state(plugin, scope)["summary"])
    if getattr(plugin, "_persona_fallback", ""):
        lines.append("• 旧人格桥不可用，当前使用本地规则判断。")
    for key, label, _ in _INTERNAL_COMMANDS:
        owner = getattr(core, key, None)
        if not getattr(owner, "ready", False) or getattr(owner, "closed", False):
            lines.append(f"• {label}内置引擎未就绪")
        elif scope and key != "internal_world":
            status = _scope_enabled(owner, scope)
            if status is not True:
                lines.append(f"• {label} " + ("本群未启用" if status is False else "本群范围无法确认"))
    for pid, label, _, _ in CORE_SERIES_PLUGINS[1:]:
        owner = series_panels.find_plugin_owner(getattr(plugin, "context", None), pid)
        if owner is None:
            lines.append(f"• {label}未加载，外部联动不可用")
        elif scope and _scope_enabled(owner, scope) is None:
            lines.append(f"• {label}已加载，无法确认本群范围")

    panels_sync = health.get("series_panels_sync") or {}
    drifted = panels_sync.get("drifted") or []
    canonical_hash = str(panels_sync.get("canonical_sha256") or "")
    if drifted:
        drift_names = ", ".join(str(d.get("plugin_id") or "") for d in drifted[:6])
        lines.append(f"• 共享底座校验：⚠️ 检测到 {len(drifted)} 处哈希漂移（{drift_names}），请同步 series_panels.py")
    elif not panels_sync.get("checked"):
        lines.append("• 共享底座校验：未找到可比较的共享文件")
    else:
        checked_n = len(panels_sync["checked"])
        lines.append(
            f"• 共享底座校验：✅ 一致（已校验 {checked_n} 个伴生插件"
            + (f"，sha256:{canonical_hash[:8]}" if canonical_hash else "")
            + "）"
        )

    env_warnings = health.get("environment_warnings") or []
    strong_warns = [w for w in env_warnings if w.get("severity") in {"error", "warning", "warn"}]

    if strong_warns:
        lines.append("• 强冲突/环境告警：")
        for w in strong_warns[:5]:
            lines.append(f"  - [{w.get('severity')}] {w.get('message')}")
    else:
        lines.append("• 强冲突/环境告警：无")

    issues = health.get("issues") or []
    if issues:
        lines.append("• 插件待处理项：")
        for item in issues[:5]:
            lines.append(f"  - {item.get('label') or item.get('plugin_id')}　{item.get('issue')}")

    return "\n".join(lines)
