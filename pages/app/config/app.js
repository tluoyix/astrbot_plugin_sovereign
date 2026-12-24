import {msg, tr, setText, apply} from "../shared/series-ui.js";
import { friendlyError } from "./api.js";
import { mountIntegrationStatus } from "./integration_status.js";

import { domains, domainOf, domainForPage, isCustomized, normalizeSearch, matchesTerms } from "./domains.js";
import { fieldInfo } from "./audit-labels.js";
import {
  activeStages, applicationStatus, applicationSummary, excludedGroup, groupNumber,
  invalidStageModels, requireConfigReceipt, stageKey, STAGE_LABELS, usesStageModels,
} from "../shared/config-state.js";

const PLUGIN = "astrbot_plugin_sovereign";
const REQUEST_TIMEOUT_MS = 8000;
const CHAT_PROVIDER_KEYS = new Set([
  "reply_provider",
  "vibe_provider",
  "decision_provider",
  "topic_reranker_provider",
  "discussion_llm_provider",
  "peer_llm_provider",
  "decision_llm_provider",
  "light_analysis_provider",
  "vision_provider",
]);
const EMBEDDING_PROVIDER_KEYS = new Set(["embedding_provider"]);
const RERANK_PROVIDER_KEYS = new Set(["discussion_reranker_provider", "peer_reranker_provider", "rerank_provider"]);
const ROUTE_KEYS = new Set([
  "enable", "shadow_mode", "takeover_all", "takeover_groups", "exclude_groups",
  "decision_provider", "reply_provider",
  "participation_backend", "decision_llm_provider",
  "topic_reranker_enabled", ]);
const BASE_BASIC_KEYS = new Set([
  "private_chat_enabled", "peer_bot_ids", "peer_bot_max_rounds", "peer_bot_reset_seconds",
  "context_completion_enabled",
  "enable", "shadow_mode", "takeover_all", "takeover_groups", "exclude_groups",
  "reply_probability_threshold", "quote_reply_threshold", "name_reply_threshold", "reply_provider", "reply_timeout", "bot_names",
  "narrative_enabled", "narrative_all_groups", "narrative_sessions", "narrative_private_chat_enabled",
  "narrative_outreach_enabled", "narrative_outreach_sessions",
]);
const BASIC_HINTS = {
  private_chat_enabled: "私聊接管独立于群范围，仍需满足主开关与运行条件。",
  participation_backend: "基础参与判断可使用 Jev 或普通聊天模型。统御阶段另选模型。",
  decision_llm_provider: "留空先沿用回复模型，再跟随当前会话模型。",
  decision_llm_timeout: "普通聊天模型参与判断的等待秒数。",
  peer_bot_ids: "填写其他机器人的账号，每行一个，用于识别机器人互动。",
  peer_bot_max_rounds: "限制连续机器人互聊的轮数。",
  peer_bot_reset_seconds: "超过该间隔后重新计算互聊轮数，单位为秒。",
  context_completion_enabled: "缺少关键上下文时先补查一次（限时8秒），再复判并回复或澄清；群聊与戳戳共用。",
  quote_reply_threshold: "引用机器人的对象置信门槛；达到门槛后仍需通过动作判断。规则模式下真实平台引用可直接确认对象。这不是随机回复概率。",
  name_reply_threshold: "昵称呼唤的对象置信门槛；仅把机器人当作谈论对象时不强制接话，动作判断独立生效。这不是随机回复概率。",
  enable: "关闭后，本插件不会处理群聊消息。",
  shadow_mode: "观察模式只记录判断，不发送插件回复。",
  takeover_all: "选择指定群或全部群。排除名单始终优先。",
  takeover_groups: "仅在“指定群”模式生效；多个群号用逗号或换行分隔。",
  exclude_groups: "这里的群始终不接管，即使选择全部群。",
  bot_names: "填写机器人昵称。规则模式根据真实 @、引用和明确呼唤识别对象；普通参与仍由决策模型判断，成员屏蔽和停止策略优先。",
  decision_provider: "选择已启用的 Jev / System One 或 OpenAI Decisions 模型。地址和密钥沿用该模型服务。",
  jev_timeout: "普通参与判断超时后继续旁听。真实 @ 直接进入回复链，不等待是否开口判断；成员屏蔽和停止策略仍生效。",
  jev_min_confidence: "普通群聊动作门槛 0.3–0.95；状态、长度或理由不确定时采用默认值。引用和昵称对象门槛分别由对应百分比设置控制，动作判断仍独立生效。",
  reply_probability_threshold: "填 0–100；例如 60 表示普通群聊开口概率达到 60% 才回复。@不受这个门槛限制；引用和昵称使用各自的对象门槛；昵称还需通过动作判断。",
  reply_provider: "生成基础回复正文，留空使用当前会话模型。普通 LLM 决策也可沿用此模型。",
  reply_timeout: "回复生成总时限，与决策时限独立。真实 @ 生成失败时可反馈简短状态；已停止、失效或受屏蔽的回合不补发。",
  narrative_enabled: "启用角色持续生活与状态共享。选择全部群或填写完整会话 UMO，可用能力取决于当前叙事服务。",
  narrative_all_groups: "明确对所有群启用持续生活；只接入角色与生活配置匹配的群聊，私聊和明确卸下角色的会话仍跳过。此开关不随“全部群接管”自动开启，生活配置的范围也须匹配。",
  narrative_sessions: "未开启“全部群叙事”时只对这些完整会话 UMO 生效，例如 qq-main:GroupMessage:123456；每行一个。开启全部群叙事后此列表无需填写，可保留以便以后切回指定会话。",
  narrative_private_chat_enabled: "需同时开启私聊接管，并在角色世界开启私聊叙事。私聊证据仅用于原私聊会话。",
  narrative_outreach_enabled: "允许已启用叙事的会话接收有明确动机的主动联系；生活推进本身不会强制发言。可在更多与运维中的本地小本（旧）中单独暂停。",
  narrative_outreach_sessions: "留空允许所有已接管且启用叙事的群聊和私聊。填写后仅允许精确匹配的完整 UMO，每行一个。",
};
const OPTION_LABELS = {
  participation_backend: { jev: "Jev／原生抉择（默认）", llm: "普通 LLM 参与决策" },
  discussion_judgment_mode: { rerank: "规则＋原生重排序（默认）", llm: "LLM 判断对象与讨论" },
  // Keep participation labels identical to the control panel.
  presence_knob: { ghost: "隐身", sensible: "懂事（默认）", lively: "活跃" },
  pipeline_mode: { filter: "过滤（默认，不影响其它插件）", exclusive: "独占（会吞掉后续插件）" },
};

