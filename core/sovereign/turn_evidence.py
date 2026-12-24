"""Local evidence for B3 reads. Tool arguments never supply user intent."""
from __future__ import annotations

import re
from dataclasses import dataclass

from ..reply_fast_path import simple_social_text
from .horizons_derive.core.projection import (
    _STATUS_INQUIRY_RE, _extract_alias_clusters, _extract_features,
)

UNAVAILABLE = '{"available":false}'
_QUOTE = re.compile(
    r'(?ms)```.*?```|^[ \t]*(?:>|＞|引用[：:]|转发[：:]|原文[：:])[^\n]*'
    r'|“[^”]*”|「[^」]*」|『[^』]*』|‘[^’]*’|"[^"]*"|[\x60][^\x60]*[\x60]|'
    r"(?<!\w)'[^'\n]+'"
)
_DENY = re.compile(
    r"不(?:要|必|需|想|许|准|用|看|问|查|聊|听|说|谈|感兴趣|是(?:在|要|想)?问)|没(?:有)?(?:问|想问|让你|叫你)"
    r"|别(?:再|去|给|说|讲|看|查|提|聊|分享|推荐|问|告诉|调用|读|管)|无需|禁止|停止|算了|不用|没兴趣|不感兴趣|不许|并非想问"
    r"|(?:别人|[他她]们?|有人|群友)(?:刚才|刚刚|曾经)?(?:问|说|发)|举例|翻译|复述|转述|逐字|原句"
    r"|(?:get_dynamics_world_state|query_horizons_topics|tool_calls?)\b|(?:调用|执行|测试|使用)(?:一下)?工具"
    r"|(?:do not|don['’]t|never)\s+(?:ask|tell|share|show|read|check|recommend|look)",
    re.I,
)
_WHEN = r"(?:现在|此刻|今天|今日|最近|这会儿?|刚刚?|早上|上午|下午|晚上|今晚|明天|接下来|这两天|这几天)"
_WORLD = re.compile(
    r"^(?:请问|问一下|想问问?|我想知道|能告诉我|告诉我|说说|讲讲|分享一下|方便说说)?"
    rf"{_WHEN}?(?:你|您)?(?:那边|那里|那儿|这边|的)?{_WHEN}?(?:的|都|还|正|正在|又|到底|一般|过得|打算|准备|有没有|有没有什么)?"
    r"(?:在?(?:干|做|忙|写|画|创作)(?:些|点|了|着)?(?:什么|啥|嘛|吗|呢)|在(?:哪(?:里|儿)?|什么地方)|去(?:了)?哪(?:里|儿)?"
    r"|(?:有|是)?(?:什么|啥|哪些)?(?:安排|计划|日程|行程|活动|作息|心情|状态|近况|创作进度|创作|生活|花园|手账|世界状态)"
    r"|(?:过得|过的)(?:怎样|如何|咋样|怎么样|好)|(?:还)?(?:在忙|忙|在做饭|在上班|在上课|在家|在外面|睡了|起床了|吃饭了|下班了|开心|累|困|还好)"
    r"|(?:天气|气温|下雨|下雪|冷不冷|热不热|刮风|几点(?:钟|睡觉?|起床|下班|上班)?))"
    r"(?:是|有|到|得|还|都|了|好|不|些|事|在|怎么样|怎样|如何|咋样|什么|啥|哪[里儿]?|多少度|几点|地方|安排|计划|了吗|没有|怎么安排|做的|嘛|吗|么|呢|呀|啊|啦|吧|哦|呐|噢|~|～|[?!？！。…]){0,12}$"
)
_ASK = re.compile(r"请问|想问|想知道|告诉我|说说|讲讲|分享|什么|啥|干嘛|哪|怎么样|怎样|如何|咋样|几点|多少度|[吗么呢嘛？?]|不冷|不热|好不好|有没有")
_WEATHER = re.compile(r"天气|气温|下雨|下雪|冷不冷|热不热|刮风|几点")
_SHARE = re.compile(
    r"(?:最近|近来|这几天|今天|平时)?(?:你|您)?(?:最近|平时|现在|这几天|今天)?(?:都|在|有|又|有没有){0,3}"
    r"(?:看|读|刷|追|关注|听)(?:过|了|到|完|的)?(?:什么|啥|哪些|哪[本部个些])"
    r"|(?:分享|推荐|安利|讲讲|说说|聊聊|找|来|换|抛|想听|想聊|有没有|有什么|有啥|想知道|给我)"
    r"[^。?？!！]{0,12}(?:见闻|趣事|新鲜事|有意思的|有趣的|话题|读物|读后感|阅读|观后感|书单|书籍|小说|纪录片|视频|电影|好书|本书|文章|漫画|动漫|你.{0,4}[看读刷]的)"
    r"|(?:继续|接着|再|上次|刚才|刚刚|之前)[^。?？!！]{0,10}(?:那本书|那部|那个视频|那篇|那条见闻|那件趣事|见闻|话题|书评|观后感|读后感)"
    r"|(?:有什么|有啥|有没有).{0,5}(?:想聊|想分享|值得分享|推荐|可聊)的"
    r"|(?:看|读|听|刷|追)(?:过|了)?《[^》]{1,64}》.{0,4}(?:[吗呢？?]|怎么样|如何)"
)
_TITLE = re.compile(r"《([^》]{1,64})》")


