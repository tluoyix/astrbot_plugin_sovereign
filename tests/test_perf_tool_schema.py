"""Warm schema reuse cannot carry authorization, live arguments or media across turns."""
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_sovereign.core.sovereign import tool_media as tm
from .test_sovereign_budget import core as core, sdk as sdk


@pytest.mark.asyncio
async def test_identical_metadata_rebinds_every_turn(sdk):
    from astrbot.core.agent.tool import FunctionTool
    tm._validated_template.cache_clear()
    params = {"type": "object", "properties": {"arg": {"type": "string"}}}
    a, b = tm.ToolTurn(), tm.ToolTurn()
    a.execute, b.execute = AsyncMock(return_value="a"), AsyncMock(return_value="b")
    first, second = [FunctionTool(name="sample", description="v1", parameters=params,
                                  handler=AsyncMock(), handler_module_path=scope)
                     for scope in ("one", "two")]
    left = a.wrap(first)
    left.parameters["properties"]["arg"]["type"] = "integer"
    right = b.wrap(second)
    assert tm._validated_template.cache_info().hits == 1
    assert right.handler_module_path == "two"
    assert right.parameters == first.parameters == params
    assert await right.call(None, arg="ok") == "b"
    b.execute.assert_awaited_once_with(second, None, {"arg": "ok"})
    a.execute.assert_not_called()
    second.parameters["properties"]["arg"]["type"] = "number"
    second.description, second.execution_timeout = "v2", 7
    revised = b.wrap(second)
    assert revised.parameters["properties"]["arg"]["type"] == "number"
    assert revised.description == "v2" and revised.execution_timeout == 7
    assert right.parameters["properties"]["arg"]["type"] == "string"
    assert tm._validated_template.cache_info().misses == 2
    second.parameters["type"] = "not-a-type"
    import jsonschema
    with pytest.raises(jsonschema.ValidationError):
        b.wrap(second)


def test_schema_cache_is_finite_and_bypasses_large_entries(sdk):
    from astrbot.core.agent.tool import FunctionTool
    wrap = tm.ToolTurn().wrap
    tm._validated_template.cache_clear()
    item = FunctionTool(name="test", description="x" * 33000, parameters={})
    assert wrap(item).description == item.description
    assert tm._validated_template.cache_info().currsize == 0
    for i in range(66):
        item.description = str(i)
        wrap(item)
    assert tm._validated_template.cache_info().currsize == 64


@pytest.mark.asyncio
async def test_revoked_permission_after_template_hit(core, sdk):
    from .test_tool_media5 import prepare
    seen = []

    async def action(event, **kwargs):
        seen.append(event)
        return "ok"

    manager = core.context.provider_manager.llm_tools
    tm._validated_template.cache_clear()
    await prepare(core, sdk, "", action)
    assert len(seen) == 1
    checks = manager._check_tool_permission.await_count
    view = sdk.event
    sdk.event = lambda: view(mid="id2", session="101")
    await prepare(core, sdk, "", action, deny=True)
    assert len(seen) == 1 and manager._check_tool_permission.await_count > checks
    assert tm._validated_template.cache_info().hits > 0
