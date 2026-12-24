"""人设注入：分节解析、默认路由、四份内容的存取与 runtime 接线。

运行时**直接注入不解析**，所以这里钉的是三件事：
解析器对任何人设都切得动、默认路由只给「导入」用、四份内容各自落到正确的位置。
空字段必须退回现状——这是不破现状的底线。
"""

from __future__ import annotations

import sys
import types
from types import SimpleNamespace

import pytest

from astrbot_plugin_sovereign.core import persona_inject_api, web_api
from astrbot_plugin_sovereign.core.sovereign import persona_split, planner, zones

PERSONA = """你是助手，说话短。

一、身份
大学生。

三、性格结构
冒失、中二、自大。

九、说话方式
默认短句，一句说完不接第二句。

十一、拒绝客服腔与烂梗
不写「有什么可以帮您」。

十二、她绝不做的事
不假装查过。

十五、社交边界与好感度
别越界。

十六、判断与工具
不确定就说不确定。

十七、绝对禁止
不许编造。

附录：语气短句池
啊、嗯、哦。
"""


# ---------------------------------------------------------------- 解析器
def test_parse_sections_supports_every_heading_marker():
    text = (
        "开头一句。\n\n"
        "一、中文数字\n正文一\n\n"
        "附录：附录标题\n正文二\n\n"
        "1. 数字标题\n正文三\n\n"
        "【方括号】\n正文四\n\n"
        "## markdown\n正文五\n"
    )
    rows = persona_split.parse_sections(text)
    assert [row["title"] for row in rows] == [
        "", "一、中文数字", "附录：附录标题", "1. 数字标题", "【方括号】", "## markdown",
    ]
    assert rows[0]["body"] == "开头一句。"
    assert rows[2]["body"] == "正文二"
    # 保序
    assert rows[1]["title"] == "一、中文数字" and rows[-1]["title"] == "## markdown"


def test_parse_sections_keeps_body_lines_and_ignores_empty_text():
    assert persona_split.parse_sections("") == []
    assert persona_split.parse_sections("   \n  ") == []
    rows = persona_split.parse_sections("一、标题\n第一行\n\n第二行")
    assert rows[0]["body"] == "第一行\n\n第二行"
    assert persona_split.render_section(rows[0]) == "一、标题\n第一行\n\n第二行"


def test_parse_sections_is_not_hardcoded_to_one_persona():
    rows = persona_split.parse_sections("# Role\nYou are a cat.\n\n# Tone\nShort.")
    assert [row["title"] for row in rows] == ["# Role", "# Tone"]
    assert rows[0]["body"] == "You are a cat."


# ---------------------------------------------------------------- 默认路由
@pytest.mark.parametrize(
    "title,zone",
    [
        ("九、说话方式", "language"),
        ("十一、拒绝客服腔与烂梗", "language"),
        ("附录：语气短句池", "language"),
        ("语气词清单", "language"),
        ("十五、社交边界与好感度", "logic"),
        ("十六、判断与工具", "logic"),
        ("十二、她绝不做的事", "logic"),
        ("三、性格结构", "logic"),
        ("一、身份", "logic"),
        ("十七、绝对禁止", "logic"),
        ("", "logic"),
    ],
)
def test_default_route(title, zone):
    assert persona_split.default_route(title) == zone


def test_import_from_persona_routes_sections_by_zone():
    imported = persona_split.import_from_persona(PERSONA)
    assert imported["jev"] == ""
    # planner 不按节摘——它由 LLM 压缩整坨人设得来（见 compress_planner_persona），纯导入留空。
    assert imported["planner"] == ""
    assert imported["language"].startswith("九、说话方式")
    assert "十一、拒绝客服腔与烂梗" in imported["language"]
    assert imported["language"].endswith("啊、嗯、哦。")
    assert "九、说话方式" not in imported["logic"]
    # 身份/性格/社交/禁令都归逻辑区（细人设），不再摘给 planner
    for title in ("一、身份", "三、性格结构", "十五、社交边界与好感度", "十六、判断与工具", "十二、她绝不做的事", "十七、绝对禁止"):
        assert title in imported["logic"]
    assert "\n\n" in imported["language"]


def test_describe_sections_labels_every_section():
    rows = persona_split.describe_sections(PERSONA)
    assert rows[0]["title"] == ""
    assert {row["zone"] for row in rows} == {"logic", "language"}
    assert all(row["chars"] > 0 for row in rows)


