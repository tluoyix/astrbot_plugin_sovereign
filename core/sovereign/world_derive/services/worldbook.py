"""Persona cards (SillyTavern V1/V2 import/export) and WorldBook matcher service."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from ..defaults import (
    DEFAULT_MAX_CONSTANT_ENTRIES,
    DEFAULT_MAX_ENTRIES,
    DEFAULT_MAX_INJECT_CHARS,
)
from ..models import CharacterCard, WorldBook, WorldEntry
from ..store import WorldSQLiteStore


@dataclass(slots=True)
class MatchedEntry:
    book_name: str
    entry: WorldEntry
    reasons: list[str] = field(default_factory=list)


@dataclass(slots=True)
class MatchResult:
    matched: list[MatchedEntry]
    auto_scenario: str = ""
    scanned_text: str = ""


def _key_hit(haystack: str, key: str, *, case_sensitive: bool, whole_word: bool) -> bool:
    clean = str(key or "").strip()
    if not clean:
        return False
    if whole_word:
        flags = 0 if case_sensitive else re.IGNORECASE
        return re.search(rf"(?<![\w]){re.escape(clean)}(?![\w])", haystack, flags) is not None
    return (clean in haystack) if case_sensitive else (clean.lower() in haystack.lower())


def _entry_matches(entry: WorldEntry, text: str) -> tuple[bool, list[str]]:
    if entry.constant:
        return True, ["constant"]
    if not entry.keys and not entry.secondary_keys:
        return False, []
    hits = [k for k in entry.keys if _key_hit(text, k, case_sensitive=entry.case_sensitive, whole_word=entry.match_whole_word)]
    if entry.keys and not hits:
        return False, []
    if entry.secondary_keys and (entry.selective or not entry.keys):
        sec = next((k for k in entry.secondary_keys if _key_hit(text, k, case_sensitive=entry.case_sensitive, whole_word=entry.match_whole_word)), "")
        if not sec:
            return False, []
        hits.append(f"+{sec}")
    return True, ["keys:" + ",".join(hits[:6])]


def _scenario_allows(entry: WorldEntry, active_scenario: str) -> bool:
    if not entry.scenarios:
        return True
    if not active_scenario:
        return not entry.constant
    target = active_scenario.strip().lower()
    return any(s.strip().lower() == target for s in entry.scenarios)


def import_character_card_payload(raw: str | dict[str, Any]) -> tuple[CharacterCard, WorldBook | None]:
    """Import SillyTavern V1/V2 or native card JSON; returns `(card, optional_embedded_worldbook)`."""
    if isinstance(raw, str):
        text = raw.strip()
        if m := re.match(r"^```(?:json)?\s*([\s\S]*?)\s*```$", text, re.I):
            text = m.group(1).strip()
        obj = json.loads(text)
    else:
        obj = raw
    if not isinstance(obj, dict):
        raise ValueError("角色卡根节点必须是 JSON 对象")

    if obj.get("spec") == "chara_card_v2" or (isinstance(obj.get("data"), dict) and obj.get("spec_version")):
        data = obj["data"]
        card = CharacterCard.from_dict(data)
        card.source = "tavern_v2"
        char_book = data.get("character_book")
    else:
        card = CharacterCard.from_dict(obj)
        card.source = "tavern_v1" if "first_mes" in obj else str(obj.get("source") or "plugin")
        char_book = obj.get("character_book")

    embedded: WorldBook | None = None
    if isinstance(char_book, dict) and char_book.get("entries"):
        embedded = WorldBook.from_dict({
            "name": char_book.get("name") or f"{card.name}·角色书",
            "description": f"来自角色卡「{card.name}」",
            "entries": char_book["entries"],
        })
        card.linked_book_id = embedded.id
    return card, embedded


class WorldBookService:
    """Manages character cards, worldbooks, keyword/scenario matching, and context formatting."""

    def __init__(
        self,
        store: WorldSQLiteStore,
        *,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        max_constant_entries: int = DEFAULT_MAX_CONSTANT_ENTRIES,
        max_chars: int = DEFAULT_MAX_INJECT_CHARS,
    ) -> None:
        self.store = store
        self.enabled: bool = True
        self.inject_mode: str = "extra"
        self.max_entries = max(1, int(max_entries))
        self.max_constant_entries = max(0, int(max_constant_entries))
        self.max_chars = max(500, int(max_chars))
        self.scan_history_turns: int = 4
        self.scan_roles: set[str] = {"user", "assistant", "system"}
        self.scan_include_prompt: bool = True
        self.auto_scenario: bool = True
        self.dedupe_same_content: bool = True
        self.templates: dict[str, str] = {}

    def apply_config(self, cfg: dict[str, Any]) -> None:
        self.enabled = bool(cfg.get("worldbook_enabled", True))
        mode = str(cfg.get("inject_mode") or "extra").strip().lower()
        self.inject_mode = mode if mode in {"extra", "system"} else "extra"
        self.max_entries = max(1, int(cfg.get("worldbook_max_entries") or DEFAULT_MAX_ENTRIES))
        self.max_constant_entries = max(0, int(cfg.get("max_constant_entries") or DEFAULT_MAX_CONSTANT_ENTRIES))
        self.max_chars = max(200, int(cfg.get("worldbook_max_chars") or DEFAULT_MAX_INJECT_CHARS))
        self.scan_history_turns = max(0, int(cfg.get("scan_history_turns") or 4))
        raw_roles = str(cfg.get("scan_roles") or "user,assistant,system")
        self.scan_roles = {r.strip().lower() for r in raw_roles.split(",") if r.strip()} or {"user", "assistant", "system"}
        self.scan_include_prompt = bool(cfg.get("scan_include_prompt", True))
        self.auto_scenario = bool(cfg.get("auto_scenario", True))
        self.dedupe_same_content = bool(cfg.get("dedupe_same_content", True))
        for k in (
            "inject_header", "inject_preamble", "inject_scenario_header",
            "inject_footer_with_scenario", "inject_footer_without_scenario",
            "inject_card_label", "inject_card_label_group",
        ):
            if cfg.get(k) is not None:
                self.templates[k] = str(cfg[k])

    def build_scan_text(self, trigger_text: str, history: list[dict[str, Any]] | None = None) -> str:
        parts: list[str] = []
        if history and self.scan_history_turns > 0:
            for msg in list(history)[-self.scan_history_turns :]:
                if not isinstance(msg, dict):
                    continue
                role = str(msg.get("role") or "user").strip().lower()
                if role in self.scan_roles:
                    content = str(msg.get("content") or msg.get("text") or "").strip()
                    if content:
                        parts.append(content)
        if self.scan_include_prompt and trigger_text:
            parts.append(str(trigger_text))
        return "\n".join(parts) if parts else str(trigger_text or "")

    def save_card(self, payload: dict[str, Any]) -> dict[str, Any]:
        card, embedded = import_character_card_payload(payload)
        if embedded is not None:
            self.store.save_worldbook(embedded)
        self.store.save_card(card)
        return card.to_dict()

    def build_card_prompt(self, card: CharacterCard, *, is_group: bool = False) -> str:
        parts: list[str] = []
        if card.system_prompt:
            parts.append(card.system_prompt)
        else:
            parts.append(f"你正在扮演「{card.name}」。保持口吻与行为一致，不要跳出角色。")
        if card.description:
            parts.append(f"【角色描述】\n{card.description}")
        if card.personality:
            parts.append(f"【性格】\n{card.personality}")
        if card.scenario:
            parts.append(f"【场景】\n{card.scenario}")
        if is_group and card.group_addendum:
            parts.append(f"【群聊适配】\n{card.group_addendum}")
        if card.post_history_instructions:
            parts.append(f"【输出要求】\n{card.post_history_instructions}")
        return "\n\n".join(parts)

    def save_worldbook(self, payload: dict[str, Any]) -> dict[str, Any]:
        book = WorldBook.from_dict(payload)
        self.store.save_worldbook(book)
        return book.to_dict()

    def export_card_tavern_v2(self, card_id: str) -> dict[str, Any]:
        card = self.store.get_card(card_id)
        if card is None:
            raise KeyError(f"Card not found: {card_id}")
        data: dict[str, Any] = {
            "name": card.name, "description": card.description, "personality": card.personality,
            "scenario": card.scenario, "first_mes": card.first_mes, "mes_example": card.mes_example,
            "system_prompt": card.system_prompt, "post_history_instructions": card.post_history_instructions,
            "tags": list(card.tags), "extensions": {"astrbot_worldbook": {"group_addendum": card.group_addendum}} if card.group_addendum else {},
        }
        if card.linked_book_id and (book := self.store.get_worldbook(card.linked_book_id)):
            data["character_book"] = {"name": book.name, "entries": [e.to_dict() for e in book.entries]}
        return {"spec": "chara_card_v2", "spec_version": "2.0", "data": data}

    def mutate_worldbook_entry(self, book_id: str, *, action: str, entry_data: dict[str, Any]) -> dict[str, Any]:
        book = self.store.get_worldbook(book_id)
        if book is None:
            raise KeyError(f"WorldBook not found: {book_id}")
        uid = str(entry_data.get("uid") or entry_data.get("id") or "").strip()
        if action == "delete":
            book.entries = [e for e in book.entries if e.uid != uid]
        elif action == "toggle":
            for e in book.entries:
                if e.uid == uid:
                    e.enabled = bool(entry_data["enabled"]) if "enabled" in entry_data else (not e.enabled)
                    break
        else:
            entry = WorldEntry.from_dict(entry_data)
            idx = next((i for i, e in enumerate(book.entries) if e.uid == entry.uid), -1)
            if idx >= 0:
                book.entries[idx] = entry
            else:
                book.entries.append(entry)
        self.store.save_worldbook(book)
        return book.to_dict()

    def batch_toggle_entries(self, book_id: str, *, uids: list[str], enabled: bool) -> dict[str, Any]:
        book = self.store.get_worldbook(book_id)
        if book is None:
            raise KeyError(f"WorldBook not found: {book_id}")
        target = {str(u).strip() for u in uids if str(u or "").strip()}
        affected = 0
        for entry in book.entries:
            if entry.uid in target:
                entry.enabled = bool(enabled)
                affected += 1
        self.store.save_worldbook(book)
        return {"book": book.to_dict(), "affected": affected, "enabled": bool(enabled)}

    def resolve_persona_book_ids(self, persona_id: str) -> list[str] | None:
        """Scope worldbooks to global books + this persona's `linked_book_id`, isolating other personas' linked books."""
        cards = self.store.list_cards()
        linked_all = {c.linked_book_id for c in cards if c.linked_book_id}
        own_card = self.store.get_card_by_persona(persona_id)
        own_linked = own_card.linked_book_id if own_card else ""
        if not linked_all:
            return None
        allowed: list[str] = []
        for book in self.store.list_worldbooks():
            if book.id == own_linked or book.id not in linked_all:
                allowed.append(book.id)
        return allowed

    def match(
        self,
        text: str,
        *,
        active_scenario: str = "",
        book_ids: list[str] | None = None,
        max_entries: int | None = None,
        max_constant_entries: int | None = None,
        max_chars: int | None = None,
    ) -> MatchResult:
        books = self.store.list_worldbooks()
        if book_ids is not None:
            allowed = set(book_ids)
            books = [b for b in books if b.id in allowed]

        candidates: list[MatchedEntry] = []
        votes: dict[str, int] = {}
        for book in books:
            if not book.enabled:
                continue
            for entry in book.entries:
                if not entry.enabled or (not entry.content and not entry.behavior):
                    continue
                if not _scenario_allows(entry, active_scenario):
                    continue
                ok, reasons = _entry_matches(entry, text)
                if not ok:
                    continue
                if not active_scenario and self.auto_scenario and book.auto_scenario and entry.scenarios and not entry.constant:
                    for sc in entry.scenarios:
                        votes[sc] = votes.get(sc, 0) + max(1, entry.priority // 10)
                candidates.append(MatchedEntry(book.name, entry, reasons))

        auto_scenario = max(votes.items(), key=lambda kv: kv[1])[0] if (not active_scenario and self.auto_scenario and votes) else ""
        if auto_scenario:
            seen_uids = {c.entry.uid for c in candidates}
            for book in books:
                if not book.enabled:
                    continue
                for entry in book.entries:
                    if entry.enabled and entry.constant and entry.uid not in seen_uids and _scenario_allows(entry, auto_scenario):
                        candidates.append(MatchedEntry(book.name, entry, ["constant+auto_scenario"]))
                        seen_uids.add(entry.uid)

        ordered = sorted(candidates, key=lambda m: (0 if m.entry.constant else 1, -m.entry.priority, m.entry.display_name()))
        selected: list[MatchedEntry] = []
        seen_body: set[str] = set()
        const_count = kw_count = total_chars = 0
        lim_entries = max(1, int(self.max_entries if max_entries is None else max_entries))
        lim_const = max(0, int(self.max_constant_entries if max_constant_entries is None else max_constant_entries))
        lim_chars = max(200, int(self.max_chars if max_chars is None else max_chars))

        for item in ordered:
            body_key = f"{item.entry.content}||{item.entry.behavior}"
            if self.dedupe_same_content and body_key in seen_body:
                continue
            seen_body.add(body_key)
            if item.entry.constant:
                if lim_const > 0 and const_count >= lim_const:
                    continue
                const_count += 1
            else:
                if kw_count >= lim_entries:
                    continue
                kw_count += 1
            cost = len(item.entry.name) + len(item.entry.content) + len(item.entry.behavior)
            if total_chars + cost > lim_chars and selected:
                break
            total_chars += cost
            selected.append(item)

        return MatchResult(matched=selected, auto_scenario=auto_scenario, scanned_text=text[:500])

    def format_injection(self, result: MatchResult) -> str:
        if not result.matched:
            return ""
        lines: list[str] = []
        if hdr := self.templates.get("inject_header", "").strip():
            lines.append(hdr)
        if pre := self.templates.get("inject_preamble", "").strip():
            lines.append(pre)
        if result.auto_scenario:
            sc_tpl = self.templates.get("inject_scenario_header") or "当前场景：{scenario}"
            lines.append(sc_tpl.replace("{scenario}", result.auto_scenario))
        for m in result.matched:
            header = f"• {m.entry.display_name()}"
            body = m.entry.content
            if m.entry.behavior:
                body = f"{body}\n  行为指引：{m.entry.behavior}" if body else f"行为指引：{m.entry.behavior}"
            lines.append(f"{header}：{body}")
        if result.auto_scenario and (f_sc := self.templates.get("inject_footer_with_scenario", "").strip()):
            lines.append(f_sc.replace("{scenario}", result.auto_scenario))
        elif not result.auto_scenario and (f_no := self.templates.get("inject_footer_without_scenario", "").strip()):
            lines.append(f_no)
        return "\n".join(lines)
