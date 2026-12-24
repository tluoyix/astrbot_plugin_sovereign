"""Exercise the pre-reset builder contract without patching AstrBot itself."""
from dataclasses import dataclass
from types import SimpleNamespace

from astrbot_plugin_sovereign.core import agent_bridge


@dataclass
class DeferredConfig:
    provider_settings: dict
    tool_call_timeout: int = 60
    streaming_response: bool = False
    provider_wake_prefix: str = ""
    kb_agentic_mode: bool = False
    subagent_orchestrator: dict | None = None
    timezone: str | None = None
    sandbox_cfg: dict | None = None
    add_cron_tools: bool = True
    file_extract_enabled: bool = False
    file_extract_prov: str = "moonshotai"
    file_extract_msh_api_key: str = ""
    tool_schema_mode: str = "full"
    fallback_provider_ids: list | None = None


def deferred_builder(monkeypatch, builder):
    api = SimpleNamespace(MainAgentBuildConfig=DeferredConfig, build_main_agent=builder)
    monkeypatch.setattr(agent_bridge, "_deferred_agent_api", lambda: api)
