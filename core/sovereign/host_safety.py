"""Resolve host safety instructions without loading an agent or acquiring tools."""


def safety_prompt():
    try:
        from astrbot.core.astr_agent_runtime.main_agent.persona import LLM_SAFETY_MODE_SYSTEM_PROMPT
    except ModuleNotFoundError as exc:
        if exc.name != "astrbot.core.astr_agent_runtime":
            raise
        from astrbot.core.astr_main_agent_resources import LLM_SAFETY_MODE_SYSTEM_PROMPT
    return LLM_SAFETY_MODE_SYSTEM_PROMPT


def apply_plain_safety(settings, request):
    """Use each SDK's own configuration layout and prompt for tool-free calls."""
    try:
        from astrbot.core.astr_agent_runtime.main_agent.config import MainAgentBuildConfig
    except ModuleNotFoundError as exc:
        if exc.name != "astrbot.core.astr_agent_runtime":
            raise
        from astrbot.core.astr_main_agent import MainAgentBuildConfig, _apply_llm_safety_mode

        persona = settings.get("agent_runner", {}).get("config", {}).get("persona", {})
        config = MainAgentBuildConfig(
            tool_call_timeout=60,
            llm_safety_mode=persona.get("safety_mode", True),
            safety_mode_strategy=persona.get("safety_mode_strategy", "system_prompt"),
        )
        apply = _apply_llm_safety_mode
    else:
        from astrbot.core.astr_agent_runtime.main_agent.persona import apply_safety_instructions

        config = MainAgentBuildConfig.from_config(settings)
        apply = apply_safety_instructions
    if config.llm_safety_mode:
        apply(config, request)
