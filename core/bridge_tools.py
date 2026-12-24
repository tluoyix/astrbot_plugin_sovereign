"""Request-local legacy tool policy. The two-stage Sovereign chain is separate."""
from __future__ import annotations

import copy
import re
from dataclasses import dataclass

_GROUP = re.compile(r"[^:\s]+(?::[^:\s]+)*:GroupMessage:[^:\s]+")


def group_scope(umo):
    return (isinstance(umo, str) and bool(_GROUP.fullmatch(umo)) and umo.isprintable()
            and umo.count(":GroupMessage:") == 1
            and ":FriendMessage:" not in umo and ":PrivateMessage:" not in umo)


def _registries(request, runner):
    # In skills_like mode 4.29 keeps three views of the same tool set.
    yield request, "func_tool"
    yield runner, "_skill_like_raw_tool_set"
    yield runner, "_tool_schema_param_set"


@dataclass(frozen=True)
class BridgeTools:
    internal: bool
    strip: bool

    @classmethod
    def for_turn(cls, *, internal, private, enabled):
        return cls(bool(internal), enabled is True and not private and not internal)

    @classmethod
    def for_request(cls, event, *, internal, private, enabled):
        scope = getattr(event, "unified_msg_origin", None)
        if enabled is True and not internal and not private and group_scope(scope):
            from .legacy_bridge_stream import LegacyGroupTools

            return LegacyGroupTools(scope)
        return cls(bool(internal), False)

    def configure(self, event, values, field_names):
        if self.internal:
            values["provider_settings"] = dict(values["provider_settings"], tool_schema_mode="full")
            values["add_cron_tools"] = False
            if "tool_schema_mode" in field_names:
                values["tool_schema_mode"] = "full"
        elif self.strip and "tool_schema_mode" in field_names:
            # Preserve the old explicit build_config(strip_tools=True) API.
            # Live generation selects a policy through for_request instead.
            from .legacy_bridge_stream import _social_request

            if _social_request(event):
                values["tool_schema_mode"] = "skills_like"

    def apply(self, request, runner, *, poke_only=False):
        blocked = ["stop_conversation"]
        if self.strip and poke_only:
            from .legacy_bridge_stream import POKE_BLOCKED

            blocked.extend(POKE_BLOCKED)
        _order_request_tools(request, runner, blocked, internal=self.internal)

    def start(self, request, runner, event, source, **conditions):
        return None

    def stream_allowed(self, request, runner, event, *, partial, plain, media, execution_log, captured):
        return (self.can_stream(request, runner) and callable(partial)
                and not getattr(event, "_cd_reply_modes_v1", False)
                and plain and not media
                and not execution_log and not captured)

    def begin_stream(self, request, runner, event, **conditions):
        if not self.stream_allowed(request, runner, event, **conditions):
            return None
        from .stream_reply import PlainSentenceStream

        for owner, key in _registries(request, runner):
            if getattr(owner, key, None) is not None:
                setattr(owner, key, None)
        runner.streaming = True
        return PlainSentenceStream()

    def can_stream(self, request, runner):
        if self.internal or not self.strip:
            return False
        for owner, key in _registries(request, runner):
            registry = getattr(owner, key, None)
            if registry is None:
                continue
            entries = getattr(registry, "tools", registry)
            if not isinstance(entries, (list, tuple, set, frozenset, dict)) or len(entries):
                return False
        return True


def _order_request_tools(request, runner, blocked_tools, *, internal=False):
    """Preserve request-local execution guards while ordering provider declarations deterministically."""
    from .agent_bridge import AgentBridgeUnavailable

    copies = {}
    blocked = set(blocked_tools)
    for owner, attribute in _registries(request, runner):
        tool_set = getattr(owner, attribute, None)
        if tool_set is None:
            continue
        if internal:
            setattr(owner, attribute, None)
            continue
        key = id(tool_set)
        if key not in copies:
            if hasattr(tool_set, "tools"):
                local = copy.copy(tool_set)
                if local is tool_set:
                    raise AgentBridgeUnavailable("owned_tool_filter_unavailable")
                local.tools = sorted(
                    (tool for tool in tool_set.tools if tool.name not in blocked and getattr(tool, "active", True)),
                    key=lambda tool: tool.name,
                )
                copies[key] = local
            else:
                # Older SDK registries only expose a mutating remove_tool.
                # A shared registry must never lose a tool on the next turn.
                try:
                    local = copy.deepcopy(tool_set)
                except Exception as exc:
                    raise AgentBridgeUnavailable("owned_tool_filter_unavailable") from exc
                remove_tool = getattr(local, "remove_tool", None)
                if local is tool_set or not callable(remove_tool):
                    raise AgentBridgeUnavailable("owned_tool_filter_unavailable")
                for name in blocked_tools:
                    remove_tool(name)
                copies[key] = local
        setattr(owner, attribute, copies[key])