# ---------------------------------------------------------------- 语言区 / planner 槽位
def test_language_zone_renders_persona_before_style_card():
    z = zones.assemble(language_persona="说话短句。", style_card="风格卡。")
    assert z.prompt.startswith(zones.LANGUAGE_HEADER)
    assert z.prompt.index("说话短句。") < z.prompt.index("风格卡。")
    assert "说话短句。" in z.prompt


def test_language_zone_skips_empty_persona():
    assert zones.assemble().prompt == zones.assemble(language_persona="").prompt
    assert zones.assemble(persona="你是助手。").prompt == zones.assemble().prompt


def test_language_persona_numbers_are_not_internal_leaks():
    z = zones.assemble(language_persona="一句平均 8 字，75% 的句子 12 字。", style_card="说话短。")
    assert "8 字" in z.prompt
    assert z.leaks() == ()


def test_planner_persona_block_is_own_section_and_clipped():
    prompt = planner.build_user_prompt(
        state_lines=[],
        recent_lines=["阿岚: 在聊什么"],
        trigger="那你怎么看",
        persona_block="社交边界：别越界。" + "啊" * 400,
    )
    assert planner.PERSONA_HEADER in prompt
    assert prompt.index("最近的群聊：") < prompt.index(planner.PERSONA_HEADER) < prompt.index("只输出 JSON。")
    block = prompt.split(planner.PERSONA_HEADER)[1].split("\n\n")[0].strip()
    assert 0 < len(block) <= planner.MAX_PERSONA_CHARS
    assert planner.PERSONA_HEADER not in planner.build_user_prompt(
        state_lines=[], recent_lines=[], trigger="x"
    )


@pytest.mark.asyncio
async def test_plan_passes_persona_block_to_the_call():
    seen = {}

    async def call(system, user, max_tokens):
        seen["user"] = user
        return '{"timing":"light","stance":"接一句","entry":"从这句接"}'

    hint = await planner.plan(call, recent_lines=["阿岚: 好累"], persona_block="别越界。")
    assert hint.timing == "light"
    assert planner.PERSONA_HEADER in seen["user"]
    assert "别越界。" in seen["user"]


# ---------------------------------------------------------------- runtime 接线
class _FakePersonaManager:
    default_persona = "助手"

    def __init__(self, text: str):
        self._text = text

    async def get_persona(self, persona_id):
        return SimpleNamespace(system_prompt=self._text)


def _core(config: dict):
    """一个只装了人设读取的 SovereignCore（不碰账本、不碰发送链）。"""
    from astrbot_plugin_sovereign.core.sovereign import runtime as rt

    core = rt.SovereignCore.__new__(rt.SovereignCore)
    core.cfg = dict(rt.DEFAULT_CONFIG)
    core.cfg.update(config)
    core._persona_cache = None
    core.context = SimpleNamespace(persona_manager=_FakePersonaManager(PERSONA))
    return core


@pytest.mark.asyncio
async def test_logic_persona_falls_back_to_whole_persona_when_empty():
    core = _core({})
    assert await core._logic_persona_text() == PERSONA
    assert await core._persona_text() == PERSONA


@pytest.mark.asyncio
async def test_logic_persona_prefers_injected_text():
    core = _core({"persona_inject_logic": "只留逻辑人设。"})
    assert await core._logic_persona_text() == "只留逻辑人设。"
    # 表达层、jev、快照要的还是整坨人设
    assert await core._persona_text() == PERSONA


@pytest.mark.asyncio
async def test_jev_persona_uses_injected_text_when_present():
    core = _core({"persona_inject_jev": "jev 专用人设。"})
    assert (core._inject("persona_inject_jev") or await core._persona_text()) == "jev 专用人设。"
    empty = _core({})
    assert (empty._inject("persona_inject_jev") or await empty._persona_text()) == PERSONA


def test_runtime_defaults_expose_the_four_fields():
    from astrbot_plugin_sovereign.core.sovereign import runtime as rt

    for key in persona_split.FIELD_KEYS.values():
        assert key in rt.DEFAULT_CONFIG
        assert rt.DEFAULT_CONFIG[key] == ""


