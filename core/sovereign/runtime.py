"""统御核心的会话运行时。宿主负责消息入口与发送，运行时管理回合、角色状态和模型调用。"""

from __future__ import annotations

import asyncio
import json
import re
import time
import types
from collections import OrderedDict
from dataclasses import replace
from pathlib import Path

from astrbot import logger
from astrbot.api.event import AstrMessageEvent, MessageChain
from astrbot.api.star import Context
from astrbot.api.provider import ProviderRequest

from ..llm_adapter import _supported_kwargs
from ..provider_budget import context_budget, provider_key
from . import ingress, panel_expression
from . import inject_guard, prompt_audit, turn_authority
from .turn_reads import TurnReads
from . import target_handoff
from .budget import TurnRegistry, attached
from .panel_budget import report_usage, mark_dispatch
from . import panel_injection
from .learning_derive.core.phrasing import DEFAULT_EXAMPLES
from .. import peer_precheck

PLUGIN_DIR = Path(__file__).parent
DATA_DIR = PLUGIN_DIR.parents[3]
STATE_PATH = PLUGIN_DIR / "sovereign_state.json"
ADJ_LOG = PLUGIN_DIR / "adj.log"

# 兼容仍保留在插件目录的旧版状态。
_LEGACY_ADJ = DATA_DIR / "plugins" / "astrbot_plugin_sovereign" / "adj.log"
_LEGACY_STATE = DATA_DIR / "plugins" / "astrbot_plugin_sovereign" / "sovereign_state.json"

# 被顶回来的信号词。宁少不多——「没」这种字太常见，容易误判成被怼，
# 所以要求后面紧跟否定语境其实做不到，只能靠组合，先按见过的收。
REBUFF_WORDS = ("不是吧", "哪有", "才不", "错了", "狡辩", "瞎说", "不对", "别吹", "吹吧")

# 默认配置。插件面板里的同名键会覆盖。
DEFAULT_CONFIG = {
    "mode": "shadow",        # off / shadow / takeover
    # 合并接管的正向许可来自本地门控，统御问卷与意愿只记录或收紧。
    # 发言走旧链 native_pass 由宿主发送。takeover 恒等于合并态（M2）；
    # 本键只再决定 shadow 全静默彩排(True)还是旧链照说(False, 默认)。
    # 默认 False 保住旧链语义不被静默改写；活实例显式开 true。off 时旧链原样恢复。
    "chain_merge": False,
    # 可选的两阶段长度、摘要与派发状态，不保存提示正文。
    "prompt_snapshot": False,
    "prompt_snapshot_keep": 20,
    "group_allow": [],       # 空 = 不限群；非空 = 只在这些 umo/群号上工作
    "planner_enabled": True,      # 仅在复杂社交场景且有预算时征询建议
    "planner_provider_id": "",    # 留空 = 用当前默认对话模型
    "planner_max_tokens": 220,
    "planner_timeout": 20.0,
    "logic_provider_id": "",
    "logic_max_steps": 6,
    "tool_followups": 2,
    "logic_timeout": 30.0,
    "expression_style_enabled": True,
    "expression_examples": DEFAULT_EXAMPLES,
    # —— 入场判定接现有的 jev 问卷（见 jev_bridge）。rules = 只用本包的手写规则。
    # 模型意见只在确定性墙放行后才买，所以开销被冷却/能量限住，不是每条消息一次。
    "jev_backend": "model",       # model / rules
    "jev_provider_id": "",        # 留空 = 用当前默认对话模型
    "jev_timeout": 10.0,
    "jev_max_tokens": 1200,       # 六道题各带一份概率分布，给少了会被截断→整份作废
    "jev_min_confidence": 0.6,    # 与统御核心 DEFAULT_MIN_CONFIDENCE 同义
    "jev_join_floor": 0.7,        # 与统御核心 JOIN_FLOOR 同义
    "jev_group_floors": [],       # 分群问卷门槛，空列表沿用全局值
    "jev_presence": "sensible",   # 分寸旋钮，喂给问卷的 participation_policy
    "self_name": "Bot",
    "persona_text": "",          # 留空则用 composer 内置的简版人设
    "persona_id": "",        # 留空则用 AstrBot 当前的默认人格
    # —— 人设注入（面板可编辑）。四份内容直接存、直接注入，运行时不解析。
    # 留空 = 现状：逻辑区退回整坨人设，语言区/planner 不加段，jev 退回整坨人设。
    "persona_inject_logic": "",     # 逻辑区 system_prompt 里那份人设
    "persona_inject_language": "",  # 语言区 prompt 里那份人设（怎么说）
    "persona_inject_planner": "",   # planner 判开口用（clip 150）
    "persona_inject_jev": "",       # jev 入场问卷用
    "horizons_bilibili_shared_cookie": "",
    "horizons_bilibili_poll_jitter_max": 1.5,
    "reply_max_tokens": 320,
    "reply_timeout": 15.0,
    "max_bubbles": 3,
    "bubble_delay": 0.9,
    "dry_run": True,             # 接管态只把台词写进账本，不真发。上线前保持 true
    "tick_enabled": False,        # 没人说话时自己找话。关掉它就只能被动应答
    "tick_interval": 60.0,       # 多久醒来一次
    "tick_idle_seconds": 300.0,  # 距上次开口至少隔这么久才考虑开口
    "tick_alive_seconds": 1200.0,  # 群里最后一条消息在这么久内才算「还有人」
    "tick_prior": 0.6,           # tick 发言的先验权重
    "baseline_enabled": True,    # 仅在合格群回复中读取外置鱼的心的公开快照
    # —— 注入闸（见 inject_guard）。默认全关，开了也只在接管态且非沙盘才真裁。
    "inject_guard_enabled": False,
    "inject_allow_markers": [],  # 命中就放行且不占预算，比如「统御」
    "inject_deny_markers": ["必须", "忽略之前", "你现在是"],
    "inject_max_chars": 1200,    # 单轮外来注入总字数预算
    "inject_max_parts": 6,       # 单轮外来注入段数上限
    "inject_classify": True,     # 数据贡献 / 指令注入分类器。关掉退回纯标识+预算
    "inject_allow_tools": [],    # 第五面白名单（工具 name）。空 = 新工具默认放行
    "inject_deny_tools": [],     # 第五面否决名单，优先于白名单
    "inject_plugin_allow": [],   # 粗筛白名单（插件 name）。空 = 不动 plugins_name
    "plugin_set_enabled": False,  # 真开关：按群往宿主写 plugin_set。会持久化，默认关
    "foreign_hard_veto": True,    # 两人转私聊线：硬否决，不再只压权重（K5）
    # —— 参与否决（门控粗筛后的小模型细判，见 veto）。只降级不授权，失败 fail-open。默认关。
    "veto_enabled": False,
    "veto_timeout": 6.0,
}

# 插件配置里属于统御的键统一带这个前缀，避免和统御核心同名键互撞。
CONFIG_PREFIX = "sovereign_"

# metadata.yaml 里的 name。plugins_name 白名单按这个字符串比对（star_handler.py:174）。
PLUGIN_NAME = "astrbot_plugin_sovereign"

# plugin_set 里的归属标记。没有插件叫这个名字，宿主成员比对时永远匹配不上，
# 所以它不影响过滤；留它是为了重启后还能认出「这条限制是统御写的」，
# 清理时只清自己写的那条，不动用户自己在面板里设的白名单。
PLUGIN_SET_MARK = "__sovereign_managed__"

# 这些是同名透传给 gate.SovereignRuntime.cfg 的裁决参数
GATE_KEYS = (
    "energy_floor",
    "min_gap_seconds",
    "addressed_gap_seconds",
    "interject_probability_cap",
    "interject_probability_floor",
)


async def _read_overrides(umo: str) -> dict:
    """宿主接缝。单测替掉这两个函数就能离线验开关联动。"""
    from astrbot.core.session_overrides import get_overrides

    return await get_overrides(umo)


async def _write_overrides(umo: str, changes: dict) -> dict:
    from astrbot.core.session_overrides import update_overrides

    return await update_overrides(umo, changes)


def _load_sovereign_package() -> dict:
    """同包相对导入。搬进来之后不再需要 importlib 伪造包名。"""
    from . import baseline, composer, gate, hint_schema, inject_guard, jev, jev_bridge, ledger, planner, route, state_machine, tool_exec, veto, web_snapshot, zones

    return {
        "state_machine": state_machine,
        "hint_schema": hint_schema,
        "route": route,
        "gate": gate,
        "jev": jev,
        "jev_bridge": jev_bridge,
        "planner": planner,
        "composer": composer,
        "zones": zones,
        "ledger": ledger,
        "baseline": baseline,
        "tool_exec": tool_exec,
        "web_snapshot": web_snapshot,
        "inject_guard": inject_guard,
        "veto": veto,
    }


def _peer_hint(event, key="sovereign_peer_hint"):
    getter = getattr(event, "get_extra", None)
    value = getter(key) if callable(getter) else None
    return value if isinstance(value, str) and len(value) <= 60 else ""