def user_text(event) -> str:
    """Use current Plain components when present, never Reply/Forward contents."""
    try:
        if event is None or getattr(event, "_sovereign_boundary_silence", False):
            return ""
        getter = getattr(event, "get_messages", None)
        msg = getattr(event, "message_obj", None)
        chain = getattr(msg, "message", None) or (getter() if callable(getter) else None)
        if chain:
            if not isinstance(chain, (list, tuple)):
                return ""
            parts = []
            for part in chain:
                if isinstance(part, str):
                    parts.append(part)
                    continue
                mapping = isinstance(part, dict)
                kind = str(part.get("type") or "").lower() if mapping else type(part).__name__.lower()
                data = (part.get("data") or part) if mapping else None
                if kind in {"text", "plain"}:
                    parts.append(data.get("text", "") if mapping else part.text)
                elif kind in {"atall", "at_all"}:
                    return ""
                elif kind in {"at", "mention"}:
                    target = str((data.get("qq") or data.get("user_id") if mapping else
                                  getattr(part, "qq", None) or getattr(part, "user_id", None)) or "")
                    if not target or target != str(event.get_self_id() or ""):
                        return ""
            raw = " ".join(parts)
        else:
            getter = getattr(event, "get_message_str", None)
            raw = getter() if callable(getter) else getattr(event, "message_str", "")
        if not isinstance(raw, str) or len(raw) > 4096:
            return ""
        text = " ".join(_QUOTE.sub(" ", raw).split()).strip(" ，,：:")
        if not text or _DENY.search(text) or re.match(r"^(?:引用|转发|原文|[「『“\x60>])", text):
            return ""
        return text
    except Exception:
        return ""


def world_requested(event, self_name: str = "") -> bool:
    text = re.sub(r"[\s，,、：:]+", "", user_text(event))
    if not text or len(text) > 100 or re.fullmatch(r"(?:你|您)?(?:好|还好|忙)[吗呢？?~～!！]*", text):
        return False
    # Treat the configured name as literal text, only at an address position.
    name = re.sub(r"[\s，,、：:]+", "", str(self_name or ""))
    addressed = False
    if name and len(name) <= len(text):
        if text.startswith(name):
            text = text[len(name):]
            addressed = True
        elif name in text:
            prefix = re.match(rf"^(?:请问|问一下|想问问?|我想知道|能告诉我|告诉我|说说|讲讲|分享一下|方便说说)?{_WHEN}?", text)
            if prefix and text.startswith(name, prefix.end()):
                text = text[:prefix.end()] + "你" + text[prefix.end() + len(name):]
                addressed = True
    if not addressed and _WEATHER.search(text) and not re.search(r"你|您|那边|那里|那儿", text):
        return False
    return bool(_ASK.search(text) and _WORLD.fullmatch(text))