# ---------------------------------------------------------------- 面板 API
def _install_dashboard_auth(monkeypatch, handler):
    dash = sys.modules.get("astrbot.dashboard") or types.ModuleType("astrbot.dashboard")
    dash_api = sys.modules.get("astrbot.dashboard.api") or types.ModuleType("astrbot.dashboard.api")
    dash_auth = types.ModuleType("astrbot.dashboard.api.auth")
    dash_auth.require_dashboard_user = handler
    monkeypatch.setitem(sys.modules, "astrbot.dashboard", dash)
    monkeypatch.setitem(sys.modules, "astrbot.dashboard.api", dash_api)
    monkeypatch.setitem(sys.modules, "astrbot.dashboard.api.auth", dash_auth)


def _request(*, username="admin", method="GET", headers=None):
    if headers is None:
        headers = {"Host": "dashboard.local"}
        if method != "GET":
            headers = {**headers, "Origin": "https://dashboard.local", "Sec-Fetch-Site": "same-origin"}
    raw = SimpleNamespace(method=method, headers=headers, cookies={})
    return SimpleNamespace(
        method=method,
        username=username,
        headers=headers,
        cookies={},
        query={},
        args={},
        _request=raw,
    )


class _PluginDouble:
    def __init__(self, persona_text: str = PERSONA):
        self.context = SimpleNamespace(
            register_web_api=lambda *row: None,
            registered_web_apis=[],
            get_config=lambda: {"dashboard": {"username": "admin"}},
            persona_manager=_FakePersonaManager(persona_text),
        )
        self.config = {}
        self.saved = []
        self._shutting_down = False

    async def save_config_values(self, updates):
        unknown = sorted(set(updates) - {"sovereign_" + k for k in persona_split.FIELD_KEYS.values()})
        if unknown:
            raise ValueError("unknown fields: " + ", ".join(unknown))
        self.saved.append(dict(updates))
        self.config.update(updates)


def _api(plugin):
    return persona_inject_api.PersonaInjectWebAPI(plugin)


@pytest.mark.asyncio
async def test_overview_returns_fields_and_section_zones(monkeypatch, offline_web_responses):
    plugin = _PluginDouble()
    plugin.config["sovereign_persona_inject_logic"] = "已存的逻辑区人设。"

    async def auth(_raw):
        return "admin"

    _install_dashboard_auth(monkeypatch, auth)
    monkeypatch.setattr(web_api, "request", _request())
    result = await _api(plugin).overview()
    assert result["status_code"] == 200
    data = result["data"]
    assert data["fields"]["persona_inject_logic"] == "已存的逻辑区人设。"
    assert data["fields"]["persona_inject_jev"] == ""
    assert data["persona"]["persona_id"] == "助手"
    assert data["persona"]["chars"] == len(PERSONA)
    titles = {row["title"]: row["zone"] for row in data["persona"]["sections"]}
    assert titles["九、说话方式"] == "language"
    assert titles["十五、社交边界与好感度"] == "logic"
    assert titles["一、身份"] == "logic"


@pytest.mark.asyncio
async def test_save_writes_four_fields_and_hot_applies(monkeypatch, offline_web_responses):
    plugin = _PluginDouble()
    plugin.sovereign = SimpleNamespace(cfg={})

    async def auth(_raw):
        return "admin"

    _install_dashboard_auth(monkeypatch, auth)
    monkeypatch.setattr(web_api, "request", _request(method="POST"))
    body = {key: f"{key} 内容" for key in persona_split.FIELD_KEYS.values()}
    monkeypatch.setattr(persona_inject_api, "_json_body", _async_body(body))
    result = await _api(plugin).save()
    assert result["status_code"] == 200
    assert plugin.config["sovereign_persona_inject_logic"] == "persona_inject_logic 内容"
    assert plugin.sovereign.cfg["persona_inject_jev"] == "persona_inject_jev 内容"


@pytest.mark.asyncio
async def test_save_rejects_non_string_and_oversize(monkeypatch, offline_web_responses):
    plugin = _PluginDouble()

    async def auth(_raw):
        return "admin"

    _install_dashboard_auth(monkeypatch, auth)
    monkeypatch.setattr(web_api, "request", _request(method="POST"))
    api = _api(plugin)

    monkeypatch.setattr(persona_inject_api, "_json_body", _async_body({"persona_inject_logic": 5}))
    assert (await api.save())["status_code"] == 400

    monkeypatch.setattr(
        persona_inject_api, "_json_body", _async_body({"persona_inject_logic": "啊" * 20001})
    )
    assert (await api.save())["status_code"] == 400
    assert plugin.saved == []


