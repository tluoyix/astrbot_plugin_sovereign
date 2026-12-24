"""阶段2c：吸收的 v2 世界核心挂载（world_derive 库收归完全自有）。

覆盖：契约 shim 形状、sdk vendored 导入、命令去重、world_bridge 改指内部、
health 误报消除、无资产 initialize 就绪、世界书按需读取。
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore
from astrbot_plugin_sovereign.core.sovereign.world_derive.host_main import WorldSubsystem

PLUGIN_ROOT = Path(__file__).resolve().parent.parent


class _Ctx:
    def get_provider_by_id(self, pid):
        return None

    def get_using_provider(self, *a):
        return None

    def get_all_stars(self):
        return []

    def register_web_api(self, *a, **k):
        pass

    def subscribe_event(self, *a, **k):
        pass


def _stub():
    stub = SovereignCore.__new__(SovereignCore)
    stub.cfg = {
        "self_name": "助手",
        "persona_text": "你是助手，温柔细腻的创作者，喜欢观察生活并记录手账。",
    }
    stub._takeover_groups = ["200000002", "1000000001"]
    from .test_bc_session import host_sessions
    stub.expression_host = host_sessions([f"助手:GroupMessage:{g}" for g in stub._takeover_groups])
    stub.context = _Ctx()
    stub._persona_cache = None
    return stub


async def _init_sub(tmp_path, stub=None):
    stub = stub or _stub()
    sub = stub._build_internal_world()
    assert isinstance(sub, WorldSubsystem)
    sub._data_dir_override = str(tmp_path)
    await asyncio.wait_for(sub.initialize(), timeout=40)
    return stub, sub


# ------------------------------------------------------------------
# 接线与配置
# ------------------------------------------------------------------


def test_world_config_full_umos():
    cfg = _stub()._world_config()
    assert cfg["narrative_sessions"] == [
        "助手:GroupMessage:200000002",
        "助手:GroupMessage:1000000001",
    ]
    assert cfg["enabled"] is True


def test_build_internal_world_is_absorbed_subsystem():
    sub = _stub()._build_internal_world()
    assert isinstance(sub, WorldSubsystem)
    assert sub.ready is False
    assert callable(sub._persona_fallback)


# ------------------------------------------------------------------
# sdk vendoring（完全自有，不依赖禁用的外部 chat_dynamics）
# ------------------------------------------------------------------


def test_sdk_vendored_self_owned():
    from astrbot_plugin_sovereign.core.sovereign.world_derive import sdk

    for name in (
        "ExtensionHandle",
        "ConfigSchemaManager",
        "SQLiteStore",
        "TurnEvent",
        "IdleTickEvent",
        "PersonaChangedEvent",
        "ReplyContext",
        "register_extension",
    ):
        assert hasattr(sdk, name), name
    sdk_dir = Path(sdk.__file__).resolve().parent
    assert sdk_dir.parent.name == "world_derive"
    # vendored sdk 自身仅 stdlib；别名注册后 chat_dynamics.sdk 指向统御内部副本
    # （learning/sdk 与 world_derive/sdk 均为完全自有 vendored 副本）。
    import sys

    aliased = sys.modules.get("chat_dynamics.sdk")
    assert aliased is not None
    assert "astrbot_plugin_sovereign" in str(getattr(aliased, "__file__", ""))


def test_vendored_code_has_no_external_chat_dynamics_import():
    wd = PLUGIN_ROOT / "core" / "sovereign" / "world_derive"
    offenders = []
    for py in wd.rglob("*.py"):
        text = py.read_text(encoding="utf-8")
        if re.search(r"^\s*(from|import)\s+chat_dynamics", text, re.M):
            offenders.append(str(py))
    assert offenders == []


# ------------------------------------------------------------------
# 无资产 initialize 就绪（无 cabin3d/azgaar）
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_initialize_no_assets_ready_and_terminate(tmp_path):
    stub, sub = await _init_sub(tmp_path)
    try:
        assert sub.ready is True and sub.world is not None
        assert sub.world.geo_weather.azgaar_available() is False
        caps = sub.get_dynamics_capabilities()
        assert caps["schema_version"] == 1
        assert caps["provider_id"] == "astrbot_plugin_dynamics_world"
        assert caps["enabled"] is True and caps["ready"] is True
        assert caps["capabilities"]["character"] == 1
        assert caps["capabilities"]["life"] == 1
        # 模拟天气降级可用（无地图渲染）。
        weather, _ = sub.world.geo_weather.get_weather_cached("default")
        assert (weather.get("current") or {}).get("label")
    finally:
        await sub.terminate()
    assert sub.closed is True and sub.ready is False


# ------------------------------------------------------------------
# 契约 shim：get_character_context / get_snapshot / record_horizon_reading
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_character_context_fallback_and_card(tmp_path):
    stub = _stub()
    stub.cfg["persona_id"] = "persona_example"
    stub, sub = await _init_sub(tmp_path, stub)
    try:
        scope = {
            "platform": "助手",
            "umo": "",
            "persona_id": "persona_example",
            "instance_id": "persona_example",
        }
        # 无卡 → 回退统御人设 prompt（world_connected 即使世界书空）。
        ctx = await sub.get_character_context(scope)
        assert ctx["available"] is True and ctx["disabled"] is False
        assert ctx["core_prompt"].strip()
        assert "助手" in ctx["core_prompt"]
        assert ctx["scope"]["persona_id"] == "persona_example"
        assert ctx["scope"]["instance_id"] == "persona_example"
        # 有卡 → 角色卡 prompt。
        sub.world.worldbook.save_card(
            {
                "name": "测试卡角色",
                "description": "一段角色描述",
                "personality": "温柔",
                "system_prompt": "你是测试卡角色，保持口吻一致。",
                "persona_id": "persona_example",
            }
        )
        ctx2 = await sub.get_character_context(scope)
        assert ctx2["available"] is True
        assert ctx2["name"] == "测试卡角色"
        assert "测试卡角色" in ctx2["core_prompt"]
        assert "角色描述" in ctx2["core_prompt"]
    finally:
        await sub.terminate()


@pytest.mark.asyncio
async def test_snapshot_shapes_and_sleeping(tmp_path):
    stub, sub = await _init_sub(tmp_path)
    try:
        pid = "persona_example"
        scope = {"platform": "助手", "umo": "", "persona_id": pid, "instance_id": pid}
        # 关掉静默时段保证测试时刻确定性。
        sub.world.clock.transition(pid, quiet_hours="off", activity_code="resting")
        snap = sub.get_snapshot(scope)
        assert snap["managed"] is True
        assert snap["availability"] == "available"
        assert snap["paused"] is False
        assert snap["activity"]
        assert snap["spatial"] == {"journey": False, "in_transit": False, "status": "settled"}
        assert isinstance(snap["humanlike"]["preferences"], list)
        assert isinstance(snap["humanlike"]["interests"], list)
        sub.world.clock.transition(pid, activity_code="sleeping")
        snap2 = sub.get_snapshot(scope)
        assert snap2["availability"] == "asleep"
    finally:
        await sub.terminate()


@pytest.mark.asyncio
async def test_record_horizon_reading_bookmark(tmp_path):
    stub, sub = await _init_sub(tmp_path)
    try:
        assert callable(sub.record_horizon_reading)
        scope = {"persona_id": "persona_example", "instance_id": "persona_example"}
        payload = {
            "log_id": "log_test_1",
            "source_kind": "rss",
            "title": "一篇外部文章",
            "creator": "某作者",
            "digest": "摘要",
            "reflection": "随感",
            "occurred_at": 1700000000.0,
        }
        res = sub.record_horizon_reading(scope, payload)
        assert res["ok"] is True
        note = sub.world.store.get_note("persona_example", res["note_id"])
        assert note is not None and note.title == "一篇外部文章"
        assert note.fact_kind == "external_media"
        # 幂等：同 log_id 重复同步不产生第二条。
        res2 = sub.record_horizon_reading(scope, payload)
        assert res2["note_id"] == res["note_id"]
        notes = sub.world.store.list_notes("persona_example")
        assert len(notes) == 1
    finally:
        await sub.terminate()


# ------------------------------------------------------------------
# world_bridge 改指内部（照 find_learning_plugin 模式）
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_world_bridge_prefers_internal_world(tmp_path):
    from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.contract import (
        make_identity,
    )
    from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.world_bridge import (
        WorldBridge,
    )

    stub, sub = await _init_sub(tmp_path)
    pid = "persona_example"
    sub.world.clock.transition(pid, quiet_hours="off", activity_code="resting")
    sub.world.worldbook.save_card(
        {"name": "测试卡角色", "system_prompt": "你是测试卡角色。", "persona_id": pid}
    )
    stub.internal_world = sub

    class _Host:
        sovereign = stub
        context = stub.context

    host = _Host()

    class _BridgeCtx(_Ctx):
        def get_all_stars(self):
            return {
                "astrbot_plugin_sovereign": {
                    "activated": True,
                    "name": "astrbot_plugin_sovereign",
                    "star_cls": host,
                }
            }

    try:
        bridge = WorldBridge(_BridgeCtx())
        assert bridge.find_world_plugin() is sub
        # discover_personas 经 world.world.store.cards 发现角色卡 persona。
        personas = bridge.discover_personas(None, [])
        assert any(p["persona_id"] == pid for p in personas)
        wake = await bridge.inspect_wake_and_profile(make_identity(pid, pid))
        assert wake["world_connected"] is True
        assert wake["awake"] is True
        assert wake["skip_reason"] == ""
        assert wake["character_prompt"].strip()
        assert wake["character_name"] == "测试卡角色"
        # 阅读书签同步走内部 record_horizon_reading。
        receipt = await bridge.sync_reading_receipt(
            make_identity(pid, pid),
            {"log_id": "log_bridge_1", "citation": {"title": "桥接文章"}, "digest": "d"},
        )
        assert receipt["synced"] is True
        # 卸载后立即停止读取，不保留上一个世界实例。
        stub.internal_world = None
        assert bridge.find_world_plugin() is None
    finally:
        stub.internal_world = sub
        await sub.terminate()


# ------------------------------------------------------------------
# health：吸收架构下不报 sovereign_missing
# ------------------------------------------------------------------


def _fake_health_engine(plugins, world=None):
    class _FakeEngine:
        proactive_scope = "disabled"
        review_mode = "human"
        last_error = ""
        next_poll_at = 0.0
        next_digest_at = 0.0

        def __init__(self):
            self.config = {"enabled": True}
            self.context = SimpleNamespace(get_all_stars=lambda: [
                SimpleNamespace(name=name, activated=True, star_cls=owner)
                for name, owner in plugins
            ])
            self.world_bridge = SimpleNamespace(find_world_plugin=lambda: world)

        def _provider_id(self, role):
            return "p1"

    return _FakeEngine()


def test_health_internal_horizons_suppresses_sovereign_missing():
    from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.runtime import (
        EngineLifecycle,
    )

    host = SimpleNamespace(sovereign=SimpleNamespace(internal_horizons=object()))
    plugins = [("astrbot_plugin_sovereign", host)]
    health = EngineLifecycle._build_health(_fake_health_engine(plugins), {}, {})
    assert "sovereign_missing" not in health["blockers"]
    # 旧版插件不得掩盖内部见闻未加载。
    host_none = SimpleNamespace(sovereign=SimpleNamespace(internal_horizons=None))
    health2 = EngineLifecycle._build_health(
        _fake_health_engine([
            ("astrbot_plugin_sovereign", host_none),
            ("astrbot_plugin_chat_dynamics", SimpleNamespace(horizons_integration_capabilities=lambda: {})),
        ]), {}, {}
    )
    assert "sovereign_missing" in health2["blockers"]


# ------------------------------------------------------------------
# 命令去重：绝不注册 cabin/horizons 重复命令
# ------------------------------------------------------------------


def test_main_py_command_dedup():
    text = (PLUGIN_ROOT / "main.py").read_text(encoding="utf-8")
    cmd_names = re.findall(r'@filter\.command\("([^"]+)"', text)
    tool_names = re.findall(r'@filter\.llm_tool\(name="([^"]+)"', text)
    cabin = {"小屋", "小屋帮助", "小屋实况", "书架", "探访", "投递", "浇水"}
    assert not (set(cmd_names) & cabin), set(cmd_names) & cabin
    cabin_tools = {"deliver_cabin_mailbox", "visit_cabin_garden", "capture_cabin_postcard"}
    assert not (set(tool_names) & cabin_tools)
    # 世界命令/工具仅新增一套。
    assert cmd_names.count("世界手账") == 1
    assert cmd_names.count("角色世界") == 1
    assert tool_names.count("get_dynamics_world_state") == 1
    # horizons 命令/工具不重复注册。
    for name in ("安利", "见闻退订", "见闻恢复", "共读进度"):
        assert cmd_names.count(name) == 1, name
    for name in ("query_horizons_topics", "recommend_horizon_content"):
        assert tool_names.count(name) == 1, name


def test_world_subsystem_has_no_cabin_or_horizons_commands():
    forbidden = (
        "cmd_cabin_help",
        "cmd_cabin_postcard",
        "cmd_cabin_deliver",
        "cmd_cabin_water",
        "cmd_cabin_bookshelf",
        "cmd_cabin_visit",
        "cmd_anli",
        "cmd_opt_out_horizons",
        "cmd_opt_in_horizons",
        "cmd_co_reading_progress",
        "tool_deliver_mailbox",
        "tool_visit_garden",
        "tool_capture_postcard",
        "tool_query_horizons_topics",
        "tool_recommend_horizon",
    )
    for name in forbidden:
        assert not hasattr(WorldSubsystem, name), name


# ------------------------------------------------------------------
# 读注入：world 角色卡/世界书匹配进逻辑区 extra
# ------------------------------------------------------------------


@pytest.mark.asyncio
async def test_world_subsystem_matches_card_and_book_on_explicit_read(tmp_path):
    _, sub = await _init_sub(tmp_path)
    try:
        sub.world.worldbook.save_card(
            {
                "name": "助手",
                "system_prompt": "你是助手，喜欢星空摄影。",
                "persona_id": "助手",
            }
        )
        sub.world.worldbook.save_worldbook(
            {
                "name": "星空百科",
                "entries": [
                    {"name": "银河", "keys": ["星空"], "content": "银河是横跨夜空的明亮光带。"}
                ],
            }
        )
        extra = sub.get_reply_extra(
            persona_id="助手", trigger_text="聊聊星空摄影吧", umo="助手:GroupMessage:200000002",
        )
        assert "角色世界" in extra
        assert "星空摄影" in extra
        assert "银河" in extra
    finally:
        await sub.terminate()


@pytest.mark.asyncio
async def test_bookmark_versions_and_tombstone_survive_restart(tmp_path):
    _, sub = await _init_sub(tmp_path)
    first, second = {"persona_id": "alice"}, {"persona_id": "bob"}
    msg = {"log_id": "shared", "revision": 1, "title": "first"}
    try:
        store = sub.world.store
        write = sub.record_horizon_reading
        a = write(first, msg)
        assert a["ok"] and a["changed"]
        assert not write(first, msg)["changed"]
        b = write(second, msg)
        assert b["note_id"] != a["note_id"]
        assert write(first, dict(msg, revision=2, title="updated"))["changed"]
        assert not write(first, msg)["changed"]
        assert store.list_notes("alice")[0].title == "updated"
        assert store.list_notes("bob")[0].title == "first"
        assert len(store.fetchall("SELECT * FROM world_activity_feed WHERE source='horizons'")) == 2
        revoke = dict(msg, revision=3, operation="revoke")
        assert write(first, revoke)["changed"]
        assert not write(first, revoke)["changed"]
        assert not store.list_notes("alice")
        assert not store.fetchall("SELECT * FROM world_activity_feed WHERE persona_id='alice' AND source='horizons'")
    finally:
        await sub.terminate()
    _, sub = await _init_sub(tmp_path)
    try:
        assert not sub.record_horizon_reading(first, msg)["changed"]
        assert not sub.world.store.list_notes("alice")
        assert sub.world.store.list_notes("bob")[0].title == "first"
    finally:
        await sub.terminate()


@pytest.mark.asyncio
async def test_bookmark_feed_failure_rolls_back_and_accepts_retry(tmp_path):
    _, sub = await _init_sub(tmp_path)
    try:
        store = sub.world.store
        scope = {"persona_id": "reader"}
        msg = {"log_id": "r", "revision": 1}
        for broken in ({"log_id": ""}, {"revision": True}, {"revision": 0}, {"operation": "unknown"}):
            assert not sub.record_horizon_reading(scope, {**msg, **broken})["ok"]
        store.execute("CREATE TRIGGER fail_note BEFORE INSERT ON world_activity_feed "
                      "BEGIN SELECT RAISE(ABORT, 'offline'); END")
        assert not sub.record_horizon_reading(scope, msg)["ok"]
        assert not store.list_notes("reader") and not store.fetchall("SELECT * FROM horizon_receipts")
        store.execute("DROP TRIGGER fail_note")
        assert sub.record_horizon_reading(scope, msg)["changed"]
        assert not sub.record_horizon_reading(scope, msg)["changed"]
    finally:
        await sub.terminate()
