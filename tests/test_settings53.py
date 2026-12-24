"""Phase five configuration regression, using fixtures only in sandbox."""
from __future__ import annotations

import asyncio
import copy
import json
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.main import SovereignPlugin
from astrbot_plugin_sovereign.core import horizons_bilibili_api as b, persona_inject_api as px, web_api as web
from astrbot_plugin_sovereign.core.config import parse_runtime_config
from astrbot_plugin_sovereign.core.config_commit import revision
from astrbot_plugin_sovereign.core.config_contract import topic_projection
from astrbot_plugin_sovereign.core.sovereign import runtime
from .test_plugin_lifecycle import MockContext

COOKIE = "sovereign_horizons_bilibili_shared_cookie"
JITTER = "sovereign_horizons_bilibili_poll_jitter_max"
SECRET = "synthetic-cookie-dont-log"
SECTIONS = ["sovereign_" + k for k in px.FIELD_KEYS.values()]
ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "_conf_schema.json").read_bytes())


@pytest.fixture
def host(tmp_path, monkeypatch):
    for name in ("STATE_PATH", "ADJ_LOG", "_LEGACY_STATE", "_LEGACY_ADJ"):
        monkeypatch.setattr(runtime, name, tmp_path / name)
    config = {k: copy.deepcopy(v["default"]) for k, v in SCHEMA.items()}
    config.update({COOKIE: SECRET, JITTER: 2, "sovereign_self_name": "unit",
                   "takeover_groups": ["100", "200"], "sovereign_group_allow": ["100"],
                   "sovereign_mode": "takeover", "sovereign_dry_run": False})
    config.update({k: "fixture-" + k for k in SECTIONS})
    plugin = SovereignPlugin(MockContext(), config)
    plugin.save_config = Mock(return_value=True)
    return plugin


def page(cls, host, monkeypatch):
    api = cls(host)
    monkeypatch.setattr(api, "_require_admin", AsyncMock(return_value=None))
    monkeypatch.setattr(api, "_rate_limit", Mock(return_value=None))
    return api


@pytest.mark.asyncio
async def test_hidden_paths_end_to_end(host, monkeypatch, offline_web_responses):
    api = page(px.PersonaInjectWebAPI, host, monkeypatch)
    data = (await api.overview())["data"]
    token = data["revision"]
    before = copy.deepcopy(host.config)
    body = {"persona_inject_logic": "one\ntwo", "revision": token}
    monkeypatch.setattr(px, "_json_body", AsyncMock(return_value=body))
    result = await api.save()
    assert result["status_code"] == 200 and token != result["data"]["revision"]
    assert host.sovereign.cfg["persona_inject_logic"] == "one\ntwo"
    before["sovereign_persona_inject_logic"] = "one\ntwo"
    assert host.config == before
    assert (await api.save())["status_code"] == 409
    host.save_config.assert_called_once()
    for key in SECTIONS:
        field = key.removeprefix("sovereign_")
        monkeypatch.setattr(px, "_json_body", AsyncMock(return_value={field: ""}))
        assert (await api.save())["status_code"] == 200
        assert host.config[key] == host.sovereign.cfg[field] == ""
    assert api._require_admin.await_args.kwargs == {"check_csrf": True}


@pytest.mark.asyncio
async def test_special_preserves_empty_omitted_cookie_and_zero(host, monkeypatch, offline_web_responses):
    api = page(b.HorizonsBilibiliWebAPI, host, monkeypatch)
    original = (await api.get_config())["data"]
    assert SECRET not in str(original)
    target = host.sovereign.internal_horizons
    target.engine = NS(config=copy.deepcopy(target.config))
    async def submit(**values):
        monkeypatch.setattr(web, "_json_body", AsyncMock(return_value=values))
        return await api.save_config()
    first = await submit(jitter=0, shared_cookie="", revision=original["revision"])
    assert first["status_code"] == 200 and first["data"]["jitter"] == 0
    assert host.config[COOKIE] == SECRET and SECRET not in str(first)
    for settings in (target.config, target.engine.config):
        assert settings["bilibili_poll_jitter_max"] == 0
        assert settings["bilibili_shared_cookie"] == SECRET
    assert (await submit(clear_cookie=True, revision=original["revision"]))["status_code"] == 409
    assert (await submit(shared_cookie="new", clear_cookie=True))["status_code"] == 400
    assert (await submit(jitter=float("nan")))["status_code"] == 400
    assert (await submit(jitter=1.25))["status_code"] == 200 and host.config[COOKIE] == SECRET
    assert (await submit(shared_cookie="new"))["status_code"] == 200
    assert (await submit(clear_cookie=True))["status_code"] == 200
    assert host.config[COOKIE] == "" and host.config[JITTER] == 1.25
    assert "bilibili_shared_cookie" not in target.engine.config


