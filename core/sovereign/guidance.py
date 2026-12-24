"""Project operator guidance and per-message ownership into separate stages."""
from __future__ import annotations

import json
import re

from ..prompt_policy import DEFAULT_REPLY_PROMPT, MAX_PROMPT_CHARS, resolve_prompt_default
from .jev_bridge import platform_quote

_SECTION = re.compile(r"^【(逻辑|表达|Logic|Language)】", re.I)
_OLD_PROTOCOL = re.compile(r'\[(?:SILENT|POKE|MEME)(?:[:：][^\]]*)?\]|"reply_mode"|回复方式协议|回应方式协议', re.I)


def partition(value, existing=()):
    """Unmarked hand-written style stays in Language. Old defaults are not imported."""
    if not isinstance(value, str) or resolve_prompt_default("reply_prompt", value) == DEFAULT_REPLY_PROMPT:
        return "", ""
    buckets = [[], []]
    seen = {" ".join(row.split()) for part in existing for row in str(part or "").splitlines()}
    mode = 1
    for line in value[:MAX_PROMPT_CHARS].splitlines():
        line = line.strip()
        marker = _SECTION.match(line)
        if marker:
            mode = int(marker[1].lower() in {"表达", "language"})
            line = line[marker.end():].strip()
        key = " ".join(line.split())
        if not key or key in seen or _OLD_PROTOCOL.search(line):
            continue
        seen.add(key)
        buckets[mode].append(line)
    return tuple("\n".join(rows) for rows in buckets)


def operator_guidance(core, stage):
    cfg = getattr(getattr(core, "expression_host", None), "_runtime_config", None)
    value = getattr(cfg, "reply_prompt", None)
    return partition(value, (stage.system_prompt, stage.language_persona, core.lib["composer"].PROMPT_SYSTEM))


def ownership(core, event, umo):
    """Only add relationships missing from the current turn. Never copy quoted text or IDs."""
    if event is None or event.unified_msg_origin != umo:
        return ""
    host = getattr(core, "expression_host", None)
    runtime = getattr(host, "_sessions", {}).get(umo)
    if (getattr(runtime, "scope_kind", None) != "group" or getattr(runtime, "umo", None) != umo
            or getattr(runtime, "dag", None) is None or not callable(getattr(runtime, "is_recalled", None))):
        return ""
    quote = platform_quote(event)
    sender = str(event.get_sender_id() or "")
    mid = str(getattr(getattr(event, "message_obj", None), "message_id", "") or
              getattr(event, "message_id", "") or "")
    if not sender or not mid or runtime.is_recalled(mid):
        return ""
    node = runtime.dag.get_node(mid)
    if node is None or node.user_id != sender or node.metadata.get("recalled"):
        return ""
    facts = {}
    if quote and node.reply_to_id == quote[0] and not node.metadata.get("quoted_recalled"):
        parent = runtime.dag.get_node(quote[0])
        if (parent is not None and parent.user_id == quote[1] and not runtime.is_recalled(quote[0])
                and not parent.metadata.get("recalled")
                and node.metadata.get("quoted_author_id") in (None, "", quote[1])):
            if parent.user_id == sender:
                label = "发言者本人"
            elif parent.user_id == runtime.bot_id:
                label = "机器人"
            else:
                label = str(parent.metadata.get("sender_name") or "另一位成员")[:48]
            facts["引用作者"] = label
            facts["引用本人"] = parent.user_id == sender
    mentions = set(node.metadata.get("actual_mentions") or ())
    if mentions:
        facts["提及机器人"] = runtime.bot_id in mentions
        facts["提及其他人"] = bool(mentions - {sender, runtime.bot_id})
    return "本轮归属数据 " + json.dumps(facts, ensure_ascii=False) if facts else ""


def language_text(value):
    """Language has no action capability. Extract visible words, never perform a legacy action."""
    from ..reply_request_prompt import parse_reply_protocol

    if not isinstance(value, str):
        return ""
    raw = value.lstrip("\ufeff \r\n\t")
    if not raw.startswith(("[", "{", chr(96) * 3)):
        return value
    plan = parse_reply_protocol(raw, poke_supported=False, has_meme_candidates=False)
    if plan.is_legacy_json:
        row = plan.legacy_json or {}
        if row.get("reply_mode") not in ("text", "poke_text", "meme_text", "text_meme"):
            return ""
        body = row.get("text")
        if not isinstance(body, str) or _OLD_PROTOCOL.search(body):
            return ""
        return body.strip()
    if plan.had_silent_tag:
        return ""
    if plan.had_poke_tag or plan.had_meme_tag:
        return plan.text.strip()
    if re.match(r"^\[(?:POKE|MEME|SILENT)(?:\s|[:：]|$)", raw, re.I):
        return ""
    return value


def normalize_language_result(result):
    """Do not strip non-text components or touch unrelated host results."""
    chain = getattr(result, "chain", ())
    if not isinstance(chain, (tuple, list)) or not chain:
        return True
    if not all(type(part).__name__ in {"Plain", "Text"} for part in chain):
        for part in chain:
            if type(part).__name__ in {"Plain", "Text"}:
                original = getattr(part, "text", "")
                cleaned = language_text(original)
                if cleaned != original:
                    part.text = cleaned
        return True
    text = "".join(getattr(part, "text", "") or "" for part in chain)
    clean = language_text(text)
    if not clean.strip():
        return False
    if clean != text:
        chain[0].text = clean
        result.chain = [chain[0]]
    return True
