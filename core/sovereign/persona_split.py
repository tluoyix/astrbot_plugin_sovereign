"""统御核心 · 人设分节与默认路由。

人设注入是「四份内容直接存、直接注入」：面板里存什么，运行时就原样注进去，
本模块不做每轮组装，只负责一次性动作——

1. ``parse_sections``   把任意人设长文按常见标题标记切成若干节（保序）。
2. ``default_route``    给每一节一个**建议**区（只给「导入」用，运行时不看它）。
3. ``import_from_persona`` 把整坨人设按建议区摊成四份内容，供面板填进文本域。

解析规则与人格名称无关。中文数字标题、附录、数字标题、【方括号】、markdown
标题都能切；第一个标题之前的内容作为 ``title=""`` 的首节保留。任何人设都切得动。

本模块纯标准库、无 IO、不 import astrbot，可脱框架单测。
"""

from __future__ import annotations

import re

# 四个区。jev 默认留空——判开口的闸要什么只有用户知道，猜不如空着。
ZONES = ("logic", "language", "planner", "jev")

# 区 → 插件配置字段名（运行时 cfg 里的键；面板持久化时加 sovereign_ 前缀）。
FIELD_KEYS = {
    "logic": "persona_inject_logic",
    "language": "persona_inject_language",
    "planner": "persona_inject_planner",
    "jev": "persona_inject_jev",
}

# 单字段上限。面板 save 与导入都按它校验。
MAX_FIELD_CHARS = 20000

# 常见标题标记。第一行就命中其中一个才算标题，正文里的数字/井号不算。
_HEADING_PATTERNS = (
    re.compile(r"^[一二三四五六七八九十百零]+、"),
    re.compile(r"^附录[：:]"),
    re.compile(r"^\d+[、.\s]"),
    re.compile(r"^【[^】]+】"),
    re.compile(r"^#{1,6}\s"),
)

_LANGUAGE_KEYWORDS = ("说话", "语气", "口吻", "短句", "句尾", "客服", "口头禅", "语气词")
# planner 不按节摘——它要的是「她是谁」的压缩画像，由 LLM 概括整坨人设得来
# （见 compress_planner_persona），不是禁令/规矩清单。故没有节默认归 planner。
_PLANNER_KEYWORDS: tuple[str, ...] = ()

# planner 简单人设的字数上限（判开口小模型是细筛，要决策倾向＋喜恶，放宽）。
PLANNER_SUMMARY_LIMIT = 400

_COMPRESS_SYSTEM = (
    "把下面的人格设定提炼成一段「开口决策倾向」，给一个细筛要不要开口的小模型用。"
    "要：什么情况会主动开口/接话、什么情况沉默不接、对熟人和生人分别怎样、"
    "什么话题爱接/什么话题避开、什么点会炸毛护短必开口、讨厌什么会拒接、在意什么。"
    "不要传记背景（专业/生日/身份设定，除非直接影响开口）、不要输出格式规矩、"
    "不要禁令清单、不要语气词池、不要说话方式细节。"
    f"不超过{PLANNER_SUMMARY_LIMIT}字，直接给决策倾向本身，不要解释、不要引号。"
)


async def compress_planner_persona(call, persona_text: str, *, limit: int = PLANNER_SUMMARY_LIMIT) -> str:
    """LLM 把整坨人设概括成 ≤limit 字的简单人设（她是谁）。无兜底：失败/无模型回空。

    ``call`` 形如 ``async (system, user, max_tokens) -> str``（统御 provider 包装）。
    一次性动作（导入时调），不是每轮跑。
    """
    text = str(persona_text or "").strip()
    if not text or call is None:
        return ""
    raw = await call(_COMPRESS_SYSTEM, text, 256)
    summary = " ".join(str(raw or "").split()).strip()
    return summary[:limit]


def is_heading(line: str) -> bool:
    """这一行是不是标题。只看行首标记，行内出现数字不算。"""
    text = str(line or "").strip()
    if not text:
        return False
    return any(pattern.match(text) for pattern in _HEADING_PATTERNS)