@pytest.mark.asyncio
async def test_hidden_fields_cannot_escape_or_be_written_through_bulk(host):
    panel = host.get_config_panel()
    assert len(panel["schema"]) == 218
    assert not set(panel["schema"]) & {*SECTIONS, COOKIE, JITTER}
    assert SECRET not in str(panel)
    assert all("fixture-" + k not in str(panel) for k in SECTIONS)
    for k in [*SECTIONS, COOKIE, JITTER]:
        with pytest.raises(ValueError, match="unknown"):
            await host.save_config_values({k: "forbidden"})
    host.save_config.assert_not_called()


@pytest.mark.asyncio
async def test_concurrent_revision_rejects_second_writer(host, monkeypatch, offline_web_responses):
    api = page(px.PersonaInjectWebAPI, host, monkeypatch)
    token = revision(host, "persona")
    entered, done = asyncio.Event(), asyncio.Event()
    async def pause():
        entered.set()
        await done.wait()
    host.save_config = pause
    monkeypatch.setattr(px, "_json_body", AsyncMock(return_value={"persona_inject_logic": "new", "revision": token}))
    first = asyncio.create_task(api.save())
    await asyncio.wait_for(entered.wait(), timeout=3)
    second = asyncio.create_task(api.save())
    done.set()
    assert [res["status_code"] for res in await asyncio.gather(first, second)] == [200, 409]


@pytest.mark.asyncio
async def test_private_cancel_is_atomic(host, monkeypatch, offline_web_responses):
    api = page(b.HorizonsBilibiliWebAPI, host, monkeypatch)
    entered = asyncio.Event()
    async def pending():
        entered.set()
        await asyncio.Future()
    host.save_config = pending
    before = copy.deepcopy(host.config)
    monkeypatch.setattr(web, "_json_body", AsyncMock(return_value={"clear_cookie": True, "jitter": 0}))
    job = asyncio.create_task(api.save_config())
    await asyncio.wait_for(entered.wait(), timeout=2)
    job.cancel()
    with pytest.raises(asyncio.CancelledError):
        await job
    assert host.config == before and not host._config_lock.locked()
    assert host.sovereign.cfg["horizons_bilibili_shared_cookie"] == SECRET


@pytest.mark.asyncio
async def test_atomic_scope_and_lifecycle(host):
    for group in ("100", "200", "300", "400"):
        key = f"unit:GroupMessage:{group}"
        host._get_or_create_runtime(key, group_id=group, umo=key, bot_id="bot")
    core = host.sovereign
    learning, horizons, world = core.internal_learning, core.internal_horizons, core.internal_world
    learning.engine = NS(config=copy.deepcopy(learning.config), expressions=NS(manual=[]), scope_generations={})
    horizons.engine = NS(config=dict(horizons.config))
    world.world = NS(config=dict(world.config), config_service=NS(_base=dict(world.config)))
    core._persona_cache = "old"
    saved = await host.save_config_values({
        "takeover_groups": ["200", "300", "400"], "exclude_groups": ["400"],
        "sovereign_group_allow": ["300"], "sovereign_persona_id": "new",
        "sovereign_min_gap_seconds": 42.0, "sovereign_expression_examples": ["赞同 → 没错"],
    })
    assert saved["pending_reload"] == [] and "sovereign_group_allow" in saved["applied_keys"]
    assert host.sovereign is core and core.rt.cfg["min_gap_seconds"] == 42
    assert not core._permitted("unit:GroupMessage:200") and core._permitted("unit:GroupMessage:300")
    assert not host.is_group_takeover_enabled("400") and not host.is_group_takeover_enabled("100")
    expected = ["unit:GroupMessage:200", "unit:GroupMessage:300"]
    assert learning.engine.config["sessions"] == learning.config["sessions"] == horizons.engine.config["sessions"] == expected
    assert learning.engine.config["expression_sessions"] == expected[1:]
    assert learning.engine.expressions.manual and learning.engine.scope_generations["unit:GroupMessage:100"] == 1
    assert world.world.config["narrative_sessions"] == expected and world.world.config["persona_id"] == "new"
    assert core._persona_cache is None
    assert horizons.engine.config["bilibili_shared_cookie"] == SECRET
    await host.save_config_values({"takeover_groups": []})
    assert horizons.engine.config["sessions_allowlist_empty"] and learning.config["sessions_allowlist_empty"]
    assert world.config["narrative_sessions"] == []