def horizons_mode(text: str) -> str:
    """A topic candidate still needs an actual same-turn projection match."""
    if not text or simple_social_text(text) or re.search(r"(?:最近|今天|这两天|近来).{0,5}忙[啥什]", text):
        return ""
    if re.match(r"^(?:我|他|她|大家|你们|他们|她们)(?:最近|今天|现在|平时)?(?:在|想)?(?:看|刷|读|追|忙)", text):
        return "topic"
    # Product and engineering questions containing “推荐” are not requests
    # for the character to share recent readings.
    if re.search(r"(?:推荐|分享)(?:系统|算法|模型|机制|接口|按钮|功能|链接|权限|失败|报错)", text):
        return "topic"
    if _STATUS_INQUIRY_RE.search(text) or _SHARE.search(text):
        return "ask"
    return "topic"


def indexed_topic(sub, umo, persona, text):
    """Cheap negative filter on the existing per-persona feature index, no records."""
    projection = getattr(getattr(sub, "engine", None), "projection", None)
    if projection is None:
        return False
    ident = projection.resolve_identity(umo=umo, persona=persona)
    index = getattr(projection, "_feature_index", {}).get(ident)
    if not index:
        return False
    strong, pairs = _extract_features(text)
    aliases = _extract_alias_clusters(text)
    lower = text.casefold()
    for group, rows in index.items():
        for features in rows.values():
            for item in (features if group == "logs" else (features,)):
                if not item:
                    continue
                label, tokens, grams, tags = item
                if (aliases & tags or strong & tokens or len(pairs & grams) >= 2
                        or (2 <= len(label) <= 4 and any(b in label for b in pairs & grams))
                        or (len(label) >= 2 and label in lower and (strong or pairs))):
                    return True
    return False


@dataclass(frozen=True)
class _Match:
    key: tuple
    identity: str


def _key(sub, event, text):
    get = getattr(event, "get_extra", None)
    trace = get("sovereign_trace") if callable(get) else ""
    msg = getattr(event, "message_obj", None)
    projection = getattr(getattr(sub, "engine", None), "projection", None)
    sender = getattr(event, "get_sender_id", None)
    budget = getattr(event, "_sovereign_budget", None)
    anchor = id(event) if msg is None and budget is None and not trace else id(msg)
    return (id(sub), id(projection), getattr(projection, "generation", 0),
            event.unified_msg_origin, str(sender() if callable(sender) else ""), trace,
            anchor, getattr(msg, "message_id", ""), id(budget), hash(text))


def mark_match(sub, event, text, persona):
    """Only a validated projection mints this event-local, SDK-copyable marker."""
    try:
        projection = sub.engine.projection
        ident = projection.resolve_identity(umo=event.unified_msg_origin, persona=persona)
        if ident:
            event._sovereign_horizons_match = _Match(_key(sub, event, text), ident)
    except Exception:
        pass


def horizons_request(sub, event, query):
    """Return a bounded local filter and optional matched identity, or fail closed."""
    try:
        text = user_text(event)
        mode = horizons_mode(text)
        if not mode or not isinstance(query, str) or not getattr(event, "unified_msg_origin", ""):
            return None
        query = query.strip()
        if query and (not 2 <= len(query) <= 128 or query.casefold() not in text.casefold()):
            return None
        title = _TITLE.search(text)
        if mode == "ask":
            if query == text or query in {"最近", "近期", "话题", "见闻", "推荐", "读什么", "看什么"}:
                query = ""
            return (title[1] if title else query), None, _key(sub, event, text)
        proof = getattr(event, "_sovereign_horizons_match", None)
        if not isinstance(proof, _Match) or proof.key != _key(sub, event, text):
            return None
        # Topic-only permission cannot be repurposed for a generic recent lookup.
        return (title[1] if title else text), proof.identity, proof.key
    except Exception:
        return None
