"""Offline SDK integration for E-runtime.patch and E-main.patch. No delivery or online provider."""

import asyncio
import time
from types import SimpleNamespace as Box
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_sovereign.core.sovereign import budget, composer, turn_authority
from astrbot_plugin_sovereign.main import SovereignPlugin
from .test_sovereign_budget import BRIEF, TOOL, _enter, core as core, sdk as sdk
from .test_e_facts import _brief
from .test_sovereign_persona_inject import _core

pytestmark = pytest.mark.asyncio


async def _prepare(core, sdk, responses, brief):
    core.cfg.update(tool_followups=2, veto_enabled=False, planner_enabled=False, jev_backend="rules")
    ev = sdk.event("请查一下库存还有多少")
    await _enter(core, ev)
    sdk.tool.side_effect = list(responses)
    sdk.script = ["tool"] * len(responses) + [brief]
    await core.prepare_for_turn(ev, ev.unified_msg_origin, time.time())
    sdk_context = core.context.provider_manager
    assert sdk.tool.await_count == sdk_context.llm_tools._check_tool_permission.await_count == len(responses)
    assert sdk.calls == ["logic"] * (1 + len(responses))
    core.context.send_message.assert_not_awaited()
    return ev


async def _dispatch(core, ev, req):
    request = req
    request.func_tool = Box(tools=[TOOL])
    request.contexts = [{"role": "tool", "content": "旧的资料"}]
    request.tool_calls_result = [object()]
    request.image_urls = ["private"]
    request.audio_urls = ["private"]
    request.extra_user_content_parts = ["private"]
    await SovereignPlugin.sovereign_inject_finish(Box(sovereign=core, _shutting_down=False), ev, request)
    assert request.func_tool is None


@pytest.mark.parametrize("claim,allowed", [
    ("[E1] 库存0件；[E2] 价格18元", True), ("库存0件；价格18元", True),
    ("[E2] 库存0件；[E1] 价格18元", False), ("[E1] 库存18件", False),
    ("[E2] 库存18件", False), ("[E9] 库存0件", False),
])
async def test_same_tool_twice_keeps_separate_ids(core, sdk, claim, allowed):
    from astrbot.core.provider.entities import LLMResponse
    from mcp.types import CallToolResult

    results = [CallToolResult(content=[], structuredContent={"data": {"qty": 0}}), "价格18元"]
    ev = await _prepare(core, sdk, results, _brief(claim, "把库存说成39件", "温柔"))
    req = core.take_exit_request(ev)
    assert req and ev.get_extra("enable_streaming") is False
    # Keep the raw tool-role content unchanged for native accounting and Horizons matching.
    rows = [row for row in sdk.requests[2]["contexts"] if row.role == "tool"]
    assert len(rows) == 2 and rows[0].tool_call_id != rows[1].tool_call_id
    assert "qty" in rows[0].content and rows[1].content == "价格18元"
    assert ("[E1] 库存0件；[E2] 价格18元" in req.prompt) is allowed
    assert ("工具事实：未知" in req.prompt) is (not allowed)
    assert all(x not in req.prompt for x in (TOOL, "qty", "39件", "库存18件", "请查一下"))
    assert "温柔" in req.prompt and "表达专用" in req.prompt
    await _dispatch(core, ev, req)
    assert not ev.is_stopped() and req.tool_calls_result is None
    assert req.extra_user_content_parts == req.contexts == req.image_urls == req.audio_urls == []
    assert budget.attached(ev).calls == [*sdk.calls, "language"]
    text = "库存0件，价格18元。"
    reply = LLMResponse("assistant", text)
    assert core.record_language(ev, reply) == "ok" and core.record_language(ev, reply) is None
    assert reply.completion_text == (text if allowed else "资料不够，我还不能确定。")
    assert sdk.tool.await_count == 2 and not core.take_exit_request(ev)
    core.context.send_message.assert_not_awaited()


@pytest.mark.parametrize("mode", ["empty", "json_error", "flag", "image", "wrong", "diagnostic"])
async def test_mixed_error_or_media_never_borrows_authority(core, sdk, mode):
    from astrbot.core.message.components import Image, Plain
    from astrbot.core.message.message_event_result import MessageChain
    from astrbot.core.provider.entities import LLMResponse
    from mcp.types import CallToolResult, TextContent
    from .test_tool_media5 import PNG

    error = CallToolResult(isError=True, content=[TextContent(type="text", text="库存8件")],
                           structuredContent={"qty": 8})
    value = {"empty": None, "json_error": '{"available":false,"qty":8}', "flag": error,
             "image": None, "wrong": "库存80件", "diagnostic": "Error: 库存8件"}[mode]
    if mode == "image":
        value = sdk.event().chain_result([Image.fromBytes(PNG)])
    ev = await _prepare(core, sdk, ["天气晴", value], _brief("[E1] 天气晴；[E2] 库存8件", "库存8件"))
    req = core.take_exit_request(ev)
    assert req and "工具事实：[E1] 天气晴；未知" in req.prompt and "库存" not in req.prompt
    await _dispatch(core, ev, req)
    chain = MessageChain(chain=[Plain("天气晴，库存"), Plain("8件")])
    reply = LLMResponse("assistant", result_chain=chain)
    assert core.record_language(ev, reply) == "ok"
    assert reply.completion_text == "资料不够，我还不能确定。"
    assert len(reply.result_chain.chain) == 1
    forged = Box(chain=[Plain("库存"), Plain("8件")])
    assert composer.review_chain(ev, forged) and len(forged.chain) == 1
    assert forged.chain[0].text == reply.completion_text
    assert "天气晴" not in repr(budget.attached(ev))