@pytest.mark.asyncio
async def test_import_returns_fields_without_writing_config(monkeypatch, offline_web_responses):
    plugin = _PluginDouble()

    async def auth(_raw):
        return "admin"

    _install_dashboard_auth(monkeypatch, auth)
    monkeypatch.setattr(web_api, "request", _request(method="POST"))
    monkeypatch.setattr(persona_inject_api, "_json_body", _async_body({}))
    result = await _api(plugin).import_persona()
    assert result["status_code"] == 200
    fields = result["data"]["fields"]
    assert fields["persona_inject_logic"].startswith("你是助手，说话短。")
    assert "九、说话方式" in fields["persona_inject_language"]
    assert "十五、社交边界与好感度" in fields["persona_inject_logic"]
    # _PluginDouble 无 sovereign → 无 LLM → planner 留空（无兜底）＋提示
    assert fields["persona_inject_planner"] == ""
    assert result["data"]["note"]
    assert fields["persona_inject_jev"] == ""
    assert plugin.saved == [] and plugin.config == {}


@pytest.mark.asyncio
async def test_compress_planner_persona_summarizes_and_clips():
    seen = {}

    async def call(system, user, max_tokens):
        seen["system"] = system
        seen["user"] = user
        return "  傲娇中二的理科女大学生，自称本王，嘴硬心软，对熟人黏人爱恶作剧。  "

    out = await persona_split.compress_planner_persona(call, PERSONA)
    assert out == "傲娇中二的理科女大学生，自称本王，嘴硬心软，对熟人黏人爱恶作剧。"
    assert "禁令" in seen["system"] and "开口" in seen["system"]
    assert "沉默" in seen["system"] and "讨厌" in seen["system"]
    assert seen["user"] == PERSONA.strip()
    # 超长概括硬截到上限
    async def long_call(system, user, max_tokens):
        return "啊" * 500
    assert len(await persona_split.compress_planner_persona(long_call, PERSONA)) == persona_split.PLANNER_SUMMARY_LIMIT
    # 无兜底：空人设/无 call 回空
    assert await persona_split.compress_planner_persona(call, "") == ""
    assert await persona_split.compress_planner_persona(None, PERSONA) == ""


@pytest.mark.asyncio
async def test_import_uses_llm_compression_for_planner(monkeypatch, offline_web_responses):
    plugin = _PluginDouble()

    async def call(system, user, max_tokens):
        return "助手：傲娇理科女大学生，嘴硬心软，对熟人黏人。"

    plugin.sovereign = SimpleNamespace(cfg={}, _make_planner_call=lambda umo, purpose="planner": call)

    async def auth(_raw):
        return "admin"

    _install_dashboard_auth(monkeypatch, auth)
    monkeypatch.setattr(web_api, "request", _request(method="POST"))
    monkeypatch.setattr(persona_inject_api, "_json_body", _async_body({}))
    result = await _api(plugin).import_persona()
    assert result["status_code"] == 200
    fields = result["data"]["fields"]
    assert fields["persona_inject_planner"] == "助手：傲娇理科女大学生，嘴硬心软，对熟人黏人。"
    assert result["data"]["note"] == ""
    assert "九、说话方式" in fields["persona_inject_language"]


@pytest.mark.asyncio
async def test_import_planner_compression_failure_leaves_empty(monkeypatch, offline_web_responses):
    plugin = _PluginDouble()

    async def boom(system, user, max_tokens):
        raise RuntimeError("no_chat_provider")

    plugin.sovereign = SimpleNamespace(cfg={}, _make_planner_call=lambda umo, purpose="planner": boom)

    async def auth(_raw):
        return "admin"

    _install_dashboard_auth(monkeypatch, auth)
    monkeypatch.setattr(web_api, "request", _request(method="POST"))
    monkeypatch.setattr(persona_inject_api, "_json_body", _async_body({}))
    result = await _api(plugin).import_persona()
    assert result["status_code"] == 200
    assert result["data"]["fields"]["persona_inject_planner"] == ""
    assert "压缩失败" in result["data"]["note"]
    # 逻辑/语言区不受影响
    assert result["data"]["fields"]["persona_inject_logic"]


def test_planner_relation_line_projects_affection():
    from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore

    class _Learning:
        def get_affection_for_decision(self, *, scope, persona, member):
            return {"affection_level": 72, "user_id": member}

    class _Event:
        def get_sender_id(self):
            return "u1"

        def get_sender_name(self):
            return "鱼鱼"

    obj = SimpleNamespace(
        internal_learning=_Learning(),
        learning_persona=lambda: SimpleNamespace(persona_id="助手", prompt="p"),
    )
    line = SovereignCore._planner_relation_line(obj, _Event(), "助手:GroupMessage:1")
    assert "鱼鱼" in line and "72/100" in line and "熟稔" in line