const CONFIG_GROUPS = [
  {
    "id": "basics",
    "title": "启用与接管范围",
    "blurb": "先确定在哪些群生效，以及使用哪种决策方式",
    "open": true,
    "keys": [
      "enable",
      "private_chat_enabled",
      "pipeline_mode",
      "resource_profile",
      "takeover_all",
      "takeover_groups",
      "exclude_groups",
      "sovereign_group_allow",
      "peer_shadow_sessions",
      "bot_names",
      "peer_bot_ids",
      "peer_bot_max_rounds",
      "peer_bot_reset_seconds",
      "command_prefix"
    ]
  },
  {
    "id": "decision",
    "title": "决策模型",
    "blurb": "决定是否开口、动作、目标和回复长度；故障处理见上方路径预览",
    "open": true,
    "keys": [
      "decision_provider",
      "participation_backend",
      "decision_llm_provider",
      "decision_llm_timeout",
      "context_completion_enabled",
      "jev_timeout",
      "jev_min_confidence",
      "reply_probability_threshold",
      "quote_reply_threshold",
      "name_reply_threshold",
      "decision_timeout",
      "decision_prompt"
    ]
  },
    {
      "id": "peer_weights",
      "title": "机器人互动权重",
      "blurb": "对象预判影响人机对话权重，相关路由设置及比较统计见话题识别与归属",
      "open": false,
      "keys": [
        "peer_precheck_mode",
        "peer_bot_weight_enabled",
        "peer_bot_human_asks",
        "peer_bot_answers_human",
        "peer_bot_asks_human",
        "peer_bot_broadcast",
        "peer_bot_pair",
        "peer_bot_direct"
      ]
    },
    {
      "id": "diversity",
      "title": "回复多样性",
      "blurb": "全局模式与分群覆盖",
      "open": false,
      "keys": [
        "diversity_mode",
        "diversity_group_overrides"
      ]
    },
    {
      "id": "sovereign_runtime",
      "title": "统御 · 运行与接管",
      "blurb": "全局观察、试运行、统御与旧链合并、提示词快照",
      "open": false,
      "keys": [
        "shadow_mode",
        "sovereign_mode",
        "sovereign_dry_run",
        "sovereign_chain_merge",
        "sovereign_prompt_snapshot",
        "sovereign_prompt_snapshot_keep"
      ]
    },
    {
      "id": "sovereign_tick",
      "title": "统御 · 主动检查",
      "blurb": "定时检查、空闲时间和活跃窗口",
      "open": false,
      "keys": [
        "sovereign_tick_enabled",
        "sovereign_tick_interval",
        "sovereign_tick_idle_seconds",
        "sovereign_tick_alive_seconds",
        "sovereign_tick_prior"
      ]
    },
    {
      "id": "sovereign_persona",
      "title": "统御 · 角色与回复",
      "blurb": "角色设定、回复时限和分段发送",
      "open": false,
      "keys": [
        "sovereign_persona_id",
        "sovereign_persona_text",
        "sovereign_self_name",
        "sovereign_reply_timeout",
        "sovereign_max_bubbles",
        "sovereign_bubble_delay"
      ]
    },
    {
      "id": "sovereign_participation",
      "title": "统御 · 参与节奏",
      "blurb": "精力、冷却、插话概率与基准判断",
      "open": false,
      "keys": [
        "sovereign_energy_floor",
        "sovereign_min_gap_seconds",
        "sovereign_addressed_gap_seconds",
        "sovereign_interject_probability_cap",
        "sovereign_interject_probability_floor",
        "sovereign_baseline_enabled"
      ]
    },
    {
      "id": "sovereign_injection",
      "title": "统御 · 上下文注入",
      "blurb": "来源、内容标识和注入长度限制",
      "open": false,
      "keys": [
        "sovereign_inject_guard_enabled",
        "sovereign_inject_allow_markers",
        "sovereign_inject_deny_markers",
        "sovereign_inject_max_chars",
        "sovereign_inject_max_parts",
        "sovereign_inject_classify",
        "sovereign_inject_plugin_allow",
        "sovereign_plugin_set_enabled"
      ]
    },
    {
      "id": "sovereign_tools",
      "title": "统御 · 工具权限",
      "blurb": "允许与拒绝列表各自保存。工具注册、会话授权、服务就绪和实际送达需分别核对。",
      "keys": ["sovereign_inject_allow_tools", "sovereign_inject_deny_tools"]
    },
    {
      "id": "sovereign_judgement",
      "title": "统御 · 决策阈值与否决",
      "blurb": "决策预算、置信度、参与门槛与否决时限",
      "open": false,
      "keys": [
        "sovereign_foreign_hard_veto",
        "sovereign_jev_min_confidence",
        "sovereign_jev_join_floor",
        "sovereign_jev_group_floors",
        "sovereign_jev_presence",
        "sovereign_veto_enabled",
        "sovereign_veto_timeout"
      ]
    },
  {
    "id": "sovereign_models",
    "title": "统御 · 四模型两段式",
    "blurb": "入场、开口和逻辑模型留空时沿用会话模型。语言区由宿主主模型生成。保存后请核对待重载提示。",
    "open": false,
    "keys": [
      "sovereign_jev_backend",
      "sovereign_jev_provider_id",
      "sovereign_jev_timeout",
      "sovereign_jev_max_tokens",
      "sovereign_planner_enabled",
      "sovereign_planner_provider_id",
      "sovereign_planner_timeout",
      "sovereign_logic_provider_id",
      "sovereign_logic_max_steps",
      "sovereign_tool_followups",
      "sovereign_logic_timeout"
    ]
  },
  {
    "id": "sovereign_expressions",
    "title": "语言表达学习",
    "blurb": "为不同情境提供说法，例如「突然明白原因 → 我悟了」。可在学习审查页查看各群学到的表达。保存后请核对待重载提示。",
    "open": false,
    "keys": [
      "sovereign_expression_style_enabled",
      "sovereign_expression_examples"
    ]
  },
  {
    "id": "providers",
    "title": "回复正文",
    "blurb": "选择生成回复文字的模型；不参与开口判断",
    "open": false,
    "keys": [
      "reply_provider",
      "reply_timeout",
      "reply_first_sentence_enabled",
      "slow_turn_ack_enabled",
      "slow_turn_ack_seconds",
      "stream_safe_strip_tools",
      "history_cache_high_rounds",
      "history_cache_low_rounds",
      "isolate_volatile_system_tail",
      "tool_agent_timeout",
      "reply_prompt"
    ]
  },
  {
    "id": "series_shared",
    "title": "系列共享模型与群源",
    "blurb": "供支持继承的模块使用，实际读取范围由接收方决定。快速引导另列常用默认项",
    "open": false,
    "keys": [
      "light_analysis_provider",
      "vision_provider",
      "rerank_provider",
      "private_shared_group_sources"
    ]
  },
  {
    "id": "narrative",
    "title": "角色持续生活",
    "blurb": "角色状态与事件推演、群聊和私聊范围、主动联系；详细记录见更多与运维中的本地小本（旧）",
    "open": false,
    "keys": [
      "narrative_enabled",
      "narrative_all_groups",
      "narrative_sessions",
      "narrative_private_chat_enabled",
      "narrative_outreach_enabled",
      "narrative_outreach_sessions",
      "narrative_context_retention_days",
      "narrative_archive_retention_days",
      "narrative_dead_letter_ttl_days",
      "narrative_rpc_timeout_seconds",
      "narrative_evidence_timeout_seconds"
    ]
  },
  {
    "id": "routing",
    "title": "话题识别与归属",
    "blurb": "可切换规则＋重排序或 LLM 判断对象和讨论归属；LLM 独立归纳主题名称，低分先待定",
    "open": true,
    "keys": [
      "conversation_router_enabled",
      "rule_topic_routing_enabled",
      "peer_relation_mode",
      "peer_window",
      "peer_cache",
      "peer_top_k",
      "peer_active_seconds",
      "peer_question_seconds",
      "peer_reranker_provider",
      "peer_llm_provider",
      "discussion_judgment_mode",
      "discussion_llm_provider",
      "discussion_llm_timeout",
      "discussion_reranker_provider",
      "discussion_rerank_threshold",
      "discussion_rerank_margin",
      "topic_reranker_enabled",
      "topic_reranker_provider",
      "topic_batch_interval",
      "topic_title_timeout",
      "topic_reranker_timeout",
      "topic_window_seconds",
      "replay_message_limit",
      "topic_join_threshold",
      "topic_commit_threshold",
      "topic_ambiguity_threshold",
      "topic_margin_threshold",
      "parent_window_seconds",
      "parent_accept_threshold",
      "routing_neural_timeout"
    ]
  },
  {
    "id": "embedding",
    "title": "语义理解",
    "blurb": "向量模型、关联阈值、缓存容量与有效期",
    "open": false,
    "keys": [
      "neural_embedding_enabled",
      "embedding_provider",
      "neural_link_threshold",
      "embedding_cache_size",
      "embedding_cache_ttl_seconds"
    ]
  },
  {
    "id": "addressivity",
    "title": "点名与冷却",
    "blurb": "明确点名、等待接话与深度冷却",
    "open": false,
    "keys": [
      "strong_addressivity_threshold",
      "safe_hover_threshold",
      "deep_cooling_minutes"
    ]
  },
  {
    "id": "manners",
    "title": "社交分寸",
    "blurb": "参与程度、接话礼仪与私密话题边界",
    "open": false,
    "keys": [
      "presence_knob",
      "social_manners_enabled",
      "relay_baton_enabled",
      "private_field_enabled",
      "deciding_detect_enabled"
    ]
  },
  {
    "id": "proactive",
    "title": "主动参与与配额",
    "blurb": "主动找话题、新人保护与发言次数限制",
    "open": false,
    "keys": [
      "gap_fill_proactive_enabled",
      "cold_memory_nudge_enabled",
      "newcomer_caution_enabled",
      "hyped_quota_enabled",
      "proactive_quota_enabled",
      "proactive_quota_per_hour",
      "proactive_quota_per_topic"
    ]
  },
  {
    "id": "media",
    "title": "图片与语音",
    "blurb": "输入媒体理解、回复门槛与隐私保护。输出权限另见统御工具权限",
    "open": false,
    "keys": [
      "media_image_gate_enabled",
      "media_voice_gate_enabled",
      "media_understand_reply_enabled",
      "force_refine_host_caption",
      "media_privacy_strict"
    ]
  },
  {
    "id": "vibe",
    "title": "群聊氛围",
    "blurb": "低频氛围校准仅在规则模式启用；人设模式使用本地遥测",
    "open": false,
    "keys": [
      "vibe_provider",
      "telemetrics_window_seconds",
      "fast_banter_enter_mpm",
      "chill_fade_enter_mpm"
    ]
  },
  {
    "id": "debounce",
    "title": "消息合并",
    "blurb": "由所选决策模型判断是否说完，收到补充后重判，超时结束等待",
    "open": false,
    "keys": [
      "debounce_base_cooldown",
      "debounce_extended_cooldown",
      "debounce_max_cap",
      "pending_input_timeout",
      "pending_input_soft_timeout"
    ]
  },
  {
    "id": "pacing",
    "title": "回复节奏与格式",
    "blurb": "打字速度、分段间隔、长度与文字风格",
    "open": false,
    "keys": [
      "chars_per_second",
      "base_thinking_delay",
      "max_fragments",
      "max_fragment_chars",
      "inter_burst_interval",
      "pace_align_enabled",
      "strip_markdown_in_banter"
    ]
  },
  {
    "id": "daily_rhythm",
    "title": "每日作息",
    "blurb": "早晚问候、入睡、唤醒与当晚安排",
    "open": false,
    "keys": [
      "daily_rhythm_enabled",
      "rhythm_timezone",
      "rhythm_morning_hi_enabled",
      "rhythm_day_share_slots",
      "rhythm_goodnight_text_quota",
      "rhythm_sleep_after_winddown",
      "rhythm_allow_self_sleep",
      "rhythm_allow_wake",
      "rhythm_insomnia_enabled",
      "rhythm_force_sleep",
      "rhythm_skip_morning_hi_tonight"
    ]
  },
  {
    "id": "natural_rhythm",
    "title": "自然回复节奏",
    "blurb": "暂离按序回看、聊完补话、短暂分心与拟真微节奏",
    "open": false,
    "keys": [
      "natural_reply_rhythm_enabled",
      "rhythm_catchup_enabled",
      "rhythm_afterthought_enabled",
      "rhythm_micro_pacing_enabled",
      "rhythm_lookback_minutes",
      "rhythm_direct_lookback_minutes",
      "rhythm_distract_min_seconds",
      "rhythm_distract_max_seconds",
      "rhythm_distract_probability",
      "rhythm_catchup_max_items",
      "rhythm_afterthought_min_seconds",
      "rhythm_afterthought_max_seconds",
      "rhythm_afterthought_cooldown_seconds",
      "rhythm_afterthought_probability"
    ]
  },
  {
    "id": "memory",
    "title": "记忆与联动",
    "blurb": "本地群记忆、情绪记忆和试用梗。长期记忆由 LivingMemory 管理，学习、见闻和世界由主控提供。",
    "open": false,
    "keys": [
      "group_memory_enabled",
      "mood_memory_enabled",
      "slang_trial_enabled"
    ]
  },
  {
    "id": "boundaries",
    "title": "边界与联动依赖",
    "blurb": "成员屏蔽服务的可用性要求",
    "open": false,
    "keys": ["autonomous_blocking_required"]
  },
  {
    "id": "host_display",
    "title": "宿主设置显示",
    "blurb": "仅控制 AstrBot 原生设置中的高级项，本页可直接切换常用或全部",
    "keys": ["show_advanced_options"]
  },
  {
    "id": "console",
    "title": "面板隐私",
    "blurb": "分别控制话题小标题和消息正文的显示",
    "open": false,
    "keys": [
      "console_show_message_content",
      "replay_show_topic_titles"
    ]
  }
];

const SPAN2_KEYS = new Set([
  "takeover_groups",
  "exclude_groups",
  "bot_names",
  "narrative_sessions",
  ]);

const els = {
  pageTitle: document.getElementById("pageTitle"),
  pageDesc: document.getElementById("pageDesc"),
  linkLamp: document.getElementById("linkLamp"),
  linkLabel: document.getElementById("linkLabel"),
  actionTitle: document.getElementById("actionTitle"),
  configForm: document.getElementById("configForm"),
  configNote: document.getElementById("configNote"),
  configMismatch: document.getElementById("configMismatch"),
  configWarnings: document.getElementById("configWarnings"),
  btnConfigReload: document.getElementById("btnConfigReload"),
  btnConfigApply: document.getElementById("btnConfigApply"),
  btnConfigSave: document.getElementById("btnConfigSave"),
  configSearch: document.getElementById("configSearch"),
  configCategory: document.getElementById("configCategory"),
  configResultCount: document.getElementById("configResultCount"),
  configStartTitle: document.getElementById("configStartTitle"),
  configOverviewState: document.getElementById("configOverviewState"),
  configConflicts: document.getElementById("configConflicts"),
  configConflictTitle: document.getElementById("configConflictTitle"),
  configConflictCount: document.getElementById("configConflictCount"),
  configConflictList: document.getElementById("configConflictList"),
  configScopeStatus: document.getElementById("configScopeStatus"),
  configScopeHeadline: document.getElementById("configScopeHeadline"),
  configDecisionHeadline: document.getElementById("configDecisionHeadline"),
  configDecisionStatus: document.getElementById("configDecisionStatus"),
  configModelHeadline: document.getElementById("configModelHeadline"),
  configModelStatus: document.getElementById("configModelStatus"),
  decisionOverview: document.getElementById("decisionOverview"),
  btnBasicConfig: document.getElementById("btnBasicConfig"),
  btnAdvancedConfig: document.getElementById("btnAdvancedConfig"),
  configDiffBar: document.getElementById("configDiffBar"),
  configDiffCount: document.getElementById("configDiffCount"),
  configDiffList: document.getElementById("configDiffList"),
  btnDiffDiscard: document.getElementById("btnDiffDiscard"),
  btnDiffSave: document.getElementById("btnDiffSave"),
};

let bridge = (window.DynamicsPanelBridge || window.AstrBotPluginPage) || null;

let navModule = null;

async function wirePageNav(currentPage) {
  navModule = await import("./plugin_nav.js");
  navModule.mountPluginSideNav(currentPage);
}