@pytest.mark.asyncio
async def test_tick_only_after_initialization_and_no_duplicate(host):
    core = host.sovereign
    await host.save_config_values({"sovereign_tick_enabled": True})
    assert core._tick_task is None
    core._settings_started = True
    await host.save_config_values({"sovereign_tick_interval": 70})
    first = core._tick_task
    assert first and not first.done()
    await host.save_config_values({"sovereign_logic_timeout": 40.0})
    assert first is core._tick_task
    await host.save_config_values({"sovereign_tick_enabled": False})
    await asyncio.sleep(0)
    assert first.cancelled() and not core._tick_task


@pytest.mark.asyncio
async def test_apply_and_failed_write(host):
    core = host.sovereign
    host.config["sovereign_tool_followups"] = 0
    host.refresh_config()
    assert core.cfg["tool_followups"] == 0
    core.cfg["tool_followups"] = 1
    panel = host.get_config_panel()
    assert "sovereign_tool_followups" in panel["mismatches"]
    panel = await host.apply_stored_config()
    assert not panel["pending_reload"] and core.cfg["tool_followups"] == 0
    before = copy.deepcopy(host.config)
    host.save_config = AsyncMock(return_value=False)
    with pytest.raises(RuntimeError):
        await host.save_config_values({"sovereign_mode": "off", "takeover_groups": []})
    assert host.config == before and core.cfg["mode"] == "takeover"


@pytest.mark.parametrize("bad", [
    {"topic_commit_threshold": .01}, {"topic_ambiguity_threshold": .12},
    {"history_cache_low_rounds": 20}, {"history_cache_low_rounds": 0},
    {"debounce_extended_cooldown": 0}, {"debounce_max_cap": 0},
    {"strong_addressivity_threshold": 0}, {"safe_hover_threshold": 1},
    {"sovereign_tick_interval": 0}, {"sovereign_jev_max_tokens": -1},
    {"sovereign_tick_idle_seconds": 1000, "sovereign_tick_alive_seconds": 900},
    {"sovereign_interject_probability_floor": .8, "sovereign_interject_probability_cap": .7},
    {"rhythm_afterthought_max_seconds": 20}, {"rhythm_distract_min_seconds": 330},
    {"sovereign_mode": "fake"}, {"sovereign_inject_max_parts": -1},
])
@pytest.mark.asyncio
async def test_reject_before_mutation(host, bad):
    before = copy.deepcopy(host.config)
    with pytest.raises(ValueError):
        await host.save_config_values({"enable": False, **bad})
    assert host.config == before and host.enabled
    host.save_config.assert_not_called()


@pytest.mark.asyncio
async def test_never_reset_existing_custom_settings(host):
    host.config.update({"topic_join_threshold": .54, "rerank_provider": "keep.me", "custom_extra": 42})
    before = copy.deepcopy(host.config)
    result = await host.save_config_values({"sovereign_tool_followups": 0, "sovereign_inject_max_chars": 0,
                                            "sovereign_jev_min_confidence": 0.0})
    assert result["topic_thresholds"] == {"topic_commit_threshold": .64, "topic_ambiguity_threshold": .54}
    for key in set(before) - set(result["applied_keys"]):
        assert before[key] == host.config[key]
    assert host.sovereign.cfg["inject_max_chars"] == host.sovereign.cfg["jev_min_confidence"] == 0


@pytest.mark.parametrize("old", [.30, .48, .55, .57, .58, .75, .85])
@pytest.mark.parametrize("ct", [0, .32, .8])
@pytest.mark.parametrize("at", [0, .4, .65])
def test_legacy_thresholds_no_destructive_write(old, ct, at):
    from astrbot_plugin_sovereign.core.thread_router import ThreadRouter
    src = dict(topic_join_threshold=old, topic_commit_threshold=ct, topic_ambiguity_threshold=at)
    view = topic_projection(parse_runtime_config(src)[0])
    router = NS(topic_resolver=NS())
    ThreadRouter.configure_topics(router, window_seconds=300, legacy_threshold=old,
                                  commit_threshold=ct, ambiguity_threshold=at)
    assert view["topic_commit_threshold"] == router.topic_resolver.join_threshold
    assert view["topic_ambiguity_threshold"] == router.topic_resolver.ambiguity_threshold
    assert topic_projection(parse_runtime_config({**src, **view})[0]) == view