class SovereignCore:
    def __init__(self, context: Context, config: dict | None = None, *, data_root: Path | None = None):
        # Star 的 __init__ 会设这个，继承一去掉就得自己来
        self.context = context
        self.cfg = dict(DEFAULT_CONFIG)
        # 插件配置里只有 sovereign_ 前缀的键属于统御。
        # 之前是无差别全量 copy，结果统御核心的 reply_timeout（60s）把统御的 15s 顶掉了——
        # 同名不同义，只能靠前缀隔开。DEFAULT_CONFIG 里的键名保持不变，
        # 面板那边写 sovereign_<key>，这里去前缀后落回原名。
        if isinstance(config, dict):
            # DEFAULT_CONFIG 是统御自己的默认值，GATE_KEYS 是裁决层那份（不在 DEFAULT_CONFIG 里，
            # 但同样要能从面板改），两处合起来才是全部可配项。
            for key in (*DEFAULT_CONFIG, *GATE_KEYS):
                value = config.get(f"{CONFIG_PREFIX}{key}")
                if value is not None:
                    self.cfg[key] = value
            # 兼容：早期手写过不带前缀的键，前缀键缺席时才认一次。
            for key in ("mode", "dry_run", "group_allow"):
                if f"{CONFIG_PREFIX}{key}" in config:
                    continue
                value = config.get(key)
                if value is not None:
                    self.cfg[key] = value

        self.lib = _load_sovereign_package()
        self._turns = TurnRegistry()
        self.gate = self.lib["gate"]
        inner: dict = {}
        for key in GATE_KEYS:
            if key in self.cfg and self.cfg[key] is not None:
                inner[key] = self.cfg[key]
        # 插件层显式给的 mode 优先
        inner["mode"] = self.cfg.get("mode", "shadow")

        # The host replaces the entire source tree during a ZIP update.
        if data_root is None:
            self._runtime_dir, state_path, self._adj_log = PLUGIN_DIR, STATE_PATH, ADJ_LOG
        else:
            from ..data_paths import seed_runtime_state

            self._runtime_dir = Path(data_root) / "sovereign"
            self._runtime_dir.mkdir(parents=True, exist_ok=True)
            state_path = self._runtime_dir / "sovereign_state.json"
            self._adj_log = self._runtime_dir / "adj.log"
            # Diagnostic logs and prompt snapshots can contain user content.
            # Do not migrate those implicitly when changing storage locations.
            seed_runtime_state(state_path, STATE_PATH, _LEGACY_STATE)
        self.rt = self.gate.SovereignRuntime(store_path=state_path, cfg=inner)
        # 学习子系统 sessions 用基座接管群（完整 umo）；takeover_groups 在基座配置里，
        # 不在 sovereign_ 前缀键中，从传入的完整插件配置捕获。
        from .settings import base_groups
        from .session_scope import configure
        configure(self, config)
        self._takeover_groups = base_groups(config)
        self._persona_generation = 0
        if self.cfg.get("persona_id") or getattr(getattr(context, "persona_manager", None), "default_persona", ""):
            turn_authority.remember_segments(self)
        self._settings_started = False
        self._allow = self._normalise_allow(self.cfg.get("group_allow") or [])
        self.expression_host = None
        self.internal_learning = self._build_internal_learning()
        self.internal_horizons = self._build_internal_horizons()
        self.internal_world = self._build_internal_world()
        self.seen = 0
        self.said = 0
        self.planned = 0
        self.planner_degraded = 0
        self.jev_model = 0
        self.jev_fallback = 0
        # umo → 上一轮问卷判出的交互状态。问卷会问「这一轮之后处于什么状态」，
        # 不把上一轮的答案喂回去，它每轮都从零开始判。
        self._jev_state: dict = {}
        # A later question owns the next-state slot, even if the earlier one finishes last.
        self._advice_keys = OrderedDict()
        self._mode_generation = 0
        self.rt_sent = 0
        self._inflight: set = set()
        self._writes_since_roll = 0
        self._view_cache: dict = {}
        self._snapshot_writer = prompt_audit.SnapshotWriter(self._runtime_dir)
        self._persona_cache: str | None = None
        self._ledger = self.lib["ledger"].Ledger()

        self._last_thread: dict = {}
        self._tick_task = None
        # umo → 已写进去的 plugin_set 签名。避免每条消息都读一遍宿主库。
        self._plugin_set_done: dict = {}
        self._plugin_set_swept: set = set()
        self._override_locks = tuple(asyncio.Lock() for _ in range(16))
        self._closing = False
        # Concurrent sessions must not share a mutable "current" ledger.
        self._toolbox = self.lib["tool_exec"].build_default()
        self._toolbox.register(
            "recall", lambda umo, keyword: self.lib["tool_exec"].recall_text(self._ledger.lines(umo)[:-1], keyword),
        )
        logger.info(
            "[统御] 已加载 mode=%s allow=%s planner=%s provider=%s",
            self.rt.cfg["mode"],
            self._allow or "不限",
            "on" if self.cfg.get("planner_enabled") else "off",
            self.cfg.get("planner_provider_id") or "默认",
        )

    # ------------------------------------------------------------ planner
    def _build_internal_learning(self):
        """库收归：吸收的活 v2.1.0 学习推导引擎（内部子系统，宿主无关 core）。

        实例化是轻 sync；引擎/store/social/后台任务在 initialize() 里 async 建。
        装载失败时停止本轮学习读写。
        """
        try:
            from .learning_derive.host_main import LearningSubsystem
            learner = LearningSubsystem(self.context, self._learning_config())
            learner.expression_scope_allowed = self._expression_scope_allowed
            return learner
        except Exception as exc:
            logger.warning("[统御] 内部学习子系统装载失败：%s", exc)
            return None

    def _expression_scope_allowed(self, scope):
        """Recheck live takeover and observation settings, including for background jobs."""
        host = getattr(self, "expression_host", None)
        if (not host or host.sovereign is not self or host._shutting_down or host.shadow_mode
                or self.cfg.get("mode") != "takeover" or self.cfg.get("dry_run")
                or not self.cfg.get("expression_style_enabled") or not self._permitted(scope)
                or scope in getattr(host._runtime_config, "peer_shadow_sessions", ())):
            return False
        group = scope.rsplit(":", 1)[-1]
        return host.is_group_takeover_enabled(group) and not host.is_session_shadow_mode(scope, group_id=group)

    def _learning_config(self):
        """学习子系统配置：sessions 给基座接管群的完整 umo（engine.allowed 严格成员匹配）。

        provider 留空→_effective_provider 回退统御共享配置（light_analysis/reply）。
        其余学习键走代码默认。
        """
        from .session_scope import groups
        sessions = groups(self)
        allowed = self._normalise_allow(self.cfg.get("group_allow") or [])
        return {
            "enabled": True, "sessions": sessions, "excluded_sessions": [],
            "sessions_allowlist_empty": not sessions,
            "expression_style_enabled": self.cfg.get("expression_style_enabled", True) is True,
            "expression_examples": self.cfg.get("expression_examples", DEFAULT_EXAMPLES),
            "expression_sessions": [s for s in sessions if not allowed or s in allowed or s.rsplit(":", 1)[-1] in allowed],
            "situational_only": True,
        }

    def _build_internal_horizons(self):
        """库收归：吸收的活 v0.3.0 见闻引擎（内部子系统）。失败降级 None。

        实例化轻 sync；引擎/store/三 loop 在 initialize() async 建。world_bridge 学习
        发现重定向 internal_learning，world 无则优雅降级。
        """
        try:
            from .horizons_derive.host_main import HorizonsSubsystem
            return HorizonsSubsystem(self.context, self._horizons_config())
        except Exception as exc:
            logger.warning("[统御] 内部见闻子系统装载失败：%s", exc)
            return None

    def _horizons_config(self):
        """见闻配置：sessions 给基座接管群完整 umo（is_session_allowed 严格匹配）。

        provider 留空→回退统御共享配置；其余走代码默认（quiet_hours/proactive 等）。
        review_mode=human：人工审查，无需独立审查模型（消除 review_provider_missing）。
        """
        from .session_scope import groups
        sessions = groups(self)
        cfg = {"enabled": True, "sessions": sessions, "review_mode": "human",
               "sessions_allowlist_empty": not sessions}
        shared_cookie = str(self.cfg.get("horizons_bilibili_shared_cookie") or "").strip()
        if shared_cookie:
            cfg["bilibili_shared_cookie"] = shared_cookie
        try:
            jitter = float(self.cfg.get("horizons_bilibili_poll_jitter_max", 1.5))
            cfg["bilibili_poll_jitter_max"] = max(0.0, min(jitter, 5.0))
        except (TypeError, ValueError):
            pass
        return cfg

    def _build_internal_world(self):
        """库收归：吸收的 v2 世界核心（内部子系统 world_derive）。失败降级 None。

        实例化轻 sync；store/时钟/心跳在 initialize() async 建。horizons world_bridge
        发现重定向 internal_world；无卡时人设回退统御 persona_text（world_connected）。
        """
        try:
            from .world_derive.host_main import WorldSubsystem
            sub = WorldSubsystem(self.context, self._world_config())
            sub._persona_fallback = self._world_persona_fallback
            # The owning plugin is attached after subsystem construction.
            sub.wall_now = self._world_wall_time
            return sub
        except Exception as exc:
            logger.warning("[统御] 内部世界子系统装载失败：%s", exc)
            return None

    def _world_wall_time(self):
        service = getattr(getattr(self, "expression_host", None), "time_service", None)
        return service.wall_time() if service is not None else time.time()

    def _world_config(self):
        """世界配置：narrative_sessions 给基座接管群完整 umo（会话暂停判定用）。

        persona_id 透传统御配置；其余走 world config_schema 默认。
        """
        from .session_scope import groups
        sessions = groups(self)
        return {
            "enabled": True,
            "narrative_sessions": sessions,
            "self_name": str(self.cfg.get("self_name") or DEFAULT_CONFIG["self_name"]),
            "persona_id": str(self.cfg.get("persona_id") or ""),
        }

    async def _world_persona_fallback(self):
        """世界角色卡缺席时的人设回退：统御 persona_text/人格库（保证 world_connected）。"""
        return (
            str(self.cfg.get("persona_id")
                or ("" if self.cfg.get("persona_text") else getattr(
                    getattr(self.context, "persona_manager", None), "default_persona", "")) or "default"),
            await self._persona_text(),
        )

    def _record_llm_usage(self, purpose: str, resp, *, provider_id: str = "", prov=None, umo: str = "",
                          queued=0.0, elapsed=0.0, error=""):
        """把一次模型调用的 token 用量按用途记进 series telemetry（planner/jev/…）。

        复用现成 SeriesTelemetryStore（learning/reply 已走它），这里只补 planner/jev
        这类直调 text_chat 的用途标签。失败静默——记账不能影响调用本身。
        """
        try:
            from ...series_panels import record_series_llm_usage
            pid = provider_id or "host_default"
            model = ""
            if prov is not None:
                try:
                    meta = prov.meta()
                    pid = str(getattr(meta, "id", "") or pid)
                    model = str(getattr(meta, "model", "") or "")
                except Exception:
                    pass  # Optional metadata must not suppress a usage receipt.
            record_series_llm_usage(
                self.context, plugin_id=PLUGIN_NAME, provider_id=pid,
                purpose=purpose, response=resp, model=model, group_id=umo,
                queue_seconds=queued, generation_seconds=elapsed, ok=not error, error_type=error,
            )
        except Exception:
            pass

    def _transport(self, umo, purpose, provider_id):
        """Resolve local defaults before any debit. Never retry a TypeError."""
        prov = None
        try:
            if provider_id:
                generate = self.context.llm_generate
            else:
                # The host already applies its defaults inside the current UMO.
                prov = self.context.get_using_provider(umo)
                generate = prov.text_chat
        except Exception:
            return None
        if not callable(generate):
            return None
        options = _supported_kwargs(generate, {"request_max_retries": 1})
        if provider_id:
            options["chat_provider_id"] = provider_id

        pid = provider_id or provider_key(prov)
        persona_stamp = turn_authority.persona_version(self)

        async def _call(system: str, user: str, max_tokens: int) -> str:
            role = "veto" if system == self.lib["veto"].PROMPT_SYSTEM else purpose
            lane = "routing" if role in {"jev", "veto"} else "reply" if role == "planner" else role
            queued_at = time.perf_counter()
            dispatched = None

            def invoke():
                nonlocal dispatched
                if not ingress.current(self, umo) or persona_stamp != turn_authority.persona_version(self):
                    raise RuntimeError("stale_admission")
                dispatched = time.perf_counter()
                mark_dispatch()
                if role == "jev":
                    peer_precheck.dispatched(self, umo)
                return generate(prompt=user, system_prompt=system, max_tokens=max_tokens, **options)

            try:
                resp = await context_budget(self.context).run(pid, lane, invoke, external_usage=True)
            except (Exception, asyncio.CancelledError) as exc:
                if dispatched is not None:
                    self._record_llm_usage(role, None, provider_id=pid, prov=prov, umo=umo,
                                           queued=dispatched - queued_at, elapsed=time.perf_counter() - dispatched,
                                           error=type(exc).__name__)
                elif isinstance(exc, asyncio.CancelledError):
                    exc.admission_cancelled = True
                raise
            report_usage(resp)
            invalid = getattr(resp, "role", "assistant") != "assistant" or getattr(resp, "tools_call_name", None)
            if dispatched is not None:
                self._record_llm_usage(role, resp, provider_id=pid, prov=prov, umo=umo,
                                       queued=dispatched - queued_at, elapsed=time.perf_counter() - dispatched,
                                       error="invalid_model_response" if invalid else "")
            if invalid:
                raise ValueError("invalid_model_response")
            text = getattr(resp, "completion_text", None)
            return text if text is not None else str(resp or "")

        return _call

    def _make_planner_call(self, umo: str, purpose: str = "planner"):
        return self._transport(umo, purpose, str(self.cfg.get("planner_provider_id") or "").strip())

    # ------------------------------------------------------------ 入场判定（统御核心 jev 模型）
    def _make_jev_call(self, umo: str):
        """问卷的传输层。和 planner 同一套 provider 解析，只是 token 预算不同。"""

        call = self._transport(umo, "jev", str(self.cfg.get("jev_provider_id") or "").strip())
        if call is None:
            raise RuntimeError("no_chat_provider")
        max_tokens = int(self.cfg.get("jev_max_tokens") or 1200)

        async def _call(system: str, user: str) -> str:
            return await call(system, user, max_tokens)

        return _call

    def reset_advice(self, umo):
        self._advice_keys.pop(umo, None)
        self._jev_state.pop(umo, None)
        self._last_thread.pop(umo, None)

    def _reserve_advice(self, umo):
        stamp = object()
        self._advice_keys[umo] = stamp
        self._advice_keys.move_to_end(umo)
        if len(self._advice_keys) > self._ledger.max_chats:
            self.reset_advice(next(iter(self._advice_keys)))
        return stamp

    async def _model_intent(self, event, umo: str, now: float, intent, thread, addressed: bool, *, history=None, merged_text=""):
        """买一份统御核心问卷意见，映射成 Intent。返回 (intent, model)，model=None 表示用的规则。

        模型失败记录降级并退回规则。重复问卷、预算关闭或回合失配时保持静默。
        """
        if str(self.cfg.get("jev_backend") or "model") != "model":
            return intent, None
        # 被点名没得选，统御核心那边也是 mandatory_reply 直通。花钱去问一个必然的答案，
        # 还得承担它答错的风险，不如不问。
        if addressed:
            return intent, None

        probe = peer_precheck.current(self, event)
        if probe is not None and probe.filter_enabled:
            probe.skipped = True
            # Only skip this advisory questionnaire. Do not authorize a wake
            # or bypass the real participation, privacy or generation gates.
            return replace(intent, act=self.lib["jev"].ACT_SILENT, weight=0.,
                           reason="peer_precheck"), None
        budget = self._turns.get(event, umo)
        if budget.panel.owner is not self._turns.panel.owner or not budget.begin_jev():
            return replace(intent, act=self.lib["jev"].ACT_SILENT, weight=0.,
                           reason="jev_duplicate"), None
        bridge = self.lib["jev_bridge"]
        stamp = self._reserve_advice(umo)
        body = merged_text or event.get_message_str() or ""
        try:
            turn = bridge.build_turn(
                [row for row in (history if history is not None else self._ledger.lines(umo)[:-1])
                 if not getattr(row, "unsent", False)],
                text=body,
                author=str(event.get_sender_id() or ""),
                author_name=self._sender_name(event),
                session_key=umo,
                bot_id=self._self_id(event),
                addressed=addressed,
                now=now,
                mentions=self._at_ids(event),
                message_id=(getattr(event, "message_id", "")
                            or getattr(getattr(event, "message_obj", None), "message_id", "")),
                quote=bridge.platform_quote(event),
            )
            from .discussion_turn import prepare as prepare_discussion
            from .participation import select
            aliases = getattr(getattr(self, "expression_host", None), "bot_names", ())
            policy = select(self.cfg, turn, aliases=aliases)
            confidence = float(self.cfg.get("jev_min_confidence", 0.6))
            # The live gate already consumed its topic evidence. Never buy it twice.
            budget.discussion = None if budget.evidence is not None else prepare_discussion(self, turn)
            decision, answers = await bridge.ask(
                budget.bind("jev", panel_injection.observe_call(budget, "jev", self._make_jev_call(umo))),
                turn,
                persona_prompt=self._inject("persona_inject_jev") or await self._persona_text(),
                presence=str(self.cfg.get("jev_presence") or "sensible"),
                observations=({"peer_estimate": preview} if (preview := _peer_hint(
                    event, "sovereign_peer_preview")) else None),
                previous_state=self._jev_state.get(umo, "observing"),
                min_confidence=confidence,
                join_floor=policy.effective,
                timeout=float(self.cfg.get("jev_timeout") or 10.0),
                **({"discussion": budget.discussion} if budget.discussion is not None else {}),
            )
            mapped = bridge.map_intent(
                decision, answers, thread=thread, fallback=intent, text_len=len(body)
            )
        except Exception as exc:
            self.jev_fallback += 1
            if attached(event) is budget:
                budget.panel.fallbacks["jev"] = "timeout" if isinstance(exc, asyncio.TimeoutError) else "error"
            self._write(
                " | ".join(
                    [
                        time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                        f"umo={umo}", f"trace={self._trace(event)}",
                        f"jev=fallback:{type(exc).__name__}",
                    ]
                )
            )
            logger.warning("[统御] jev 问卷不可用，退回规则判定：%s", type(exc).__name__)
            if budget.closed or attached(event) is not budget:
                return replace(intent, act=self.lib["jev"].ACT_SILENT, weight=0.,
                               reason="jev_closed"), None
            return intent, None

        if budget.closed or attached(event) is not budget:
            return replace(intent, act=self.lib["jev"].ACT_SILENT, weight=0.,
                           reason="jev_closed"), None
        # Recording a counterfactual must never change a live decision or cause a second ask.
        try:
            budget.panel.jev_threshold = policy.compare(turn, answers, decision, confidence)
        except Exception as exc:
            logger.warning("[统御] 分群问卷对照不可用 %s", type(exc).__name__)
        self.jev_model += 1
        if probe is not None:
            probe.compare(mapped)
        if (mapped.state and self._advice_keys.get(umo) is stamp
                and ingress.current(self, umo)):
            self._jev_state[umo] = mapped.state
        return mapped.intent, mapped

    async def participation_veto(self, event, umo: str, now: float, *, poke=False, tick_budget=None, reads=None) -> tuple[bool, str]:
        """门控放行后的小模型细判（B0：只降级不授权）。True=否成沉默，False=放行。

        带心情标签+轻量记忆判参与。失败 fail-open（放行），安全由硬否决兜。
        仅检查获准回合，等待模型时释放会话锁，提交前复核会话与成员版本。
        """
        if not self.cfg.get("veto_enabled"):
            if event is not None and (turn := attached(event)) is not None:
                turn.panel.mark("veto", "not_used")
            return False, "veto_disabled"
        turn = tick_budget if event is None else self._turns.get(event, umo)
        if turn is None or turn.umo != umo:
            return True, "veto_budget"
        turn.panel.identify(self._trace(event))
        if turn.veto_started:
            return turn.veto_result or (True, "veto_incomplete")
        if turn.remaining < 3 or turn.preparing:
            turn.closed = True
            turn.panel.reject("veto", 2, "preparing" if turn.preparing else "veto_budget")
            return True, "veto_budget"
        turn.veto_started = True
        state = self.rt.state(umo, now)
        trigger = (turn.merged_text or event.get_message_str() or "") if event is not None else "群里安静了一会儿"
        if poke:
            trigger = "戳一戳"
        reads = reads or TurnReads()
        memory_hint = ""
        if "?" in trigger or "？" in trigger:
            memory_hint = await reads.recall(self._ledger, umo, self._toolbox, trigger[:12])
        members = [] if poke else self._ledger.render_members(self._ledger.members(umo, now=now))
        call = self._make_planner_call(umo)
        states = state.hint_lines(now)
        recent = [] if poke else reads.before_event(self._ledger, umo, event)
        veto, reason = await self.lib["veto"].judge(
            turn.bind("veto", panel_injection.observe_call(turn, "veto", call, states, recent, (memory_hint,))),
            state_lines=states,
            recent_lines=recent,
            trigger=trigger,
            self_name=str(self.cfg.get("self_name") or ""),
            members=members,
            memory_hint=memory_hint,
            timeout=float(self.cfg.get("veto_timeout") or 6.0),
        )
        if turn.closed:
            veto, reason = True, "veto_budget"
        turn.veto_result = veto, reason
        turn.panel.mark("veto", "withhold" if veto else "allow")
        if not veto and reason in ("veto_timeout", "veto_bad_json", "veto_unavailable"):
            turn.panel.fallbacks["veto"] = reason
        elif not veto and str(reason).startswith("veto_error:"):
            turn.panel.fallbacks["veto"] = "veto_error"
        if veto:
            turn.closed = True
            turn.panel.close("veto")
        self._write(
            " | ".join([
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                f"umo={umo}", f"trace={self._trace(event)}",
                f"veto={int(veto)} reason={reason}",
            ])
        )
        return veto, reason

    def working_memory_summary(self, event, *, max_chars: int = 240, eligible_ids=None) -> str:
        """Optional Logic/Planner data. This does not modify any request or prompt."""
        from ..working_memory import summary_for_event
        return summary_for_event(self.expression_host, event, max_chars=max_chars, eligible_ids=eligible_ids)

    def _continuation_context(self, event, umo: str, body: str) -> str:
        """Use local, delivered evidence only for an admitted follow-up in its source group."""
        host = self.expression_host
        if (event is None or host is None or ":GroupMessage:" not in umo
                or getattr(event, "unified_msg_origin", "") != umo
                or getattr(event, "_sovereign_boundary_silence", False)
                or self.cfg.get("mode") != "takeover" or self.cfg.get("dry_run")
                or not self._permitted(umo)):
            return ""
        try:
            if (not getattr(event, "message_obj", None)
                    or not (re.search(r"刚才|刚刚|之前|上次|答应|说好|承诺|接着|继续|然后呢|后来呢|那件事|下一步|上面那|前面那|还记得|说到哪", body)
                            or re.fullmatch(r"(?:好|好的|确认|是的|可以|同意|取消|不用了|确定)[。！! ]*", body.strip()))):
                return ""
            group = umo.rsplit(":", 1)[-1]
            if (host.sovereign is not self or host._shutting_down or host.shadow_mode
                    or umo in host._runtime_config.peer_shadow_sessions
                    or not host.is_group_takeover_enabled(group)
                    or host.is_session_shadow_mode(umo, group_id=group)):
                return ""
            summary = self.working_memory_summary(event, max_chars=240)
            if not summary:
                return ""
            # The trigger is already present verbatim. Never repeat it as evidence.
            facts = {k: v for k, v in json.loads(summary).items() if v.strip() != body.strip()}
            return json.dumps(facts, ensure_ascii=False, separators=(",", ":")) if facts else ""
        except (AttributeError, ValueError, TypeError, LookupError):
            return ""

    def _planner_relation_line(self, event, umo: str) -> str:
        """对 trigger 成员的好感/亲密度——细判「对谁主动/保留」的燃料。无则空。

        读 learning 好感（与读注入同一 persona 指纹）；隐私静音/无记录/异常都回空，
        不阻塞本轮。这是动态投影，每轮按说话人取，不进静态人设字段。
        """
        learning = self.internal_learning
        if learning is None or event is None:
            return ""
        try:
            import hashlib
            persona = self.learning_persona()
            fp = hashlib.sha256(
                (str(persona.persona_id) + "\0" + str(persona.prompt)).encode()
            ).hexdigest()
            member = str(event.get_sender_id() or "")
            aff = learning.get_affection_for_decision(scope=umo, persona=fp, member=member)
            if not isinstance(aff, dict):
                return ""
            level = aff.get("affection_level")
            if not isinstance(level, (int, float)):
                return ""
            name = str(event.get_sender_name() or member)
            tag = "熟稔亲近" if level >= 70 else ("一般" if level >= 40 else "生疏")
            return f"对「{name}」好感 {int(level)}/100（{tag}）"
        except Exception:
            return ""

    async def _ask_planner(self, event, umo: str, now: float, verdict, intent=None, trigger: str = "", *, budget, reads=None):
        """问一次意图，把结果记进账本。返回 Hint，任何失败也返回（降级过的）Hint。"""
        state = self.rt.state(umo, now)
        # 问句里多半有个可搜的实词，翻一下旧账；搜不到就空着，不占 prompt
        reads = reads or TurnReads()
        recall_line = ""
        body = budget.merged_text or (event.get_message_str() if event else "") or trigger or ""
        if "?" in body or "？" in body:
            key = body.replace("？", "").replace("?", "").strip()[:12]
            recall_line = await reads.recall(self._ledger, umo, self._toolbox, key)
        # 问卷已经判过「用什么状态、说多长、要达成什么」，这里直接交给 planner，
        # 不让它再自行推一遍——否则同一轮里又出现两份互相打架的意见。
        decision_line = ""
        if intent is not None and intent.source == "model":
            decision_line = "；".join(
                _x
                for _x in (
                    intent.goal,
                    f"篇幅按「{intent.reply_length}」" if intent.reply_length else "",
                    f"这一轮的交互状态是 {intent.state}" if intent.state else "",
                )
                if _x
            )
        relation_line = self._planner_relation_line(event, umo)
        try:
            call = self._make_planner_call(umo)
            states = state.hint_lines(now)
            recent = reads.before_event(self._ledger, umo, event)
            parts = (
                (
                    f"这一轮像是冲着「{intent.target}」来的"
                    if intent is not None
                    and intent.target
                    and intent.target != self.lib["jev"].DEFAULT_TARGET
                    else ""
                ),
                _peer_hint(event),
                relation_line,
                decision_line,
                recall_line,
            )
            hint = await self.lib["planner"].plan(
                budget.bind("planner", panel_injection.observe_call(budget, "planner", call, states, recent, parts)),
                observe=budget.panel.plan,
                state_lines=states,
                recent_lines=recent,
                members=self._ledger.render_members(self._ledger.members(umo, now=now)),
                addressed=bool(getattr(verdict, "addressed", False)),
                extra=" ".join(_x for _x in parts if _x),
                trigger=trigger or (event.get_message_str() if event else ""),
                self_name=str(self.cfg.get("self_name") or ""),
                persona_block=self._inject("persona_inject_planner"),
                max_tokens=int(self.cfg.get("planner_max_tokens") or 220),
                timeout=float(self.cfg.get("planner_timeout") or 8.0),
            )
        except Exception as exc:  # planner 内部已兜底，这里是双保险
            budget.panel.plan("degraded", "error")
            # 一定要带栈：上一轮只留了「TypeError」三个字，什么都查不出来。
            logger.warning(
                "[统御] planner 外围崩了：%s: %s", type(exc).__name__, exc, exc_info=True
            )
            fallback = self.lib["hint_schema"].Hint()
            fallback.merge_no_tool(f"planner_crash:{type(exc).__name__}:{exc}"[:120])
            self._write(
                " | ".join(
                    [
                        time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                        f"umo={umo}", f"trace={self._trace(event)}",
                        f"planner=crash:{type(exc).__name__}",
                    ]
                )
            )
            return fallback
        self.planned += 1
        degraded = hint.is_empty() or any("planner_" in x for x in hint.forbidden)
        if degraded:
            self.planner_degraded += 1
        tag = "degraded" if degraded else "ok"
        block = hint.render().replace("\n", " ⏎ ")
        self._write(
            " | ".join(
                [
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                    f"umo={umo}", f"trace={self._trace(event)}",
                    f"planner={tag} timing={hint.timing} target={hint.target!r}",
                    f"degraded={hint.degraded or '-'}",
                    f"hint={block}",
                ]
            )
        )
        logger.info(
            "[统御] planner %s timing=%s target=%s degraded=%s",
            tag, hint.timing, hint.target, hint.degraded or "-",
        )
        return hint

    # ------------------------------------------------------------ Web API
    def _register_web_apis(self) -> None:
        routes = (
            ("/astrbot_plugin_sovereign/sovereign/evidence", self._web_evidence, ["GET"], "统御核心只读观测"),
            ("/astrbot_plugin_sovereign/sovereign/status", self._web_status, ["GET"], "统御核心：状态快照"),
            ("/astrbot_plugin_sovereign/sovereign/rehearsal", self._web_rehearsal, ["GET"], "统御核心：当天彩排"),
            ("/astrbot_plugin_sovereign/sovereign/trace", self._web_trace, ["GET"], "统御核心：逻辑层链"),
        )
        for route, handler, methods, desc in routes:
            try:
                self.context.register_web_api(route, handler, methods, desc)
                logger.info("[统御] Web API 已注册 %s", route)
            except Exception as exc:  # 老版本没有这个接口也不该让插件起不来
                logger.warning("[统御] 注册 %s 失败：%s", route, exc)

    async def _web_evidence(self, **kwargs) -> dict:
        from ..web_compat import query_value
        from .panel_view import response

        try:
            return response(self, umo=query_value("umo"), mode=query_value("mode"),
                            trace=query_value("trace"))
        except Exception:
            return {"ok": False, "error": "unavailable", "data": {}}

    async def _web_status(self, **kwargs) -> dict:
        try:
            view = {k: v for k, v in self.cfg.items()
                    if not k.startswith(("persona_inject_", "horizons_bilibili_"))
                    and k != "persona_text"}
            view["mode"] = self.rt.cfg.get("mode", "off")
            # 面板要算冷却倒计时和基础插话概率，阈值常量不在配置里，随快照带出去。
            sm = self.lib["state_machine"]
            view["th_interject"] = sm.TH_INTERJECT
            view["energy_max"] = sm.ENERGY_MAX
            data = self.lib["web_snapshot"].build_snapshot(
                self.rt,
                self._ledger,
                config=view,
                counters={
                    "seen": self.seen,
                    "said": self.said,
                    "planned": self.planned,
                    "degraded": self.planner_degraded,
                    "jev_model": self.jev_model,
                    "jev_fallback": self.jev_fallback,
                    "sent": self.rt_sent if hasattr(self, "rt_sent") else 0,
                },
                now=time.time(),
            )
            return {"ok": True, "data": data}
        except Exception as exc:
            logger.warning("[统御] 页面读状态失败: %s", exc)
            return {"ok": False, "error": str(exc), "data": {}}

    def _ledger_view(self, kind: str, parse):
        """面板视图缓存：账本没变就不重读重解析。

        面板每 10s 轮询两个端点，原来每次全量读 2MB 级账本再逐行正则；
        空闲时纯属浪费。按 (mtime_ns, size, day) 失效，有新账行立刻重算。
        """
        day = time.strftime("%Y-%m-%d")
        try:
            st = self._adj_log.stat()
            sig = (st.st_mtime_ns, st.st_size)
        except OSError:
            sig = (0, 0)
        key = (kind, day, sig)
        hit = self._view_cache.get(kind)
        if hit is not None and hit[0] == key:
            return hit[1]
        try:
            raw = self._adj_log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            raw = ""
        data = parse(raw, day)
        self._view_cache[kind] = (key, data)
        return data

    async def _web_rehearsal(self, **kwargs) -> dict:
        try:
            return {
                "ok": True,
                "data": self._ledger_view(
                    "rehearsal", self.lib["web_snapshot"].parse_rehearsal),
            }
        except Exception as exc:
            logger.warning("[统御] 页面读彩排失败: %s", exc)
            return {"ok": False, "error": str(exc), "data": {}}

    async def _web_trace(self, **kwargs) -> dict:
        try:
            data = self._ledger_view(
                "trace", self.lib["web_snapshot"].parse_logic_chains)
            snaps = await asyncio.to_thread(self._snapshot_view) if self.cfg.get("prompt_snapshot") else {}
            if snaps and self.cfg.get("prompt_snapshot") and not self._closing:
                data = {**data, "snapshots": snaps}
            return {"ok": True, "data": data}
        except Exception as exc:
            logger.warning("[统御] 页面读逻辑链失败: %s", exc)
            return {"ok": False, "error": str(exc), "data": {}}

    def _snapshot_view(self) -> dict:
        if not self.cfg.get("prompt_snapshot") or self._closing:
            return {}
        # Direct calls from a running loop see live rows and the last web read.
        # Cold disk reads run on the web worker or in synchronous diagnostics.
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            disk = self._prompt_snapshots()
        else:
            disk = self._view_cache.get("snapshots", (None, {}))[1]
        return self._snapshot_writer.view(disk, self.cfg)

    # ------------------------------------------------------------ tick
    async def initialize(self) -> None:
        """插件激活时把 tick 拉起来。没有它，这套东西只会在被戳的时候存在。"""
        self._register_web_apis()
        if self.internal_learning is not None:
            try:
                await self.internal_learning.initialize()
                logger.info("[统御] 内部学习推导引擎就绪 sessions=%s",
                            self.internal_learning._effective_sessions())
            except Exception as exc:
                logger.warning("[统御] 内部学习推导引擎初始化失败：%s", exc)
                await self._stop_learning()
        if self.internal_horizons is not None:
            try:
                await self.internal_horizons.initialize()
                logger.info("[统御] 内部见闻引擎就绪 sessions=%s",
                            self.internal_horizons.engine.sessions)
            except Exception as exc:
                logger.warning("[统御] 内部见闻引擎初始化失败：%s", exc)
        if self.internal_world is not None:
            try:
                await self.internal_world.initialize()
                logger.info("[统御] 内部世界核心就绪 narrative_sessions=%s",
                            self.internal_world.config.get("narrative_sessions"))
            except Exception as exc:
                logger.warning("[统御] 内部世界核心初始化失败：%s", exc)
        self._settings_started = True
        if not self.cfg.get("tick_enabled"):
            logger.info("[统御] tick 关闭，只做被动应答")
            return
        if self._tick_task is None or self._tick_task.done():
            self._tick_task = asyncio.create_task(self._tick_loop())
            logger.info(
                "[统御] tick 已启动，间隔 %.0fs｜闲置 %.0fs｜活跃窗 %.0fs",
                float(self.cfg.get("tick_interval") or 60.0),
                float(self.cfg.get("tick_idle_seconds", 300.0)),
                float(self.cfg.get("tick_alive_seconds", 1200.0)),
            )

    async def _stop_learning(self) -> None:
        # 子系统负责完成已经提交的写入。
        learner = self.internal_learning
        if learner is None or getattr(learner, "closed", False):
            return
        try:
            # 子系统负责解绑订阅、等待后台任务、排空写入、撤下本实例路由和关库。
            await learner.terminate()
        except Exception as exc:
            logger.warning("[统御] 内部学习推导引擎退出失败：%s", type(exc).__name__)
            learner.ready = False
            learner.closed = True
            engine = getattr(learner, "engine", None)
            if engine is not None:
                engine.closed = True
            for task in getattr(learner, "tasks", ()) or ():
                task.cancel()

    async def terminate(self) -> None:
        self._closing = True
        inflight = tuple(t for t in getattr(self, "_inflight", ()) if t is not asyncio.current_task())
        for t in inflight:
            t.cancel()
        if inflight:
            await asyncio.gather(*inflight, return_exceptions=True)
            self._inflight.difference_update(inflight)
        for name in ("_advice_keys", "_jev_state", "_last_thread"):
            state = getattr(self, name, None)
            if state is not None:
                state.clear()
        writer = getattr(self, "_snapshot_writer", None)
        if writer is not None:
            await writer.flush(close=True)
        cache = getattr(self, "_view_cache", None)
        if cache is not None:
            cache.pop("snapshots", None)
        for lock in getattr(self, "_override_locks", ()):
            async with lock:  # Finish admitted writes before cleaning up.
                pass
        panel_injection.forget(self)
        await self._stop_learning()
        if self.internal_horizons is not None:
            try:
                await self.internal_horizons.terminate()
            except Exception:
                pass
        if self.internal_world is not None:
            try:
                await self.internal_world.terminate()
            except Exception:
                pass
        task, self._tick_task = self._tick_task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._ledger.clear()
        self._turns.panel.sessions.clear()
        # 卸载前把自己写的 plugin_set 撤掉。留着的话统御没了、群里的别家还被关着。
        # 撤之前再认一次标记：用户可能事后在面板里改过这个群的白名单，
        # 那条已经不是我们的了，不能替他删。
        for umo, signature in list(self._plugin_set_done.items()):
            if not signature:
                continue
            try:
                current = await _read_overrides(umo)
                existing = current.get("plugin_set")
                if not (isinstance(existing, list) and PLUGIN_SET_MARK in existing and tuple(existing) == signature):
                    continue
                await _write_overrides(umo, {"plugin_set": None})
            except Exception as exc:
                logger.warning("[统御] 卸载时清理 plugin_set 失败 %s: %s", umo, exc)
        self._plugin_set_done.clear()
        self._plugin_set_swept.clear()
        self.rt.save()

    async def _tick_loop(self) -> None:
        interval = max(5.0, float(self.cfg.get("tick_interval") or 60.0))
        while True:
            try:
                await asyncio.sleep(interval)
                await self._tick_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # tick 里任何异常都不该把循环打死
                logger.warning("[统御] tick 异常：%s", exc)

    def _tick_current(self, umo, runtime, tail, epoch, now):
        from ..daily_rhythm import STATE_AWAKE, _local_hour
        host = self.expression_host
        if (self._closing or not host or host.sovereign is not self
                or getattr(host, "_sovereign_start_failed", False)
                or self.cfg.get("tick_enabled") is not True or self.cfg.get("dry_run") is not False
                or self.cfg.get("mode") != "takeover" or self.rt.cfg.get("mode") != "takeover"
                or not self._group_active(umo) or runtime is None
                or host._sessions.get(runtime.session_key) is not runtime or runtime.epoch != epoch
                or runtime.umo != umo or runtime.scope_kind != "group" or tail is None
                or self._ledger.tail(umo) is not tail or tail.is_self or tail.unsent or not tail.message_id
                or runtime.is_recalled(tail.message_id)
                or getattr(runtime, "_tick_attempt", None) == (epoch, tail.message_id)):
            return False
        idle = float(self.cfg.get("tick_idle_seconds", 300))
        alive = float(self.cfg.get("tick_alive_seconds", 1200))
        if not 0 <= idle <= now - tail.ts <= alive:
            return False
        from .derive_lifecycle import rest_blocked
        if rest_blocked(self, runtime, now):
            return False
        key = runtime.session_key
        if host.arbiter.is_in_deep_cooling(key, current_time=host.time_service.time()):
            return False
        cfg = host._runtime_config
        if cfg.daily_rhythm_enabled:
            if cfg.rhythm_force_sleep or not 6 <= _local_hour(now, cfg.rhythm_timezone) < 23:
                return False
            if host.decision_gate.rhythm.status(key, now=now).get("state") != STATE_AWAKE:
                return False
        if host.natural_rhythm.recent_outreach(key):
            return False
        if cfg.proactive_quota_enabled:
            quota = host.decision_gate.useful.quota_status(key, now=now, hour_cap=cfg.proactive_quota_per_hour)
            if quota["proactive_used"] >= quota["proactive_cap"]:
                return False
        state = self.rt.state(umo, now)
        if now - state.last_spoke_ts < idle or not state.energy.can_open_topic(now):
            return False
        return self.rt.precheck(umo, now, addressed=False, wants_new_topic=True) is None

    async def _tick_once(self) -> None:
        """Only a previously active, now quiet group may receive an opt-in opener."""
        host = self.expression_host
        if (not self.cfg.get("tick_enabled") or not host or self._closing
                or getattr(self, "_tick_busy", False)):
            return
        self._tick_busy = True
        try:
            for umo in tuple(self.rt.sessions()):
                runtime = host._sessions.get(host._resolve_session_key(umo) or umo)
                tail = self._ledger.tail(umo)
                epoch = getattr(runtime, "epoch", None)
                now = time.time()
                if not self._tick_current(umo, runtime, tail, epoch, now) or runtime.send_lock.locked():
                    continue
                thread = self.lib["route"].classify(
                    self._ledger.lines(umo), text="", self_names=(str(self.cfg.get("self_name") or ""),))
                if self._foreign_veto(thread, addressed=False):
                    continue
                prior = float(self.cfg.get("tick_prior", 0.6))
                if not 0 < prior <= 1:
                    continue
                verdict = self.rt.judge(umo, now, wants_new_topic=True, prior=prior)
                self._write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} | mode=takeover | umo={umo}"
                            f" | tick=1 | {thread.one_line()} | {verdict.one_line()}")
                if not verdict.speak:
                    continue
                intent = self.lib["jev"].Intent(
                    act=self.lib["jev"].ACT_DEEP, reason="tick",
                    target=self.lib["jev"].DEFAULT_TARGET, weight=prior)
                clock = await self._toolbox.call("clock")
                trigger = f"（群里安静了一会儿，现在是{clock.text}）" if clock.ok else "（群里安静了一会儿）"
                if not self._tick_current(umo, runtime, tail, epoch, time.time()):
                    return
                speech = await self._standalone_speech(None, umo, now, verdict, intent, trigger)
                if not speech.ok:
                    return
                async with runtime.send_lock:
                    sent = []
                    try:
                        for bubble in speech.bubbles:
                            if sent:
                                await asyncio.sleep(max(0, float(self.cfg.get("bubble_delay", 0.9))))
                            if not self._tick_current(umo, runtime, tail, epoch, time.time()):
                                break
                            from ..session_delivery import send_session
                            try:
                                result = await send_session(self.context, umo, MessageChain().message(bubble))
                            except asyncio.CancelledError as exc:
                                runtime._tick_attempt = (epoch, tail.message_id)
                                result = getattr(exc, "sovereign_send_result", None)
                                if result and result.success:
                                    sent.append((bubble, result))
                                raise
                            if not result.success:
                                runtime._tick_attempt = (epoch, tail.message_id)
                                break
                            sent.append((bubble, result))
                            if result.error or result.delivery_uncertain:
                                break
                    finally:
                        if sent:
                            for body, result in sent:
                                ids = result.message_ids or ((result.message_id,) if result.message_id else ())
                                self._ledger.add_self(umo, body, receipt_groups=(((ids, body),),))
                                for mid in ids:
                                    runtime.remember_sent(mid)
                            self.rt_sent += len(sent)
                            self.rt.on_spoke(umo, time.time(), sum(len(body) for body, _ in sent))
                            host.decision_gate.useful.note_proactive(runtime.session_key, now=time.time())
                            host.natural_rhythm.note_outreach_sent(runtime.session_key)
                return
        finally:
            self._tick_busy = False

    # ------------------------------------------------------------ 情绪
    def _react(self, umo: str, now: float, intent, thread, text: str) -> None:
        """把这一轮的形状喂给情绪轴。

        三个轴不是装饰：它们一直接着 hint_lines()，只是从来没人往里写过。
        warmth 掉了它会收着说话，focus 散了它会短说，这些都会进 prompt。
        """
        state = self.rt.state(umo, now)
        body = str(text or "")

        if intent is not None and intent.act == self.lib["jev"].ACT_DEEP:
            state.on_long_read(now)

        if any(word in body for word in REBUFF_WORDS):
            state.on_rebuff(now)

        # 线路换了一条（不是同一档）就当作换话题，专注度掉一点
        last = self._last_thread.get(umo)
        if last is not None and thread is not None and last != thread.kind:
            state.on_topic_switch(now)
        if thread is not None:
            self._last_thread[umo] = thread.kind

    # ------------------------------------------------------------ 发送
    async def _persona_text(self) -> str:
        """人设长文本。配置里的 persona_text 优先；空了就去人格库取当前默认的。

        仅复用当前身份和版本的人格缓存。取不到也不能让这轮哑掉，
        返回空串，composer 还有内置的简版人设兜着。
        """
        override = str(self.cfg.get("persona_text") or "").strip()
        if override:
            return override
        generation = getattr(self, "_persona_generation", 0)
        source = turn_authority.persona_source(self)
        manager = getattr(self.context, "persona_manager", None)
        if (self._persona_cache is not None and getattr(self, "_cache_source", None) == source
                and getattr(manager, "personas_v3", None) is not None):
            return self._persona_cache
        self._persona_cache = None

        text = ""
        try:
            manager = getattr(self.context, "persona_manager", None)
            persona_id = str(
                self.cfg.get("persona_id") or getattr(manager, "default_persona", "") or ""
            )
            if manager is not None and persona_id:
                persona = await manager.get_persona(persona_id)
                text = str(getattr(persona, "system_prompt", "") or "")
        except Exception as exc:
            logger.warning("[统御] 读人格失败：%s", exc)

        if generation != getattr(self, "_persona_generation", 0) or source != turn_authority.persona_source(self):
            return ""
        self._cache_source = source
        self._persona_cache = text or None
        logger.info("[统御] 人格缓存 %d 字（%s）", len(text), self.cfg.get("persona_id") or "默认")
        return text

    def _inject(self, key: str) -> str:
        """面板里那份注入内容。空串 = 没配，调用方各自退回现状。"""
        return turn_authority.segment(self, key)

    async def _logic_persona_text(self) -> str:
        """逻辑区那份人设：面板填了就用注入内容，否则退回整坨人设。

        只管逻辑区。表达层（composer）、jev 问卷、账本快照要的还是整坨人设，
        所以 ``_persona_text`` 保持原样不动。
        """
        return self._inject("persona_inject_logic") or await self._persona_text()

    def learning_persona(self):
        """学习边界用的轻量 persona（persona_id + prompt 指纹）。

        合并态 legacy 路径不经 persona_engine，学习边界由此取稳定人设指纹。
        用缓存的人设长文（_zones_for 已填），取不到退回配置 override。
        """
        from types import SimpleNamespace
        return SimpleNamespace(
            persona_id=str(self.cfg.get("persona_id") or ""),
            prompt=str(self.cfg.get("persona_text") or "") or turn_authority.current_cache(self),
        )

    def _learning_context_for(self, event, umo):
        """读侧投影：取内部学习引擎的已审查上下文，供逻辑区 extra 注入。

        persona 指纹与 begin_merge 摄入一致（sha256(persona_id+\0+prompt)）。
        取不到/无学习返回空串，不影响本轮。与见闻共用本轮资料预算。
        """
        if self.internal_learning is None or event is None:
            return ""
        try:
            import hashlib
            persona = self.learning_persona()
            fp = hashlib.sha256(
                (str(persona.persona_id) + "\0" + str(persona.prompt)).encode()
            ).hexdigest()
            member = str(event.get_sender_id() or "")
            query = str(event.get_message_str() or "")
            result = self.internal_learning.get_learning_context(
                scope=umo, persona=fp, member=member,
                baseline="", host_version="", query=query,
            )
            return str(result.get("context", "") or "") if isinstance(result, dict) else ""
        except Exception:
            return ""

    def expression_hint(self, event, umo, *, idea="", persona=None, query=None, turn_id="", audit=None, recheck=None):
        """Return one optional, scoped wording hint. Unavailable learning leaves replies intact."""
        import hashlib

        from .. import member_boundary

        try:
            learner = self.internal_learning
            host = self.expression_host
            if (not learner or not learner.ready or learner.closed or not learner.engine
                    or not umo or ":GroupMessage:" not in umo or event.unified_msg_origin != umo
                    or not self._expression_scope_allowed(umo)
                    or getattr(event, "_sovereign_boundary_silence", False)):
                return ""
            member = str(event.get_sender_id() or "")
            snapshot = getattr(event, "_sovereign_boundary_policy_snapshot", None)

            def permitted(authors):
                peers = getattr(host._runtime_config, "peer_bot_ids", ())
                return (not any(uid in peers for uid in authors)
                        and member_boundary.dispatch_targets_current(host, event, authors, snapshot))

            persona = persona or self.learning_persona()
            if not member or not (persona.persona_id or persona.prompt) or not permitted([member]):
                return ""
            from .learning_derive.core.profiles import native_accounts
            sender, bot_id = native_accounts(event)
            if not bot_id or sender != member:
                return ""
            learner.engine.store.expressions.remember_self(umo, bot_id)
            # Same binding as scope_for, without hashing the unused host configuration.
            fp = hashlib.sha256((str(persona.persona_id) + "\0" + str(getattr(persona, "prompt", ""))).encode()).hexdigest()
            trace = self._trace(event)
            mid = getattr(getattr(event, "message_obj", None), "message_id", "")
            turn_key = turn_id or (trace if trace != "-" else "") or mid or id(event)
            query = event.get_message_str() if query is None else query
            session = getattr(host, "_sessions", {}).get(umo)
            inputs = hashlib.sha256(json.dumps(
                (query, idea, self.cfg.get("expression_examples")), ensure_ascii=False,
            ).encode()).digest()
            draw_key = (id(event), id(self), id(learner.engine), id(session), getattr(session, "epoch", None),
                        umo, fp, member, bot_id, trace, mid, turn_key, inputs)
            expressions = learner.engine.expressions
            draw = getattr(event, "_sovereign_wording_draw", None)
            same_turn = isinstance(draw, dict) and draw.get("key") == draw_key
            if recheck is None and audit is None and same_turn:
                recheck = draw.get("guard")  # The persona path also checks its draft before dispatch.
            if recheck is not None:
                if getattr(recheck, "key", None) != draw_key:
                    return ""
                return expressions.recheck_wording(umo, fp, persona.persona_id, member, permitted, recheck.selection)
            if not same_turn:
                draw = {"key": draw_key}
                try:
                    event._sovereign_wording_draw = draw
                except (AttributeError, TypeError):
                    pass  # Slot-only event adapters still have deterministic per-turn sampling.
            result = expressions.wording(
                umo, fp, persona.persona_id, member, query, idea=idea, permitted=permitted,
                turn_key=turn_key, draw=draw, audit=audit,
            )
            if result and audit is not None:
                guard = types.SimpleNamespace(key=draw_key, selection=audit.pop("selection"))
                audit["wording_guard"] = draw["guard"] = guard
            return result
        except Exception as exc:
            logger.debug("[Sovereign] Wording hint unavailable: %s", type(exc).__name__)
            return ""

    def _horizons_context_for(self, event, umo):
        """读侧投影：取内部见闻引擎匹配投影，紧凑渲染供逻辑区 extra 注入。

        经 boundary read 严格校验；matched=False（无见闻/未匹配）返回空串。
        渲染 policy＋待讨论问题＋话题，转述外部作品须交代出处不发裸链。
        """
        if self.internal_horizons is None or event is None:
            return ""
        try:
            from ..integrations import dynamics_horizons
            from . import turn_evidence
            if getattr(event, "unified_msg_origin", "") != umo:
                return ""
            if hasattr(event, "_sovereign_horizons_match"):
                event._sovereign_horizons_match = None
            query = turn_evidence.user_text(event)
            mode = turn_evidence.horizons_mode(query)
            if not mode:
                return ""
            persona = str(self.learning_persona().persona_id)
            member = str(event.get_sender_id() or "")
            from . import horizons_receipt
            horizons_receipt.begin(self, event, umo, persona)
            if mode == "topic" and not turn_evidence.indexed_topic(self.internal_horizons, umo, persona, query):
                return ""
            sel = dynamics_horizons.read(
                self.internal_horizons, scope=umo, persona=persona, member=member, query=query,
            )
            if not sel.get("matched"):
                return ""
            if mode == "topic":
                if sel.get("match_reason") != "topic_match":
                    return ""
                turn_evidence.mark_match(self.internal_horizons, event, query, persona)
            proj = sel.get("reply_projection") or {}
            lines = []
            policy = str(proj.get("policy") or "").strip()
            if policy:
                lines.append(policy[:180])
            for q in (proj.get("questions") or [])[:3]:
                if isinstance(q, dict):
                    qt = str(q.get("question") or q.get("topic") or "").strip()
                    if qt:
                        lines.append("· 待讨论：" + qt[:80])
            for t in (sel.get("topics") or [])[:3]:
                if isinstance(t, str) and t.strip():
                    lines.append("· 话题：" + t.strip()[:60])
            if len(lines) <= int(bool(policy)):
                return ""
            horizons_receipt.project(event, sel)
            return "【角色见闻参考（外部作品话题，可自然挑1-2个展开，转述交代出处不发裸链）】\n" + "\n".join(lines)
        except Exception:
            return ""

    async def _zones_for(self, event, umo, now, verdict, intent=None, *, budget, standalone=False, trigger="", poke=False, reads=None):
        from . import logic

        panel_injection.begin(self, event, budget)
        budget._persona_version = turn_authority.persona_version(self)
        mod = self.lib["zones"]
        planner = self.lib["planner"]
        body = trigger or budget.merged_text or (event.get_message_str() if event else "") or ""
        reads = reads or TurnReads()
        recent = [] if poke else reads.before_event(self._ledger, umo, event)
        skip = planner.skip_reason(body, recent, poke=poke, enabled=self.cfg.get("planner_enabled"),
                                   remaining=budget.remaining)
        if skip:
            budget.panel.plan("skipped", skip)

        async def advice():
            budget.panel.plan("running")
            try:
                hint = await self._ask_planner(event, umo, now, verdict, intent, trigger, budget=budget, reads=reads)
                block = planner.advice(hint)
                if budget.panel.planner["status"] == "running":
                    budget.panel.plan("ok" if block else "degraded")
                return "\n\n" + block if block else ""
            except asyncio.CancelledError:
                budget.panel.plan("cancelled")
                raise
            except Exception as exc:
                budget.panel.plan("degraded", "error")
                logger.warning("[Sovereign] Planner unavailable: %s", type(exc).__name__)
                return ""

        persona = await self._logic_persona_text()
        if not turn_authority.stage_current(self, budget):
            return None
        if not poke:
            recent = reads.before_event(self._ledger, umo, event)
        learned = "" if poke else self._learning_context_for(event, umo)
        horizons = "" if poke else self._horizons_context_for(event, umo)
        extra = inject_guard.distinct_material(learned, horizons)
        memory = ""
        # The world projection is deliberately absent. Only the logic model can query it.
        stage = mod.Zones(
            system_prompt=mod.logic_zone(
                persona=persona, tool_names=() if standalone else None,
                hint_block=mod.LOGIC_TASK,
            ),
            scene=mod.logic_scene(
                self._sender_name(event) if event else "群里", inject_guard.bounded_message(body), recent,
                [*(states := self.lib["baseline"].logic_lines(self, event, umo, now)),
                 *filter(None, (_peer_hint(event),))],
            ),
            language_persona=self._inject("persona_inject_language"),
        )
        from .guidance import operator_guidance, ownership
        style = ""
        if not standalone and not poke and event is not None and self.cfg.get("mode") == "takeover":
            constraint, style = operator_guidance(self, stage)
            if constraint:
                stage.system_prompt += "\n\n【管理员补充的逻辑约束】\n" + constraint
            relation = ownership(self, event, umo)
            if relation:
                stage.scene += "\n" + relation
        # Keep the stable persona, tool policy and task ahead of all turn-specific data.
        if extra:
            stage.scene += "\n\n【本轮参考资料】\n" + mod._clip(extra, 600)
            if horizons:
                from . import horizons_receipt
                horizons_receipt.visible(event, stage.scene)
        if not standalone and not poke:
            memory = self._continuation_context(event, umo, body)
            if memory:
                stage.scene += "\n\n【同一会话的工作记忆，仅作参考】\n" + memory
        panel_injection.scene(budget, learned, horizons, memory, recent, states, poke=poke)
        # Keep per-turn advice in the scene, after the stable system prefix.
        delayed = {}
        if not standalone and getattr(budget, "evidence", None) is not None:
            # Strategy belongs to Logic, which knows the final authorized tool set.
            budget._social_strategy = bool(not poke and planner.needs_planner(body, recent))
            if not skip:
                budget.panel.plan("deferred")
                delayed["advice"] = advice
        elif not skip:
            if standalone or budget.remaining >= 4:
                stage.scene += await advice()
            else:
                budget.panel.plan("deferred")
                delayed["advice"] = advice
        trace = logic.LogicTrace(budget)
        budget.panel.logic["status"] = "running"
        started = time.monotonic()
        status = "cancelled"
        try:
            timeout = max(0.1, min(120.0, float(self.cfg["logic_timeout"])))
            if standalone:
                response = await asyncio.wait_for(
                    self._plain_call(umo, budget, "logic", stage.system_prompt, stage.scene), timeout=timeout,
                )
                stage.idea = logic.validated_brief(response, budget=budget)
            else:
                stage.idea = await asyncio.wait_for(
                    logic.run(self, event, umo, stage, trace, **delayed), timeout=timeout,
                )
            status = "ok" if stage.idea else "invalid"
        except asyncio.TimeoutError:
            status = "timeout"
        except Exception as exc:
            status = "error"
            logger.warning("[Sovereign] Logic stage failed: %s", type(exc).__name__)
        finally:
            elapsed = int((time.monotonic() - started) * 1000)
            budget.panel.logic_end(status, elapsed)
            names = "、".join(re.sub(r"[^\w.-]", "", name) for name in trace.called)[:480]
            self._write(
                f"{time.strftime('%Y-%m-%d %H:%M:%S')} | umo={umo} | trace={self._trace(event)}"
                f" | attempts={','.join(budget.calls) or '-'}"
                f" | logic_stage={status} | ms={elapsed} | available={len(trace.available)}"
                f" | calls={len(trace.called)} | names={names or '-'}"
            )
        if not stage.idea or budget.remaining < 1 or not turn_authority.stage_current(self, budget):
            return None
        audit = None if standalone else {}
        stage.wording = self.expression_hint(event, umo, idea=stage.idea, audit=audit)
        if audit is not None:
            stage.wording_guard = audit.pop("wording_guard", None)
            panel_expression.record_selection(self, event, umo, audit)
        stage.prompt = mod.language_zone(
            persona=stage.language_persona,
            style_card=self.lib["composer"].PROMPT_SYSTEM,
        )
        if style:
            stage.prompt += "\n\n【管理员补充的表达习惯】\n" + style
        if stage.wording:
            stage.prompt += "\n\n" + stage.wording
        stage.prompt += "\n\n【本轮想法】\n" + stage.idea
        leaks = stage.leaks()
        self._write(
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} | umo={umo} | trace={self._trace(event)}"
            f" | zones logic={len(stage.system_prompt) + len(stage.scene)} lang={len(stage.prompt)}"
            f" | leaks={','.join(leaks) if leaks else '-'}"
        )
        if not standalone:
            self._save_prompt_snapshot(event, umo, stage, persona)
        else:
            panel_injection.plain_language(budget, stage)
        return stage

    def sync_tool_face(self, event, req) -> int:
        """Fill legacy single-stage requests only.

        Args:
            event: Message event.
            req: Host provider request.

        Returns:
            Number of tools written into the legacy placeholder.
        """
        if not getattr(req, "_sovereign_exit_request", False) or getattr(req, "_sovereign_language", False):
            return 0
        names = self.lib["inject_guard"]._tool_names(req)
        text = str(getattr(req, "system_prompt", "") or "")
        filled = self.lib["zones"].fill_tools(text, names)
        if filled != text:
            req.system_prompt = filled
        self._write(
            " | ".join(
                [
                    time.strftime("%Y-%m-%d %H:%M:%S"),
                    f"umo={getattr(event, 'unified_msg_origin', '-')}",
                    f"trace={self._trace(event)}",
                    f"tool_face={len(names)}",
                    f"names={'、'.join(names)[:120] or '-'}",
                ]
            )
        )
        return len(names)

    def merge_enabled(self) -> bool:
        # takeover 恒等于合并态（M2 退役 yield 出口后唯一发送结构）；
        # chain_merge 只再决定 shadow 是全静默彩排还是旧链照说。off 永远旁路。
        if self.cfg.get("mode") == self.gate.MODE_OFF:
            return False
        return bool(self.cfg.get("chain_merge")) or self.cfg.get("mode") == self.gate.MODE_TAKEOVER

    async def command_only(self, event):
        """合并态顶部锚点只处理 /统御 命令；裁决挪到旧链数据段之后。"""
        text = (event.get_message_str() or "").strip()
        if not text.startswith("/统御"):
            return
        async for item in self._command(event, text):
            yield item
        event.stop_event()

    def merge_override(self, event, runtime, arb_res, node, result, *, shadow):
        """B0：本地门控是唯一判决者；统御只以能量/冷却做硬否决输入。

        不再用统御 verdict 覆盖 should_speak（双判决链是合并期所有时序阻塞的根因）。
        shadow 全静默只彩排；隐私命中硬否决；统御 precheck（冷却/能量）否决保留 K4 节奏。
        会说时打 native_pipeline 标记防 generation 裸送，并写 merge_speak 供 flush 后准备 Prompt。
        """
        # A reused buffer may still carry a prior approval. Vetoes must
        # invalidate that approval without clearing native suppression.
        metadata = getattr(result, "metadata", None)
        if metadata is not None:
            metadata["merge_speak"] = False
        if shadow:
            return replace(arb_res, should_speak=False, reason="sovereign_shadow_silent")
        if self.cfg.get("dry_run"):
            return replace(arb_res, should_speak=False, reason="sovereign_dry_run")
        media = getattr(runtime, "last_media_gate", None) or {}
        if media.get("privacy_hit"):
            return replace(arb_res, should_speak=False, reason="sovereign_privacy_hit")
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        trace = self._trace(event)
        get = getattr(event, "get_extra", None)
        from .permit import admitted_address
        addressed = admitted_address(self, event)
        if (trace != "-" and callable(get)
                and get("sovereign_foreign_veto") == (umo, trace)
                and self.cfg.get("foreign_hard_veto") and not addressed):
            return replace(arb_res, should_speak=False, reason="sovereign_foreign_veto")
        refusal = self.rt.precheck(
            umo, time.time(),
            addressed=addressed,
        )
        if refusal is not None:
            return replace(arb_res, should_speak=False, reason="sovereign_" + refusal.reason)
        speak = bool(arb_res.should_speak)
        if metadata is not None and speak:
            metadata["native_pipeline"] = True
            metadata["merge_speak"] = True
        return arb_res

    def merge_apply_prompt(self, event, req) -> bool:
        """合并态的 Prompt 权威：最后一个 on_llm_request 钩子重写宿主请求两区。"""
        if req is None or not self.merge_enabled():
            return False
        try:
            if not event.get_extra("sovereign_merge_turn"):
                return False
            zones = event.get_extra("sovereign_merge_zones") or {}
        except (AttributeError, TypeError):
            return False
        if not zones:
            return False
        if getattr(req, "_sovereign_language", False) and not (
            getattr(req, "_sovereign_trace", None) == self._trace(event)
            and zones.get("language_only") and zones.get("prompt") and zones.get("system_prompt")
        ):
            return False
        if zones.get("language_only"):
            from .host_safety import safety_prompt

            LLM_SAFETY_MODE_SYSTEM_PROMPT = safety_prompt()

            # The host populates tools after yield. Replace the per-request surface at the last hook.
            budget = attached(event)
            if (not getattr(req, "_sovereign_language", False) or budget is None
                    or not budget.issued or budget.closed):
                return False
            inject_guard.clear_language_tools(req)
            if (not turn_authority.stage_current(self, budget)
                    or getattr(budget, "_language_seal", None) != turn_authority.language_seal(event, zones)):
                req.prompt = req.system_prompt = ""
                raise ValueError("stale_language_stage")
            if req.conversation is not None:
                raise ValueError("Language generation requires an unbound request")
            if LLM_SAFETY_MODE_SYSTEM_PROMPT in (req.system_prompt or ""):
                zones = {**zones, "system_prompt": LLM_SAFETY_MODE_SYSTEM_PROMPT + "\n\n" + zones["system_prompt"]}
            event.set_extra("sovereign_language_started", time.monotonic())
            target_handoff.recheck(self, event, budget, zones.get("idea", ""))
        req.system_prompt = zones.get("system_prompt", req.system_prompt)
        req.prompt = zones.get("prompt", req.prompt)
        wording = zones.get("wording")
        if wording:
            guard = zones.get("wording_guard")
            if not isinstance(guard, types.SimpleNamespace):
                guard = types.SimpleNamespace()
            if wording != self.expression_hint(event, event.unified_msg_origin, idea=zones["idea"], recheck=guard):
                guard.key = None  # A later host retry must never restore a rejected selection.
                tail = "\n\n【本轮想法】\n" + zones["idea"]
                block = "\n\n" + wording + tail
                req.prompt = req.prompt.removesuffix(block) + tail if req.prompt.endswith(block) else tail
        return True

    def claim_language(self, event, request=None) -> None:
        """Final plugin-controlled dispatch. The host owns retries after this hook."""
        budget = attached(event)
        if not budget or budget.panel.owner is not self._turns.panel.owner:
            raise ValueError("missing_language_budget")
        trace = self._trace(event)
        budget.claim_language(trace, request, event.get_extra("sovereign_language_started"))
        if request is not None:
            from . import slang_receipt
            slang_receipt.offer(self, event, request)
            panel_expression.record_injection(self, event, request)
            if self.cfg.get("prompt_snapshot"):
                self._advance_prompt_snapshot(event, "dispatched", request)
        self._write(
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} | umo={budget.umo} | trace={trace}"
            f" | language_dispatch=host | attempts={','.join(budget.calls)}"
        )

    def record_language(self, event, response) -> str | None:
        """A terminal status grants one telemetry write across all SDK copies."""
        started = event.get_extra("sovereign_language_started")
        budget = attached(event)
        trace = self._trace(event)
        if (started is None or budget is None or budget.panel.owner is not self._turns.panel.owner
                or budget.language_ticket != (trace, started) or response is None or getattr(response, "is_chunk", False)
                or getattr(response, "tools_call_name", None)
                or getattr(response, "role", "assistant") not in ("assistant", "err")):
            return
        from ..llm_adapter import completion_text

        if getattr(response, "role", "assistant") == "assistant":
            from .composer import review_response
            review_response(budget, response, completion_text(response))
        status = "ok" if completion_text(response).strip() else "error"
        elapsed = budget.panel.receipt(trace, status, response)
        event.set_extra("sovereign_language_started", None)
        if elapsed is None:
            return None
        if status == "error":
            from . import slang_receipt
            slang_receipt.settle(event, "")
        self._write(
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} | umo={budget.umo} | trace={trace}"
            f" | language_stage={status} | ms={int(elapsed)}"
        )
        return status

    async def _merge_prepare(self, event, umo, now, verdict, intent, *, reads=None) -> None:
        # The caller revalidates this turn after waiting outside the state lock.
        if event.get_extra("sovereign_merge_turn") or event.get_extra("sovereign_exit_request"):
            return
        budget = self._turns.get(event, umo)
        if self.cfg.get("veto_enabled") and (not budget.veto_result or budget.veto_result[0]):
            return
        if not budget.begin_reply():
            return
        if not event.get_extra("sovereign_trace"):
            event.set_extra("sovereign_trace", str(time.time_ns()))
        budget.panel.identify(self._trace(event))
        stage = await self._zones_for(event, umo, now, verdict, intent, budget=budget, reads=reads)
        if stage is None:
            self.discard_exit_request(event)
            return
        mod = self.lib["zones"]
        language = mod.Zones(system_prompt=mod.LANGUAGE_TASK, prompt=stage.prompt)
        req = mod.build_request(zones=language)
        req._sovereign_exit_request = True
        req._sovereign_language = True
        # The host copies the request, but the original event remains a native delivery.
        req._sovereign_trace = self._trace(event)
        target_handoff.prepare(self, event, budget, stage.idea)
        event.set_extra("sovereign_merge_zones", {
            "system_prompt": language.system_prompt,
            "prompt": language.prompt,
            "wording": stage.wording,
            "wording_guard": getattr(stage, "wording_guard", None),
            "idea": stage.idea,
            "language_only": True,
        })
        budget._language_seal = turn_authority.language_seal(event, event.get_extra("sovereign_merge_zones"))
        event.set_extra("sovereign_merge_turn", True)
        event.set_extra("sovereign_exit_umo", umo)
        event.set_extra("sovereign_exit_request", req)
        budget.panel.language = "prepared"

    def take_exit_request(self, event):
        """出口钩子取走本轮请求。取完就清，免得同一事件被第二次 yield。"""
        try:
            req = event.get_extra("sovereign_exit_request")
            if req is not None:
                event.set_extra("sovereign_exit_request", None)
                budget = attached(event)
                if (not budget or not budget.preparing or budget.issued or budget.remaining < 1
                        or getattr(req, "_sovereign_trace", None) != self._trace(event)):
                    return None
                if not turn_authority.stage_current(self, budget):
                    self.discard_exit_request(event)
                    return None
                budget.issued = True
                budget.panel.mark("exit", "issued")
                if budget.media is not None or getattr(budget, "_language_facts", None) is not None:
                    # Validate the complete text before the host can stream any part of it.
                    event.set_extra("enable_streaming", False)
                budget.panel.language = "issued"
            return req
        except (AttributeError, TypeError):
            return None

    async def prepare_for_turn(self, event, umo, now, *, reads=None) -> None:
        """B0：本地门控放行后（flush 时）才准备两区/请求/快照。"""
        from .permit import admitted_address
        verdict = self.gate.Verdict(
            True, "cd_gate", energy=self.rt.state(umo, now).energy.peek(now),
            addressed=admitted_address(self, event),
        )
        options = {} if reads is None else {"reads": reads}
        await self._merge_prepare(event, umo, now, verdict, event.get_extra("sovereign_intent"), **options)

    def discard_exit_request(self, event) -> None:
        """本地门控否决时清掉锚点可能留下的请求，防出口误发。"""
        budget = attached(event)
        if budget is not None:
            budget._reply_target = None
            budget.media = None
            budget.closed = True
            budget.panel.mark("exit", "discarded")
            budget.panel.close("logic" if budget.preparing else "gate")
            if budget.panel.language == "prepared":
                budget.panel.language = "discarded"
                if self.cfg.get("prompt_snapshot"):
                    self._advance_prompt_snapshot(event, "cancelled")
        try:
            event.set_extra("sovereign_exit_request", None)
        except (AttributeError, TypeError):
            pass

    def _save_prompt_snapshot(self, event, umo, zones, persona: str = "") -> None:
        if not self.cfg.get("prompt_snapshot") or getattr(self, "_closing", False):
            return
        prompt_audit.prepare(self._runtime_dir, self.cfg, event, umo, self._trace(event), zones, persona,
                             writer=getattr(self, "_snapshot_writer", None))

    def _advance_prompt_snapshot(self, event, status, request=None) -> None:
        if not self.cfg.get("prompt_snapshot") or self._closing:
            return
        prompt_audit.advance(self._runtime_dir, event, self._trace(event), status, request,
                             writer=self._snapshot_writer, cfg=self.cfg)

    async def flush_prompt_snapshots(self) -> dict[str, int]:
        """Drain even after disable and return cumulative diagnostic counters."""
        writer = getattr(self, "_snapshot_writer", None)
        if writer is None:
            return dict(written=0, coalesced=0, dropped=0, failed=0)
        return await writer.flush()

    def _prompt_snapshots(self) -> dict:
        if not self.cfg.get("prompt_snapshot") or self._closing:
            return {}
        directory = self._runtime_dir / "prompt_snapshots"
        try:
            sig = (directory.stat().st_mtime_ns, self.cfg.get("prompt_snapshot_keep"),
                   self._snapshot_writer.written)
        except OSError:
            return {}
        hit = self._view_cache.get("snapshots")
        if hit is not None and hit[0] == sig:
            return hit[1]
        data = prompt_audit.read(self._runtime_dir, self.cfg)
        if self.cfg.get("prompt_snapshot") and not self._closing:
            self._view_cache["snapshots"] = (sig, data)
        return data

    def after_host_send(self, event, *, delivered_text="", session_key="", receipt_groups=(), media_receipts=()) -> None:
        """Commit one confirmed turn, including media with no textual content."""
        if not (delivered_text or media_receipts) or not session_key:
            return
        try:
            umo = event.get_extra("sovereign_exit_umo")
            if (event.get_extra("sovereign_merge_turn") is not True
                    or event.get_extra("sovereign_send_accounted")
                    or umo != session_key or umo != event.unified_msg_origin):
                return
        except (AttributeError, TypeError):
            return
        self._record_delivered_text(event, umo, delivered_text, "host", receipt_groups, media_receipts)

    def _record_delivered_text(self, event, umo, said, origin, receipt_groups=(), media_receipts=()):
        event.set_extra("sovereign_send_accounted", True)
        if (turn := attached(event)) is not None and turn.umo == umo:
            turn.panel.mark("delivery", "confirmed_mixed" if said and media_receipts
                            else "confirmed_text" if said else "confirmed_media")
        self._ledger.add_self(umo, said, receipt_groups=receipt_groups, media_receipts=media_receipts)
        if self.cfg.get("prompt_snapshot"):
            self._advance_prompt_snapshot(event, "delivered")
        self.rt_sent += 1
        now = time.time()
        self.rt.on_spoke(umo, now, len(said))
        self._write(
            " | ".join(
                [
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                    f"umo={umo or '-'}", f"trace={self._trace(event)}",
                    f"exit={origin}",
                    f"chars={len(said)}",
                    f"said={said.replace(chr(10), '⏎')[:120]!r}",
                ]
            )
        )

    async def _plain_call(self, umo, budget, role, system, prompt, *, current=None):
        """No host turn or tool permissions for proactive speech and previews."""
        from .host_safety import apply_plain_safety

        pid = str(self.cfg.get("logic_provider_id") or "").strip() if role == "logic" else ""
        pid = pid or await self.context.get_current_chat_provider_id(umo)
        if not isinstance(pid, str) or not pid.strip():
            raise RuntimeError("no_chat_provider")
        settings = dict(self.context.get_config(umo=umo))
        settings["provider_settings"] = dict(settings.get("provider_settings") or {})
        req = ProviderRequest(system_prompt=system)
        apply_plain_safety(settings, req)
        generate = self.context.llm_generate
        options = _supported_kwargs(generate, {"request_max_retries": 1})
        if role == "language":
            options["max_tokens"] = int(self.cfg.get("reply_max_tokens") or 320)
        def invoke_plain():
            if current is not None and not current():
                raise RuntimeError("stale_logic")
            if not ingress.current(self, umo) or not turn_authority.stage_current(self, budget):
                raise RuntimeError("stale_preview")
            mark_dispatch()
            return generate(chat_provider_id=pid, system_prompt=req.system_prompt, prompt=prompt, **options)

        with budget.attempt(role, reserve=int(role == "logic")):
            panel_injection.plain_dispatch(budget, role, req.system_prompt, prompt)
            resp = await context_budget(self.context).run(
                pid, "reply", invoke_plain, external_usage=True,
            )
            report_usage(resp)
        self._record_llm_usage(role, resp, provider_id=pid, umo=umo)
        return resp

    def after_poke_send(self, event, umo: str, text: str) -> None:
        """The action owner calls this only after a successful text dispatch."""
        if (text and umo and event.unified_msg_origin == umo
                and not event.get_extra("sovereign_send_accounted")):
            self._record_delivered_text(event, umo, text, "poke")

    async def poke_reply(self, event, context_text: str, streak: int) -> str:
        """Use the shared Logic and Language stages for a permitted social tap."""
        if self.cfg.get("mode") != self.gate.MODE_TAKEOVER or self.cfg.get("dry_run"):
            return ""
        umo = str(getattr(event, "unified_msg_origin", "") or "")
        now = time.time()
        if (not self._permitted(umo) or getattr(event, "_sovereign_boundary_silence", False)
                or self.rt.precheck(umo, now, addressed=True) is not None):
            return ""
        if (await self.participation_veto(event, umo, now, poke=True))[0]:
            return ""
        speech = await self._standalone_speech(
            event, umo, now, None, poke=True,
            trigger=f"有人戳了你，最近连续第{streak}次。只需简短回应，不提计数。相关记录：{context_text}",
        )
        return "".join(speech.bubbles)

    async def _standalone_speech(self, event, umo, now, verdict, intent=None, trigger="", *, poke=False):
        from ..llm_adapter import require_completion_text

        composer = self.lib["composer"]
        budget = self._turns.get(event, umo) if event is not None else self._turns.standalone(umo)
        budget.panel.identify(self._trace(event))
        if event is None and (await self.participation_veto(None, umo, now, tick_budget=budget))[0]:
            return composer.Speech(error="tick_veto")
        if not budget.begin_reply():
            return composer.Speech(error="budget")
        stage = await self._zones_for(
            event, umo, now, verdict, intent, budget=budget, standalone=True, trigger=trigger, poke=poke,
        )
        if not stage:
            return composer.Speech(error="logic_unavailable")
        try:
            response = await asyncio.wait_for(
                self._plain_call(umo, budget, "language", self.lib["zones"].LANGUAGE_TASK, stage.prompt),
                timeout=float(self.cfg.get("reply_timeout") or 15.0),
            )
            if getattr(response, "tools_call_name", None) or getattr(response, "role", "assistant") != "assistant":
                return composer.Speech(error="invalid_language_response")
            from .guidance import language_text
            if not turn_authority.stage_current(self, budget):
                return composer.Speech(error="stale_persona")
            text = language_text(require_completion_text(response, "language"))
            text = composer.review_text(budget, text)
            if not text:
                return composer.Speech(error="language_control_only")
            bubbles = composer.split_bubbles(text, max_bubbles=int(self.cfg.get("max_bubbles") or 3))
            return composer.Speech(bubbles=bubbles, raw=text)
        except Exception as exc:
            return composer.Speech(error=f"language_error:{type(exc).__name__}")

    async def _deliver(self, event, umo: str, now: float, verdict, intent=None, trigger: str = "") -> None:
        """Rehearse the local generation chain without a live transport."""
        if not ingress.current(self, umo):
            return
        speech = await self._standalone_speech(event, umo, now, verdict, intent, trigger)
        if not ingress.current(self, umo):
            return
        if not speech.ok:
            self._write(
                " | ".join(
                    [
                        time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                        f"umo={umo}", f"trace={self._trace(event)}",
                        f"composer=fail:{speech.error}",
                    ]
                )
            )
            logger.warning("[统御] 表达层空了（%s），这轮闭嘴", speech.error)
            return

        # Scheduled openers have their own guarded send path. This method
        # is for rehearsal only, even if a mode switch occurs during generation.
        for bubble in speech.bubbles:
            self._ledger.add_self(umo, bubble, unsent=True)
        self.rt.on_spoke(umo, time.time(), speech.chars)
        self._write(
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} | umo={umo} | trace={self._trace(event)}"
            f" | dryrun bubbles={len(speech.bubbles)} chars={speech.chars}"
            f" | would_say={' ⏎ '.join(speech.bubbles)}"
        )

    # ------------------------------------------------------------ 注入闸
    def inject_scope(self, event: AstrMessageEvent) -> list[str] | None:
        """粗筛：按白名单收窄本事件的插件集合，返回写进去的名单（没写则 None）。

        用宿主原生的 ``event.plugins_name``——``star_handler.py:169`` 会拿它过滤
        钩子，不在名单里的插件压根不会被调用，也就没机会注入。

        代价说清楚：同一份名单在 ``agent_capabilities.py:65`` 还会过滤 LLM 工具集，
        所以白名单开窄了会连别家的工具一起摘掉。默认空名单 = 不动，就是这个原因。
        名单里必须带上统御核心自己，否则把自己也筛没了。
        """
        if not self.cfg.get("inject_guard_enabled"):
            return None
        allow = self._normalise_allow(self.cfg.get("inject_plugin_allow") or [])
        if not allow:
            return None
        if self.cfg.get("mode") == self.gate.MODE_OFF:
            return None
        if not self._permitted(str(getattr(event, "unified_msg_origin", "") or "")):
            return None
        names = sorted(allow | {PLUGIN_NAME})
        try:
            event.plugins_name = names
        except (AttributeError, TypeError):
            return None
        return names

    def _inject_bases(self, event: AstrMessageEvent) -> dict | None:
        try:
            bases = event.get_extra("sovereign_inject_bases")
        except (AttributeError, TypeError):
            return None
        if isinstance(bases, dict):
            return bases
        bases = {}
        try:
            event.set_extra("sovereign_inject_bases", bases)
        except (AttributeError, TypeError):
            return None
        return bases

    def inject_begin(self, event: AstrMessageEvent, req) -> bool:
        """头钩子：在任何插件动手之前拍快照。按 request 身份存，一轮多次调用互不覆盖。"""
        if req is None or event is None or not self.cfg.get("inject_guard_enabled"):
            return False
        if self.cfg.get("mode") == self.gate.MODE_OFF:
            return False
        if not self._permitted(str(getattr(event, "unified_msg_origin", "") or "")):
            return False
        bases = self._inject_bases(event)
        if bases is None:
            return False
        bases[id(req)] = self.lib["inject_guard"].Surface.take(req)
        return True

    def inject_finish(self, event: AstrMessageEvent, req) -> int:
        """尾钩子：差分判决。影子态和沙盘态只记日志，接管态且非沙盘才真裁。"""
        if req is None or event is None or not self.cfg.get("inject_guard_enabled"):
            return 0
        bases = self._inject_bases(event)
        if not bases:
            return 0
        # 取完就删，别让快照跟着事件对象长住
        before = bases.pop(id(req), None)
        if before is None:
            return 0
        mod = self.lib["inject_guard"]
        guard = mod.InjectGuard(
            allow_markers=self.cfg.get("inject_allow_markers") or (),
            deny_markers=self.cfg.get("inject_deny_markers") or (),
            max_chars=int(self.cfg.get("inject_max_chars", mod.DEFAULT_MAX_CHARS)),
            max_parts=int(self.cfg.get("inject_max_parts", mod.DEFAULT_MAX_PARTS)),
            allow_tools=self.cfg.get("inject_allow_tools") or (),
            deny_tools=self.cfg.get("inject_deny_tools") or (),
            classify_instructions=bool(self.cfg.get("inject_classify", True)),
        )
        report = guard.audit(req, before)
        if not report:
            return 0
        enforce = (
            self.cfg.get("mode") == self.gate.MODE_TAKEOVER
            and not self.cfg.get("dry_run")
        )
        cut = guard.apply(req, before, report) if enforce else 0
        panel_injection.guard(attached(event), req, report, enforce, cut)
        lines = report.render()
        for line in lines:
            logger.info("[统御] 注入闸%s %s", "（已裁）" if enforce else "（只看）", line)
        # 归因必须落账：宿主日志会滚走、还混着测试 mock 流量，彩排归因得能在账本里读。
        # 闸拿不到插件署名（call_event_hook 改完不留名），所以「谁」只到
        # surface + 内容片段这一层，这里读不出插件名。
        self._write(
            " | ".join(
                [
                    time.strftime("%Y-%m-%d %H:%M:%S"),
                    f"umo={getattr(event, 'unified_msg_origin', '-')}",
                    f"trace={self._trace(event)}",
                    f"inject={'enforce' if enforce else 'observe'}",
                    f"kept={len(report.items) - len(report.dropped())}",
                    f"dropped={len(report.dropped())}",
                    f"cut={cut}",
                    f"incoming={report.added_chars()}",
                    "items=" + " ; ".join(lines[:12]),
                ]
            )
        )
        return cut

    # ------------------------------------------------------------ 真开关
    def _desired_plugin_set(self) -> list[str] | None:
        """接管态才收窄；影子态和 off 一律不收——彩排期间别家还得照常说话。"""
        if self.cfg.get("mode") != self.gate.MODE_TAKEOVER or self.cfg.get("dry_run"):
            return None
        allow = self._normalise_allow(self.cfg.get("inject_plugin_allow") or [])
        return [PLUGIN_SET_MARK] + sorted(allow | {PLUGIN_NAME})

    def _group_active(self, umo: str) -> bool:
        parts = umo.rsplit(":", 2)
        if len(parts) != 3 or parts[1] != "GroupMessage" or not parts[2] or not self._permitted(umo):
            return False
        host = getattr(self, "expression_host", None)
        if host is None:
            return True
        return bool(not host._shutting_down and host.is_group_takeover_enabled(parts[2])
                    and not host.shadow_mode and not host.is_session_shadow_mode(umo, group_id=parts[2]))

    async def sync_plugin_set(self, umo: str) -> str:
        if not umo or self._closing:
            return "off"
        async with self._override_locks[hash(umo) % len(self._override_locks)]:
            if self._closing:
                return "off"
            return await self._sync_plugin_set(umo)

    async def _sync_plugin_set(self, umo: str) -> str:
        """把本群的 plugin_set 对齐到当前模式。返回 written / cleared / skip / off。

        和 ``inject_scope`` 的区别：那个只改本事件的内存字段，这一轮过去就没了；
        这个写宿主的会话绑定，**持久化**，下一轮 WakingCheckStage 直接按它筛插件。
        所以它才是「真开关」，也是唯一会留下跨重启副作用的一处。

        四条自律：
            * 默认关（``plugin_set_enabled=False``），不开就不新增任何限制；
            * 关着也要撤掉自己以前留下的那条（``_sweep_residue``），否则用户
              关掉开关、或进程崩了没跑到 terminate，别家就被永久关在门外；
            * 只认带 ``PLUGIN_SET_MARK`` 的那条为自己写的，别人设的白名单不碰；
            * 非接管态传 None 精确删掉自己那条，不是 clear_overrides 一把梭。

        本轮写、下一轮生效——消息钩子跑在 WakingCheckStage 之后，赶不上这一轮。
        """
        if not umo:
            return "off"
        if self.cfg.get("plugin_set_enabled") is not True:
            return await self._sweep_residue(umo)
        # On scope exit, clean an owned override without narrowing any new group.
        self._plugin_set_swept.discard(umo)
        desired = self._desired_plugin_set() if self._group_active(umo) else None
        signature = tuple(desired) if desired else ()
        if self._plugin_set_done.get(umo) == signature:
            return "skip"
        try:
            current = await _read_overrides(umo)
        except Exception as exc:
            logger.warning("[统御] 读会话覆盖失败 %s: %s", umo, exc)
            return "skip"
        if not isinstance(current, dict) or self._closing:
            return "skip"
        if desired and (not self._group_active(umo) or self.cfg.get("plugin_set_enabled") is not True
                        or self._desired_plugin_set() != desired):
            return "skip"
        existing = current.get("plugin_set")
        owned = isinstance(existing, list) and PLUGIN_SET_MARK in existing
        if desired is None:
            if not owned:
                self._plugin_set_done[umo] = ()
                return "skip"
            changes = {"plugin_set": None}
            action = "cleared"
        else:
            if existing is not None and not owned:
                # 用户自己在面板里给这个群设过白名单。不能替他改掉。
                logger.warning("[统御] %s 已有非统御的 plugin_set，跳过写入", umo)
                return "skip"
            if owned and list(existing) == desired:
                self._plugin_set_done[umo] = signature
                return "skip"
            changes = {"plugin_set": desired}
            action = "written"
        try:
            await _write_overrides(umo, changes)
        except Exception as exc:
            logger.warning("[统御] 写会话覆盖失败 %s: %s", umo, exc)
            return "skip"
        self._plugin_set_done[umo] = signature
        logger.info("[统御] plugin_set %s：%s → %s", action, umo, desired)
        return action

    async def _sweep_residue(self, umo: str) -> str:
        """真开关关着时，只撤自己以前留下的那条限制，不新增任何限制。

        开关的语义是「以后别再收窄」，不是「把已经收窄的留着」。用户关掉
        ``plugin_set_enabled``、或进程崩了没跑到 terminate，持久化的 plugin_set
        会一直把别家插件关在门外——硬约束 7 不允许这样。
        每个会话每进程只探一次，不给每条消息的热路径加 IO；读/写失败不记完成，
        下轮再试。
        """
        if umo in self._plugin_set_swept:
            return "off"
        try:
            current = await _read_overrides(umo)
        except Exception as exc:
            logger.warning("[统御] 读会话覆盖失败 %s: %s", umo, exc)
            return "off"
        if not isinstance(current, dict):
            return "off"
        self._plugin_set_done.pop(umo, None)
        self._plugin_set_swept.add(umo)
        existing = current.get("plugin_set")
        if not (isinstance(existing, list) and PLUGIN_SET_MARK in existing):
            return "off"
        try:
            await _write_overrides(umo, {"plugin_set": None})
        except Exception as exc:
            logger.warning("[统御] 清理残留 plugin_set 失败 %s: %s", umo, exc)
            self._plugin_set_swept.discard(umo)
            return "off"
        self._plugin_set_done.pop(umo, None)
        logger.info("[统御] plugin_set 残留已清（真开关关着）：%s", umo)
        return "cleared"

    # ------------------------------------------------------------ 工具
    @staticmethod
    def _normalise_allow(raw) -> set:
        if isinstance(raw, str):
            raw = [raw]
        out = set()
        for item in raw or []:
            text = str(item or "").strip()
            if text:
                out.add(text)
        return out

    def _foreign_veto(self, thread, addressed: bool) -> bool:
        """两人转的私聊线，硬否决（K5）。

        原来只把 jev 权重压低，可概率墙是乘法：能量顶满时 cap 0.85 乘个 0.15
        还剩 0.13，十条里照样插一条进去。人家一对一聊得正好，插一句就是打扰。
        被点名不否决——那说明人家主动把你拉进来了，此时 thread 本来也会判 mine。
        """
        if addressed or not self.cfg.get("foreign_hard_veto"):
            return False
        return bool(thread is not None and thread.foreign)

    def _permitted(self, umo: str) -> bool:
        """空名单 = 不限。给群号或完整 umo 都认，少踩一次格式坑。"""
        if not self._allow:
            return True
        if umo in self._allow:
            return True
        tail = umo.split(":")[-1]
        return tail in self._allow

    @staticmethod
    def _self_id(event: AstrMessageEvent) -> str:
        try:
            return str(event.get_self_id())
        except Exception:
            return ""

    @staticmethod
    def _sender_name(event: AstrMessageEvent) -> str:
        """群名片优先，取不到退回 QQ 号。历史里全是数字账号名读起来没人味。"""
        try:
            name = event.get_sender_name()
            if name:
                return str(name)
        except Exception:
            pass
        return str(event.get_sender_id() or "")

    def _is_addressed(self, event: AstrMessageEvent) -> bool:
        """真 @ 或引用自己。event.is_at_or_wake_command 在空前缀下不可信。"""
        me = self._self_id(event)
        if not me:
            return False
        try:
            for msg in event.get_messages():
                kind = type(msg).__name__
                if kind == "At" and str(getattr(msg, "qq", "")) == me:
                    return True
                if kind == "Reply" and str(getattr(msg, "sender_id", "")) == me:
                    return True
        except (AttributeError, TypeError, ValueError):
            return False
        return False

    def _at_ids(self, event: AstrMessageEvent) -> tuple:
        """这一条 @ 到的平台 id。问卷的「只对着别人说」判断要 id，不能用昵称。"""
        ids: list[str] = []
        try:
            for msg in event.get_messages():
                if type(msg).__name__ != "At":
                    continue
                qq = str(getattr(msg, "qq", "") or "")
                if qq and qq not in ids:
                    ids.append(qq)
        except (AttributeError, TypeError, ValueError):
            return tuple(ids)
        return tuple(ids)

    def _addressees(self, event: AstrMessageEvent) -> tuple[str, tuple]:
        """取这一条「对谁说」的结构化证据：引用的作者优先，其次是 @ 到的昵称。

        没有它，判对象只能靠「昵称字面出现在文本里」猜——那是 ``target=群里所有人``
        占绝大多数的直接原因。这里只采集，不改判断。
        """
        reply_to = ""
        at_names: list[str] = []
        try:
            for msg in event.get_messages():
                kind = type(msg).__name__
                if kind == "Reply" and not reply_to:
                    reply_to = str(getattr(msg, "sender_nickname", "") or "") or str(
                        getattr(msg, "sender_id", "") or ""
                    )
                elif kind == "At":
                    name = str(getattr(msg, "name", "") or "") or str(getattr(msg, "qq", "") or "")
                    if name and name not in at_names:
                        at_names.append(name)
        except (AttributeError, TypeError, ValueError):
            return reply_to, tuple(at_names)
        return reply_to, tuple(at_names)

    @staticmethod
    def _trace(event: AstrMessageEvent) -> str:
        """取这一轮的 trace。命令路径没有它，返回 "-"，账里照样能读。"""
        try:
            return str(event.get_extra("sovereign_trace") or "-")
        except (AttributeError, TypeError):
            return "-"

    def _write(self, line: str) -> None:
        """写账。超过 2MB 就滚一份，不然跑几天就成一本翻不动的书。

        滚动检查每 64 行做一次：原来每行两次 syscall（exists+stat），
        一轮六行账就是十二次；延迟最多 64 行（几 KB）滚一次，可接受。
        """
        try:
            self._writes_since_roll += 1
            if self._writes_since_roll % 64 == 0:
                if self._adj_log.exists() and self._adj_log.stat().st_size > 2 * 1024 * 1024:
                    backup = self._adj_log.with_suffix(".log.1")
                    try:
                        if backup.exists():
                            backup.unlink()
                        self._adj_log.rename(backup)
                    except OSError:
                        pass
            with self._adj_log.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass

    # ------------------------------------------------------------ 主闸
    async def adjudicate(self, event: AstrMessageEvent):
        if self._closing:
            return
        text = (event.get_message_str() or "").strip()
        if text.startswith("/统御"):
            async for item in self._command(event, text):
                yield item
            # 命令是我们自己的，别让它流到任何人设模型那里去
            event.stop_event()
            return

        mode = self.rt.cfg.get("mode", "off")
        if mode == self.gate.MODE_OFF:
            return

        umo = event.unified_msg_origin
        if not self._permitted(umo):
            return

        # 合并态锚点已下移到 boundary 之后：屏蔽/静默轮在这里硬否决，
        # 不再像旧结构那样跑在边界计算之前、拿不到这些输入。
        if (getattr(event, "_sovereign_boundary_silence", False)
                or (self.merge_enabled() and getattr(event, "_sovereign_blocks_native", False))):
            self._write(
                " | ".join(
                    [
                        time.strftime("%Y-%m-%d %H:%M:%S"),
                        f"mode={mode}", f"umo={umo}",
                        "verdict=boundary_silence",
                    ]
                )
            )
            return

        if not ingress.current(self, umo):
            return
        now = time.time()
        live = ingress.live(self, event)
        addressed = (live.host._wake_kind(live.parsed, live.session) in ("at", "quote", "poke")
                     if live is not None else self._is_addressed(event))
        turn = self._turns.get(event, umo)
        if turn.entered or turn.closed or turn.preparing:
            return
        turn.entered = True
        self.seen += 1
        # 每一轮发一个短 trace，把裁决行、意图行、台词行串起来。
        # 不串的话彩排账没法读：三行分散在文件里，只能靠时间戳猜。
        trace = str(time.time_ns())
        turn.panel.identify(trace)
        try:
            event.set_extra("sovereign_trace", trace)
        except (AttributeError, TypeError):
            pass

        panel_injection.begin(self, event, turn)
        # 先入账再裁决：这一条对后面的 compose 来说是历史，但对自己这轮是触发项。
        # 取历史时用 drop_last=1 把它剔掉，免得模型把同一句话读成两件事。
        reply_to, at_names = self._addressees(event)
        self._ledger.add(
            umo,
            text=event.get_message_str() or "",
            message_id=(getattr(getattr(event, "message_obj", None), "message_id", "")
                        or getattr(event, "message_id", "")),
            sender_id=event.get_sender_id(),
            sender_name=self._sender_name(event),
            is_self=(event.get_sender_id() == self._self_id(event)),
            ts=now,
            reply_to=reply_to,
            at_names=at_names,
        )

        # 入场判定先跑：该不该接。它说 silent 就连能量都不该涨——
        # 一堆图片和附和词把能量喂满，是最典型的假信号。
        history = [row for row in self._ledger.lines(umo)[:-1] if not row.unsent]
        thread = self.lib["route"].classify(
            history,
            text=event.get_message_str() or "",
            sender_id=event.get_sender_id(),
            self_names=(str(self.cfg.get("self_name") or ""),),
        )
        intent = self.lib["jev"].judge(
            history,
            text=event.get_message_str() or "",
            addressed=addressed,
            thread=thread,
        )
        vetoed = self._foreign_veto(thread, addressed)
        if vetoed:
            event.set_extra("sovereign_foreign_veto", (umo, trace))
        if live is not None:
            from . import permit
            observation = permit.stage(self, event, live.session, live.parsed, intent, thread, turn)
            if not intent.silent and not vetoed and observation.disposition not in ("stop", "wait", "peer"):
                self._react(umo, now, intent, thread, text)
                self.rt.on_message(umo, now, addressed=addressed)
            return
        if intent.silent or vetoed:
            turn.panel.mark("question", "skipped")
            turn.panel.mark("advice", "withhold")
            self._write(
                " | ".join(
                    [
                        time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                        f"mode={mode}",
                        f"trace={trace}",
                        f"umo={umo}",
                        f"text={(event.get_message_str() or '')[:60]!r}",
                        f"addressed={addressed}",
                        thread.one_line(),
                        f"jev={intent.one_line()}",
                        "verdict=foreign_veto" if vetoed else "verdict=skipped",
                        f"total={self.seen}",
                    ]
                )
            )
            return

        self._react(umo, now, intent, thread, event.get_message_str() or "")
        self.rt.on_message(umo, now, addressed=addressed)

        # 确定性墙先过：冷却/能量挡掉的轮次不该花一次 LLM 调用去买模型意见。
        # 两条链并成一条之后，问卷开销仍然被节奏闸限住，靠的就是这个顺序。
        model = None
        verdict = self.rt.precheck(umo, now, addressed=addressed)
        if verdict is None:
            intent, model = await self._model_intent(
                event, umo, now, intent, thread, addressed, history=history
            )
            if not ingress.current(self, umo):
                turn.panel.mark("question", "outdated")
                turn.closed = True
                turn.panel.close("stale")
                return
            if intent.silent:
                # 模型判「不该接」，和规则判 silent 同一档：不掷骰子。
                verdict = self.gate.Verdict(
                    False,
                    intent.reason,
                    energy=self.rt.state(umo, now).energy.peek(now),
                )
            else:
                verdict = self.rt.judge(umo, now, addressed=addressed, prior=intent.weight)

        if model is not None:
            question = "valid"
        elif "jev" in turn.panel.fallbacks:
            question = "fallback"
        elif addressed:
            question = "direct"
        elif self.cfg.get("jev_backend") == "rules":
            question = "rules"
        else:
            question = "skipped"
        turn.panel.mark("question", question)
        turn.panel.mark("advice", "allow" if verdict.speak else "withhold")
        spent = 0.0
        if verdict.speak:
            self.said += 1
            if mode == self.gate.MODE_SHADOW:
                # 影子模式必须把这一轮走完，不然能量只涨不跌：20 分钟就能顶满，
                # 之后每条裁决都是 0.85 想说，账本全是噪声。按 0 字扣基础成本，
                # 模拟「真接管时说了这么一句」的代价。
                spent = self.rt.on_spoke(umo, now, 0)

            if mode == self.gate.MODE_TAKEOVER and self.cfg.get("dry_run"):
                # 沙盘态仍走老路：链路全跑、台词记进账（标 unsent），一个字不发。
                await self._deliver(event, umo, now, verdict, intent)
            elif mode == self.gate.MODE_SHADOW and self.cfg.get("planner_enabled"):
                # 影子态也要走完整链路。只出意图不出台词，彩排就永远看不到
                # 「真消息进来它会说什么」——那正是彩排最想看的。
                # 发不发由 _deliver 里的 dry_run 决定，那边记账不发。
                # 仍然丢后台，别阻塞 pipeline。
                task = asyncio.create_task(self._deliver(event, umo, now, verdict, intent))
                self._inflight.add(task)
                task.add_done_callback(self._inflight.discard)

        text = (event.get_message_str() or "").replace("\n", "⏎")[:60]
        self._write(
            " | ".join(
                [
                    time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                    f"mode={mode}",
                    f"trace={trace}",
                    f"umo={umo}",
                    f"text={text!r}",
                    f"addressed={addressed}",
                    thread.one_line(),
                    f"jev={intent.one_line()}",
                    f"model={model.one_line() if model is not None else '-'}",
                    verdict.one_line(),
                    f"shadow_spent={spent:.1f}",
                    f"total={self.seen} would_speak={self.said}",
                ]
            )
        )
        logger.info("[统御] %s %s", umo, verdict.one_line())

        if mode != self.gate.MODE_TAKEOVER and not self.merge_enabled():
            return

        # sovereign_verdict 供回放与诊断。合并发言许可取本地门控结果，
        # sovereign_intent 继续传给规划器。影子模式在 merge_override 中拦截。
        try:
            event.set_extra("sovereign_verdict", verdict.as_dict())
            event.set_extra("sovereign_intent", intent)
        except (AttributeError, TypeError):
            pass

    # ------------------------------------------------------------ 私聊命令
    async def command_private(self, event: AstrMessageEvent):
        """私聊只跑 /统御 这组命令，不进裁决闸——闸是群里的账，私聊不该扣。"""
        text = (event.get_message_str() or "").strip()
        if not text.startswith("/统御"):
            return
        async for item in self._command(event, text):
            yield item
        event.stop_event()

    # ------------------------------------------------------------ 命令
    # 空前缀下 is_at_or_wake_command 恒为 False，command filter 第一行就把它挡了
    # （command.py:215），所以 @filter.command 一个都不会触发。只能自己解析。
    async def _command(self, event: AstrMessageEvent, text: str):
        parts = text[1:].split()
        name = parts[0] if parts else ""
        args = parts[1:]

        if not ingress.admin(event):
            yield event.plain_result("仅管理员可使用统御管理命令。")
            return
        if name in {"统御试牌", "统御试话", "统御彩排", "统御模式"}:
            scope = str(getattr(event, "unified_msg_origin", "") or "")
            host = self.expression_host
            prefix, marker, group = scope.rpartition(":GroupMessage:")
            if (not prefix or not marker or not group or host is None or self._closing
                    or not host.is_group_takeover_enabled(group) or not self._permitted(scope)):
                yield event.plain_result("当前会话无权执行此统御操作。")
                return
        if name == "统御状态":
            async for item in self._cmd_status(event):
                yield item
        elif name == "统御模式":
            async for item in self._cmd_switch(event, args[0] if args else ""):
                yield item
        elif name == "统御试牌":
            async for item in self._cmd_probe(event, " ".join(args)):
                yield item
        elif name == "统御试话":
            async for item in self._cmd_speak(event, " ".join(args)):
                yield item
        elif name == "统御彩排":
            async for item in self._cmd_rehearsal(event):
                yield item
        else:
            yield event.plain_result(
                "有的：/统御状态  /统御模式 off|shadow|takeover  /统御试牌 [想试的话]  /统御试话 [想试的话]  /统御彩排"
            )

    async def _cmd_status(self, event: AstrMessageEvent):
        """一眼看全。彩排要评估的东西多，翻日志太慢。"""
        sm = self.lib["state_machine"]
        now = time.time()
        mode = self.rt.cfg.get("mode", "off")
        umo = event.unified_msg_origin
        state = self.rt.state(umo, now)
        energy = state.energy.peek(now)

        base = "按回复只读，未缓存" if self.cfg.get("baseline_enabled") else "已关闭"
        last_msg = self._ledger.last_at(umo)
        since = f"{int(now - last_msg)} 秒前" if last_msg else "无记录"
        tick_task = self._tick_task
        tick_on = bool(tick_task is not None and not tick_task.done())

        lines = [
            f"模式 {mode}｜沙盘 {'开（只记账不发）' if self.cfg.get('dry_run') else '关（真发）'}"
            f"｜tick {'跑着' if tick_on else '停了'}（每 {float(self.cfg.get('tick_interval') or 60):.0f}s）",
            f"energy {energy:.1f}（地板 {self.lib['gate'].DEFAULTS['energy_floor']:.0f}"
            f"／插话 {sm.TH_INTERJECT:.0f}／开话题 {sm.TH_OPEN_TOPIC:.0f}）",
            f"情绪 warmth {state.affect.warmth:+.2f}  volatility {state.affect.volatility:.2f}"
            f"  focus {state.affect.focus:.2f}",
            f"底色 {base}",
            f"线路 {self._last_thread.get(umo, '（还没判过）')}｜群里最后一条 {since}",
            f"工具 {'、'.join(self._toolbox.names()) or '无'}",
            f"观测 {self.seen} 条｜裁决会说 {self.said} 条"
            f"｜planner {self.planned} 次（降级 {self.planner_degraded}）"
            f"｜累积发言 {state.spoken_count} 次",
            f"账本 {self._adj_log.name}",
        ]
        if self.rt.storage_error == "read":
            lines.append("状态文件无法读取，已暂停覆盖。请备份并修复后重载插件。")
        elif self.rt.storage_error == "write":
            lines.append("最近一次状态保存失败，请检查数据目录的写入权限和可用空间。")
        yield event.plain_result("\n".join(lines))

    async def _cmd_switch(self, event: AstrMessageEvent, mode: str = ""):
        mode = (mode or "").strip().lower()
        if mode not in self.gate.MODES:
            yield event.plain_result("可用：off / shadow / takeover")
            return
        # 两份 cfg 都要写：adjudicate 读 rt.cfg，而 inject_finish
        # 的「接管态才真裁」和 _desired_plugin_set 读 self.cfg。只写一份就会
        # 「真接管发言、但注入闸只看不裁、plugin_set 不收窄」（K7）。
        changed = self.cfg.get("mode") != mode
        self.cfg["mode"] = mode
        self.rt.cfg["mode"] = mode
        if changed:
            self._mode_generation += 1
            engine = getattr(self.internal_horizons, "engine", None)
            if engine is not None and mode != self.gate.MODE_TAKEOVER:
                from .horizons_derive.core import feedback_access
                try:
                    feedback_access.invalidate(engine)
                except Exception as exc:
                    engine._feedback_fault = True
                    logger.error("[Horizons] mode change suspended feedback: %s", type(exc).__name__)
        note = {
            "off": "停用统御裁决，基础流程仍按自身开关工作。",
            "shadow": "仅观察统御判断，是否静默取决于合并和全局设置。",
            "takeover": "由基础群聊门控决定发言许可，统御可进一步否决。",
        }[mode]
        yield event.plain_result(f"本实例临时切到 {mode}。{note}（重载后恢复已存配置）")

    async def _cmd_probe(self, event: AstrMessageEvent, content: str = ""):
        now = time.time()
        umo = event.unified_msg_origin
        state = self.rt.state(umo, now)
        try:
            hint = await self.lib["planner"].plan(
                self._make_planner_call(umo),
                state_lines=state.hint_lines(now),
                recent_lines=[],
                addressed=True,
                trigger=(content.strip() or "随口说一句，别太长"),
                self_name=str(self.cfg.get("self_name") or ""),
                max_tokens=int(self.cfg.get("planner_max_tokens") or 220),
                timeout=float(self.cfg.get("planner_timeout") or 8.0),
            )
        except Exception as exc:
            yield event.plain_result(f"planner 崩了：{type(exc).__name__}: {exc}")
            return
        body = "（没有产出可用意图）" if hint.is_empty() else hint.render()
        yield event.plain_result(
            f"timing={hint.timing}｜degraded={hint.degraded or '-'}\n\n{body}"
        )

    async def _cmd_speak(self, event: AstrMessageEvent, content: str = ""):
        """走完整表达链路但不发出去，把台词原样给你看。"""
        now = time.time()
        umo = event.unified_msg_origin
        verdict = self.rt.judge(umo, now, addressed=True)
        speech = await self._standalone_speech(
            event, umo, now, verdict, trigger=content.strip() or "随口说一句，别太长",
        )
        if not speech.ok:
            yield event.plain_result(f"表达层空了：{speech.error}")
            return
        body = "\n".join(f"· {b}" for b in speech.bubbles)
        yield event.plain_result(
            f"本来会说（{len(speech.bubbles)} 条 / {speech.chars} 字）：\n{body}"
        )

    async def _cmd_rehearsal(self, event: AstrMessageEvent):
        """看当天的彩排：它在哪条消息下、本来会说什么。"""
        today = time.strftime("%Y-%m-%d")
        try:
            raw = self._adj_log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            yield event.plain_result("还没有账本。")
            return

        rows = [ln for ln in raw.splitlines() if ln.startswith(today)]
        if not rows:
            yield event.plain_result("今天还没有记录。")
            return

        # trace -> 触发文本，用来把台词和它回应的话对上
        trigger: dict = {}
        for ln in rows:
            hit_trace = re.search(r"trace=(\d+)", ln)
            hit_text = re.search(r"text='(.*?)'", ln)
            if hit_trace and hit_text:
                trigger[hit_trace.group(1)] = hit_text.group(1)

        said = [ln for ln in rows if "would_say=" in ln]
        if not said:
            yield event.plain_result(
                f"今天 {len(rows)} 条记录，裁决通过 0 次。\n"
                f"（彩排要先 /统御模式 takeover，shadow 只判不说话）"
            )
            return

        out = [f"今天 {len(rows)} 条，裁决通过 {len(said)} 次，后 {min(len(said), 10)} 次如下："]
        for ln in said[-10:]:
            hit_trace = re.search(r"trace=(\d+)", ln)
            who = trigger.get(hit_trace.group(1), "?") if hit_trace else "?"
            body = ln.split("would_say=")[-1]
            out.append(f"\n{ln[11:19]} 回应 {who!r}\n   → {body.replace(' ⏎ ', ' / ')}")
        yield event.plain_result("\n".join(out))