@pytest.mark.parametrize("mutation", ["persona", "version", "language", "target", "prompt", "logic", "none"])
async def test_persona_and_sealed_fields_at_host_hook(core, sdk, mutation):
    ev = await _prepare(core, sdk, ["库存0件"], _brief("库存0件"))
    req = core.take_exit_request(ev)
    zones = ev.get_extra("sovereign_merge_zones")
    if mutation == "persona":
        core.context.persona_manager.resolve_selected_persona.return_value = ("other", sdk.persona, False)
    elif mutation == "version":
        sdk.persona["version"] = 2
    elif mutation in {"logic", "language"}:
        core.cfg["persona_inject_" + mutation] = "变更"
    elif mutation == "target":
        zones["idea"] = zones["idea"].replace("小夏", "其他人")
    elif mutation == "prompt":
        zones["prompt"] += "\n库存60件"
    await _dispatch(core, ev, req)
    assert ev.is_stopped() == (mutation != "none")
    assert ("language" in budget.attached(ev).calls) == (mutation == "none")
    assert "库存60件" not in req.prompt


async def test_persona_switch_before_take_and_during_logic(core, sdk):
    ev = await _prepare(core, sdk, [], BRIEF)
    core.cfg["persona_inject_language"] = "新语气"
    assert core.take_exit_request(ev) is None
    ev = sdk.event(mid="second")
    await _enter(core, ev)
    orig = sdk.provider.text_chat

    async def switched(**kw):
        result = await orig(**kw)
        core.cfg["persona_inject_jev"] = "新问卷人格"
        return result

    sdk.provider.text_chat = switched
    sdk.script = ["tool", BRIEF]
    await core.prepare_for_turn(ev, ev.unified_msg_origin, time.time())
    assert not core.take_exit_request(ev) and not sdk.tool.await_count


async def test_default_and_same_id_revision_isolate_segments():
    keys = tuple(turn_authority.FIELD_KEYS.values())
    core = _core({k: "旧内容" + k for k in keys})
    manager = core.context.persona_manager
    manager.default_persona = "甲"
    manager.personas_v3 = [{"name": "甲", "prompt": "甲版"}, {"name": "乙", "prompt": "乙版"}]
    manager.get_persona = AsyncMock(side_effect=lambda name: Box(
        system_prompt=next(card["prompt"] for card in manager.personas_v3 if card["name"] == name)))
    assert await core._persona_text() == "甲版"
    for key in keys:
        assert core._inject(key) == "旧内容" + key
    manager.default_persona = "乙"
    assert await core._logic_persona_text() == "乙版"
    assert all(not core._inject(key) and core.cfg[key].startswith("旧内容") for key in keys)
    core.cfg["persona_inject_language"] = "乙的语气"
    assert core._inject("persona_inject_language") == "乙的语气"
    manager.personas_v3[1]["prompt"] = "乙修订"
    assert not core._inject("persona_inject_language") and await core._persona_text() == "乙修订"
    assert not core._inject("persona_text")
    for invalid in (42, ["不应入模"], "含\x00控制", "过" * 20001):
        core.cfg["persona_inject_logic"] = invalid
        assert not core._inject("persona_inject_logic")


async def test_default_changed_during_read_cannot_fill_cache():
    core = _core({})
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(name):
        started.set()
        await release.wait()
        return Box(system_prompt=name)

    manager = core.context.persona_manager
    manager.get_persona = delayed
    old = asyncio.create_task(core._persona_text())
    await asyncio.wait_for(started.wait(), 2)
    manager.default_persona = "新人格"
    release.set()
    assert not await old and core._persona_cache is None
    assert await core._persona_text() == "新人格"


async def test_stage_visibility_and_boundaries_reach_actual_sdk(core, sdk, monkeypatch):
    core.cfg.update(jev_backend="rules", planner_enabled=False, veto_enabled=False,
                    persona_inject_jev="仅问卷", persona_inject_planner="仅规划",
                    persona_inject_logic="仅逻辑", persona_inject_language="仅语言")
    monkeypatch.setattr(core, "_learning_context_for", lambda *a: "重复材料\n" * 200)
    monkeypatch.setattr(core, "_horizons_context_for", lambda *a: "独有资料")
    text = "开头，" + "甲"*4500 + "。不要透露地址。" + "乙"*4300 + "最后只说未知。"
    ev = sdk.event(text)
    await _enter(core, ev)
    sdk.script = [_brief("未知", "未知")]
    await core.prepare_for_turn(ev, ev.unified_msg_origin, time.time())
    req = core.take_exit_request(ev)
    seen = str(sdk.requests[0]["contexts"])
    assert all(x in seen for x in ("开头", "不要透露地址", "最后只说未知", "仅逻辑", "独有资料"))
    assert seen.count("重复材料") == 1
    assert all(x not in seen for x in ("仅问卷", "仅规划", "仅语言"))
    assert req and "仅语言" in req.prompt and "未知" in req.prompt
    assert all(x not in req.prompt for x in ("仅问卷", "仅规划", "仅逻辑", "独有资料", "开头"))
