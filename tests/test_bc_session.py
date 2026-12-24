"""Cross-service identity and scope checks. Use only synthetic accounts."""

from types import SimpleNamespace as NS

import pytest

from .test_plugin_lifecycle import _plugin
from ..core.sovereign import session_scope
from ..core.sovereign.learning_derive.core.engine import Engine
from ..core.sovereign.horizons_derive.core.engine import HorizonsEngine


def host_sessions(keys):
    return NS(_sessions={key: NS(umo=key, group_id=key.rsplit(":", 1)[1], session_key=key,
                                  scope_kind="group", bot_id="123") for key in keys})


def bind(host, key, group="42", account="account"):
    return host._get_or_create_runtime(key, group_id=group, umo=key, bot_id=account)


def check(core, allowed):
    configs = (core.internal_learning.config, core.internal_horizons.config, core.internal_world.config)
    assert configs[0]["sessions"] == configs[1]["sessions"] == configs[2]["narrative_sessions"] == allowed
    engine = object.__new__(Engine)
    engine.config, engine._host_context, engine.closed = configs[0], None, False
    hz = object.__new__(HorizonsEngine)
    hz.config, hz.context = configs[1], None
    for key in ("p:GroupMessage:42", "q:GroupMessage:42", "Bot:GroupMessage:42", "p:GroupMessage:43"):
        assert engine.allowed(key) == hz.is_session_allowed(key) == (key in allowed)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["distinct", "match", "all", "all_with_list", "off", "exclude", "none"])
async def test_children_follow_host(case):
    host = _plugin(dict(enable=case != "off", takeover_all=case.startswith("all"),
                        takeover_groups=[] if case in ("none", "all") else ["41" if case == "all_with_list" else "42"],
                        exclude_groups=["42"] if case == "exclude" else [],
                        sovereign_self_name="p" if case == "match" else "Bot"))
    try:
        core = host.sovereign
        check(core, [])
        key = "p:GroupMessage:42"
        bind(host, key)
        allowed = [] if case in ("exclude", "none", "off") else [key]
        check(core, allowed)
        core.cfg["self_name"] = "Another"
        session_scope.refresh(host)
        check(core, allowed)
        bind(host, "q:GroupMessage:42", account="other")
        check(core, allowed + (["q:GroupMessage:42"] if allowed else []))
        assert session_scope.conflict(host, key, "other")
        with pytest.raises(ValueError, match="account mismatch"):
            bind(host, key, account="other")
        assert host._sessions[key].bot_id == "account"
        host._registry.drop(key)
        session_scope.refresh(host, removed=key)
        check(core, ["q:GroupMessage:42"] if allowed else [])
    finally:
        await host.terminate()


@pytest.mark.parametrize("key,group,account", [
    ("p:GroupMessage:42", "43", "a"), ("p:FriendMessage:42", "42", "a"),
    ("42", "42", "a"), ("*:GroupMessage:42", "42", "a"),
    ("p:GroupMessage:42", "42", ""), ("p:GroupMessage::GroupMessage:42", "42", "a"),
])
def test_unknown_group_key_has_no_grant(key, group, account):
    assert not session_scope.valid(key, group, account)


@pytest.mark.asyncio
async def test_host_restore_excludes_cross_session_snapshots():
    from ..core.runtime_persistence import export_runtime_state
    from unittest.mock import AsyncMock

    options = dict(enable=True, takeover_all=False, takeover_groups=["42"], sovereign_self_name="Bot")
    host = _plugin(dict(options))
    restored = _plugin(dict(options, sovereign_self_name="other"))
    try:
        key = "p:GroupMessage:42"
        bind(host, key)
        bind(host, "q:GroupMessage:42", group="43")
        bind(host, "no:GroupMessage:42", account="")
        data = export_runtime_state(host)
        restored.get_kv_data = AsyncMock(return_value=data)
        await restored._load_panel_runtime()
        check(restored.sovereign, [key])
        restored._drop_session(key)
        check(restored.sovereign, [])
    finally:
        await host.terminate()
        await restored.terminate()


@pytest.mark.asyncio
async def test_other_account_never_joins_existing_runtime(monkeypatch):
    from .test_plugin_lifecycle import MockEvent
    from unittest.mock import Mock

    host = _plugin(dict(takeover_all=True, enable=True))
    try:
        ev = MockEvent("synthetic", group_id="42", self_id="other")
        key = ev.unified_msg_origin
        rt = bind(host, key)
        observer = Mock()
        monkeypatch.setattr(host, "_register_outbound_session", observer)
        await host.on_group_message(ev)
        assert rt.bot_id == "account" and not rt.dag.nodes
        observer.assert_not_called()
    finally:
        await host.terminate()
