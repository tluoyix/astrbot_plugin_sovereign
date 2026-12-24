"""The current instance supplies identity. Static examples must never decide intent."""
import json
from pathlib import Path
from types import SimpleNamespace
from astrbot_plugin_sovereign.core.sovereign.turn_evidence import world_requested
from astrbot_plugin_sovereign.core.sovereign.runtime import DEFAULT_CONFIG

def test_neutral_defaults_match_runtime():
    schema = json.loads((Path(__file__).parents[1] / "_conf_schema.json").read_text("utf-8"))
    assert DEFAULT_CONFIG["persona_id"] == schema["sovereign_persona_id"]["default"] == ""
    assert DEFAULT_CONFIG["self_name"] == schema["sovereign_self_name"]["default"] == "Bot"

def test_address_is_configured_and_literal():
    def check(text, alias):
        return world_requested(SimpleNamespace(message_str=text), alias)
    assert check("蓝猫，今天在忙什么？", "蓝猫")
    assert check("请问蓝猫那边天气怎么样？", "蓝猫")
    assert check("A+B，今天气温多少度？", "A+B")
    assert not check("AAAB，今天气温多少度？", "A+B")
    assert not check("今天气温多少度？", "A+B")
    assert not check("蓝猫，今天在忙什么？", "白鲸")
    assert not check("不要问蓝猫今天在忙什么？", "蓝猫")
    assert not check("“蓝猫，今天在忙什么？”", "蓝猫")
    assert check("你今天在忙什么？", "")

def test_default_and_pinned_persona():
    import asyncio
    from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore
    seen = []
    async def lookup(key):
        seen.append(key)
        return SimpleNamespace(system_prompt=f"prompt {key}")
    ctx = SimpleNamespace(persona_manager=SimpleNamespace(default_persona="room-default",get_persona=lookup))
    for value, expected in [("", "room-default"), ("fixed", "fixed")]:
        instance = SimpleNamespace(context=ctx, cfg={"persona_id": value}, _persona_cache=None)
        assert asyncio.run(SovereignCore._persona_text(instance)) == "prompt " + expected
    assert seen == ["room-default", "fixed"]
