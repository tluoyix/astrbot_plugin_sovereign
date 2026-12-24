"""逻辑区 / 语言区组装。

走甲之后统御只交请求，台词由宿主那次 LLM 调用产。这里钉三件事：
两区各就各位、约束卡永远在逻辑区最末、**表达层看不见内部数值**。

第三条按设计权威 2026-12-01 的答复验：不追求模块边界级保证，
改成对 prompt 内容断言（群聊原文里的数字属于外部内容，豁免）。
"""

from __future__ import annotations

import pytest

from astrbot_plugin_sovereign.core.sovereign import hint_schema, zones


@pytest.fixture
def card():
    return hint_schema.Hint.from_payload(
        {
            "timing": "direct",
            "target": "小夏",
            "stance": "接住这句，别科普",
            "entry": "从火锅本身接",
            "forbidden": ["别提上周那次"],
        }
    ).render()


def test_zones_land_in_the_right_fields(card):
    z = zones.assemble(
        persona="你是助手。",
        hint_block=card,
        tool_names=["get_weather"],
        style_card="说话短，不用 markdown。",
        state_lines=["有点兴致，接得上话"],
        recent_lines=["小夏: 阿伟，吃火锅去吗？"],
        trigger="阿伟，吃火锅去吗？",
    )
    assert z.system_prompt.startswith(zones.LOGIC_HEADER)
    assert z.prompt.startswith(zones.LANGUAGE_HEADER)
    assert "你是助手。" in z.system_prompt
    assert "get_weather" in z.system_prompt
    assert "说话短" in z.prompt
    assert "这条需要你接：阿伟，吃火锅去吗？" in z.prompt


def test_hint_card_is_last_in_logic_zone(card):
    z = zones.assemble(persona="你是助手。", hint_block=card, tool_names=["t"])
    assert z.system_prompt.rstrip().endswith(card)


def test_persona_and_card_do_not_leak_into_language_zone(card):
    z = zones.assemble(persona="你是助手。", hint_block=card, style_card="说话短。")
    assert "你是助手。" not in z.prompt
    assert card not in z.prompt


def test_language_zone_has_no_internal_numbers(card):
    z = zones.assemble(
        persona="你是助手。",
        hint_block=card,
        style_card="说话短。",
        state_lines=["有点兴致，接得上话", "今天的底色：平静"],
        recent_lines=["小夏: 在聊什么"],
        trigger="那你怎么看",
    )
    assert z.leaks() == ()


def test_external_numbers_are_exempt():
    z = zones.assemble(
        style_card="说话短。",
        state_lines=["兴致一般"],
        recent_lines=["小夏: 这件 3.5 折，占 20% 便宜"],
        trigger="3.5 折要不要冲",
    )
    assert z.leaks() == ()
    assert "3.5" in z.prompt


@pytest.mark.parametrize(
    "line",
    ["energy=0.85", "概率 0.72", "cooldown=25", "能量：42", "置信 0.91", "12%"],
)
def test_numeric_state_lines_are_detected(line):
    z = zones.assemble(style_card="说话短。", state_lines=[line])
    assert z.leaks(), line


def test_real_state_machine_labels_are_clean():
    """上游 state_machine 的标签本来就该是干净的，这里把它钉住。"""
    from astrbot_plugin_sovereign.core.sovereign import state_machine

    state = state_machine.SovereignState()
    lines = state.hint_lines(1_800_000_000.0)
    assert lines
    assert zones.numeric_leaks("\n".join(lines)) == ()


def test_no_tools_forbids_claiming_unverified():
    z = zones.assemble(persona="你是助手。")
    assert "没有可用工具" in z.system_prompt
    assert "没查过的事不许说成查过" in z.system_prompt


def test_tool_list_capped():
    z = zones.assemble(tool_names=[f"t{i}" for i in range(60)])
    assert "t23" in z.system_prompt
    assert "t24" not in z.system_prompt


def test_recent_lines_capped_and_clipped():
    many = [f"某人: {'啊' * 300}" for _ in range(30)]
    z = zones.assemble(recent_lines=many, trigger="x")
    assert z.prompt.count("- 某人:") == zones.MAX_RECENT_LINES
    for line in z.prompt.splitlines():
        if line.startswith("- 某人:"):
            assert len(line) <= zones.MAX_LINE_CHARS + 2


def test_language_zone_takes_no_member_counts(card):
    z = zones.assemble(hint_block=card, style_card="说话短。", state_lines=["兴致一般"])
    assert "在场的人" not in z.prompt
    assert "句，" not in z.prompt


def test_empty_input_still_produces_two_zones():
    z = zones.assemble()
    assert z.system_prompt.startswith(zones.LOGIC_HEADER)
    assert z.prompt.startswith(zones.LANGUAGE_HEADER)
    assert z.leaks() == ()


def test_build_request_maps_zones_to_host_fields(card):
    z = zones.assemble(persona="你是助手。", hint_block=card, style_card="说话短。")
    req = zones.build_request(zones=z, session_id="group_42")
    assert req.system_prompt == z.system_prompt
    assert req.prompt == z.prompt
    assert req.session_id == "group_42"
    assert req.func_tool is None


# ---------------------------------------------------------------- S4 工具归一
def test_unknown_tool_face_does_not_claim_no_tools():
    """装配时看不到宿主终值，不许谎称「本轮没有可用工具」。"""
    z = zones.assemble(persona="你是助手。", tool_names=None)
    assert zones.TOOL_UNKNOWN_LINE in z.system_prompt
    assert zones.NO_TOOL_LINE not in z.system_prompt


def test_fill_tools_writes_real_list_and_keeps_card_last(card):
    z = zones.assemble(persona="你是助手。", hint_block=card, tool_names=None)
    filled = zones.fill_tools(z.system_prompt, ["search_meme", "send_meme"])
    assert "本轮可用工具：search_meme、send_meme" in filled
    assert zones.TOOL_UNKNOWN_LINE not in filled
    assert filled.rstrip().endswith(card), "补工具面不许把约束卡挤走"


def test_fill_tools_empty_list_forbids_claiming_unverified(card):
    z = zones.assemble(hint_block=card, tool_names=None)
    filled = zones.fill_tools(z.system_prompt, [])
    assert zones.NO_TOOL_LINE in filled
    assert filled.rstrip().endswith(card)


def test_fill_tools_is_idempotent():
    z = zones.assemble(tool_names=None)
    once = zones.fill_tools(z.system_prompt, ["a"])
    assert zones.fill_tools(once, ["a", "b"]) == once


def test_fill_tools_leaves_an_explicit_list_alone():
    z = zones.assemble(tool_names=["a"])
    assert zones.fill_tools(z.system_prompt, ["b"]) == z.system_prompt


def test_fill_tools_caps_the_list():
    z = zones.assemble(tool_names=None)
    filled = zones.fill_tools(z.system_prompt, [f"t{i}" for i in range(60)])
    assert "t23" in filled
    assert "t24" not in filled