def test_planner_relation_line_empty_when_unavailable():
    from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore

    class _Learning:
        def get_affection_for_decision(self, **k):
            return None

    class _Event:
        def get_sender_id(self):
            return "u1"

        def get_sender_name(self):
            return "鱼鱼"

    obj = SimpleNamespace(
        internal_learning=_Learning(),
        learning_persona=lambda: SimpleNamespace(persona_id="助手", prompt="p"),
    )
    assert SovereignCore._planner_relation_line(obj, _Event(), "s") == ""
    assert SovereignCore._planner_relation_line(SimpleNamespace(internal_learning=None), _Event(), "s") == ""
    assert SovereignCore._planner_relation_line(obj, None, "s") == ""


def test_record_llm_usage_tags_purpose(monkeypatch):
    from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore
    from astrbot_plugin_sovereign import series_panels

    captured = {}

    def fake_record(context, **kw):
        captured.update(kw)
        return True

    monkeypatch.setattr(series_panels, "record_series_llm_usage", fake_record)
    obj = SimpleNamespace(context=object())
    resp = SimpleNamespace(usage=SimpleNamespace(input_other=10, input_cached=5, output=3))
    prov = SimpleNamespace(meta=lambda: SimpleNamespace(id="p1", model="m1"))
    SovereignCore._record_llm_usage(obj, "planner", resp, prov=prov, umo="s")
    assert captured["purpose"] == "planner"
    assert captured["plugin_id"] == "astrbot_plugin_sovereign"
    assert captured["provider_id"] == "p1"
    assert captured["model"] == "m1"
    assert captured["response"] is resp
    captured.clear()
    SovereignCore._record_llm_usage(obj, "jev", resp, provider_id="qx", umo="s")
    assert captured["purpose"] == "jev" and captured["provider_id"] == "qx"


def test_snapshot_only_keeps_lengths_and_digests(tmp_path, monkeypatch):
    import json
    from astrbot_plugin_sovereign.core.sovereign import runtime as rt

    monkeypatch.setattr(rt, "PLUGIN_DIR", tmp_path / "code")
    data_dir = tmp_path / "plugin_data" / "sovereign"
    data_dir.mkdir(parents=True)
    persona = "你是助手。\n\n一、身份\n大学生。"
    system_prompt = "【逻辑区】\n\n" + persona.strip() + "\n\n动态注入内容"
    zones = SimpleNamespace(system_prompt=system_prompt, prompt="语言区全文")
    obj = SimpleNamespace(
        _runtime_dir=data_dir,
        cfg={"prompt_snapshot": True, "prompt_snapshot_keep": 5},
        _trace=lambda e: "t1",
    )
    rt.SovereignCore._save_prompt_snapshot(obj, None, "umo", zones, persona)
    assert not (rt.PLUGIN_DIR / "prompt_snapshots").exists()
    snap = json.loads((data_dir / "prompt_snapshots" / "t1.json").read_text(encoding="utf-8"))
    raw = json.dumps(snap, ensure_ascii=False)
    assert all(fragment not in raw for fragment in ("一、身份", "动态注入内容", "语言区全文"))
    assert snap["persona_chars"] == len(persona.strip())
    assert snap["logic"]["chars"] == len(system_prompt)
    assert len(snap["prepared"]["prompt"]["sha256"]) == 64


@pytest.mark.asyncio
@pytest.mark.parametrize("handler", ["overview", "save", "import_persona"])
@pytest.mark.parametrize("attack", ["api_key", "wrong_user", "no_raw"])
async def test_endpoints_reject_unauthorized(monkeypatch, offline_web_responses, handler, attack):
    plugin = _PluginDouble()

    async def auth(_raw):
        return "api_key:token-1" if attack == "api_key" else "admin"

    _install_dashboard_auth(monkeypatch, auth)
    username = "api_key:token-1" if attack == "api_key" else ("guest" if attack == "wrong_user" else "admin")
    req = _request(username=username, method="POST")
    if attack == "no_raw":
        req._request = None
    monkeypatch.setattr(web_api, "request", req)
    result = await getattr(_api(plugin), handler)()
    assert result["status_code"] == 403
    assert plugin.saved == []


def _async_body(payload):
    async def loader():
        return dict(payload)

    return loader