let configState = { schema: {}, stored: {}, effective: {}, mismatches: [] };
let providerOptions = { chat: [], systemone: [], embedding: [], routerReady: false, loaded: false };
// Offset the desktop save controls when the shared status bar changes height.
const configSeriesBar = document.querySelector(".qx-topbar");
if (configSeriesBar && window.ResizeObserver) {
  const alignSaveBar = () => document.documentElement.style.setProperty(
    "--config-series-height", Math.ceil(configSeriesBar.getBoundingClientRect().height) + "px"
  );
  new ResizeObserver(alignSaveBar).observe(configSeriesBar);
  alignSaveBar();
}

let configDirty = false;
let configBusy = false;
const initialValues = new WeakMap();
let navigationApproved = false;
let configMode = "basic";
let selectedDomain = "";
let stateFilter = "";
const byId = id => document.getElementById(id);
const filterTitles = {
  custom: ["自定义设置", "普通参数中已保存且与默认值不同的设置。人设片段和 B 站凭据在各自专页管理。"],
  changed: ["未保存修改", "保存将提交所有分类中修改过的参数。点击底部标签旁的撤销可放弃这一处修改。"],
  pending: ["待生效", "已保存但运行值不同或需要重载的设置。请先检查提示，再选择重新应用。"],
};
// A category may contain fields from several domains. Only label what is visible.
const sectionNames = {
  persona: {basics:"群内称呼", sovereign_persona:"人格来源与称呼", sovereign_participation:"情绪基线"},
  mind: {basics:"其他机器人与互聊限制", sovereign_models:"判断、规划和逻辑模型"},
  expression: {sovereign_persona:"回复时限与分段", providers:"基础回复与慢回复提示"},
  tools: {sovereign_models:"工具推理预算", sovereign_injection:"可用插件范围", providers:"工具调用时限", series_shared:"图片理解模型"},
  memory: {series_shared:"私聊可引用的群来源"},
  advanced: {sovereign_runtime:"提示词快照", providers:"历史裁剪与兼容", routing:"回放记录上限", series_shared:"共享分析与重排模型"},
};
const domainCounts = new Map();
const viewIsTemporary = () => Boolean(els.configSearch.value.trim() || stateFilter || selectedDomain || configMode === "basic");

let openGroups = new Set(CONFIG_GROUPS.filter((group) => group.open).map((group) => group.id));
const VIEW_STORAGE_KEY = `${PLUGIN}:config-view:v1`;
try {
  const view = JSON.parse(localStorage.getItem(VIEW_STORAGE_KEY) || "null");
  if (view && Array.isArray(view.openGroups)) openGroups = new Set(view.openGroups.filter((id) => typeof id === "string"));
  if (view?.mode === "advanced") configMode = "advanced";
} catch (_) { /* Storage may be unavailable in embedded pages. */ }

function persistView() {
  try { localStorage.setItem(VIEW_STORAGE_KEY, JSON.stringify({ openGroups: [...openGroups], mode: configMode })); } catch (_) { /* Keep controls usable without storage. */ }
}

function settingValue(key) {
  const input = els.configForm.querySelector(`[data-config-key="${key}"]`);
  if (configDirty && input && !configState.schema[key]?.read_only) return input.dataset.booleanSelect === "true" ? input.value === "true"
    : input.type === "checkbox" ? input.checked : input.value;
  return configState.effective[key] ?? configState.stored[key] ?? configState.schema[key]?.default;
}

function listSetting(raw) {
  return Array.isArray(raw) ? raw.map(String).filter(Boolean)
    : String(raw || "").split(/[\n,，]/).map(item => item.trim()).filter(Boolean);
}

function routeInfo() {
  const value = settingValue;
  const excluded = new Set(listSetting(value("exclude_groups")));
  const whitelist = [...new Set(listSetting(value("takeover_groups")))];
  const groups = whitelist.filter(id => !excludedGroup(excluded, id));
  const allowed = [...new Set(listSetting(value("sovereign_group_allow")))];
  const control = configState.control;
  const staged = usesStageModels(control);
  const stages = activeStages(control);
  const stageKeys = stages.map(stageKey);
  const invalid = invalidStageModels(stageKeys, value, providerOptions);
  const enabled = Boolean(value("enable"));
  const takeoverAll = Boolean(value("takeover_all"));
  const observing = Boolean((!configDirty ? control?.global_shadow : undefined) ?? value("shadow_mode"));
  const providerId = String(value("decision_provider") || "");
  const jevProvider = providerOptions.systemone.find(row => row.id === providerId);
  const llm = value("participation_backend") === "llm";
  const llmProviderId = String(value("decision_llm_provider") || value("reply_provider") || "");
  const llmProvider = providerOptions.chat.find(row => row.id === llmProviderId && !row.systemone && !row.decision);
  const decisionReady = staged ? !invalid.length : llm ? (!llmProviderId || !providerOptions.loaded || Boolean(llmProvider))
    : Boolean(providerId && (!providerOptions.loaded || (jevProvider && providerOptions.routerReady)));
  const narrativeEnabled = Boolean(value("narrative_enabled"));
  const narrativeAllGroups = Boolean(value("narrative_all_groups"));
  const narrativeSessions = [...new Set(listSetting(value("narrative_sessions")))];
  const issues = [];
  if (takeoverAll && whitelist.length) issues.push({key: "takeover_groups", kind: "未使用", text: "已选择全部群聊，白名单不会缩小生效范围；排除名单仍有效。"});
  for (const key of invalid) issues.push({ key, kind: "阶段模型未就绪",
    text: STAGE_LABELS[stages[stageKeys.indexOf(key)]] + " 需要已加载的普通聊天模型，也可留空跟随会话。" });
  if (!staged && !llm && (!providerId || (providerOptions.loaded && !jevProvider))) issues.push({key: "decision_provider", kind: "决策模型未就绪", text: "请选择已启用的 Jev / System One 或 OpenAI Decisions 模型。"});
  if (!staged && !llm && providerOptions.loaded && !providerOptions.routerReady) issues.push({key: "decision_provider", kind: "模型连接未就绪", text: "内置决策模型连接尚未就绪，请重新加载插件。"});
  if (!staged && llm && !decisionReady) issues.push({key:"decision_llm_provider",kind:"LLM 决策模型未就绪",text:"请选择已启用的普通聊天模型，不能使用 Jev 或重排序模型。"});
  if (!providerOptions.loaded) issues.push({key: staged ? stageKeys[0] : "decision_provider", kind: "列表读取失败", text: "已保存的选择会保留，请刷新模型列表后核对。"});
  if (observing) issues.push({key: "shadow_mode", kind: "不会发送", text: "观察模式只记录判断，不发送插件回复。"});
  return {value, excluded, whitelist, groups, allowed, control, staged, stages, stageKeys, enabled, takeoverAll, observing, providerId, jevProvider, issues,
    narrativeEnabled, narrativeAllGroups, narrativeSessions, llm, llmProviderId, llmProvider, decisionReady};
}

function basicKeysForRoute(route) {
  const { pending } = applicationStatus(configState);
  const common = new Set([...BASE_BASIC_KEYS, ...(route.control ? pending : configState.pending_reload || [])]);
  if (route.control) {
    for (const key of ["sovereign_mode", "sovereign_group_allow", "sovereign_dry_run", "sovereign_chain_merge",
      "console_show_message_content", "replay_show_topic_titles", "sovereign_inject_allow_tools", "sovereign_inject_deny_tools"]) common.add(key);
  }
  if (route.staged) {
    for (const key of ["reply_provider", "reply_timeout", "quote_reply_threshold", "name_reply_threshold", "reply_probability_threshold"]) {
      if (!pending.has(key)) common.delete(key);
    }
    return new Set([...common, ...route.stageKeys]);
  }
  return new Set([...common, "participation_backend", "jev_min_confidence",
    ...(route.llm ? ["decision_llm_provider", "decision_llm_timeout"] : ["decision_provider", "jev_timeout"])]);
}

function mountDirectory() {
  const back = byId("backToIndex");
  const rail = byId("settingsIndex");
  if (window.IntersectionObserver) {
    new IntersectionObserver(([entry]) => {
      back.hidden = entry.isIntersecting || entry.boundingClientRect.top >= 0;
    }).observe(rail);
  }
  back.addEventListener("click", () => {
    rail.scrollIntoView({block:"start"});
    els.btnBasicConfig.focus({preventScroll:true});
  });
  byId("domainNav").innerHTML = domains.map(({id, title, icon}) =>
    `<button type="button" data-config-domain="${id}" aria-pressed="false" aria-controls="settingsEditor">
      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${icon}"/></svg>
      <span>${escapeHtml(msg(title))}</span><small>0</small></button>`).join("");
  byId("domainNav").addEventListener("click", event => {
    const button = event.target.closest("[data-config-domain]");
    if (button) switchView(button.dataset.configDomain);
  });
  document.querySelectorAll("[data-filter]").forEach(button => button.addEventListener("click", () => {
    const target = button.dataset.filter;
    stateFilter = stateFilter === target ? "" : target;
    els.configSearch.value = "";
    filterConfigFields();
    bringEditorIntoView();
  }));
  byId("exitFilter").addEventListener("click", () => {
    stateFilter = "";
    els.configSearch.value = "";
    filterConfigFields();
    byId("viewTitle").focus({preventScroll:true});
    bringEditorIntoView();
  });
  byId("showTechnical").addEventListener("click", event => {
    const show = els.configForm.classList.toggle("technical");
    event.currentTarget.setAttribute("aria-pressed", String(show));
  });
  byId("toggleOverview").addEventListener("click", event => {
    const show = byId("overviewSteps").classList.toggle("explained");
    event.currentTarget.setAttribute("aria-expanded", String(show));
    setText(event.currentTarget, msg(show ? "收起详情" : "展开详情"));
  });
  els.configSearch.addEventListener("keydown", event => {
    if (event.key === "Escape" && els.configSearch.value) {
      event.preventDefault();
      els.configSearch.value = "";
      filterConfigFields();
    }
  });
  els.configDiffList.addEventListener("click", event => {
    const button = event.target.closest("[data-undo]");
    if (!button || configBusy) return;
    event.preventDefault();
    const input = [...els.configForm.querySelectorAll("[data-config-key]")].find(node => node.dataset.configKey === button.dataset.undo);
    if (!input) return;
    const field = input.closest(".config-field");
    if (input.disabled || !initialValues.has(input)) return;
    if (input.type === "checkbox") input.checked = initialValues.get(input);
    else input.value = initialValues.get(input);
    input.dispatchEvent(new Event("input", {bubbles:true}));
    if (field.hidden || !input.getClientRects().length) byId("viewTitle").focus();
    else input.focus({preventScroll:true});
  });
}

function bringEditorIntoView() {
  const editor = byId("settingsEditor");
  if (editor.getBoundingClientRect().top < 145 || matchMedia("(max-width: 820px)").matches) {
    editor.scrollIntoView({block:"start"});
  }
}

function switchView(id) {
  rememberOpenGroups();
  selectedDomain = id;
  stateFilter = "";
  els.configCategory.value = "";
  els.configSearch.value = "";
  filterConfigFields();
  bringEditorIntoView();
}

