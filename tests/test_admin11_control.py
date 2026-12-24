"""Offline control-plane contracts for applied mode, admission and delivery."""
from types import SimpleNamespace
from copy import deepcopy

import pytest
from astrbot_plugin_sovereign.core.control_state import control_state
from astrbot_plugin_sovereign.core.dashboard import snapshot_session
from astrbot_plugin_sovereign.core.dry_run import simulate_decision_dry_run
from astrbot_plugin_sovereign.core.group_profiles import GroupProfileStore
from astrbot_plugin_sovereign.core.series_guide import build_group_ecosystem_card
from astrbot_plugin_sovereign.core.setup_wizard import probe_setup_providers
from .test_plugin_lifecycle import MockEvent, _plugin
from .test_setup_wizard_api import _FakeChatProvider
from .test_web_api_auth_csrf import admin_request

KEY = "qq:GroupMessage:42"


def host(**options):
    p = _plugin(dict(sovereign_mode="takeover", sovereign_dry_run=False, takeover_all=False, takeover_groups=["42"], **options))
    p.group_profiles_store = GroupProfileStore()
    return p


@pytest.mark.parametrize("global_shadow,group_shadow,dry,mode,eligible", [
    (True, False, False, "takeover", False), (False, True, False, "takeover", False),
    (False, False, True, "takeover", False), (False, False, False, "shadow", False),
    (False, False, False, "off", False), (False, False, False, "takeover", True)])
def test_control(global_shadow, group_shadow, dry, mode, eligible):
    p = host(shadow_mode=global_shadow)
    p.sovereign.cfg.update(mode=mode, dry_run=dry)
    p.sovereign.rt.cfg["mode"] = mode
    p.decision_mode = "legacy"
    p.set_group_profile(KEY, {"shadow_mode": group_shadow})
    state = control_state(p, KEY)
    assert state["takeover"] == (mode == "takeover")
    assert state["configuration_allows"] == eligible
    assert not control_state(p, "qq:GroupMessage:43")["configuration_allows"]
    assert not control_state(p)["configuration_allows"]


@pytest.mark.asyncio
async def test_group_transition_and_confirm(monkeypatch, offline_web_responses):
    p = host(shadow_mode=True)
    p.set_group_profile(KEY, {"shadow_mode": True, "presence_knob": "lively"})
    p.set_group_profile("43", {"shadow_mode": True})
    req = admin_request(monkeypatch, p, method="POST")
    for body in ({"session_key": KEY}, {"confirm": True, "umo": " "}, {"confirm": True, "umo": None}):
        req.json.return_value = body
        assert (await p._web.shadow_go_live_post())["status_code"] == 400
    assert p.is_session_shadow_mode(KEY)
    req.json.return_value = {"confirm": True, "session_key": KEY}
    result = (await p._web.shadow_go_live_post())["data"]
    assert not result["control"]["configuration_allows"]
    assert p.shadow_mode and not p.is_session_shadow_mode(KEY) and p.is_session_shadow_mode("43")
    assert p.group_profiles_store.get(KEY)["presence_knob"] == "lively"


@pytest.mark.asyncio
@pytest.mark.parametrize("stage,pid", [("logic", "explicit"), ("planner", ""), ("jev", "")])
async def test_stage_selection(stage, pid):
    p = host(sovereign_jev_backend="model", sovereign_planner_enabled=True)
    providers = {key: _FakeChatProvider(key) for key in ("explicit", "default")}
    p.context.get_provider_by_id = providers.get
    p.context.get_current_chat_provider_id = lambda umo: "default"
    p.context.llm_generate = None
    assert stage in p.get_config_panel()["control"]["stages"]
    assert not any(x.calls for x in providers.values())
    body = {"stage": stage, f"sovereign_{stage}_provider_id": pid}
    result = await probe_setup_providers(p, body)
    assert list(result["results"]) == [stage]
    assert result["results"][stage]["status"] == "ok"
    assert providers[pid or "default"].calls == 1 and sum(x.calls for x in providers.values()) == 1
    with pytest.raises(ValueError):
        await probe_setup_providers(p, {**body, "decision_provider": "x"})
    p.sovereign.cfg["mode"] = "off"
    with pytest.raises(ValueError):
        await probe_setup_providers(p, body)


@pytest.mark.parametrize("allowed,reason", [(True, "policy:direct"), (False, "policy:sovereign_cooldown")])
def test_replay_admission_separate_from_delivery(allowed, reason):
    p = host()
    rt = p._get_or_create_runtime(KEY, group_id="42", umo=KEY, bot_id="bot")
    rt.dag.add_message("m1", "u", "SECRET_BODY", timestamp=1.0)
    node = rt.dag.get_node("m1")
    node.metadata["decision_trace"] = {"decision_finalized": True, "decision_branch": reason,
        "participation": {"should_reply": allowed, "evidence": [{"code": "bot_mention"}]}}
    before = deepcopy(node.metadata)
    states = deepcopy(p.sovereign.rt.snapshot_all())
    data = simulate_decision_dry_run(p, {"session_key": KEY, "msg_id": "m1", "draft_overrides": {"shadow_mode": True}})
    assert data["historical"]["admitted"] is allowed and data["historical"]["branch"] == reason
    assert not data["historical"]["outcome"]
    assert data["baseline"]["recipient_rule"]["targeted"] is True
    assert data["baseline"]["should_speak"] is None and not data["reproducible"]
    assert "SECRET_BODY" not in str(data)
    assert node.metadata == before and p.sovereign.rt.snapshot_all() == states
    assert snapshot_session(p, KEY)["latest_turn"] == data["historical"]
    node.metadata["recalled"] = True
    missing = simulate_decision_dry_run(p, {"session_key": KEY, "msg_id": "m1"})
    assert missing["historical"] == {} and missing["baseline"]["source"] == "missing_trace"


def test_builtin_only_and_unavailable(monkeypatch):
    p = host()
    owner = SimpleNamespace(ready=True, get_series_scope_status=lambda scope: {"enabled": scope == KEY})
    monkeypatch.setattr(p.sovereign, "internal_learning", owner)
    monkeypatch.setattr(p.sovereign, "internal_horizons", owner)
    card = build_group_ecosystem_card(p, umo=KEY)
    assert card.count("/习惯纠偏") == card.count("/安利") == 1
    owner.closed = True
    assert "/习惯纠偏" not in build_group_ecosystem_card(p, umo=KEY)


@pytest.mark.asyncio
async def test_command_confirmation_and_member_denial():
    p = host(shadow_mode=True)
    for admin, param in [(False, "confirm"), (True, ""), (True, "confirm")]:
        ev = MockEvent("/核心管理 live", group_id="42", is_admin_user=admin)
        key = ev.unified_msg_origin
        await p.cmd_core_admin(ev, action="live", param=param)
        assert p.is_session_shadow_mode(key) == (not (admin and param))
        assert p.shadow_mode is True
    assert "全局观察" in ev.replies_sent[-1]


def test_web_reload_replaces_old_handlers():
    from astrbot.core.star.context import Context
    from astrbot_plugin_sovereign.core.web_api import ConsoleWebAPI
    p = host()
    ctx = p.context
    ctx.registered_web_apis = []
    ctx.register_web_api = Context.register_web_api.__get__(ctx)
    old, new = ConsoleWebAPI(p), ConsoleWebAPI(p)
    old.register()
    count = len(ctx.registered_web_apis)
    new.register()
    new.register()
    assert count and len(ctx.registered_web_apis) == count
    assert all(handler.__self__ is new for _, handler, _, _ in ctx.registered_web_apis)