def parse_sections(text: str) -> list[dict]:
    """把人设长文切成 ``[{"title": str, "body": str}]``，保序。

    第一个标题之前的内容作为 ``title=""`` 的首节。标题行本身留在 ``title`` 里，
    渲染时（``render_section``）会补回正文，注入内容才带得住结构。
    """
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not raw.strip():
        return []
    sections: list[dict] = []
    current: dict | None = None
    for line in raw.split("\n"):
        if is_heading(line):
            current = {"title": line.strip(), "body": []}
            sections.append(current)
            continue
        if current is None:
            current = {"title": "", "body": []}
            sections.append(current)
        current["body"].append(line)
    return [{"title": item["title"], "body": "\n".join(item["body"]).strip()} for item in sections]


def render_section(section: dict) -> str:
    """一节的完整文本：标题行 + 正文。无标题的只回正文。"""
    title = str((section or {}).get("title") or "").strip()
    body = str((section or {}).get("body") or "").strip()
    if title and body:
        return f"{title}\n{body}"
    return title or body


def default_route(title: str) -> str:
    """标题 → 建议区。顺序即优先级：语言区 > planner > 其余全归逻辑区。"""
    text = str(title or "").strip()
    if not text:
        return "logic"
    if text.startswith("附录"):
        return "language"
    if any(word in text for word in _LANGUAGE_KEYWORDS):
        return "language"
    if any(word in text for word in _PLANNER_KEYWORDS):
        return "planner"
    return "logic"


def describe_sections(text: str) -> list[dict]:
    """面板总览用：每节 ``{"title", "zone", "chars"}``，zone 是建议区。"""
    rows = []
    for section in parse_sections(text):
        body = render_section(section)
        rows.append(
            {
                "title": section["title"],
                "zone": default_route(section["title"]),
                "chars": len(body),
            }
        )
    return rows


def import_from_persona(persona_text: str) -> dict:
    """整坨人设 → 四份注入内容。同区按原节序拼接，节间空行。

    返回 ``{"logic", "language", "planner", "jev"}``；jev 恒为空，等用户手填。
    这里只产出内容，不写任何配置——填进面板文本域，用户审阅后自己点保存。
    """
    buckets: dict[str, list[str]] = {zone: [] for zone in ZONES}
    for section in parse_sections(persona_text):
        body = render_section(section)
        if not body:
            continue
        buckets[default_route(section["title"])].append(body)
    return {zone: "\n\n".join(parts) for zone, parts in buckets.items()}


def clip_field(value: str, limit: int = MAX_FIELD_CHARS) -> str:
    """按单字段上限截断。超长不抛——导入只是给面板填草稿。"""
    text = str(value or "")
    return text if len(text) <= limit else text[:limit]


# ---------------------------------------------------------------- 自测
if __name__ == "__main__":
    sample = """你是助手。

一、身份
大学生。

九、说话方式
默认短句。

十五、社交边界与好感度
别越界。

附录：语气短句池
啊、嗯、哦。
"""
    rows = parse_sections(sample)
    assert [row["title"] for row in rows] == ["", "一、身份", "九、说话方式", "十五、社交边界与好感度", "附录：语气短句池"], rows
    assert rows[0]["body"] == "你是助手。"
    assert default_route("九、说话方式") == "language"
    assert default_route("十五、社交边界与好感度") == "logic"
    assert default_route("一、身份") == "logic"
    assert default_route("") == "logic"

    imported = import_from_persona(sample)
    assert imported["language"] == "九、说话方式\n默认短句。\n\n附录：语气短句池\n啊、嗯、哦。"
    assert imported["planner"] == ""
    assert imported["logic"] == "你是助手。\n\n一、身份\n大学生。\n\n十五、社交边界与好感度\n别越界。"
    assert imported["jev"] == ""

    # 其它标记也切得动
    assert [row["title"] for row in parse_sections("1. 甲\n正文\n## 乙\n正文")] == ["1. 甲", "## 乙"]
    assert [row["title"] for row in parse_sections("【设定】\n正文")] == ["【设定】"]
    assert parse_sections("") == []
    print("persona_split: all assertions passed")