@pytest.mark.asyncio
async def test_persistence_compensates_after_runtime_failure(host, monkeypatch):
    orig = host._sync_runtime_from_config
    snapshot = copy.deepcopy(host.config)
    copies = []
    host.save_config = lambda: copies.append(copy.deepcopy(host.config))
    def fail_after(*args, **kwargs):
        orig(*args, **kwargs)
        if len(copies) == 1 and host.config["sovereign_logic_timeout"] == 45:
            raise OSError("simulated publish failure")
    monkeypatch.setattr(host, "_sync_runtime_from_config", fail_after)
    with pytest.raises(OSError):
        await host.save_config_values({"sovereign_logic_timeout": 45, "shadow_mode": True})
    assert len(copies) == 2 and copies[-1] == snapshot == host.config
    assert host.sovereign.cfg["logic_timeout"] == snapshot["sovereign_logic_timeout"]
    assert host.shadow_mode is snapshot["shadow_mode"]
    assert not host._config_lock.locked() and not host._config_save_in_progress


@pytest.mark.asyncio
async def test_setup_sends_only_admitted_group_scopes(host, monkeypatch):
    from astrbot_plugin_sovereign import series_panels
    from astrbot_plugin_sovereign.core.setup_wizard import activate_setup_companions
    name = "astrbot_plugin_visual_media"
    owner = NS(set_series_scope_enabled=AsyncMock(return_value={"ok": True}),
               activate_series_runtime=AsyncMock(return_value=True))
    monkeypatch.setattr(series_panels, "find_plugin_owner", lambda *args: owner)
    await host.save_config_values({"exclude_groups": ["100", "a:GroupMessage:200"]})
    await activate_setup_companions(host, umos=["a:GroupMessage:100", "a:GroupMessage:200",
        "b:GroupMessage:200", "a:GroupMessage:300", "a:FriendMessage:100"], plugin_ids=[name])
    owner.set_series_scope_enabled.assert_awaited_once_with("b:GroupMessage:200", True)
    await activate_setup_companions(host, umos=["a:GroupMessage:100"], plugin_ids=[name])
    assert owner.activate_series_runtime.await_count == 1


@pytest.mark.asyncio
async def test_stale_persona_read_cannot_repopulate_cache(host):
    core = host.sovereign
    ready, release = asyncio.Event(), asyncio.Event()
    async def lookup(_):
        ready.set()
        await release.wait()
        return NS(system_prompt="old")
    core.context.persona_manager = NS(get_persona=lookup, default_persona="host-selected")
    first = asyncio.create_task(core._persona_text())
    await asyncio.wait_for(ready.wait(), timeout=2)
    await host.save_config_values({"sovereign_persona_text": "replacement"})
    release.set()
    assert await first == ""
    assert core._persona_cache is None and await core._persona_text() == "replacement"


@pytest.mark.asyncio
async def test_secret_saver_error_leaks_no_credential(host, monkeypatch, offline_web_responses):
    api = page(b.HorizonsBilibiliWebAPI, host, monkeypatch)
    monkeypatch.setattr(web, "_json_body", AsyncMock(return_value={"shared_cookie":"new"}))
    host.save_config = Mock(side_effect=ValueError(SECRET))
    response = await api.save_config()
    assert response["status_code"] >= 400 and SECRET not in str(response)
    assert host.config[COOKIE] == host.sovereign.cfg["horizons_bilibili_shared_cookie"] == SECRET


@pytest.mark.asyncio
async def test_visible_fields_and_defaults(host):
    panel = host.get_config_panel()
    assert len(SCHEMA) == 224 and len(panel["schema"]) == 218
    groups = {x["audit_group"] for x in panel["schema"].values()} - {""}
    assert len(groups) == 45
    assert sum(x["audit_action"] == "重命名" for x in panel["schema"].values()) == 86
    assert len({x["description"] for x in panel["schema"].values()}) == len(panel["schema"])
    assert "topic_join_threshold" in panel["schema"] and "rerank_provider" in panel["schema"]
    assert not host.save_config.called
