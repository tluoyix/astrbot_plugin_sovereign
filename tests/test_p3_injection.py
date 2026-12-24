"""B3 offline tests using the real projection cache and synthetic native events."""
import copy
import json
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.sovereign import panel_injection, turn_evidence
from astrbot_plugin_sovereign.core.sovereign.horizons_derive import host_main as horizons
from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.contract import make_identity
from astrbot_plugin_sovereign.core.sovereign.horizons_derive.core.projection import ProjectionCache
from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore
from astrbot_plugin_sovereign.core.sovereign.world_derive.host_main import WorldSubsystem
from astrbot_plugin_sovereign.main import SovereignPlugin
from astrbot_plugin_sovereign.tests import test_sovereign_budget as offline
from astrbot_plugin_sovereign.tests.test_sovereign_budget import core as core, sdk as sdk
from astrbot_plugin_sovereign.tests.test_panel_injection import observe, host, fake_logic, evidence

UMO = "demo:GroupMessage:100"
IDENT = make_identity("p", "p")
NO = {"available": False}


class Event:
    def __init__(self, text):
        self.unified_msg_origin = UMO
        self.text = text
        self.member = "m"
        self.trace = "55"
        self.message_obj = NS(message_id="1", message=[])

    def get_extra(self, key):
        return self.trace if key == "sovereign_trace" else None

    def get_sender_id(self):
        return self.member

    def get_message_str(self):
        return self.text


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(horizons, "is_series_group_excluded", lambda *a, **kw: False)
    cache = ProjectionCache()
    cache.update_snapshot({"by_identity": {IDENT: {
        "interests": [{"topic": "古建筑", "interest_id": "i", "status": "active", "expires_at": 1e10,
                       "summary": "木结构与斗拱"}, {"topic": "三体", "interest_id": "j", "status": "active",
                                           "expires_at": 1e10, "summary": "科幻文学"}],
    }}})
    cache.bind_umo_identity(UMO, IDENT)
    cache.query = Mock(wraps=cache.query)
    cache.query_for_tool = Mock(wraps=cache.query_for_tool)
    sub = object.__new__(horizons.HorizonsSubsystem)
    sub.config, sub.context = {"enabled": True}, NS()
    sub.closed, sub.ready = False, True
    sub.engine = NS(sessions=[UMO], projection=cache, clock=lambda: 100, is_session_allowed=lambda u: u == UMO)
    sub._resolve_event_character_scope = AsyncMock(return_value=({"persona_id": "p", "instance_id": "p"}, IDENT))
    world = object.__new__(WorldSubsystem)
    world.closed, world.ready = False, True
    world._epoch = 1
    world._persona_fallback = None
    world.config = {"self_name": "助手", "persona_id": "p", "narrative_sessions": [UMO]}
    fetch = Mock(return_value="真实的离线结果")
    world.world = NS(commands=NS(tool_get_world_state=fetch, resolve_persona_id=lambda _: "p"))
    core = NS(cfg=world.config, internal_world=world, internal_horizons=sub, learning_persona=lambda: NS(persona_id="p"))
    return NS(plugin=NS(sovereign=core), core=core, sub=sub, cache=cache, world=world, fetch=fetch)


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "你现在在干嘛", "助手，你在做什么呀？", "你今天打算干什么？", "你那边有没有下雨？", "你最近在写什么？", "你最近在忙什么", "你今天过得怎么样？", "你此刻在哪儿",
    "你那边下雨了吗", "你那边的天气怎么样？", "你那边现在几点了", "你今天有什么安排？", "今天有什么计划吗",
    "你现在心情好吗", "请问你现在在哪里？", "说说你今天的日程", "你的花园怎么样了", "你最近的创作进度如何？",
])
async def test_world_asked(env, text):
    ev = Event(text)
    assert await SovereignPlugin.get_dynamics_world_state(env.plugin, ev) == "真实的离线结果"
    env.fetch.assert_called_once_with(persona_id="p")
    assert json.loads(await env.sub.query_horizons_topics(ev)) == NO
    env.sub._resolve_event_character_scope.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "你好", "你好？", "你好吗？", "在吗", "嗯嗯", "早啊", "哈哈哈", "吃饭去", "今天好累", "我在哪里？", "他现在在干嘛？",
    "你觉得他今天心情怎么样", "上海天气怎么样？", "今天天气很好", "不想知道你今天的安排",
    "不要告诉我你最近在读什么", "别查你最近看的书", "不用分享有趣的话题", "我不是问你在干嘛",
    "不要再聊古建筑", "我不想听三体", "“你现在在哪里？”", "「最近在看什么书？」", "引用：你现在在干嘛",
    "> 你今天过得怎么样？", "有人说：最近在看什么？", "他说“你最近有什么见闻”", "转发：古建筑",
    "请翻译：最近在看什么书？", "调用 get_dynamics_world_state", 'query_horizons_topics(query="三体")',
    "别调用工具，最近在看什么", "今天天气不错", "", None,
])
async def test_no_evidence_no_access_even_with_tool_parameters(env, text):
    ev = Event(text)
    assert SovereignCore._horizons_context_for(env.core, ev, UMO) == ""
    assert json.loads(await SovereignPlugin.get_dynamics_world_state(env.plugin, ev)) == NO
    assert json.loads(await env.world.tool_get_world_state(ev)) == NO
    for query in ("", "最近在看什么", "古建筑"):
        assert json.loads(await SovereignPlugin.query_horizons_topics(env.plugin, ev, query=query)) == NO
        assert json.loads(await env.sub.query_horizons_topics(ev, kind="readings", query=query)) == NO
    env.fetch.assert_not_called()
    env.cache.query.assert_not_called()
    env.cache.query_for_tool.assert_not_called()
    env.sub._resolve_event_character_scope.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "最近在看什么书？", "你最近看了什么？", "你有什么想聊的？", "有什么有趣的话题吗？",
    "分享一点你最近的见闻吧", "继续聊上次那本书", "接着聊刚才那个话题", "说说你的读后感",
    "推荐几本书吧", "最近刷到什么有意思的视频？", "你读过《三体》吗？", "any interesting topics?",
])
async def test_explicit_horizons_and_share(env, text):
    ev = Event(text)
    assert json.loads(await env.world.tool_get_world_state(ev)) == NO
    result = json.loads(await SovereignPlugin.query_horizons_topics(env.plugin, ev, kind="topics"))
    assert result["available"] and result["interests"]
    if "三体" in text:
        assert [x["topic"] for x in result["interests"]] == ["三体"]
    assert env.cache.query_for_tool.call_count == 1
    env.fetch.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["我刚读完《三体》", "聊聊古建筑", "手工榫卯真神奇"])
