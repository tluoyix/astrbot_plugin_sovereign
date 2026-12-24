"""Engineering constants and defaults for the absorbed World core (Phase 2c).

Trimmed from Character World v2: cabin styles / scene actions / horizons prompts
removed (cabin excluded, horizons owned by horizons_derive).
"""

from __future__ import annotations

# 吸收后挂统御名下（内部子系统，非注册插件）。
PLUGIN_ID = "astrbot_plugin_sovereign"
PLUGIN_VERSION = "2.0.0"
# 面板 API 命名空间：/astrbot_plugin_sovereign/world/*（避免与统御主面板撞路径）。
API_PREFIX = "/astrbot_plugin_sovereign/world"
# horizons world_bridge.find_world_plugin 识别用的伴生身份（契约兼容）。
WORLD_PROVIDER_ID = "astrbot_plugin_dynamics_world"

# Persona Clock states (Single Unified Narrative State Machine)
CLOCK_STATES = ("awake", "busy", "idle", "sleep")
ACTIVITIES: dict[str, str] = {
    "writing": "独自写作",
    "gaming": "独自玩游戏",
    "resting": "休息",
    "sleeping": "睡觉",
    "eating": "用餐",
    "reading": "独自阅读",
    "walking": "散步",
    "chores": "处理日常事务",
    "idle": "发呆放空",
    "unknown": "未知",
}
OUTREACH_STATUSES = ("pending", "claimed", "sent", "cancelled", "expired")
PROJECT_STAGES = ("outline", "draft", "revision", "ready", "completed")
PROJECT_STATUSES = ("active", "paused", "completed")

# Worldbook defaults
DEFAULT_MAX_ENTRIES = 12
DEFAULT_MAX_CONSTANT_ENTRIES = 20
DEFAULT_MAX_INJECT_CHARS = 6000

# Geography & Weather defaults
DEFAULT_TIMEZONE = "Asia/Shanghai"
DEFAULT_QUIET_HOURS = "00:00-08:00"
CLIMATES: dict[str, tuple[float, float, float]] = {
    "temperate": (16.0, 13.0, 0.30),
    "warm": (27.0, 4.0, 0.45),
    "cold": (1.0, 16.0, 0.30),
    "dry": (23.0, 10.0, 0.08),
}