function updateDirectory() {
  const counts = {custom:0, changed:0, pending:0};
  domainCounts.clear();
  for (const field of els.configForm.querySelectorAll(".config-field")) {
    const id = field.dataset.domain;
    domainCounts.set(id, (domainCounts.get(id) || 0) + 1);
    if (field.dataset.custom === "true") counts.custom++;
    if (field.dataset.dirty === "true") counts.changed++;
    if (field.classList.contains("mismatched")) counts.pending++;

  }
  document.querySelectorAll("[data-config-domain]").forEach(button => {
    const n = domainCounts.get(button.dataset.configDomain) || 0;
    button.querySelector("small").textContent = String(n);
    button.title = msg("普通参数 {0} 项", n);
  });
  document.querySelectorAll("[data-filter]").forEach(button => {
    button.querySelector("span").textContent = String(counts[button.dataset.filter]);
  });
}

function filterConfigFields() {
  const query = normalizeSearch(els.configSearch.value);
  const terms = query.split(/\s+/);
  const filter = !query && stateFilter;
  const domain = !query && !filter && domains.find(item => item.id === selectedDomain);
  const basic = configMode === "basic" && !domain && !filter && !query;
  const basicKeys = basic ? basicKeysForRoute(routeInfo()) : null;
  const all = !query && !filter && !domain && !basic;
  const [title, caption] = query ? ["搜索结果", "在全部设置和专页中搜索。清空搜索可回到刚才的视图。"]
    : filter ? filterTitles[filter]
    : domain ? [domain.title, domain.description]
    : basic ? ["常用设置", "根据当前运行路径展示常用参数。切换分类会保留未保存的修改。"]
    : ["全部设置", "选择分类快速定位。参数详情可查看配置键和运行值。"];
  setText(byId("viewTitle"), msg(title));
  setText(byId("viewDescription"), msg(caption));
  byId("exitFilter").hidden = !query && !filter;
  els.configForm.dataset.view = basic ? "basic" : "advanced";
  els.configForm.dataset.scope = domain?.id || "";
  els.btnBasicConfig.setAttribute("aria-pressed", String(basic));
  els.btnAdvancedConfig.setAttribute("aria-pressed", String(all));
  document.querySelectorAll("[data-config-domain]").forEach(button =>
    button.setAttribute("aria-pressed", String(button.dataset.configDomain === domain?.id)));
  document.querySelectorAll("[data-filter]").forEach(button =>
    button.setAttribute("aria-pressed", String(button.dataset.filter === filter)));
  els.btnConfigApply.classList.toggle("hidden", !applicationStatus(configState).pending.size);
  const categories = new Map([...document.querySelectorAll("#configCategoryNav [data-category]")]
    .map(button => [button.dataset.category, button]));
  let count = 0;
  els.configForm.querySelectorAll("details.config-group").forEach(group => {
    let matches = 0;
    group.querySelectorAll(".config-field").forEach(field => {
      const visible = query ? matchesTerms(field.dataset.index, terms)
        : filter === "custom" ? field.dataset.custom === "true"
        : filter === "changed" ? field.dataset.dirty === "true"
        : filter === "pending" ? field.classList.contains("mismatched")
        : domain ? field.dataset.domain === domain.id
        : !basic || basicKeys.has(field.querySelector("[data-config-key]")?.dataset.configKey);
      if (field.hidden === visible) field.hidden = !visible;
      if (visible) matches++;
    });
    group.querySelectorAll("[data-audit-group]").forEach(section => {
      section.hidden = !section.querySelector(".config-field:not([hidden])");
    });
    group.hidden = !matches;
    const id = group.dataset.groupId;
    const rename = domain && sectionNames[domain.id]?.[id];
    const heading = group.querySelector(".group-title strong");
    const groupTitle = rename || heading.dataset.original;
    if (groupTitle && heading.dataset.current !== groupTitle) {
      heading.dataset.current = groupTitle;
      heading.dataset.seriesText = groupTitle;
      setText(heading, msg(groupTitle));
      const anchor = categories.get(id)?.querySelector("span");
      if (anchor) {
        anchor.dataset.seriesText = groupTitle;
        setText(anchor, msg(groupTitle));
      }
    }
    group.querySelector(".group-title span").hidden = Boolean(rename);
    const expand = all ? openGroups.has(id) : Boolean(matches);
    if (group.open !== expand) group.open = expand;
    const pendingCount = group.querySelectorAll(".mismatched:not([hidden])").length;
    group.querySelector(".group-badge").textContent = msg("{0} 项", matches) + (pendingCount ? msg(" · {0} 待生效", pendingCount) : "");
    const nav = categories.get(group.dataset.groupId);
    if (nav) {
      nav.hidden = !matches;
      nav.querySelector(".category-count").textContent = String(matches);
      nav.setAttribute("aria-current", String(!nav.hidden && els.configCategory.value === group.dataset.groupId));
    }
    count += matches;
  });
  let links = 0;
  document.querySelectorAll("[data-special-page]").forEach(button => {
    button.hidden = query ? !matchesTerms(normalizeSearch(button.dataset.search), terms)
      : Boolean(filter || (domain && domainForPage[button.dataset.specialPage] !== domain.id));
    if (!button.hidden) links++;
  });
  byId("configCategoryNav").hidden = !all && !(domain && categories.size && [...categories.values()].filter(b => !b.hidden).length > 4);
  byId("configEmpty").classList.toggle("hidden", count + links > 0);
  setText(byId("configEmpty").querySelector("h2"), msg(query ? "没有匹配的设置" : "当前没有符合条件的设置"));
  setText(byId("configEmpty").querySelector("p"), msg(query ? "试试更短的关键词，或搜索参数名称。" : "可返回原视图继续浏览。"));
  byId("btnClearSearch").hidden = !query;
  els.configResultCount.textContent = msg("{0} 项参数", count) + (links ? msg(" · {0} 个专页", links) : "");
}

function setConfigMode(mode) {
  rememberOpenGroups();
  configMode = mode;
  selectedDomain = stateFilter = "";
  els.configSearch.value = "";
  els.configCategory.value = "";
  persistView();
  filterConfigFields();
}

function scopePreview(route) {
  const { enabled, groups, takeoverAll, allowed, excluded, value, control } = route;
  if (!enabled) return { title: "插件已关闭", message: "总开关关闭，未接管群聊。" };
  const title = takeoverAll ? "全部未排除群" : groups.length ? `${groups.length} 个指定群聊` : "尚未选择群聊";
  let message = takeoverAll ? `基础范围为全部群，排除 ${excluded.size} 项。`
    : groups.length ? `基础范围含 ${groups.length} 个指定群。` : "尚未选择有效群聊。";
  const mode = (!configDirty && control?.mode) || value("sovereign_mode");
  const dry = (!configDirty ? control?.dry_run : undefined) ?? value("sovereign_dry_run");
  if (!mode) return { title, message };
  message += ` 统御 ${mode}，${dry === false ? "沙盘关闭" : dry ? "沙盘彩排" : "沙盘状态未知"}。`;
  if (mode === "off") message += " 由基础链处理。";
  if (mode === "shadow") message += value("sovereign_chain_merge") ? " 合并观察，全静默。" : " 旧链仍可能回复。";
  if (!allowed.length) message += " 统御未额外限定群。";
  else {
    const inScope = id => !excludedGroup(excluded, id) && (takeoverAll || groups.some(group =>
      group === id || groupNumber(group) === id || groupNumber(id) === group));
    const matches = allowed.filter(inScope);
    message += ` 统御另限 ${allowed.length} 项，${matches.length ? "与基础范围取交集" : "与基础范围无交集"}。`;
  }
  return { title, message };
}

function updateScopeStatus() {
  if (!Object.keys(configState.schema).length) return;
  const route = routeInfo();
  const {value, observing} = route;
  const scope = scopePreview(route);
  let message = scope.message;
  if (observing) message += " 插件总观察已开启，不会发送插件回复。";
  if (Object.hasOwn(configState.schema, "narrative_enabled")) {
    message += !route.narrativeEnabled ? " 持续生活已关闭。"
      : route.narrativeAllGroups ? " 持续生活：全部群，按世界书与生活人格匹配。"
        : route.narrativeSessions.length ? ` 持续生活：${route.narrativeSessions.length} 个指定会话。`
          : " 持续生活尚未选择会话；可填写完整 UMO 或明确开启全部群叙事。";
    if (route.narrativeEnabled) {
      if (value("private_chat_enabled") && value("narrative_private_chat_enabled")) message += " 私聊持续生活已允许。";
      const outreachSessions = listSetting(value("narrative_outreach_sessions"));
      message += !value("narrative_outreach_enabled") ? " 主动联系已关闭。"
        : outreachSessions.length ? ` 主动联系限 ${outreachSessions.length} 个指定会话。`
          : " 主动联系范围覆盖全部已接管且启用叙事的会话。";
    }
  }
  const { pending, reload } = applicationStatus(configState);
  if (pending.size) message += " 已存设置与运行状态存在差异，请核对待生效项。";
  els.configScopeStatus.textContent = `${configDirty ? "草稿" : "当前"}：${message}`;
  els.configScopeHeadline.textContent = scope.title;
  const impact = document.getElementById("configActionImpact");
  if (impact) impact.textContent = configDirty
    ? "保存包含其他分类和筛选外的已改项，请核对下方差异。"
    : "保存后请核对已应用和待重载项。";
  els.decisionOverview.dataset.route = route.staged ? "stages" : route.llm ? "llm" : "jev";
  const protocol = route.jevProvider?.decision_protocol;
  const protocolLabel = protocol === "openai_decisions" ? "OpenAI Decisions" : protocol === "native_decision" ? "原生抉择" : "Jev";
  els.configDecisionHeadline.textContent = route.staged ? (route.stages.length ? "统御阶段模型" : "当前无可用阶段") : route.llm
    ? `普通 LLM · ${route.llmProvider?.model || route.llmProviderId || "当前会话模型"}`
    : `${protocolLabel} · ${route.jevProvider?.model || "未选择有效模型"}`;
  els.configDecisionStatus.textContent = route.staged
    ? route.stages.map(stage => STAGE_LABELS[stage] + " · " + (value(stageKey(stage)) || "当前会话")).join(" / ") || "旧人格决策模型未参与当前路径。"
    : route.llm
    ? "普通聊天模型只做结构化参与决策；正文仍走回复链路，失败时保守处理，不补调 Jev。"
    : "使用所选模型服务中的地址、密钥和模型 ID 完成结构化决策。";
  els.configModelHeadline.textContent = route.staged ? (route.stages.length ? "宿主正文模型 · 逐轮裁决" : "统御阶段未启用")
    : `明确 @ 优先 · 引用 ≥ ${value("quote_reply_threshold") ?? 35}% · 昵称 ≥ ${value("name_reply_threshold") ?? 70}%`;
  const runtime = route.control?.summary || route.control?.blockers?.join("、");
  const wake = route.staged ? "由当前阶段逐轮判断是否接话。" :
    "明确 @ 不受普通参与概率门槛限制。引用机器人仍需确认接话对象，提及昵称不会被当作强制唤醒，动作判断仍可选择忽略。";
  els.configModelStatus.textContent = [runtime && "运行状态 · " + runtime, wake,
    "点名、引用仍受接管范围、观察与屏蔽限制。单群状态和送达结果请在控制台核对。"].filter(Boolean).join(" · ");
  setText(els.configStartTitle, msg(configDirty ? "草稿路径预览" : "当前运行路径"));
  setText(els.configOverviewState, msg(configDirty ? "尚未保存" : configState.persistence_uncertain ? "结果待核对"
    : configState.persisted === false ? "仅本次运行" : reload.size ? "待重载" : pending.size ? "已保存未应用" : "已读取"));
  els.configOverviewState.dataset.state = configDirty ? "draft" : pending.size ? "pending" : "current";
  els.configConflicts.classList.toggle("hidden", !route.issues.length);
  setText(els.configConflictTitle, msg(configDirty ? "保存前请核对" : "配置路径需要核对"));
  setText(els.configConflictCount, msg("{0} 项", route.issues.length));
  els.configConflictList.innerHTML = route.issues.map(issue => `<li><span>${escapeHtml(issue.kind)}</span><p>${escapeHtml(issue.text)}</p>${issue.key
    ? `<button type="button" data-focus-key="${escapeHtml(issue.key)}">${escapeHtml(tr("定位参数"))}</button>` : ""}</li>`).join("");
  const budget = document.getElementById("toolBudget");
  if (budget) budget.textContent = `工具完成后最多追加 ${value("sovereign_tool_followups")} 次推理，逻辑循环上限 ${value("sovereign_logic_max_steps")} 步，总时限 ${value("sovereign_logic_timeout")} 秒。三项限制分别生效。`;
  updateFieldContexts(route);
  updateModelConnectionNote();
}