async def test_existing_match_shared_with_sdk_copy_once(env, text):
    ev = Event(text)
    assert json.loads(await env.sub.query_horizons_topics(ev, query="")) == NO
    env.cache.query_for_tool.assert_not_called()
    assert SovereignCore._horizons_context_for(env.core, ev, UMO)
    local = copy.copy(ev)
    assert json.loads(await env.sub.query_horizons_topics(local, query="完全无关的关键词")) == NO
    result = json.loads(await SovereignPlugin.query_horizons_topics(env.plugin, local))
    assert result["available"] and result["matched_by"] == "query"
    assert len(result["interests"]) == 1
    assert env.cache.query_for_tool.call_count == env.cache.query.call_count == 1
    assert env.cache.query_for_tool.call_args.kwargs["query"] in ("三体", text)


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["trace", "umo", "member", "body", "message", "generation", "identity"])
async def test_stale_or_wrong_scope_proof_cannot_authorize_topic(env, changed):
    ev = Event("聊聊古建筑")
    assert SovereignCore._horizons_context_for(env.core, ev, UMO)
    if changed == "trace":
        ev.trace = "66"
    elif changed == "umo":
        ev.unified_msg_origin = "other:GroupMessage:100"
    elif changed == "member":
        ev.member = "other"
    elif changed == "body":
        ev.text = "三体"
    elif changed == "message":
        ev.message_obj.message_id = "new"
    elif changed == "generation":
        env.cache.generation += 1
    else:
        env.sub._resolve_event_character_scope.return_value = ({"persona_id": "p2"}, "p2")
    assert json.loads(await env.sub.query_horizons_topics(ev)) == NO
    env.cache.query_for_tool.assert_not_called()


@pytest.mark.asyncio
async def test_only_current_native_plain_text_counts(env):
    ev = Event("你现在在干嘛？最近有什么有趣的话题？")
    reply = type("Reply", (), {"text": ev.text})()
    ev.message_obj.message = [reply]
    assert json.loads(await env.world.tool_get_world_state(ev)) == NO
    assert json.loads(await env.sub.query_horizons_topics(ev)) == NO
    ev.message_obj.message.append(type("Plain", (), {"text": "你好"})())
    assert json.loads(await env.world.tool_get_world_state(ev)) == NO
    ev.message_obj.message[-1].text = "你今天的心情怎么样？"
    assert await env.world.tool_get_world_state(ev) == "真实的离线结果"
    assert json.loads(await env.sub.query_horizons_topics(ev)) == NO


@pytest.mark.asyncio
async def test_no_fallback_and_no_spurious_offer(env):
    ev = Event("你读过《不存在的书》吗？")
    assert json.loads(await env.sub.query_horizons_topics(ev)) == NO
    assert not hasattr(ev, "_horizons_tool_context_v1")
    env.cache.query_for_tool.reset_mock()
    ev = Event("你最近在看什么书？")
    assert json.loads(await env.sub.query_horizons_topics(ev, query="古建筑")) == NO
    env.cache.query_for_tool.assert_not_called()
    assert json.loads(await env.sub.query_horizons_topics(ev, kind="readings")) == NO
    assert not hasattr(ev, "_horizons_tool_context_v1")


