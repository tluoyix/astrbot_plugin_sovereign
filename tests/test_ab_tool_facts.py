"""Only evidence returned by a real tool can support the facts field."""

import time
import pytest
from .test_sovereign_budget import core, sdk, _enter, BRIEF  # noqa: F401 -- pytest fixtures
from .test_tool_media5 import PNG
from astrbot_plugin_sovereign.core.sovereign.tool_media import usable_result


@pytest.mark.parametrize(
    "data,expected",
    [
        (None, False),
        ("", False),
        ("  ", False),
        ("[]", False),
        ("{}", False),
        ("null", False),
        ("没有可交付的素材或文本结果。", False),
        ("0", True),
        ("库存 0", True),
        ('{"qty":0}', True),
    ],
)
def test_empty_data(data, expected):
    assert usable_result(data) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["empty", "spaces", "diagnostic", "media_only", "inventory", "no_claim"])
async def test_tools_need_data_before_a_fact(core, sdk, case):  # noqa: F811 -- pytest fixtures
    ev = sdk.event()
    core.cfg.update(tool_followups=2, veto_enabled=False)
    await _enter(core, ev)
    if case == "media_only":
        from astrbot.core.message.components import Image

        async def picture(event):
            return event.chain_result([Image.fromBytes(PNG)])

        sdk.tool.side_effect = picture
    else:
        sdk.tool.return_value = {
            "inventory": "查得库存是八件",
            "spaces": "  ",
            "diagnostic": "没有可交付的素材或文本结果。",
        }.get(case)
    brief = BRIEF if case == "no_claim" else BRIEF.replace("工具事实：无", "工具事实：查得库存是八件")
    sdk.script = ["tool", brief]
    await core.prepare_for_turn(ev, ev.unified_msg_origin, time.time())
    req = core.take_exit_request(ev)
    assert sdk.tool.await_count == 1
    assert req is not None and req.func_tool is None
    assert ("库存是八件" in req.prompt) == (case == "inventory")
    if case == "inventory":
        assert "工具事实：[E1] 查得库存是八件" in req.prompt
    elif case == "no_claim":
        assert BRIEF in req.prompt
    else:
        assert "工具事实：未知" in req.prompt and "资料不足" in req.prompt
        assert "八件" not in req.prompt and "先听听双方的想法" not in req.prompt