function updateFieldContexts(route) {
  const contexts = {
    sovereign_chain_merge: "开启后，统御观察期间基础流程也静默。关闭后，基础流程仍可能发言。",
    sovereign_logic_timeout: "逻辑区总时限，单位为秒，包含工具执行时间。",
    peer_precheck_mode: "依赖话题路由，比较统计见话题识别与归属。",
    topic_join_threshold: "兼容保留，仅在独立门槛为 0 时参与推算。",
    sovereign_self_name: "同时用于内置模块的会话前缀。改名后请核对原有会话。",
    takeover_groups: route.takeoverAll ? "当前选择全部群，此列表不会限制范围" : "基础范围还会扣除排除群，统御另有限定时取交集",
    reply_provider: "基础回复模型，也可供普通 LLM 判断回退使用",
    decision_provider: "地址和密钥在 AstrBot 模型服务中维护",
    narrative_sessions: route.narrativeAllGroups
      ? "全部群叙事已开启，此列表当前不限制范围；仅匹配生活人格的群聊生效"
      : "仅完整 UMO 列表中的群聊启用叙事；不会继承全部群接管开关",
  };
  const old = Number(route.value("topic_join_threshold"));
  if (Number.isFinite(old)) {
    const projected = configDirty ? null : configState.topic_thresholds;
    const commit = projected?.topic_commit_threshold ?? (Number(route.value("topic_commit_threshold")) ||
      (old < 0.58 ? Math.max(0.58, old + 0.1) : old));
    const ambiguity = projected?.topic_ambiguity_threshold ?? (Number(route.value("topic_ambiguity_threshold")) || old);
    contexts.topic_join_threshold += ` 预计确定门槛 ${Number(Number(commit).toFixed(4))}，歧义门槛 ${Number(Number(ambiguity).toFixed(4))}。`;
  }
  const rhythmKeys = ["daily_rhythm_enabled", "rhythm_timezone", "rhythm_morning_hi_enabled",
    "rhythm_day_share_slots", "rhythm_goodnight_text_quota", "rhythm_sleep_after_winddown",
    "rhythm_allow_self_sleep", "rhythm_allow_wake", "rhythm_insomnia_enabled",
    "rhythm_force_sleep", "rhythm_skip_morning_hi_tonight"];
  if (route.narrativeEnabled) {
    for (const key of rhythmKeys) contexts[key] = "接入持续生活状态的会话使用生活状态中的作息；这些设置仅用于未接入的会话。";
    for (const key of ["gap_fill_proactive_enabled", "cold_memory_nudge_enabled"])
      contexts[key] = "接入持续生活状态的会话不使用此主动开口规则。";
  }
  contexts.narrative_context_retention_days = "到期后精简在线摘要，完整压缩上下文与发送回执仍保留，不会自动删除历史。";
  els.configForm.querySelectorAll("[data-context-key]").forEach(node => {
    node.textContent = contexts[node.dataset.contextKey] || "";
    node.hidden = !node.textContent;
  });
}

function t(key, fallback) {
  if (bridge && typeof bridge.t === "function") {
    const value = bridge.t(key, fallback);
    if (value) return value;
  }
  return fallback;
}

function unwrap(payload) {
  if (!payload) return null;
  if (payload.status === "error" || payload.ok === false) {
    throw new Error(payload.message || payload.error || "请求失败");
  }
  if (payload.status === "ok" && payload.data !== undefined) return payload.data;
  if (payload.ok === true && payload.data !== undefined) return payload.data;
  return payload;
}

