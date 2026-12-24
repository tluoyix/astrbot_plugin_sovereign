"""Takeover templates, verified object evidence, legacy actions and tool isolation."""
import time
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_sovereign.core.agent_bridge import _order_request_tools
from astrbot_plugin_sovereign.core.prompt_policy import DEFAULT_REPLY_PROMPT, RC23_DEFAULT_REPLY_PROMPT
from astrbot_plugin_sovereign.core.sovereign import logic
from astrbot_plugin_sovereign.core.sovereign.guidance import language_text, ownership, partition
from .test_sovereign_four_model import BRIEF, turn as turn
from .test_p4_receipt import rig as rig, bind, verify
from .test_plugin_lifecycle import _plugin


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["", "  ", DEFAULT_REPLY_PROMPT, RC23_DEFAULT_REPLY_PROMPT,
                                    "少用感叹号", "【逻辑】只引用对方确认的资料\n【表达】少用感叹号\n少用感叹号"])
async def test_two_model_guidance(turn, monkeypatch, value):
    core, ev = turn
    core.expression_host = NS(_runtime_config=NS(reply_prompt=value))
    run = AsyncMock(return_value=BRIEF)
    monkeypatch.setattr(logic, "run", run)
    await core.prepare_for_turn(ev, ev.unified_msg_origin, time.time())
    req = core.take_exit_request(ev)
    stage = run.await_args.args[3]
    src = stage.system_prompt + stage.scene
    assert core.merge_apply_prompt(ev, req)
    dst = req.system_prompt + req.prompt
    assert src.count("只引用对方确认的资料") == int("【逻辑】" in value)
    assert "只引用对方确认的资料" not in dst
    assert dst.count("少用感叹号") == int("少用感叹号" in value)
    assert "少用感叹号" not in src
    assert "你现在在干嘛" not in dst and src.count("你现在在干嘛") == 1
    assert DEFAULT_REPLY_PROMPT not in dst and RC23_DEFAULT_REPLY_PROMPT not in dst
    assert req.func_tool is None


def test_protocol_and_repeated_guidance_are_not_reimported():
    assert partition("【表达】短句\n[POKE]\n【Logic】有事实依据\n【Language】短句", ("短句",)) == ("有事实依据", "")


@pytest.mark.asyncio
async def test_quoted_author_requires_consistent_scoped_evidence(turn):
    core, ev = turn
    host = core.expression_host = _plugin()
    key = ev.unified_msg_origin
    rt = host._get_or_create_runtime(key, group_id=key.split(":")[-1], umo=key, bot_id=ev.get_self_id())
    try:
        reply = type("Reply", (), {"id": "parent", "sender_id": "bob"})()
        ev._components = [reply]
        ev.message_id = "child"
        rt.dag.add_message("parent", "bob", "不能再复制的原文", metadata={"sender_name": "小乙"})
        rt.dag.add_message("child", ev.get_sender_id(), "我来", reply_to_id="parent")
        evidence = ownership(core, ev, key)
        assert "小乙" in evidence and "不能再复制的原文" not in evidence and "bob" not in evidence
        reply.sender_id = "another"
        assert not ownership(core, ev, key)
        reply.sender_id = "bob"
        rt.mark_recalled("parent")
        assert not ownership(core, ev, key)
    finally:
        await host.terminate()


@pytest.mark.parametrize("raw,visible", [
    ("[POKE:unknown]你好", "你好"), ("[SILENT]（旁白）", ""), ("[MEME:-1]说明", "说明"),
    ("[MEME:1]", ""), ('{"reply_mode":"poke","poke_target_uid":"1"}', ""),
    ('{"reply_mode":"text","text":"好呀"}', "好呀"), ("正文提及 [POKE] 作为例子", "正文提及 [POKE] 作为例子"),
    ("[MEME:" + "9" * 5000 + "]好", "好"),
])
def test_language_never_executes_control_text(raw, visible):
    assert language_text(raw) == visible


@pytest.mark.asyncio
async def test_split_control_is_removed_before_native_send(rig):
    host, rt, core, ev = rig
    try:
        result = await bind(host, ev, [{"message_id": "ok-1"}], ("[PO", "KE:123]只发正文"))
        await ev.send(result)
        await host.after_message_sent(ev)
        verify(rt, core, "只发正文")
    finally:
        await host.terminate()


def test_legacy_tools_are_isolated_for_internal_and_next_turn():
    class LegacyTools:
        def __init__(self):
            self.names = ["alpha", "world"]
        def remove_tool(self, name):
            self.names.remove(name)

    shared = LegacyTools()
    req = NS(func_tool=shared)
    runner = NS(_skill_like_raw_tool_set=shared)
    _order_request_tools(req, runner, ["world"])
    assert req.func_tool is runner._skill_like_raw_tool_set
    assert req.func_tool.names == ["alpha"] and shared.names == ["alpha", "world"]
    _order_request_tools(req, runner, [], internal=True)
    assert req.func_tool is runner._skill_like_raw_tool_set is None


def test_same_group_late_speaker_does_not_reintroduce_trigger():
    from astrbot_plugin_sovereign.core.sovereign.ledger import Ledger
    from astrbot_plugin_sovereign.core.sovereign.turn_reads import TurnReads
    ledger = Ledger()
    reads = TurnReads()
    for mid, text in (("1", "前文"), ("2", "当前句"), ("3", "后来插话")):
        ledger.add("room", message_id=mid, text=text)
    event = NS(message_id="2")
    assert reads.before_event(ledger, "room", event) == ["某人: 前文"]
    ledger.forget("room", "1")
    assert not reads.before_event(ledger, "room", event)
    ledger.forget("room", "2")
    assert not reads.before_event(ledger, "room", event)