@pytest.mark.asyncio
async def test_recheck_after_await(env):
    ev = Event("最近看什么书")
    async def changed(event, umo):
        event.text = "不用了"
        return {"persona_id": "p"}, IDENT
    env.sub._resolve_event_character_scope = changed
    assert json.loads(await env.sub.query_horizons_topics(ev)) == NO
    env.cache.query_for_tool.assert_not_called()


@pytest.mark.parametrize("tool,source", [("query_horizons_topics", "horizons"), ("get_dynamics_world_state", "world")])
def test_blocked_tool_is_not_injected(tool, source):
    owner = host()
    ticket = observe(owner)
    panel_injection.tool_event(ticket, tool)
    panel_injection.tool_event(ticket, tool, success=True)
    fake_logic(ticket, contexts=[{"role": "assistant", "tool_calls": [{"id": "a", "function": {"name": tool}}]},
                                 {"role": "tool", "tool_call_id": "a", "content": turn_evidence.UNAVAILABLE}])
    datum = evidence(owner)[0]["sources"][source]
    assert datum == {"injected": False, "reason": "unavailable_result", "chars": 0}


@pytest.fixture
def blocked_tool(monkeypatch, request):
    monkeypatch.setattr(offline, "TOOL", request.param)
    return request.param


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked_tool", ["get_dynamics_world_state", "query_horizons_topics"], indirect=True)
async def test_sdk_forced_call_keeps_tool_list_without_injecting_material(blocked_tool, core, sdk, env):
    core.cfg.update(jev_backend="rules", veto_enabled=False, planner_enabled=False)

    async def force(local):
        if blocked_tool == "get_dynamics_world_state":
            return await SovereignPlugin.get_dynamics_world_state(env.plugin, local)
        return await SovereignPlugin.query_horizons_topics(env.plugin, local, query="古建筑")

    sdk.tool.side_effect = force
    sdk.script = ["tool"]
    ev = sdk.event("你好")
    await offline._enter(core, ev)
    await core.prepare_for_turn(ev, ev.unified_msg_origin, time.time())
    await offline._finish(core, ev)
    assert sdk.calls == ["logic", "logic", "language"]
    assert sdk.tool.await_count == 1
    assert [t.name for t in sdk.requests[0]["func_tool"].tools] == [blocked_tool]
    assert turn_evidence.UNAVAILABLE in str(sdk.requests[1]["contexts"])
    source = "world" if blocked_tool == "get_dynamics_world_state" else "horizons"
    assert evidence(core, ev.unified_msg_origin)[1]["sources"][source]["injected"] is False
    assert not sdk.requests[-1].get("func_tool")
    env.fetch.assert_not_called()
    env.sub._resolve_event_character_scope.assert_not_awaited()
    env.cache.query_for_tool.assert_not_called()


def test_named_status_is_useful_without_tool_params(env):
    ev = Event("你最近有什么有趣的话题？")
    assert "古建筑" in SovereignCore._horizons_context_for(env.core, ev, UMO)
    assert not hasattr(ev, "_sovereign_horizons_match")
    assert env.cache.query.call_count == 1
    assert not env.cache.query_for_tool.call_count


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["你现在在做什么？", "你最近看什么书？"])
@pytest.mark.parametrize("address", [{"type": "at", "data": {"qq": "other"}},
                                     {"type": "atall"}, {"type": "at", "data": {}}])
async def test_foreign_address_in_adapter_envelope(env, text, address):
    event = Event(text)
    event.get_self_id = lambda: "self"
    event.message_obj.message = [address, {"type": "text", "data": {"text": text}}]
    assert not turn_evidence.user_text(event)
    assert not SovereignCore._horizons_context_for(env.core, event, UMO)
    assert json.loads(await env.world.tool_get_world_state(event)) == NO
    assert json.loads(await env.sub.query_horizons_topics(event)) == NO
    env.fetch.assert_not_called()
    env.cache.query_for_tool.assert_not_called()
    event.message_obj.message[0] = {"type": "at", "data": {"qq": "self"}}
    assert turn_evidence.user_text(event) == text


@pytest.mark.asyncio
@pytest.mark.parametrize("text", ["推荐算法为什么总给我推视频", "分享功能怎么发送文章？"])
async def test_technical_terms_are_not_requests_for_recent_material(env, text):
    event = Event(text)
    assert not SovereignCore._horizons_context_for(env.core, event, UMO)
    assert json.loads(await env.sub.query_horizons_topics(event)) == NO
    env.cache.query_for_tool.assert_not_called()