function withTimeout(promise, timeoutMs = REQUEST_TIMEOUT_MS) {
  return new Promise((resolve, reject) => {
    const timeoutId = window.setTimeout(() => reject(new Error("请求超时")), timeoutMs);
    Promise.resolve(promise).then(
      (value) => {
        window.clearTimeout(timeoutId);
        resolve(value);
      },
      (error) => {
        window.clearTimeout(timeoutId);
        reject(error);
      },
    );
  });
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function setLink(ok, label) {
  els.linkLamp.classList.toggle("on", ok);
  els.linkLamp.classList.toggle("warn", !ok);
  setText(els.linkLabel, label);
}

async function apiGet(endpoint, params = {}) {
  if (!bridge && (window.DynamicsPanelBridge || window.AstrBotPluginPage)) bridge = (window.DynamicsPanelBridge || window.AstrBotPluginPage);
  if (bridge && typeof bridge.apiGet === "function") {
    return unwrap(await withTimeout(bridge.apiGet(endpoint, params)));
  }
  throw new Error("Plugin Page bridge 不可用");
}

async function apiPost(endpoint, body = {}) {
  if (!bridge && (window.DynamicsPanelBridge || window.AstrBotPluginPage)) bridge = (window.DynamicsPanelBridge || window.AstrBotPluginPage);
  if (bridge && typeof bridge.apiPost === "function") {
    return unwrap(await withTimeout(bridge.apiPost(endpoint, body)));
  }
  throw new Error("Plugin Page bridge 不可用");
}

function setConfigNote(message, isError = false) {
  if (!els.configNote) return;
  setText(els.configNote, message);
  els.configNote.classList.toggle("error", Boolean(isError));
}

function setConfigDirty(dirty) {
  configDirty = Boolean(dirty);
  if (els.actionTitle) {
    setText(els.actionTitle, msg(configDirty ? "有未保存修改" : configState.persistence_uncertain ? "保存结果待核对"
      : configState.persisted === false ? "仅本次运行有效" : Object.keys(configState.schema).length ? "所有修改已保存" : "尚未读取配置"));
  }
  if (els.btnConfigSave) {
    els.btnConfigSave.disabled = configBusy || !configDirty;
    setText(els.btnConfigSave, msg(configDirty ? "保存并核对生效状态" : "没有未保存的修改"), "title");
  }
  if (els.btnDiffSave) els.btnDiffSave.disabled = configBusy || !configDirty;
  if (els.btnDiffDiscard) els.btnDiffDiscard.disabled = configBusy || !configDirty;
  if (els.configDiffBar) {
    els.configDiffBar.classList.toggle("hidden", !configDirty);
    if (!configDirty && els.configDiffList) els.configDiffList.innerHTML = "";
  }
  document.querySelector(".action-bar").dataset.dirty = String(configDirty);
  updateScopeStatus();
}

function setConfigBusy(busy) {
  configBusy = Boolean(busy);
  els.configForm.setAttribute("aria-busy", String(configBusy));
  els.configDiffList.querySelectorAll("button").forEach(button => { button.disabled = configBusy; });
  els.configForm.querySelectorAll("[data-config-key]").forEach(input => { input.disabled = configBusy || configState.schema[input.dataset.configKey]?.read_only === true; });
  els.btnConfigReload.disabled = configBusy;
  els.btnConfigApply.disabled = configBusy;
  document.getElementById("btnRefreshModels").disabled = configBusy;
  document.getElementById("btnUseJev").disabled = configBusy;
  setConfigDirty(configDirty);
}

function shortDiffVal(val) {
  if (typeof val === "boolean") return val ? "开" : "关";
  const text = String(val ?? "").replace(/\s+/g, " ").trim();
  if (!text) return "空";
  return text.length > 16 ? `${text.slice(0, 15)}…` : text;
}

function updateEditedFields() {
  let count = 0;
  const diffs = [];
  els.configForm.querySelectorAll("[data-config-key]").forEach(input => {
    const key = input.dataset.configKey;
    const initial = initialValues.get(input);
    const current = input.type === "checkbox" ? input.checked : input.dataset.booleanSelect === "true" ? input.value === "true" : input.value;
    const initialComparable = input.dataset.booleanSelect === "true" ? initial === "true" : initial;
    const changed = configState.schema[key]?.read_only !== true && String(initialComparable) !== String(current);
    input.closest(".config-field").dataset.dirty = String(changed);
    if (changed) {
      count += 1;
      const title = fieldInfo(key, configState.schema[key]).title;
      diffs.push({ key, title, before: shortDiffVal(initialComparable), after: shortDiffVal(current) });
    }
  });
  updateDirectory();
  setConfigDirty(count > 0);
  if (count) {
    setText(els.actionTitle, msg("{0} 项未保存修改", count));
    if (els.configDiffCount) setText(els.configDiffCount, msg("{0} 项未保存修改 · 点击标签定位参数", count));
    if (els.configDiffList) {
      els.configDiffList.innerHTML = diffs
        .map(d => `<span class="diff-item"><button type="button" class="diff-chip" data-diff-key="${escapeHtml(d.key)}"><span>${escapeHtml(d.title)}</span><code>${escapeHtml(d.before)} → ${escapeHtml(d.after)}</code></button><button type="button" class="undo-edit" data-undo="${escapeHtml(d.key)}" aria-label="撤销 ${escapeHtml(d.title)}" title="撤销这项修改">↶</button></span>`)
        .join("");
    }
  }
}

function isProviderField(key, schema) {
  if (CHAT_PROVIDER_KEYS.has(key) || EMBEDDING_PROVIDER_KEYS.has(key) || RERANK_PROVIDER_KEYS.has(key)) return true;
  const special = String((schema && schema._special) || "");
  return special === "select_provider" || special.startsWith("select_provider");
}

function providerListForKey(key) {
  if (RERANK_PROVIDER_KEYS.has(key)) return providerOptions.rerank || [];
  if (EMBEDDING_PROVIDER_KEYS.has(key)) return providerOptions.embedding || [];
  if (key === "decision_provider") return providerOptions.systemone;
  return providerOptions.chat.filter(row => !row.systemone && !row.decision);
}

function refreshProviderSelects() {
  els.configForm.querySelectorAll("select[data-config-key]").forEach(input => {
    if (!isProviderField(input.dataset.configKey, configState.schema[input.dataset.configKey])) return;
    const select = renderProviderSelect(input.dataset.configKey, input.value);
    const template = document.createElement("template");
    template.innerHTML = select;
    input.innerHTML = template.content.firstElementChild.innerHTML;
  });
  updateModelConnectionNote();
}

function updateModelConnectionNote() {
  const control = configState.control;
  const staged = usesStageModels(control);
  const stages = activeStages(control);
  const button = document.getElementById("btnUseJev");
  button.hidden = staged && !stages.length;
  setText(button, msg(staged ? "选择阶段模型" : "选择决策模型"));
  if (staged) {
    document.getElementById("jevConnectionStatus").textContent = !providerOptions.loaded
      ? "模型列表暂时不可用，保留当前选择。"
      : stages.length ? "当前阶段使用普通聊天模型，留空跟随会话。基础参与模型单独保留。"
        : "当前无可用阶段，基础参与模型单独保留。";
    return;
  }
  const llm = settingValue("participation_backend") === "llm";
  const count = llm ? providerOptions.chat.filter(row => !row.systemone && !row.decision).length : providerOptions.systemone.length;
  document.getElementById("jevConnectionStatus").textContent = !providerOptions.loaded
    ? "模型列表暂时不可用；已保存的模型选择仍会保留。"
    : llm ? `普通 LLM 模式可用 ${count} 个聊天模型，不需要配置 Jev；留空时按回复模型或当前会话模型解析。`
    : !count ? "尚无可选的决策模型。请到模型服务添加 Jev / System One 或 OpenAI Decisions，再刷新。"
    : `已找到 ${count} 个决策模型${providerOptions.routerReady ? "，内置连接已就绪。" : "；内置连接尚未就绪，请重新加载插件。"}`;
}

function prepareJevSelection() {
  if (configBusy) return;
  const route = routeInfo();
  focusConfigField(route.staged ? route.stageKeys[0] : route.llm ? "decision_llm_provider" : "decision_provider", false);
  setConfigNote(msg("请选择决策模型，核对群聊范围后保存。"));
}

async function refreshModelList() {
  if (configBusy) return;
  setConfigBusy(true);
  try {
    await loadProviders();
    refreshProviderSelects();
    updateScopeStatus();
    setConfigNote(msg("模型列表已刷新；未保存的设置已保留。"));
  } catch (_) {
    refreshProviderSelects();
    updateScopeStatus();
    setConfigNote(msg("模型列表读取失败；已保留当前选择和未保存的设置，请稍后重试。"), true);
  } finally {
    setConfigBusy(false);
  }
}

function configFieldValue(key) {
  const schema = configState.schema[key] || {};
  const type = schema.type || "string";
  const raw = configState.stored[key] ?? configState.effective[key] ?? schema.default;
  if (type === "bool") return Boolean(raw);
  if (type === "int") return Number.isFinite(Number(raw)) ? Number(raw) : Number(schema.default || 0);
  if (type === "float") return Number.isFinite(Number(raw)) ? Number(raw) : Number(schema.default || 0);
  if (type === "list") {
    if (Array.isArray(raw)) return raw.join(["sovereign_expression_examples", "sovereign_jev_group_floors"].includes(key) ? "\n" : ", ").replace(/\r\n?/g, "\n");
    return raw == null ? "" : String(raw);
  }
  return raw == null ? "" : String(raw).replace(/\r\n?/g, "\n");
}

function fieldError(key, message) {
  const error = new Error(message);
  error.configKey = key;
  return error;
}

function numericBounds(schema) {
  const [lower, upper] = Array.isArray(schema.valid_range) ? schema.valid_range : [];
  const finite = v => v != null && Number.isFinite(Number(v));
  const min = [schema.slider?.min, lower, schema.positive ? 0 : null].filter(finite);
  const max = [schema.slider?.max, upper].filter(finite);
  return { min: min.length ? Math.max(...min) : undefined, max: max.length ? Math.min(...max) : undefined };
}

function parseNumericField(key, type, raw, schema = {}) {
  // Speak in the field's own Chinese label: the raw key is shown next to it,
  // but "防抖硬上限时间" is what the user just typed into.
  const label = fieldInfo(key, schema).title;
  const text = String(raw ?? "").trim();
  if (!text) {
    throw fieldError(key, `「${label}」不能为空`);
  }
  const number = /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(text) ? Number(text) : NaN;
  if (!Number.isFinite(number)) {
    throw fieldError(key, `「${label}」必须是数字`);
  }
  if (type === "int" && !Number.isInteger(number)) {
    throw fieldError(key, `「${label}」必须是整数`);
  }
  const { min, max } = numericBounds(schema);
  if (schema.positive && number <= 0) throw fieldError(key, `「${label}」必须大于 0`);
  if (["topic_commit_threshold", "topic_ambiguity_threshold"].includes(key)
      && number !== 0 && (number < 0.30 || number > 0.95)) {
    throw fieldError(key, `「${label}」须为 0（继承）或介于 0.30 和 0.95 之间`);
  }
  if (Number.isFinite(min) && number < min) {
    throw fieldError(key, `「${label}」不能小于 ${min}`);
  }
  if (Number.isFinite(max) && number > max) {
    throw fieldError(key, `「${label}」不能大于 ${max}`);
  }
  return number;
}

function collectConfigUpdates() {
  const updates = {};
  if (!els.configForm) return updates;
  const inputs = els.configForm.querySelectorAll("[data-config-key]");
  for (const input of inputs) {
    const key = input.dataset.configKey;
    if (configState.schema[key]?.read_only === true) continue;
    const current = input.type === "checkbox" ? input.checked : input.value;
    if (String(current) === String(initialValues.get(input))) continue;
    const schema = configState.schema[key] || {};
    const type = schema.type || "string";
    if (type === "bool") {
      updates[key] = input.dataset.booleanSelect === "true" ? input.value === "true" : Boolean(input.checked);
      continue;
    }
    if (type === "int" || type === "float") {
      updates[key] = parseNumericField(key, type, input.value, schema);
      continue;
    }
    if (type === "list") {
      updates[key] = String(input.value || "")
        .split(["sovereign_expression_examples", "sovereign_jev_group_floors"].includes(key) ? /\r?\n/ : /[\n,，]/)
        .map((part) => part.trim())
        .filter(Boolean);
      continue;
    }
    updates[key] = String(input.value ?? "");
  }
  return Object.fromEntries(Object.entries(updates).filter(([key, value]) =>
    JSON.stringify(value) !== JSON.stringify(configState.stored[key] ?? configState.schema[key]?.default)));
}

function renderProviderSelect(key, value) {
  const options = providerListForKey(key);
  const current = String(value ?? "");
  const seen = new Set();
  const empty = key === "rerank_provider" ? "（兼容共享槽，沿用讨论重排模型）"
    : key === "discussion_llm_provider" || key === "decision_llm_provider" ? "（沿用回复模型或当前会话模型）"
    : key === "reply_provider" || activeStages(configState.control).map(stageKey).includes(key) ? "（当前会话模型）"
    : ["peer_reranker_provider", "peer_llm_provider"].includes(key) ? "（关闭，不调用）" : key === "decision_provider" ? "请选择 Jev / OpenAI Decisions 模型" : RERANK_PROVIDER_KEYS.has(key) ? "（未配置 / 归属保留未知）" : "（空 / 沿用默认）";
  const parts = [`<option value="">${empty}</option>`];
  for (const row of options) {
    const id = String((row && row.id) || "");
    if (!id || seen.has(id)) continue;
    seen.add(id);
    const label = String((row && row.label) || id);
    parts.push(
      `<option value="${escapeHtml(id)}" ${current === id ? "selected" : ""}>${escapeHtml(label)}</option>`,
    );
  }
  if (current && !seen.has(current)) {
    parts.push(
      `<option value="${escapeHtml(current)}" selected>${escapeHtml(current)}（未加载或类型不匹配）</option>`,
    );
  }
  return `<select data-config-key="${escapeHtml(key)}">${parts.join("")}</select>`;
}

function renderField(key, mismatchSet) {
  const schema = configState.schema[key] || {};
  const type = schema.type || "string";
  const { title, group, old } = fieldInfo(key, schema);
  const hint = ({
    private_chat_enabled: "私聊独立接入插件的回复与上下文流程。",
    narrative_enabled: "接入内置世界的角色叙事与生活状态，请同时核对角色及会话范围。",
    narrative_all_groups: "仅群聊，仍受角色绑定、内置世界设置及基础接管排除规则限制。",
  })[key] || schema.hint || "";
  const eff = configState.effective[key];
  const mismatched = mismatchSet.has(key) ? " mismatched" : "";
  const multiline = type === "text" || key === "sovereign_persona_text" || schema.editor === "textarea";
  const span = SPAN2_KEYS.has(key) || type === "list" || multiline ? " span-2" : "";
  const value = configFieldValue(key);
  let control = "";
  if (key === "takeover_all" && type === "bool") {
    control = `<select data-config-key="takeover_all" data-boolean-select="true" aria-label="群聊生效范围" data-series-aria-label="群聊生效范围">
      <option value="false" ${value ? "" : "selected"} data-series-text="仅指定群">仅指定群</option>
      <option value="true" ${value ? "selected" : ""} data-series-text="全部群（排除名单除外）">全部群（排除名单除外）</option>
    </select>`;
  } else if (type === "bool") {
    control = `<span class="config-check"><input type="checkbox" role="switch" aria-label="${escapeHtml(title)}" data-config-key="${escapeHtml(key)}" ${value ? "checked" : ""}/><span class="check-state" aria-hidden="true"><span class="check-on" data-series-text="已开启">已开启</span><span class="check-off" data-series-text="已关闭">已关闭</span></span></span>`;
  } else if (isProviderField(key, schema) && type === "string") {
    control = renderProviderSelect(key, value);
  } else if (type === "string" && Array.isArray(schema.options) && schema.options.length) {
    const choices = schema.options.some(option => String(option) === value) ? schema.options : [value, ...schema.options];
    control = `<select data-config-key="${escapeHtml(key)}">${choices
      .map(
        (opt) =>
          `<option value="${escapeHtml(opt)}" ${String(value) === String(opt) ? "selected" : ""}>${escapeHtml(OPTION_LABELS[key]?.[opt] || opt)}</option>`,
      )
      .join("")}</select>`;
  } else if (multiline) {
    const placeholder = key === "reply_prompt" ? "留空不额外注入" : key === "sovereign_persona_text" ? "可填写多行人格覆盖内容" : "留空使用默认提示词";
    const limit = key === "sovereign_persona_text" ? "" : ' maxlength="4000"';
    control = `<textarea data-config-key="${escapeHtml(key)}" rows="6"${limit} placeholder="${placeholder}">${escapeHtml(value)}</textarea>`;
  } else if (key === "sovereign_jev_group_floors") {
    control = '<textarea data-config-key="sovereign_jev_group_floors" rows="4" spellcheck="false" placeholder="qq:GroupMessage:42|ambient|0.65|shadow">' + escapeHtml(value) + '</textarea>';
  } else if (key === "sovereign_expression_examples") {
    control = `<textarea data-config-key="${escapeHtml(key)}" rows="5" placeholder="每行一条，例如 突然明白原因 → 我悟了" data-series-placeholder="每行一条，例如 突然明白原因 → 我悟了">${escapeHtml(value)}</textarea>`;
  } else if (type === "list") {
    control = `<textarea data-config-key="${escapeHtml(key)}" rows="2" placeholder="逗号或换行分隔" data-series-placeholder="逗号或换行分隔">${escapeHtml(value)}</textarea>`;
  } else if (type === "int" || type === "float") {
    const slider = schema.slider && typeof schema.slider === "object" ? schema.slider : {};
    const { min, max } = numericBounds(schema);
    const bounds = [
      Number.isFinite(min) ? ` min="${min}"` : "",
      Number.isFinite(max) ? ` max="${max}"` : "",
    ].join("");
    const step = slider.step ?? (type === "int" ? 1 : "any");
    control = `<input type="number" data-config-key="${escapeHtml(key)}" value="${escapeHtml(value)}" step="${escapeHtml(String(step))}"${bounds}/>`;
  } else {
    control = `<input type="text" data-config-key="${escapeHtml(key)}" value="${escapeHtml(value)}"/>`;
  }
  const effectiveText =
    eff === undefined ? "—" : escapeHtml(typeof eff === "object" ? JSON.stringify(eff) : String(eff));
  return `<label class="config-field${mismatched}${span}" data-domain="${domainOf(key)}" data-custom="${isCustomized(key, configState)}" data-basic="${Object.hasOwn(BASIC_HINTS, key)}" data-search="${escapeHtml(`${title} ${key} ${old} ${group} ${schema.audit_section || ""} ${hint} ${BASIC_HINTS[key] || ""}`.toLocaleLowerCase())}">
    <span class="title-line"><span class="config-title">${escapeHtml(title)}</span>${isCustomized(key, configState) ? '<small class="custom-tag">自定义</small>' : ""}</span>
    <span class="config-key">${escapeHtml(key)}</span>
    ${control}
    ${mismatched ? `<span class="config-pending">${escapeHtml(pendingLabel(key))}</span>` : ""}
    ${schema.read_only ? '<span class="config-hint">当前不可用 · 保留已存值</span>' : ""}
    <span class="config-context" data-context-key="${escapeHtml(key)}" hidden></span>
    <span class="config-effective"><span data-series-text="生效：">生效：</span>${effectiveText}</span>
    ${hint ? `<span class="config-hint config-detail-hint">${escapeHtml(hint)}</span>` : ""}
    ${BASIC_HINTS[key] ? `<span class="config-hint config-basic-hint">${escapeHtml(BASIC_HINTS[key])}</span>` : ""}
  </label>`;
}

function rememberOpenGroups() {
  if (viewIsTemporary()) return;
  if (!els.configForm || els.configSearch.value.trim() || !els.configForm.querySelector("details.config-group")) return;
  openGroups = new Set();
  els.configForm.querySelectorAll("details.config-group").forEach((node) => {
    if (node.open && node.dataset.groupId) openGroups.add(node.dataset.groupId);
  });
}

function groupedKeys(schemaKeys) {
  const remaining = new Set(schemaKeys);
  const groups = CONFIG_GROUPS.map((group) => {
    const keys = group.keys.filter((key) => remaining.has(key));
    keys.forEach((key) => remaining.delete(key));
    return { ...group, keys };
  }).filter((group) => group.keys.length);
  if (remaining.size) {
    groups.push({
      id: "other",
      title: "新增设置",
      blurb: "当前版本新增的参数，仍可在这里查看和修改",
      open: false,
      keys: Array.from(remaining),
    });
  }
  return groups;
}

function renderSections(keys, mismatchSet) {
  const sections = new Map();
  for (const key of keys) {
    const { group } = fieldInfo(key, configState.schema[key]);
    // Standalone fields keep their place. Members of a task share a heading, never an input.
    const id = group || key;
    if (!sections.has(id)) sections.set(id, { group, fields: [] });
    sections.get(id).fields.push(renderField(key, mismatchSet));
  }
  return [...sections.values()].map(({ group, fields }) => {
    if (!group) return fields.join("");
    const budget = group === "工具推理预算" ? '<p class="ops-note" id="toolBudget"></p>' : "";
    return `<section class="audit-group" data-audit-group="${escapeHtml(group)}">
      <h4>${escapeHtml(group)}</h4>${budget}<div class="config-grid">${fields.join("")}</div>
    </section>`;
  }).join("");
}

function pendingLabel(key) {
  const { reload, reasons } = applicationStatus(configState);
  const label = reload.has(key) ? "已保存，待重载" : "已保存，运行值不一致";
  return reasons[key] ? label + " · " + reasons[key] : label;
}

function renderConfigForm(panel) {
  if (!els.configForm) return;
  rememberOpenGroups();
  configState = {
    control: panel?.control ?? null,
    persisted: panel?.persisted,
    persistence_uncertain: panel?.persistence_uncertain === true,
    pending_reload: Array.isArray(panel?.pending_reload) ? panel.pending_reload : undefined,
    applied_keys: Array.isArray(panel?.applied_keys) ? panel.applied_keys : undefined,
    pending_reasons: panel?.pending_reasons || {},
    peer_metrics: panel?.peer_metrics,
    topic_thresholds: panel?.topic_thresholds,
    schema: panel && panel.schema ? panel.schema : {},
    stored: panel && panel.stored ? panel.stored : {},
    effective: panel && panel.effective ? panel.effective : {},
    mismatches: Array.isArray(panel && panel.mismatches) ? panel.mismatches : [],
    warnings: Array.isArray(panel?.warnings) ? panel.warnings : [],
  };
  if (els.configWarnings) {
    els.configWarnings.classList.toggle("hidden", !configState.warnings.length);
    els.configWarnings.innerHTML = configState.warnings.length
      ? `<strong data-series-text="运行配置提示">运行配置提示</strong><ul>${configState.warnings.map(warning => `<li>${escapeHtml(warning)}</li>`).join("")}</ul>`
      : "";
  }
  const keys = Object.keys(configState.schema).filter(key => configState.schema[key]?.invisible !== true);
  els.configForm.setAttribute("aria-busy", "false");
  if (!keys.length) {
    els.configForm.innerHTML = `<p class="empty">${escapeHtml(tr("暂无配置 schema。"))}</p>`;
    return;
  }
  const { pending: mismatchSet, applied } = applicationStatus(configState);
  if (els.configMismatch) {
    els.configMismatch.classList.toggle("hidden", !mismatchSet.size && !applied.size);
    els.configMismatch.classList.toggle("error", Boolean(mismatchSet.size));
    const lines = [...mismatchSet].map(key => `${key} · ${pendingLabel(key)}`);
    els.configMismatch.textContent = lines.join("\n");
    if (applied.size) {
      const details = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = `已应用 ${applied.size} 项`;
      details.append(summary, document.createTextNode([...applied].join("、")));
      els.configMismatch.append(details);
    }
  }

  const groups = groupedKeys(keys);
  const stats = panel?.peer_metrics || {};
  const count = key => Number(stats[key]) || 0;
  const peerStats = `累计比较 ${count("seen")} 轮 · 对象不同 ${count("different")} · 从未知找到候选 ${count("recovered")} · 从机器人改判群友 ${count("bot_to_peer")} · 门控采用 ${count("applied")} · 重排 ${count("rank_calls")} · 消歧 ${count("llm_calls")} · 异常 ${count("error")}。差异数不代表准确率。`;
  const localStats = `其中仅本地观察的群比较 ${count("shadow_only_seen")} 轮，差异 ${count("shadow_only_different")} 轮。全部会话中，等待回复时追问 ${count("pending_followup")} 轮，回复后追问 ${count("reply_followup")} 轮。`;
  const selectedCategory = els.configCategory.value;
  els.configCategory.innerHTML = '<option value="" data-series-text="选择设置分类…">选择设置分类…</option>' + groups.map((group) =>
    `<option value="${escapeHtml(group.id)}">${escapeHtml(group.title)} · ${group.keys.length} 项</option>`).join("");
  els.configCategory.value = groups.some((group) => group.id === selectedCategory) ? selectedCategory : "";
  document.getElementById("configCategoryNav").innerHTML = groups.map(group =>
    `<button type="button" class="category-link" data-category="${escapeHtml(group.id)}"><span data-series-text="${escapeHtml(group.title)}">${escapeHtml(tr(group.title))}</span><span class="category-count">${group.keys.length}</span></button>`).join("");
  els.configForm.innerHTML = groups
    .map((group) => {
      const isOpen = openGroups.has(group.id);
      const badge = `<span class="group-badge">${group.keys.length} 项</span>`;
      return `<details class="config-group" data-group-id="${escapeHtml(group.id)}" data-search="${escapeHtml(`${group.title} ${group.blurb}`.toLocaleLowerCase())}" ${isOpen ? "open" : ""}>
        <summary>
          <div class="group-title">
            <strong data-original="${escapeHtml(group.title)}" data-series-text="${escapeHtml(group.title)}">${escapeHtml(tr(group.title))}</strong>
            <span data-series-text="${escapeHtml(group.blurb)}">${escapeHtml(tr(group.blurb))}</span>
          </div>
          ${badge}
        </summary>
        <div class="group-body">
          ${group.id === "routing" && panel?.peer_metrics ? `<p class="field-hint">${escapeHtml(peerStats + localStats)}</p>` : ""}
          <div class="config-grid">${renderSections(group.keys, mismatchSet)}</div>
        </div>
      </details>`;
    })
    .join("");

  els.configForm.querySelectorAll("[data-config-key]").forEach(input => {
    const key = input.dataset.configKey;
    const field = input.closest(".config-field");
    const group = input.closest(".config-group");
    const area = domains.find(item => item.id === field.dataset.domain);
    field.dataset.index = normalizeSearch([field.dataset.search, group.dataset.search, area?.title,
      sectionNames[field.dataset.domain]?.[group.dataset.groupId]].join(" "));
    input.disabled = configBusy || configState.schema[key]?.read_only === true;
    // HTML parsing strips a leading newline inside textarea. Set the actual value explicitly.
    if (input.tagName === "TEXTAREA") input.value = configFieldValue(key);
  });
  apply(els.configForm);
  apply(els.configCategory);
  groups.forEach((group, index) => setText(els.configCategory.options[index + 1], msg("{0} · {1} 项", msg(group.title), group.keys.length)));
  apply(document.getElementById("configCategoryNav"));
  apply(els.configWarnings);
  setConfigDirty(false);
  els.configForm.querySelectorAll("details.config-group").forEach((group) => {
    group.addEventListener("toggle", () => {
      if (viewIsTemporary()) return;
      rememberOpenGroups();
      persistView();
    });
  });
  updateDirectory();
  filterConfigFields();
  refreshProviderSelects();
  els.configForm.querySelectorAll("[data-config-key]").forEach((input) => {
    // Record the exact rendered value. Browser normalization must never submit an untouched field.
    initialValues.set(input, input.type === "checkbox" ? input.checked : input.value);
    const clearFieldError = () => {
      if (!input.hasAttribute("aria-invalid")) return;
      input.removeAttribute("aria-invalid");
      input.closest(".config-field")?.classList.remove("has-error");
    };
    const onEdit = () => {
      clearFieldError();
      updateEditedFields();
      if (ROUTE_KEYS.has(input.dataset.configKey) || stateFilter === "changed") filterConfigFields();
    };
    input.addEventListener("change", onEdit);
    input.addEventListener("input", onEdit);
  });
}

async function loadProviders() {
  try {
    const data = await apiGet("providers");
    providerOptions = {
      chat: Array.isArray(data && data.chat) ? data.chat : [],
      systemone: Array.isArray(data?.decision) ? data.decision : Array.isArray(data?.systemone) ? data.systemone : (data?.chat || []).filter(row => row.systemone),
      embedding: Array.isArray(data && data.embedding) ? data.embedding : [],
      rerank: Array.isArray(data && data.rerank) ? data.rerank : [],
      routerReady: data?.systemone_router_ready === true,
      loaded: true,
    };
  } catch (_err) {
    providerOptions = { ...providerOptions, loaded: false };
    throw _err;
  }
}

async function loadConfigPanel() {
  if (!els.configForm || configBusy) return;
  setConfigBusy(true);
  try {
    const [providers, panel] = await Promise.allSettled([loadProviders(), apiGet("config")]);
    if (panel.status === "rejected") throw panel.reason;
    renderConfigForm(panel.value || {});
    if (configState.persistence_uncertain) {
      setConfigNote(msg("保存结果待核对，请检查持久化状态，当前显示运行中的配置。"), true);
      return;
    }
    const chatN = providerOptions.chat.filter(row => !row.systemone && !row.decision).length;
    const embN = providerOptions.embedding.length;
    setConfigNote(providers.status === "rejected"
      ? "配置已读取，模型列表暂时不可用；已保存的模型选择仍会保留。"
      : `已读取 · ${chatN} 个聊天模型 · ${providerOptions.systemone.length} 个抉择模型 · ${embN} 个向量模型`);
  } catch (err) {
    setConfigNote(friendlyError(err, "读取配置失败，请稍后重试。"), true);
  } finally {
    setConfigBusy(false);
  }
}

function focusConfigField(key, markInvalid = true) {
  if (!key) return;
  const input = els.configForm.querySelector(`[data-config-key="${key}"]`);
  if (!input) return;
  els.configSearch.value = "";
  stateFilter = "";
  selectedDomain = domainOf(key);
  els.configCategory.value = "";
  const group = input.closest("details.config-group");
  if (group) openGroups.add(group.dataset.groupId);
  filterConfigFields();
  persistView();
  if (markInvalid) {
    input.setAttribute("aria-invalid", "true");
    input.closest(".config-field")?.classList.add("has-error");
  }
  input.focus({ preventScroll: true });
  input.scrollIntoView({ block: "center" });
}

function validateRelatedFields(updates) {
  const value = key => updates[key] ?? configFieldValue(key);
  const check = (keys, valid, message) => {
    const changed = keys.find(key => Object.hasOwn(updates, key));
    if (changed && keys.every(key => configState.schema[key]) && !valid(...keys.map(value))) {
      throw fieldError(changed, message);
    }
  };
  check(["debounce_base_cooldown", "debounce_extended_cooldown", "debounce_max_cap"],
    (base, extended, cap) => extended >= Math.min(base, 0.25) && cap >= extended,
    "延长等待不能小于基础等待与 0.25 秒中的较小值，硬上限不能低于延长等待。");
  check(["safe_hover_threshold", "strong_addressivity_threshold"], (low, high) => low < high,
    "弱指向门槛必须低于强指向门槛。");
  check(["chill_fade_enter_mpm", "fast_banter_enter_mpm"], (low, high) => low < high,
    "冷场门槛必须低于活跃门槛。");
  check(["rhythm_distract_min_seconds", "rhythm_distract_max_seconds"], (low, high) => low <= high,
    "最短暂离时间不能超过最长暂离时间。");
  check(["rhythm_afterthought_min_seconds", "rhythm_afterthought_max_seconds"], (low, high) => low <= high,
    "最短补话等待不能超过最长补话等待。");
  check(["sovereign_interject_probability_floor", "sovereign_interject_probability_cap"], (low, high) => low <= high,
    "插话概率下限不能高于上限。");
  check(["history_cache_low_rounds", "history_cache_high_rounds"], (low, high) => !high || (low > 0 && low < high),
    "启用历史裁剪时，保留轮数必须大于 0 且小于触发轮数。");
  check(["sovereign_tick_idle_seconds", "sovereign_tick_alive_seconds"], (idle, alive) => idle <= alive,
    "最近群消息的最短静默时间不能超过群活跃窗口。");
  const invalid = invalidStageModels(Object.keys(STAGE_LABELS).map(stageKey).filter(key => Object.hasOwn(updates, key)), value, providerOptions);
  if (invalid.length) throw fieldError(invalid[0], "统御阶段需要已加载的普通聊天模型，可留空跟随会话。");
}

function showResult(panel, updates) {
  const result = {
    ...panel,
    schema: panel?.schema ?? configState.schema,
    control: panel?.control ?? configState.control,
    stored: { ...configState.stored, ...updates, ...panel?.stored },
    effective: panel?.effective ?? configState.effective,
  };
  if (updates) requireConfigReceipt(panel, updates);
  else if (!panel || panel.saved === false || panel.persistence_uncertain) throw new Error("应用结果待核对，请重新读取配置。");
  renderConfigForm(result);
  const verified = updates && !panel?.applied_keys && !applicationStatus(result).pending.size &&
    Object.entries(updates).every(([key, value]) => JSON.stringify(panel?.effective?.[key]) === JSON.stringify(value));
  setConfigNote(verified && result.persisted !== false ? "已保存并应用到运行时" : applicationSummary(result, updates ? "已保存" : "强制应用请求已完成"));
}

async function saveConfigPanel() {
  if (!els.configForm || configBusy) return;
  const route = routeInfo();
  if (!route.decisionReady) {
    const issue = route.issues.find(item => item.kind.includes("模型") && item.key);
    setConfigNote(msg(route.staged ? "请核对统御阶段模型，留空可跟随会话。" : "决策设置尚未就绪：请选择已启用的决策模型，并核对上方连接提示。"), true);
    if (issue) focusConfigField(issue.key);
    return;
  }
  let updates;
  try {
    updates = collectConfigUpdates();
    validateRelatedFields(updates);
    if (!Object.keys(updates).length) {
      setConfigNote(msg("没有需要保存的修改。"));
      return;
    }
  } catch (err) {
    setConfigNote((err && err.message) || "表单校验失败", true);
    focusConfigField(err && err.configKey);
    return;
  }
  setConfigNote(msg("正在保存配置…"));
  const baseline = Object.fromEntries(Object.keys(updates).map(key => [key, configState.stored[key] ?? null]));
  setConfigBusy(true);
  try {
    const panel = await apiPost("config", { config: updates, baseline });
    showResult(panel, updates);
  } catch (err) {
    setConfigDirty(true);
    setConfigNote(friendlyError(err, "保存失败，请稍后重试。"), true);
  } finally {
    setConfigBusy(false);
  }
}

async function applyConfigPanel() {
  if (configBusy) return;
  if (configDirty && !await window.DynamicsUI.confirm(msg("有未保存的修改，强制应用已存配置会丢弃它们。继续吗？"), {danger: true})) return;
  setConfigBusy(true);
  setConfigNote(msg("正在强制应用已存配置…"));
  try {
    const panel = await apiPost("config/apply", {});
    showResult(panel);
  } catch (err) {
    setConfigNote(friendlyError(err, "应用失败，请稍后重试。"), true);
  } finally {
    setConfigBusy(false);
  }
}

async function boot() {
  mountDirectory();
  document.getElementById("btnUseJev").addEventListener("click", prepareJevSelection);
  document.getElementById("btnRefreshModels").addEventListener("click", refreshModelList);
  els.configConflictList.addEventListener("click", event => {
    const button = event.target.closest("[data-focus-key]");
    if (button) focusConfigField(button.dataset.focusKey);
  });
  document.getElementById("btnClearSearch").addEventListener("click", () => {
    els.configSearch.value = "";
    filterConfigFields();
    els.configSearch.focus();
  });
  document.getElementById("configCategoryNav").addEventListener("click", event => {
    const button = event.target.closest("[data-category]");
    if (!button) return;
    els.configCategory.value = button.dataset.category;
    els.configCategory.dispatchEvent(new Event("change"));
  });
  els.btnBasicConfig.addEventListener("click", () => setConfigMode("basic"));
  els.btnAdvancedConfig.addEventListener("click", () => setConfigMode("advanced"));
  els.configSearch.addEventListener("input", filterConfigFields);
  for (const button of [els.btnBasicConfig, els.btnAdvancedConfig]) {
    button.addEventListener("click", bringEditorIntoView);
  }
  els.configCategory.addEventListener("change", () => {
    const id = els.configCategory.value;
    const group = [...els.configForm.querySelectorAll("details.config-group")].find((item) => item.dataset.groupId === id);
    if (!group) return;
    document.querySelectorAll("[data-category]").forEach(button => button.setAttribute("aria-current", String(button.dataset.category === id)));
    if (!selectedDomain || group.hidden || stateFilter || els.configSearch.value.trim()) setConfigMode("advanced");
    els.configCategory.value = id;
    openGroups.add(id);
    persistView();
    filterConfigFields();
    group.querySelector("summary").focus({preventScroll: true});
    group.scrollIntoView({block: "start"});
  });
  for (const [id, expand] of [["btnExpandGroups", true], ["btnCollapseGroups", false]]) {
    document.getElementById(id).addEventListener("click", () => {
      if (viewIsTemporary()) {
        els.configForm.querySelectorAll("details.config-group:not([hidden])").forEach(group => { group.open = expand; });
        return;
      }
      openGroups = new Set(expand ? [...els.configForm.querySelectorAll("details.config-group")].map((group) => group.dataset.groupId) : []);
      persistView();
      filterConfigFields();
    });
  }
  els.pageTitle.textContent = msg("参数配置");
  await wirePageNav("config");
  document.querySelectorAll("[data-special-page]").forEach(button => {
    button.addEventListener("click", () => void navModule.navigateToPluginPage(button.dataset.specialPage, button));
  });
  const btnOpenSetupWizard = document.getElementById("btnOpenSetupWizard");
  if (btnOpenSetupWizard) {
    btnOpenSetupWizard.addEventListener("click", () => {
      void navModule?.navigateToPluginPage?.("setup", btnOpenSetupWizard);
    });
  }
  els.pageDesc.textContent = t(
    "pages.config.desc",
    "选择生效群聊、决策模型和回复模型，核对后保存。",
  );
  if (bridge && typeof bridge.ready === "function") {
    try {
      await withTimeout(bridge.ready());
      setLink(true, msg("已连接"));
    } catch (_err) {
      setLink(false, msg("连接超时"));
    }
  } else {
    setLink(false, msg("本地预览"));
  }
  els.btnConfigReload.addEventListener("click", async () => {
    if (configBusy) return;
    if (configDirty && !await window.DynamicsUI.confirm(msg("有未保存的修改，重新读取会丢弃它们。继续吗？"), {danger: true})) return;
    void loadConfigPanel();
  });
  window.addEventListener("beforeunload", (event) => {
    if (navigationApproved) { navigationApproved = false; return; }
    if (!configDirty) return;
    event.preventDefault();
    event.returnValue = "";
  });
  window.SovereignBeforeNavigate = async () => {
    if (configBusy) return false;
    if (configDirty && !await window.DynamicsUI.confirm((window.DynamicsUI.msg ?? String)("有未保存的修改，离开会丢弃它们。继续吗？"), {danger: true})) return false;
    navigationApproved = true;
    window.setTimeout(() => { navigationApproved = false; }, 0);
    return true;
  };
  window.DynamicsBeforeNavigate = window.SovereignBeforeNavigate;
  els.btnConfigApply.addEventListener("click", () => {
    void applyConfigPanel();
  });
  els.btnConfigSave.addEventListener("click", () => {
    void saveConfigPanel();
  });
  if (els.btnDiffSave) {
    els.btnDiffSave.addEventListener("click", () => {
      void saveConfigPanel();
    });
  }
  if (els.btnDiffDiscard) {
    els.btnDiffDiscard.addEventListener("click", () => {
      if (configBusy || !configDirty) return;
      renderConfigForm(configState);
      setConfigNote(msg("已还原未保存的修改"));
    });
  }
  if (els.configDiffList) {
    els.configDiffList.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-diff-key]");
      if (btn) focusConfigField(btn.dataset.diffKey, false);
    });
  }
  setConfigDirty(false);
  const integrations = mountIntegrationStatus({
    apiGet,
    focusGroup(id) {
      const group = [...els.configForm.querySelectorAll("details.config-group")].find(node => node.dataset.groupId === id);
      if (!group) return;
      setConfigMode("advanced");
      openGroups.add(id);
      els.configSearch.value = "";
      filterConfigFields();
      group.open = true;
      group.querySelector("summary").focus({preventScroll: true});
      group.scrollIntoView({block: "start"});
    },
  });
  void integrations.refresh();
  await loadConfigPanel();
}

boot();
