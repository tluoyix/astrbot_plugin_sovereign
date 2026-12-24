// Domain membership uses stable configuration keys. Domain switches never rebuild inputs.
export const domains = [
  { id: "basic", title: "基础设置", description: "接管范围、群聊例外和运行模式。先确认要接管哪些会话。",
    icon: "M4 6h9m4 0h3M4 18h3m4 0h9M4 12h5m4 0h7 M17 6a2 2 0 1 1-4 0 2 2 0 1 1 4 0M13 12a2 2 0 1 1-4 0 2 2 0 1 1 4 0M11 18a2 2 0 1 1-4 0 2 2 0 1 1 4 0", keys: [
      "enable", "private_chat_enabled", "shadow_mode",
      "takeover_all", "takeover_groups", "exclude_groups",
      "peer_shadow_sessions", "pipeline_mode", "command_prefix",
      "resource_profile", "sovereign_mode", "sovereign_chain_merge",
      "sovereign_dry_run", "sovereign_group_allow",
    ] },
  { id: "persona", title: "人格与生活", description: "称呼、人格来源、四阶段人设，以及日常作息和主动联系。",
    icon: "M16 8a4 4 0 1 1-8 0 4 4 0 1 1 8 0 M4 20a8 6 0 0 1 16 0", keys: [
      "bot_names", "narrative_enabled", "narrative_all_groups",
      "narrative_sessions", "narrative_private_chat_enabled", "narrative_outreach_enabled",
      "narrative_outreach_sessions", "narrative_context_retention_days", "narrative_archive_retention_days",
      "narrative_dead_letter_ttl_days", "narrative_rpc_timeout_seconds", "narrative_evidence_timeout_seconds",
      "daily_rhythm_enabled", "rhythm_timezone", "rhythm_morning_hi_enabled",
      "rhythm_day_share_slots", "rhythm_goodnight_text_quota", "rhythm_sleep_after_winddown",
      "rhythm_allow_self_sleep", "rhythm_allow_wake", "rhythm_insomnia_enabled",
      "rhythm_force_sleep", "rhythm_skip_morning_hi_tonight", "sovereign_tick_enabled",
      "sovereign_tick_interval", "sovereign_tick_idle_seconds", "sovereign_tick_alive_seconds",
      "sovereign_tick_prior", "sovereign_persona_id", "sovereign_persona_text",
      "sovereign_baseline_enabled", "sovereign_self_name",
    ] },
  { id: "mind", title: "认知决策", description: "选择模型，调整话题判断、群聊参与和机器人互动。",
    icon: "M10 6a2 2 0 1 1 4 0 2 2 0 1 1-4 0 M3 17a2 2 0 1 1 4 0 2 2 0 1 1-4 0M17 17a2 2 0 1 1 4 0 2 2 0 1 1-4 0 M11 8l-5 7m7-7 5 7M7 17h10", keys: [
      "participation_backend", "decision_provider", "decision_llm_provider",
      "reply_probability_threshold", "jev_min_confidence", "quote_reply_threshold",
      "name_reply_threshold", "jev_timeout", "decision_llm_timeout",
      "decision_timeout", "context_completion_enabled", "decision_prompt",
      "vibe_provider", "conversation_router_enabled", "rule_topic_routing_enabled",
      "peer_relation_mode", "peer_precheck_mode", "peer_window",
      "peer_cache", "peer_top_k", "peer_active_seconds",
      "peer_question_seconds", "peer_reranker_provider", "peer_llm_provider",
      "topic_reranker_enabled", "discussion_judgment_mode", "discussion_reranker_provider",
      "discussion_llm_provider", "discussion_llm_timeout", "topic_reranker_timeout",
      "discussion_rerank_threshold", "discussion_rerank_margin", "topic_reranker_provider",
      "topic_title_timeout", "topic_batch_interval", "topic_window_seconds",
      "topic_join_threshold", "topic_commit_threshold", "topic_ambiguity_threshold",
      "topic_margin_threshold", "parent_window_seconds", "parent_accept_threshold",
      "routing_neural_timeout", "presence_knob", "social_manners_enabled",
      "relay_baton_enabled", "private_field_enabled", "deciding_detect_enabled",
      "newcomer_caution_enabled", "hyped_quota_enabled", "peer_bot_ids",
      "peer_bot_max_rounds", "peer_bot_reset_seconds", "peer_bot_weight_enabled",
      "peer_bot_human_asks", "peer_bot_answers_human", "peer_bot_asks_human",
      "peer_bot_broadcast", "peer_bot_pair", "peer_bot_direct",
      "neural_embedding_enabled", "embedding_provider", "neural_link_threshold",
      "embedding_cache_size", "embedding_cache_ttl_seconds", "strong_addressivity_threshold",
      "safe_hover_threshold", "deep_cooling_minutes", "telemetrics_window_seconds",
      "fast_banter_enter_mpm", "chill_fade_enter_mpm", "gap_fill_proactive_enabled",
      "cold_memory_nudge_enabled", "proactive_quota_enabled", "proactive_quota_per_hour",
      "proactive_quota_per_topic", "sovereign_planner_enabled", "sovereign_planner_provider_id",
      "sovereign_logic_provider_id", "sovereign_planner_timeout", "sovereign_energy_floor",
      "sovereign_min_gap_seconds", "sovereign_addressed_gap_seconds", "sovereign_interject_probability_cap",
      "sovereign_interject_probability_floor", "sovereign_foreign_hard_veto", "sovereign_jev_backend",
      "sovereign_jev_provider_id", "sovereign_jev_timeout", "sovereign_jev_max_tokens",
      "sovereign_jev_min_confidence", "sovereign_jev_join_floor", "sovereign_jev_group_floors",
      "sovereign_jev_presence", "sovereign_veto_enabled", "sovereign_veto_timeout",
    ] },
  { id: "expression", title: "语言表达", description: "回复风格、消息合并、分段和停顿。",
    icon: "M5 4h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H10l-6 3v-4a2 2 0 0 1-1-2V6a2 2 0 0 1 2-2ZM8 9h8M8 13h5", keys: [
      "reply_provider", "reply_first_sentence_enabled", "reply_timeout",
      "reply_prompt", "natural_reply_rhythm_enabled", "rhythm_catchup_enabled",
      "rhythm_afterthought_enabled", "rhythm_micro_pacing_enabled", "rhythm_lookback_minutes",
      "rhythm_direct_lookback_minutes", "rhythm_distract_min_seconds", "rhythm_distract_max_seconds",
      "rhythm_distract_probability", "rhythm_catchup_max_items", "rhythm_afterthought_min_seconds",
      "rhythm_afterthought_max_seconds", "rhythm_afterthought_cooldown_seconds", "rhythm_afterthought_probability",
      "debounce_base_cooldown", "debounce_extended_cooldown", "debounce_max_cap",
      "pending_input_timeout", "pending_input_soft_timeout", "slow_turn_ack_enabled",
      "slow_turn_ack_seconds", "chars_per_second", "base_thinking_delay",
      "max_fragments", "max_fragment_chars", "inter_burst_interval",
      "pace_align_enabled", "strip_markdown_in_banter", "diversity_mode",
      "diversity_group_overrides", "sovereign_expression_style_enabled", "sovereign_expression_examples",
      "sovereign_reply_timeout", "sovereign_max_bubbles", "sovereign_bubble_delay",
    ] },
  { id: "tools", title: "工具与能力", description: "配置 Logic 可用的工具和推理预算，管理图片、语音理解与插件权限。",
    icon: "M9 3v5m6-5v5M6 8h12v3a6 6 0 0 1-12 0ZM12 17v4", keys: [
      "tool_agent_timeout", "media_image_gate_enabled", "media_voice_gate_enabled",
      "media_understand_reply_enabled", "media_privacy_strict", "force_refine_host_caption",
      "vision_provider", "sovereign_tool_followups", "sovereign_logic_max_steps",
      "sovereign_logic_timeout", "sovereign_inject_allow_tools", "sovereign_inject_deny_tools",
      "sovereign_inject_plugin_allow", "sovereign_plugin_set_enabled",
    ] },
  { id: "memory", title: "记忆与学习", description: "管理群聊记忆、共享来源、用语学习和见闻专页。",
    icon: "M12 6C9 4 6 4 3 5v14c3-1 6-1 9 1 3-2 6-2 9-1V5c-3-1-6-1-9 1v14", keys: [
      "group_memory_enabled", "mood_memory_enabled", "slang_trial_enabled",
      "private_shared_group_sources",
    ] },
  { id: "advanced", title: "高级与调试", description: "检查隐私、回放、快照和上下文注入。兼容项沿用已有配置。",
    icon: "M4 5h16v14H4ZM8 9l3 3-3 3m5 0h3", keys: [
      "show_advanced_options", "replay_message_limit", "autonomous_blocking_required",
      "console_show_message_content", "replay_show_topic_titles", "stream_safe_strip_tools",
      "history_cache_high_rounds", "history_cache_low_rounds", "isolate_volatile_system_tail",
      "light_analysis_provider", "rerank_provider", "sovereign_prompt_snapshot",
      "sovereign_prompt_snapshot_keep", "sovereign_inject_guard_enabled", "sovereign_inject_allow_markers",
      "sovereign_inject_deny_markers", "sovereign_inject_max_chars", "sovereign_inject_max_parts",
      "sovereign_inject_classify",
    ] },
];

const byKey = new Map(domains.flatMap(({id, keys}) => keys.map(key => [key, id])));
export const domainOf = key => byKey.get(key) || "advanced";
export const domainForPage = { persona: "persona", horizons: "memory" };

// Use raw persisted values. Effective values can include inherited or derived defaults.
export function isCustomized(key, panel) {
  const spec = panel.schema[key];
  return Object.hasOwn(panel.stored, key) && Object.hasOwn(spec, "default")
    && JSON.stringify(panel.stored[key]) !== JSON.stringify(spec.default);
}

export const normalizeSearch = text => String(text || "").normalize("NFKC").trim().toLocaleLowerCase();
export const matchesTerms = (text, terms) => terms.every(term => text.includes(term));
