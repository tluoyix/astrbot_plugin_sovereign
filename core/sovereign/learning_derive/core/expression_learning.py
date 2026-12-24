"""Daily reviewed group expression, logical persona_id binding, and per-turn sample rotation."""
from __future__ import annotations

import asyncio
import json
import re
import time
import zlib
from collections import Counter, OrderedDict, deque
from dataclasses import dataclass

from .contract import candidate, clean_persona_id, digest, encode, llm_approved, policy_allowed
from .expressions import (
    ANALYZE_STYLE,
    BASIC_KINDS,
    EXPRESSION_CATEGORIES,
    PLAYFUL_ONLY_KINDS,
    group_statistics,
    usage_mode,
    validate_style,
)
from .model_projection import format_system_prompt, project_event_for_model
from .phrasing import ANALYZE_PHRASES, format_wording, parse_examples, select_expression, validate_expression
from .profiles import account_id, source_members
from .scenes import compile_identity_sanitizer, sanitize_with_compiled, scene_labels

ROTATION_WINDOW_TURNS = 3
MAX_ROTATED_SAMPLES = 3
TARGET_ROTATED_SAMPLES = 3
MAX_PACKET_CHARS = 3950
_POOL_CATEGORIES = ("expression_style", "expression_adjustment", "scene_pattern", "expression_example")
_SAMPLE_POOL_CACHE_MAX = 64

_LEADING_MEMBER_TAG_RE = re.compile(r"^(?:\[成员\]\s*)+")
_TRIVIAL_SAMPLE_RE = re.compile(r"^[\s，。！？、,.!?…~～\[\]（）()]+$")
_PLAIN_STRIP_RE = re.compile(r"[\s，。！？、,.!?…~～]+")
_OPENING_STRIP_RE = re.compile(r"^[\s\[（(「“\"']+")
_LEXICAL_ASCII_RE = re.compile(r"[a-z0-9_]{2,}")
_BORING_FILLERS = frozenset({
    "嗯", "嗯嗯", "哦", "哦哦", "好", "好的", "好吧", "收到", "明白",
    "哈哈", "哈哈哈", "ok", "yes", "no", "1", "2", "[成员]", "[消息组件]", "[链接]", "[号码]",
})
_PLAYFUL_CUES_RE = re.compile(r"[!！?？~～（）()]|[哈呵嘿草笑绷寄冲绝哇哎诶欸啧]")


def _lexical_tokens(raw: str) -> frozenset[str]:
    if not raw:
        return frozenset()
    s = str(raw)
    tokens = set(_LEXICAL_ASCII_RE.findall(s.lower()))
    n = len(s)
    for i in range(n - 1):
        c1, c2 = s[i], s[i + 1]
        if "\u4e00" <= c1 <= "\u9fff" and "\u4e00" <= c2 <= "\u9fff":
            tokens.add(s[i : i + 2])
    return frozenset(tokens)


def _sanitize_sample_text_compiled(raw: str, ascii_re, non_ascii_tokens, *, limit: int = 120) -> str:
    cleaned = sanitize_with_compiled(raw or "", ascii_re, non_ascii_tokens)
    cleaned = _LEADING_MEMBER_TAG_RE.sub("", cleaned).strip()
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > limit:
        cleaned = cleaned[:limit].rstrip()
    plain = _PLAIN_STRIP_RE.sub("", cleaned).casefold()
    if not cleaned or len(plain) < 2 or _TRIVIAL_SAMPLE_RE.match(cleaned) or plain in _BORING_FILLERS:
        return ""
    return cleaned


def _sanitize_sample_text(raw: str, identities=(), *, limit: int = 120) -> str:
    ascii_re, non_ascii_tokens = compile_identity_sanitizer(identities) if identities else (None, ())
    return _sanitize_sample_text_compiled(raw, ascii_re, non_ascii_tokens, limit=limit)


def _sample_opening(text_val: str) -> str:
    stripped = _OPENING_STRIP_RE.sub("", text_val)
    return stripped[:2].casefold()


def _auto_select_style_examples(sample: list[dict], accepted_traits: list[dict], existing_ids: list[str]) -> list[str]:
    """Ensure style proposals carry 3-6 diverse, safe short examples instead of empty examples=[]."""
    by_id = {r["id"]: r for r in sample if isinstance(r, dict) and r.get("id")}
    chosen: list[str] = []
    seen_texts: set[str] = set()
    seen_openings: set[str] = set()

    def _try_add(sid: str, *, require_distinct_opening: bool = False) -> bool:
        if sid in chosen or sid not in by_id:
            return False
        raw_text = str(by_id[sid].get("text") or "").strip()
        if not raw_text or len(raw_text) > 120:
            return False
        if re.search(r"https?://|```|\b\d{6,}\b|\[CQ:|@", raw_text, re.I):
            return False
        clean = _sanitize_sample_text(raw_text, limit=120)
        if not clean:
            return False
        norm = clean.casefold()
        opening = _sample_opening(clean)
        if norm in seen_texts:
            return False
        if require_distinct_opening and opening and opening in seen_openings:
            return False
        chosen.append(sid)
        seen_texts.add(norm)
        if opening:
            seen_openings.add(opening)
        return True

    for sid in existing_ids:
        _try_add(sid)
        if len(chosen) >= 6:
            return chosen[:6]

    priority_kinds = ("humor", "teasing", "contrast", "multibubble", "rhythm", "fragment", "length", "punctuation")
    ordered_traits = sorted(
        accepted_traits,
        key=lambda t: priority_kinds.index(t["kind"]) if t.get("kind") in priority_kinds else len(priority_kinds),
    )
    trait_sids = [sid for t in ordered_traits for sid in t.get("source_ids", []) if sid in by_id]
    for sid in trait_sids:
        if len(chosen) >= 4:
            break
        _try_add(sid, require_distinct_opening=True)

    if len(chosen) < 3:
        ranked_sample = sorted(
            sample,
            key=lambda r: (
                0 if 3 <= len(str(r.get("text") or "").strip()) <= 28 else 1,
                0 if _PLAYFUL_CUES_RE.search(str(r.get("text") or "")) else 1,
                -float(r.get("timestamp") or 0.0),
                str(r.get("id") or ""),
            ),
        )
        for row in ranked_sample:
            if len(chosen) >= 4:
                break
            _try_add(row["id"], require_distinct_opening=True)
        if len(chosen) < 3:
            for row in ranked_sample:
                if len(chosen) >= 3:
                    break
                _try_add(row["id"], require_distinct_opening=False)

    return chosen[:6]


@dataclass(frozen=True)
class _WordingSelection:
    """One dispatch only. Keep projection positions and fingerprints, never the evidence rows."""
    label: str
    choices: tuple
    state: tuple
    sources: tuple


def _source_stamp(row):
    return digest((row["proposal_id"], row["revision"], row["persona"], row.get("persona_id"),
                   row["source_uids"], row["value"]["expressions"]))


def _active_expression(row, scope, persona, pid, now):
    return (policy_allowed(row) and row["active"] and row["expires"] > now and row["scope"] == scope
            and (row["persona"] == persona or (pid and (row.get("persona_id") or row["persona"]) == pid)))


class ExpressionLearning:
    def __init__(self, engine):
        self.engine = engine
        self.manual = parse_examples(engine.config.get("expression_examples", []))
        self.scope_allowed = None
        self.recent = {}
        self.frequency = {}
        self.frequency_related = {}
        self.panel_frequency = OrderedDict()
        self.panel_samples = OrderedDict()
        self.panel_turns = OrderedDict()
        self._frequency_revision = 0
        self._turn_history: dict[tuple[str, str], deque[set[str]]] = {}
        self._turn_seq: dict[tuple[str, str], int] = {}
        self._sample_pool_cache: dict[tuple, dict] = {}

    def enabled(self, scope, persona=None, persona_id=""):
        e = self.engine
        if not (e.allowed(scope) and ":GroupMessage:" in scope and e.config.get("expression_style_enabled", False)):
            return False
        if "expression_sessions" in e.config and scope not in e.config["expression_sessions"]:
            return False
        if self.scope_allowed is not None and not self.scope_allowed(scope):
            return False
        if persona is None and not persona_id:
            return True
        current_p = e.current_personas.get(scope)
        if current_p:
            if persona and current_p == persona:
                return True
            if hasattr(e, "persona_matches"):
                return e.persona_matches(scope, persona or "", current_p, entry_persona_id=persona_id)
            return False
        resolved_pid = (
            e.resolve_persona_id(scope, persona or "", persona_id=persona_id)
            if hasattr(e, "resolve_persona_id")
            else clean_persona_id(persona_id)
        )
        if resolved_pid:
            known_pids = {
                clean_persona_id(info.get("persona_id"))
                for (sc, _p), info in getattr(e, "character_scopes", {}).items()
                if sc == scope and isinstance(info, dict)
            } - {""}
            if known_pids and resolved_pid not in known_pids:
                return False
            return True
        return bool(persona)

    def sources_allowed(self, scope, rows):
        if any(r.get("scope") != scope for r in rows):
            return False
        members = {uid for r in rows for uid in source_members(r)}
        return (self.member_sources(scope, members)
                and not self.engine.store.expressions.contains_delivery(scope, rows)
                and all(not self.engine.is_privacy_muted(scope, uid) for uid in members))

    def member_sources(self, scope, members):
        own = self.engine.store.expressions.own_ids(scope)
        authors = {account_id(uid) for uid in members or ()}
        return bool(own and authors and "" not in authors and own.isdisjoint(authors))

    def clear_frequency(self, scope):
        self._frequency_revision += 1
        # A withdrawn source can affect any historical denominator in this group.
        self.panel_turns.pop(scope, None)
        for cache in (self.frequency, self.frequency_related, self.panel_frequency, self.panel_samples):
            for pair in tuple(cache):
                if pair[0] == scope:
                    cache.pop(pair, None)

    async def refresh_frequency(self, scope, persona, pid, aliases, token):
        e = self.engine
        key = (scope, pid or persona)
        phrases = {r["phrase"] for r in self.manual}
        now = time.time()
        for row in e._entries_for_logical_persona(scope, persona, persona_id=pid, categories=("expression_style",)):
            if (policy_allowed(row) and row["active"] and row["expires"] > now
                    and self.member_sources(scope, row.get("source_uids"))):
                phrases.update(r["phrase"] for r in row["value"].get("expressions", ()))
        if not phrases:
            self.frequency.pop(key, None)
            self.frequency_related.pop(key, None)
            self.panel_frequency.pop(key, None)
            return
        revision = self._frequency_revision
        samples = Counter()
        related = {}
        by_member = await asyncio.to_thread(
            e.store.expressions.phrase_counts, scope, aliases, phrases, sample_counts=samples, related=related,
        )
        if (token != e.scope_token(scope) or revision != self._frequency_revision
                or not self.enabled(scope, persona, pid)):
            return
        # Retain counts only. The reply path never queries SQLite for popularity.
        until = time.time() + 2 * max(60, int(e.config.get("analysis_interval", 600)))
        self.frequency_related[key] = related
        self.frequency[key] = (until, by_member)
        # Pre-aggregate off the reply path. A read only needs to subtract excluded accounts.
        totals = Counter(dict.fromkeys(phrases, 0))
        for counts in by_member.values():
            totals.update(counts)
        self.panel_frequency[key] = (until, totals, samples, sum(samples.values()))
        self.panel_frequency.move_to_end(key)
        if len(self.panel_frequency) > _SAMPLE_POOL_CACHE_MAX:
            self.panel_frequency.popitem(last=False)

    def _wording_inputs(self, scope, persona, persona_id, member):
        if not member or not self.enabled(scope, persona, persona_id):
            return None
        engine = self.engine
        if account_id(member) in engine.store.expressions.own_ids(scope) or engine.is_privacy_muted(scope, member):
            return None
        now = time.time()
        pid = engine.resolve_persona_id(scope, persona, persona_id=persona_id)
        recent = self.recent.get((scope, pid or persona)) or self.recent.get((scope, persona)) or {}
        markers = recent.get("markers", ()) if recent.get("expires", 0) > now else ()
        entries = engine._entries_for_logical_persona(
            scope, persona, persona_id=pid, categories=EXPRESSION_CATEGORIES
        )
        return pid, markers, entries, now

    def _wording_state(self, scope, pid, markers, entries):
        engine = self.engine
        return (engine.scope_token(scope), engine.scope_projection_generation(scope), pid, len(entries),
                digest((self.manual, engine.config.get("expression_examples"), sorted(markers))))

    def recheck_wording(self, scope, persona, persona_id, member, permitted, selection):
        """Revalidate the original sources against the engine's live indexed projection. Never reroll."""
        inputs = self._wording_inputs(scope, persona, persona_id, member)
        if not inputs or self.engine.cache_refresh_pending:
            return ""
        pid, markers, entries, now = inputs
        if selection.state != self._wording_state(scope, pid, markers, entries):
            return ""
        targets = set()
        authors = set()
        for index, stamp in selection.sources:
            row = entries[index]
            if (row["category"] != "expression_style" or not _active_expression(row, scope, persona, pid, now)
                    or not row.get("provenance_complete") or _source_stamp(row) != stamp):
                return ""
            targets.add((row["proposal_id"], row["revision"]))
            authors.update(row["source_uids"])
        if targets:
            if any((r["value"]["target_id"], r["value"]["target_revision"]) in targets
                   for r in self.engine._entries_for_scope_category(scope, "expression_adjustment")
                   if _active_expression(r, scope, persona, pid, now)):
                return ""
            if (not self.member_sources(scope, authors)
                    or any(self.engine.is_privacy_muted(scope, uid) for uid in authors) or not permitted(authors)):
                return ""
        return format_wording(selection.label, selection.choices)

    def wording(self, scope, persona, persona_id, member, query, *, idea="", permitted=None, turn_key="", draw=None,
                audit=None):
        """Use approved short phrases only. Return no sample, identity or model rationale."""
        inputs = self._wording_inputs(scope, persona, persona_id, member)
        if not inputs:
            return ""
        engine = self.engine
        pid, markers, entries, now = inputs
        learned, skipped = self.wording_pool(scope, persona, pid, entries, now, permitted, audit)
        if audit is not None:
            audit.update(key=pid or persona, learned=learned, skipped=skipped)

        def frequencies(eligible):
            counts = {}
            until, by_member = self.frequency.get((scope, pid or persona), (0, {}))
            own = engine.store.expressions.own_ids(scope)
            if until <= now or not own:
                return counts
            for uid, totals in by_member.items():
                if account_id(uid) in own or totals.keys().isdisjoint(eligible):
                    continue
                participants = {uid, *self.frequency_related.get((scope, pid or persona), {}).get(uid, ())}
                if (any(engine.is_privacy_muted(scope, user) for user in participants)
                        or (permitted and not permitted(sorted(participants)))):
                    continue
                for phrase, n in totals.items():
                    counts[phrase] = counts.get(phrase, 0) + n
            return counts

        result = select_expression([*learned, *self.manual], query=query, idea=idea, recent=markers,
                                   counts=frequencies, turn_key=turn_key, draw=draw, audit=audit)
        if audit is not None:
            positions = audit.pop("style_positions", ())
            if result:
                label, choices = audit["situation"], audit["selected"]
                # Synonyms share a pool. The winning label may come from a different source.
                sources = tuple((i, _source_stamp(entries[i])) for i in positions
                                if any(r["phrase"] in choices or r["situation"] == label
                                       for r in entries[i]["value"]["expressions"]))
                audit["selection"] = _WordingSelection(
                    label, choices, self._wording_state(scope, pid, markers, entries), sources,
                )
            audit["complete"] = True
        return result

    def wording_pool(self, scope, persona, pid, entries, now, permitted=None, audit=None):
        """Shared eligibility checks. No matching, drawing or rotation on inventory reads."""
        engine = self.engine
        skipped = Counter()
        active = [(i, r) for i, r in enumerate(entries) if _active_expression(r, scope, persona, pid, now)]
        penalized = {(r["value"]["target_id"], r["value"]["target_revision"])
                     for _, r in active if r["category"] == "expression_adjustment"}
        learned = []
        for index, row in sorted(active, key=lambda pair: pair[1].get("state_updated_at", 0), reverse=True):
            if row["category"] != "expression_style":
                continue
            if (row["proposal_id"], row["revision"]) in penalized:
                skipped["adjusted"] += 1
                continue
            authors = row.get("source_uids")
            if not self.member_sources(scope, authors) or not row.get("provenance_complete"):
                skipped["unverified_source"] += 1
                continue
            if any(engine.is_privacy_muted(scope, uid) for uid in authors):
                skipped["privacy_muted"] += 1
                continue
            if permitted and not permitted(authors):
                skipped["source_blocked"] += 1
                continue
            if audit is not None and row["value"].get("expressions"):
                audit.setdefault("style_positions", []).append(index)
                audit.setdefault("authors", set()).update(account_id(uid) for uid in authors)
            learned.extend(row["value"].get("expressions", ()))
        return learned, skipped

    def _scope_identities(self, scope: str, pair_entries) -> set[str]:
        """Collect non-numeric identity tokens (short IDs + group nicknames) for precompiled sanitization."""
        identities: set[str] = set()
        for entry in pair_entries:
            m = str(entry.get("member") or "")
            if m and not (m.isdigit() and len(m) >= 5):
                identities.add(m)
            val = entry.get("value")
            if isinstance(val, dict):
                cm = str(val.get("context_member") or "")
                if cm and not (cm.isdigit() and len(cm) >= 5):
                    identities.add(cm)
        social = getattr(self.engine, "social", None)
        if social is not None:
            group = social.groups.get(scope, {}) if isinstance(getattr(social, "groups", None), dict) else {}
            for uid, info in (group.get("users") or {}).items():
                u_str = str(uid)
                if u_str and not (u_str.isdigit() and len(u_str) >= 5):
                    identities.add(u_str)
                if isinstance(info, dict) and info.get("name"):
                    identities.add(str(info["name"]))
        return identities

    @staticmethod
    def _scene_compatibility_score(target_scene: dict, current_labels: dict, mode: str) -> float:
        t_intent = str(target_scene.get("communication_intent") or "unclear")
        t_expr = str(target_scene.get("expression_mode") or "unclear")
        t_update = str(target_scene.get("turn_update") or "unclear")
        c_intent = current_labels["communication_intent"]
        c_expr = current_labels["expression_mode"]
        c_update = current_labels["turn_update"]

        if mode == "playful":
            if t_intent in {"task", "venting", "support"} or t_expr == "sarcasm":
                return 0.0
        elif mode == "casual":
            if t_intent in {"task", "venting", "support"} and c_intent != t_intent:
                return 0.0
            if t_expr == "sarcasm" and c_expr != "sarcasm":
                return 0.0

        if c_intent != "unclear" and t_intent == c_intent:
            if c_expr != "unclear" and t_expr == c_expr:
                return 6.5 + (1.0 if t_update == c_update and c_update != "unclear" else 0.0)
            if c_expr == "unclear":
                return 5.0
            if mode == "playful" and t_expr in {"joke", "meme", "callback", "hyperbole"}:
                return 5.2
            if t_expr != "sarcasm":
                return 3.8
        if mode == "playful" and t_intent == "banter" and t_expr in {"joke", "meme", "callback", "hyperbole"}:
            return 4.5
        if mode == "casual" and t_intent in {"banter", "sharing", "affection"} and t_expr in {"literal", "joke", "meme", "callback", "hyperbole"}:
            return 2.4
        return 0.0

    def _get_or_build_sample_pool(
        self,
        *,
        scope: str,
        logical_key: str,
        primary_row: dict,
        style_rows: list[dict],
        pair_entries,
    ) -> dict:
        """Build & cache pre-sanitized, pre-tokenized group sample pool keyed by cache_version (O(1) hot path)."""
        e = self.engine
        cache_ver = getattr(e, "_cache_version", 0)
        cs_len = len(getattr(e, "character_scopes", {}))
        social = getattr(e, "social", None)
        social_stamp = social.updated_at.get(scope, 0) if (social is not None and isinstance(getattr(social, "updated_at", None), dict)) else 0
        pool_key = (cache_ver, cs_len, scope, logical_key, primary_row["proposal_id"], primary_row["revision"], social_stamp)
        pool_key += (tuple(r["proposal_id"] for r in pair_entries),)
        cached = self._sample_pool_cache.get(pool_key)
        if cached is not None:
            return cached

        identities = self._scope_identities(scope, pair_entries)
        ascii_re, non_ascii_tokens = compile_identity_sanitizer(identities) if identities else (None, ())
        records: list[dict] = []
        by_sample_id: dict[str, dict] = {}

        def _register(rec: dict):
            sid = rec["sample_id"]
            if not sid or sid in by_sample_id:
                return
            by_sample_id[sid] = rec
            records.append(rec)

        # 1. Approved scene_pattern examples (pre-sanitized & pre-tokenized).
        for entry in pair_entries:
            if (
                entry.get("scope") != scope
                or entry.get("category") != "scene_pattern"
                or entry.get("scene_policy") != 1
                or entry.get("member")
                or not entry.get("active")
            ):
                continue
            val = entry.get("value")
            if not isinstance(val, dict):
                continue
            target_scene = val.get("scene") if isinstance(val.get("scene"), dict) else {}
            scene_tag = f"{target_scene.get('communication_intent', '')}/{target_scene.get('expression_mode', '')}".strip("/")
            cond_tokens = _lexical_tokens(str(val.get("conditions") or ""))
            state_ts = float(entry.get("state_updated_at") or 0.0)
            expires = float(entry.get("expires") or 0.0)
            for idx, ex in enumerate(val.get("examples") or ()):
                if not isinstance(ex, dict):
                    continue
                resp_text = _sanitize_sample_text_compiled(str(ex.get("response") or ""), ascii_re, non_ascii_tokens, limit=120)
                if not resp_text:
                    continue
                ctx_text = _sanitize_sample_text_compiled(str(ex.get("context") or ""), ascii_re, non_ascii_tokens, limit=80)
                ep_id = str(ex.get("episode_id") or idx)
                sample_id = f"sp:{str(entry['proposal_id'])[:12]}:{ep_id[:12]}"
                payload = {
                    "id": sample_id,
                    "sample_id": sample_id,
                    "source": "scene_pattern",
                    "text": resp_text,
                    "derived": True,
                }
                if scene_tag:
                    payload["scene"] = scene_tag
                if ctx_text:
                    payload["context"] = ctx_text
                _register({
                    "sample_id": sample_id,
                    "payload": payload,
                    "source": "scene_pattern",
                    "member": "",
                    "expires": expires,
                    "target_scene": target_scene,
                    "tokens": cond_tokens,
                    "state_updated_at": state_ts,
                    "base_playful": 0.0,
                    "base_casual": 0.0,
                    "opening": _sample_opening(resp_text),
                    "norm_text": resp_text.casefold(),
                })

        # 2. Approved group expression_example entries (pre-sanitized & pre-tokenized).
        for entry in pair_entries:
            if (
                entry.get("scope") != scope
                or entry.get("category") != "expression_example"
                or not entry.get("active")
                or not policy_allowed(entry)
            ):
                continue
            val = entry.get("value")
            if not isinstance(val, dict):
                continue
            expr_text = _sanitize_sample_text_compiled(str(val.get("expression") or ""), ascii_re, non_ascii_tokens, limit=120)
            if not expr_text:
                continue
            ctx_text = _sanitize_sample_text_compiled(str(val.get("situation") or ""), ascii_re, non_ascii_tokens, limit=80)
            sample_id = f"ee:{str(entry['proposal_id'])[:16]}"
            payload = {
                "id": sample_id,
                "sample_id": sample_id,
                "source": "expression_example",
                "text": expr_text,
                "derived": True,
            }
            if ctx_text:
                payload["context"] = ctx_text
            length = len(expr_text)
            base_playful = 2.6 if length <= 24 and _PLAYFUL_CUES_RE.search(expr_text) else (2.1 if length <= 32 else 1.4)
            base_casual = 2.4 if 3 <= length <= 48 else 1.6
            _register({
                "sample_id": sample_id,
                "payload": payload,
                "source": "expression_example",
                "member": str(entry.get("member") or ""),
                "expires": float(entry.get("expires") or 0.0),
                "target_scene": None,
                "tokens": _lexical_tokens(str(val.get("situation") or "")),
                "state_updated_at": float(entry.get("state_updated_at") or 0.0),
                "base_playful": base_playful,
                "base_casual": base_casual,
                "opening": _sample_opening(expr_text),
                "norm_text": expr_text.casefold(),
            })

        # 3. Approved expression_style derived examples (primary row first, then same-persona legacy rows).
        ordered_styles = [primary_row] + [r for r in style_rows if r is not primary_row]
        for s_row in ordered_styles:
            is_primary = s_row is primary_row
            expires = float(s_row.get("expires") or 0.0)
            for ex in (s_row.get("value") or {}).get("examples") or ():
                if not isinstance(ex, dict):
                    continue
                raw_id = str(ex.get("id") or "")
                ex_text = _sanitize_sample_text_compiled(str(ex.get("text") or ""), ascii_re, non_ascii_tokens, limit=120)
                if not raw_id or not ex_text:
                    continue
                payload = {
                    "id": raw_id,
                    "sample_id": raw_id,
                    "source": "expression_style",
                    "text": ex_text,
                    "derived": True,
                }
                base = (3.0 if is_primary else 2.2) + (0.5 if len(ex_text) <= 24 else 0.1)
                _register({
                    "sample_id": raw_id,
                    "payload": payload,
                    "source": "expression_style",
                    "member": "",
                    "expires": expires,
                    "target_scene": None,
                    "tokens": frozenset(),
                    "state_updated_at": float(s_row.get("state_updated_at") or 0.0),
                    "base_playful": base,
                    "base_casual": base,
                    "opening": _sample_opening(ex_text),
                    "norm_text": ex_text.casefold(),
                })

        built = {"records": tuple(records), "by_sample_id": by_sample_id}
        if len(self._sample_pool_cache) >= _SAMPLE_POOL_CACHE_MAX:
            self._sample_pool_cache.clear()
        self._sample_pool_cache[pool_key] = built
        return built

    def _score_cached_pool(
        self,
        *,
        scope: str,
        pool: dict,
        scene,
        mode: str,
        query: str,
        now: float,
        recent_markers: set[str],
    ) -> list[dict]:
        labels = scene_labels(scene)
        query_tokens = _lexical_tokens(query) if query else frozenset()
        is_muted = getattr(self.engine, "is_privacy_muted", None)
        muted_cache: dict[str, bool] = {}

        def _member_muted(member_id: str) -> bool:
            if not member_id or not callable(is_muted):
                return False
            res = muted_cache.get(member_id)
            if res is None:
                res = bool(is_muted(scope, member_id))
                muted_cache[member_id] = res
            return res

        candidates: list[dict] = []
        for rec in pool["records"]:
            if rec["expires"] <= now:
                continue
            member_id = rec["member"]
            if member_id and _member_muted(member_id):
                continue
            src = rec["source"]
            if src == "scene_pattern":
                scene_score = self._scene_compatibility_score(rec["target_scene"], labels, mode)
                if scene_score <= 0:
                    continue
                q_rel = len(rec["tokens"] & query_tokens) if (query_tokens and rec["tokens"]) else 0
                recency = max(0.0, 0.8 - max(0.0, now - rec["state_updated_at"]) / (45 * 86400)) if rec["state_updated_at"] else 0.4
                score = scene_score + min(1.5, q_rel * 0.4) + recency
            elif src == "expression_example":
                q_rel = len(rec["tokens"] & query_tokens) if (query_tokens and rec["tokens"]) else 0
                base = rec["base_playful"] if mode == "playful" else rec["base_casual"]
                recency = max(0.0, 0.7 - max(0.0, now - rec["state_updated_at"]) / (45 * 86400)) if rec["state_updated_at"] else 0.35
                score = base + min(3.0, q_rel * 0.8) + recency
            else:
                score = rec["base_playful"] if mode == "playful" else rec["base_casual"]
            candidates.append({
                "sample_id": rec["sample_id"],
                "payload": rec["payload"],
                "opening": rec["opening"],
                "norm_text": rec["norm_text"],
                "score": score,
            })

        if recent_markers:
            filtered = [c for c in candidates if not any(m in c["payload"]["text"] for m in recent_markers)]
            if len(filtered) >= 2:
                candidates = filtered

        return candidates

    def _recent_turn_sets(self, history_key: tuple[str, str], persisted_recent: dict) -> list[set[str]]:
        in_mem = list(self._turn_history.get(history_key, ()))
        if in_mem:
            return in_mem[-ROTATION_WINDOW_TURNS:]
        persisted_turns = persisted_recent.get("turns")
        if isinstance(persisted_turns, list) and persisted_turns:
            return [set(t) for t in persisted_turns[-ROTATION_WINDOW_TURNS:] if t]
        legacy_ids = persisted_recent.get("examples")
        if isinstance(legacy_ids, set) and legacy_ids:
            return [set(legacy_ids)]
        return []

    def _record_drawn_turn(self, history_key: tuple[str, str], sample_ids: list[str]) -> None:
        if not sample_ids:
            return
        hist = self._turn_history.get(history_key)
        if hist is None:
            hist = deque(maxlen=ROTATION_WINDOW_TURNS)
            self._turn_history[history_key] = hist
        hist.append(set(sample_ids))
        self._turn_seq[history_key] = self._turn_seq.get(history_key, 0) + 1

    def _rotate_samples(
        self,
        *,
        scope: str,
        history_key: tuple[str, str],
        candidates: list[dict],
        persisted_recent: dict,
        query: str,
        target: int = TARGET_ROTATED_SAMPLES,
    ) -> list[dict]:
        """Draw 2-3 diverse group samples while excluding the last 3 turns' drawn sample_ids."""
        if not candidates:
            return []
        recent_turns = self._recent_turn_sets(history_key, persisted_recent)
        seq = self._turn_seq.get(history_key, 0)
        q_seed = query[:48]
        h_key = history_key[1]
        seed_prefix = f"{scope}|{h_key}|{seq}|{q_seed}|".encode()

        def _rank_key(cand: dict):
            tier = int(round(cand["score"] * 2.0))
            jitter = zlib.crc32(cand["sample_id"].encode(), zlib.crc32(seed_prefix))
            return (-tier, jitter, cand["sample_id"])

        tiers_to_try: list[set[str]] = []
        for k in (3, 2, 1, 0):
            excluded = set().union(*recent_turns[-k:]) if k > 0 and recent_turns else set()
            if not tiers_to_try or excluded != tiers_to_try[-1]:
                tiers_to_try.append(excluded)

        chosen: list[dict] = []
        chosen_ids: set[str] = set()
        seen_texts: set[str] = set()
        seen_openings: set[str] = set()
        seen_sources: dict[str, int] = {}

        def _pick_from(pool: list[dict], *, prefer_diverse: bool):
            # Only rank the top score-tier slice (up to 64 items) to avoid hashing 600+ low-tier candidates.
            if len(pool) > 64:
                max_tier = max(int(round(c["score"] * 2.0)) for c in pool)
                top_slice = [c for c in pool if int(round(c["score"] * 2.0)) >= max_tier - 3]
                if len(top_slice) < 32:
                    top_slice = sorted(pool, key=lambda c: c["score"], reverse=True)[:64]
                ordered = sorted(top_slice, key=_rank_key)
            else:
                ordered = sorted(pool, key=_rank_key)
            for cand in ordered:
                if len(chosen) >= target:
                    break
                sid = cand["sample_id"]
                if sid in chosen_ids:
                    continue
                payload = cand["payload"]
                norm_text = cand["norm_text"]
                if norm_text in seen_texts:
                    continue
                opening = cand["opening"]
                src = payload.get("source", "")
                if prefer_diverse:
                    if opening and opening in seen_openings:
                        continue
                    if seen_sources.get(src, 0) >= 2 and len(pool) > target:
                        continue
                chosen.append(payload)
                chosen_ids.add(sid)
                seen_texts.add(norm_text)
                if opening:
                    seen_openings.add(opening)
                seen_sources[src] = seen_sources.get(src, 0) + 1

        for excluded in tiers_to_try:
            eligible = [c for c in candidates if c["sample_id"] not in excluded and c["sample_id"] not in chosen_ids]
            if not eligible:
                continue
            _pick_from(eligible, prefer_diverse=True)
            if len(chosen) < target:
                _pick_from(eligible, prefer_diverse=False)
            if len(chosen) >= min(target, len(candidates)):
                break

        return chosen[:target]

    def context(self, *, scope, persona, member, persona_id="", scene=None, action="", query="", frozen=None, **_):
        e = self.engine
        logical_pid = (
            e.resolve_persona_id(scope, persona, persona_id=persona_id)
            if hasattr(e, "resolve_persona_id")
            else clean_persona_id(persona_id)
        )
        result = {
            "schema_version": 1,
            "scope": scope,
            "persona": persona,
            "member": member,
            "items": [],
            "versions": [],
        }
        if logical_pid:
            result["persona_id"] = logical_pid
        if not self.enabled(scope, persona, persona_id=logical_pid):
            return result
        # This integration uses the dedicated wording selector for both reply paths.
        # Do not reintroduce unrelated raw examples via general style rotation.
        if e.config.get("situational_only"):
            return result
        now = time.time()
        if hasattr(e, "_entries_for_logical_persona"):
            style_candidates = e._entries_for_logical_persona(
                scope, persona, persona_id=logical_pid, categories=("expression_style",)
            )
        else:
            style_candidates = e._entries_for(scope, persona) if hasattr(e, "_entries_for") else e.cache
        style_rows = [
            r
            for r in style_candidates
            if r["scope"] == scope
            and r["category"] == "expression_style"
            and r.get("expression_policy") == 1
            and not any(e.is_privacy_muted(scope, uid) for uid in r.get("source_uids", ()))
            and not r["member"]
            and r["active"]
            and r["expires"] > now
        ]
        if not style_rows:
            return result
        pair_entries = (
            e._entries_for_logical_persona(scope, persona, persona_id=logical_pid, categories=_POOL_CATEGORIES)
            if hasattr(e, "_entries_for_logical_persona")
            else style_candidates
        )

        pair_entries = [r for r in pair_entries
                        if not any(e.is_privacy_muted(scope, uid) for uid in r.get("source_uids", ()))]
        logical_key = logical_pid or persona
        history_key = (scope, logical_key)
        recent = self.recent.get(history_key) or self.recent.get((scope, persona)) or {}
        if recent.get("expires", 0) < now:
            recent = {}

        if frozen is not None:
            if not isinstance(frozen, dict):
                return result
            row = next(
                (
                    r
                    for r in style_rows
                    if r["proposal_id"] == frozen.get("source_id") and r["revision"] == frozen.get("revision")
                ),
                None,
            )
            if row is None:
                return result
            selection = frozen.get("selection", {})
            if not isinstance(selection, dict):
                return result
            mode = selection.get("mode")
            if mode not in {"casual", "playful", "wording", "closing"}:
                return result
            trait_ids = selection.get("trait_ids", [])
            raw_sample_ids = (
                selection.get("sample_ids") if "sample_ids" in selection else selection.get("example_ids", [])
            )
            if (
                not isinstance(trait_ids, list)
                or not isinstance(raw_sample_ids, list)
                or len(trait_ids) > 3
                or len(raw_sample_ids) > MAX_ROTATED_SAMPLES
            ):
                return result
            traits_by_id = {t["id"]: t for t in row["value"]["traits"]}
            if any(tid not in traits_by_id for tid in trait_ids) or len(trait_ids) != len(set(trait_ids)):
                return result
            traits = [traits_by_id[tid] for tid in trait_ids]
            if len(raw_sample_ids) != len(set(raw_sample_ids)):
                return result
            if raw_sample_ids:
                pool = self._get_or_build_sample_pool(
                    scope=scope,
                    logical_key=logical_key,
                    primary_row=row,
                    style_rows=style_rows,
                    pair_entries=pair_entries,
                )
                by_sid = pool["by_sample_id"]
                is_muted = getattr(e, "is_privacy_muted", None)
                examples = []
                for sid in raw_sample_ids:
                    rec = by_sid.get(sid)
                    if rec is None or rec["expires"] <= now:
                        return result
                    if rec["member"] and callable(is_muted) and is_muted(scope, rec["member"]):
                        return result
                    examples.append(rec["payload"])
            else:
                examples = []
            sample_ids = list(raw_sample_ids)
        else:
            mode = usage_mode(scene, action, query)
            if mode == "careful":
                return result
            row = max(
                style_rows,
                key=lambda r: (
                    1 if r["persona"] in {persona, logical_pid} else 0,
                    float(r.get("state_updated_at") or 0.0),
                    int(r["revision"]),
                    len((r.get("value") or {}).get("examples") or ()),
                ),
            )
            penalized = any(
                r["category"] == "expression_adjustment"
                and r["scope"] == scope
                and r["active"]
                and r["expires"] > now
                and r["value"]["target_id"] == row["proposal_id"]
                and r["value"]["target_revision"] == row["revision"]
                for r in pair_entries
            )
            traits = []
            for t in row["value"]["traits"]:
                if t["kind"] in PLAYFUL_ONLY_KINDS and mode != "playful":
                    continue
                if mode == "wording" and t["kind"] != "punctuation":
                    continue
                if mode == "closing" and t["kind"] not in {"length", "ending"}:
                    continue
                if t.get("marker") and t.get("marker") in recent.get("markers", set()):
                    continue
                traits.append(t)
            basics = [t for t in traits if t["kind"] in BASIC_KINDS]
            voices = [t for t in traits if t not in basics]
            if voices and mode in {"casual", "playful"}:
                offset = int(digest([scope, logical_key, query])[:8], 16) % len(voices)
                voices = voices[offset:] + voices[:offset]
                traits = basics[:2] + voices[:1]
            traits = traits[: 1 if penalized else 3]
            if mode in {"closing", "wording"} or penalized:
                examples = []
            else:
                pool = self._get_or_build_sample_pool(
                    scope=scope,
                    logical_key=logical_key,
                    primary_row=row,
                    style_rows=style_rows,
                    pair_entries=pair_entries,
                )
                candidates = self._score_cached_pool(
                    scope=scope,
                    pool=pool,
                    scene=scene,
                    mode=mode,
                    query=query,
                    now=now,
                    recent_markers=recent.get("markers", set()),
                )
                examples = self._rotate_samples(
                    scope=scope,
                    history_key=history_key,
                    candidates=candidates,
                    persisted_recent=recent,
                    query=query,
                    target=TARGET_ROTATED_SAMPLES,
                )
            trait_ids = [t["id"] for t in traits]
            sample_ids = [v["sample_id"] for v in examples]

        if not traits:
            return result

        total_budget = e.reply_projection_budget() if hasattr(e, "reply_projection_budget") else 6000
        if frozen is None and hasattr(e, "_turn_budget_remaining"):
            cap = min(3200, e._turn_budget_remaining(scope, persona, member, query, include_scene=True))
        else:
            cap = min(3200, total_budget)

        def _build_item(ex_list: list[dict], sid_list: list[str]) -> dict:
            val = {
                "mode": mode,
                "guidance": "；".join(t["guidance"] for t in traits)[:800],
                "traits": [{"id": t["id"], "kind": t["kind"], "marker": t["marker"]} for t in traits],
                "examples": ex_list,
                "rotated_sample_ids": sid_list,
            }
            return {
                "source_id": row["proposal_id"],
                "revision": row["revision"],
                "member": "",
                "category": "expression_style",
                "source_umo": scope,
                "source_uids": row.get("source_uids", []),
                "provenance_complete": row.get("provenance_complete", False),
                "expires": row["expires"],
                "value": val,
                "selection": {
                    "mode": mode,
                    "trait_ids": trait_ids,
                    "example_ids": sid_list,
                    "sample_ids": sid_list,
                },
            }

        def _wire_len(pkt: dict) -> int:
            return len(json.dumps(pkt, ensure_ascii=False, allow_nan=False))

        item = _build_item(examples, sample_ids)
        if frozen is None:
            while examples and (
                len(encode(item)) > cap
                or _wire_len({**result, "items": [item], "versions": [row["proposal_id"]]}) > MAX_PACKET_CHARS
            ):
                examples = examples[:-1]
                sample_ids = sample_ids[:-1]
                item = _build_item(examples, sample_ids)

        packet_len = _wire_len({**result, "items": [item], "versions": [row["proposal_id"]]})
        if len(encode(item)) <= cap and packet_len <= MAX_PACKET_CHARS:
            result["items"], result["versions"] = [item], [row["proposal_id"]]
            if frozen is None and sample_ids:
                self._record_drawn_turn(history_key, sample_ids)
        return result

    async def analyze(self, scope, persona):
        e = self.engine
        if not e.store.expressions.own_ids(scope):
            return  # Wait for the first verified account after startup.
        logical_pid = e.resolve_persona_id(scope, persona) if hasattr(e, "resolve_persona_id") else ""
        storage_key = logical_pid or persona
        aliases = e.persona_aliases(scope, persona, persona_id=logical_pid) if hasattr(e, "persona_aliases") else {persona}
        if not self.enabled(scope, persona, persona_id=logical_pid):
            return
        async with e.operation("expression_analysis", scope):
            async with e.lock:
                if not self.enabled(scope, persona, persona_id=logical_pid):
                    return
                token = e.scope_token(scope)
                recent_key_fn = getattr(e, "_expression_recent_key", None)
                self.recent = await asyncio.to_thread(e.store.expressions.recent, recent_key_fn)
            await self.review_pending(scope, persona, token)
            if e.config.get("situational_only"):
                await self.refresh_frequency(scope, persona, logical_pid, aliases, token)
            sample_revision = self._frequency_revision
            sample, parents, frontier = await asyncio.to_thread(
                e.store.expressions.sample, scope, persona, aliases
            )
            muted = {uid for uid in {u for r in [*sample, *parents] for u in source_members(r)}
                     if e.is_privacy_muted(scope, uid)}
            if muted:
                sample = [r for r in sample if muted.isdisjoint(source_members(r))]
                quoted = {r["context"].get("reply_to") for r in sample}
                parents = [r for r in parents if muted.isdisjoint(source_members(r)) and r["message_id"] in quoted]
            stats = group_statistics(sample)
            if sample_revision == self._frequency_revision and token == e.scope_token(scope):
                key = (scope, storage_key)
                # At most six members x ten messages. Keep days only, never the source content.
                self.panel_samples[key] = (int(time.time()), tuple(
                    (r["member"], int(r["timestamp"] // 86400)) for r in sample
                ))
                self.panel_samples.move_to_end(key)
                if len(self.panel_samples) > _SAMPLE_POOL_CACHE_MAX:
                    self.panel_samples.popitem(last=False)
            if stats["messages"] < 30 or stats["members"] < 3 or stats["days"] < 2:
                return
            async with e.lock:
                if not self.enabled(scope, persona, persona_id=logical_pid) or token != e.scope_token(scope):
                    return
                reserved_at = time.time()
                if not await e.review_write(lambda: e.store.expressions.reserve(scope, storage_key, frontier, reserved_at)):
                    return
            evidence = sample + [p for p in parents if p["id"] not in {s["id"] for s in sample}]

            def public_source(row):
                return project_event_for_model(row, include_scope=False)

            data = {
                "scope": scope,
                "sample": [public_source(r) for r in sample],
                "parents": [public_source(r) for r in parents],
                "statistics": stats,
            }
            submitted = evidence
            char_ctx = await asyncio.to_thread(e.character_context_for, scope, persona)
            if e.config.get("situational_only"):
                instruction = format_system_prompt(ANALYZE_PHRASES, char_ctx)
            else:
                pair_entries = (
                    e._entries_for_logical_persona(scope, persona, persona_id=logical_pid, categories=("expression_style",))
                    if hasattr(e, "_entries_for_logical_persona")
                    else e.cache
                )
                data["current"] = [
                    r["value"] for r in pair_entries
                    if r["scope"] == scope and r["category"] == "expression_style"
                    and r["active"] and r["expires"] > time.time()
                    and not any(e.is_privacy_muted(scope, uid) for uid in r.get("source_uids", ()))
                ][:1]
                feedback = await asyncio.to_thread(e.store.scenes.adjustment_evidence, scope, persona, aliases)
                data["feedback"] = [f["context"]["scene_feedback"]["kind"] for f in feedback[:10]]
                submitted = [*evidence, *feedback[:10]]
                instruction = format_system_prompt(ANALYZE_STYLE, char_ctx)
            try:
                output = await e.invoke_model(
                    "analysis_provider",
                    instruction,
                    data,
                    lambda: self.enabled(scope, persona, persona_id=logical_pid)
                    and token == e.scope_token(scope)
                    and self.sources_allowed(scope, submitted)
                    and not e.store.source_withdrawals.has_withdrawn(scope, submitted),
                )
            finally:
                withdrawn = (not self.sources_allowed(scope, submitted)
                             or e.store.source_withdrawals.has_withdrawn(scope, submitted))
                if withdrawn:
                    await e.review_write(
                        lambda: e.store.expressions.release_reservation(scope, storage_key, frontier, reserved_at)
                    )
            if withdrawn:
                return
            if not isinstance(output, dict) or set(output) != {"style"}:
                raise ValueError("invalid expression analysis response")
            if output["style"] is None:
                return
            if not isinstance(output["style"], dict):
                raise ValueError("invalid expression style object")
            value = {**output["style"], "sample_ids": [r["id"] for r in sample]}
            offered_traits = value.get("traits", [])
            if not isinstance(offered_traits, list) or len(offered_traits) > 6:
                raise ValueError("invalid expression traits")
            accepted = []
            for trait in offered_traits:
                try:
                    validate_style({"sample_ids": value["sample_ids"], "traits": [trait], "example_ids": []}, evidence)
                    accepted.append(trait)
                except (ValueError, TypeError, KeyError):
                    continue
            value["traits"] = accepted
            offered = value.pop("expressions", [])
            if not isinstance(offered, list) or len(offered) > 12:
                raise ValueError("invalid situational expression list")
            sample_by_id = {row["id"]: row for row in sample}
            identities = {row["member"] for row in evidence}
            for row in evidence:
                identities.update(row.get("context", {}).get("identity_tokens", ()))
            pairs = {}
            for row in offered:
                try:
                    pair = validate_expression(row, sample_by_id, identities)
                except (TypeError, ValueError, KeyError):
                    continue
                pairs.setdefault(pair["phrase"], pair)
            if pairs:
                value["expressions"] = list(pairs.values())
            if not accepted and not pairs:
                return
            offered_examples = value.get("example_ids", [])
            if not isinstance(offered_examples, list) or len(offered_examples) > 6:
                raise ValueError("invalid expression example list")
            allowed_examples = {r["id"] for r in sample if len(r["text"]) <= 160}
            clean_offered = list(dict.fromkeys(i for i in offered_examples if isinstance(i, str) and i in allowed_examples))
            value["example_ids"] = _auto_select_style_examples(sample, accepted, clean_offered) if accepted else []
            basic = [t for t in accepted if t["kind"] in BASIC_KINDS]
            variants = []
            if e.config.get("situational_only"):
                if not pairs:
                    return
                variants.append({"sample_ids": value["sample_ids"], "expressions": value["expressions"],
                                 "traits": [], "example_ids": []})
            elif pairs:
                variants.append(value)
            else:
                if basic:
                    variants.append({**value, "traits": basic, "example_ids": value["example_ids"][:3]})
                if len(basic) != len(accepted) or len(value["example_ids"]) > 3:
                    variants.append(value)
            if not variants:
                raise ValueError("no supported expression traits")
            reviewed = []
            for variant in variants:
                raw = {
                    "category": "expression_style",
                    "key": "group_expression_style",
                    "member": "",
                    "value": variant,
                    "evidence_ids": [r["id"] for r in evidence],
                    "reason": (f"按成员均衡抽样，核实了 {len(pairs)} 种情境说法。"
                               if pairs else f"按成员均衡抽样，过滤了 {len(offered_traits)-len(accepted)} 项缺少证据的建议。"),
                    "days": 30,
                }
                proposal = candidate(raw, evidence, None)
                async with e.lock:
                    if not self.enabled(scope, persona, persona_id=logical_pid) or token != e.scope_token(scope):
                        return
                    p = await e.review_write(
                        lambda: e.store.propose(proposal, e.mode("expression_style"), "llm:expression-analysis")
                    )
                if p["state"] == "pending":
                    try:
                        p = await e.review(p["id"], expected_updated=p["updated"], defer_apply=True, automatic=True)
                    except Exception as exc:
                        e.last_error = type(exc).__name__
                reviewed.append(p)
            if self.enabled(scope, persona, persona_id=logical_pid) and token == e.scope_token(scope) and e.mode("expression_style") == "llm":
                approved = [p for p in reviewed if p["state"] in {"reviewed", "applied"} and llm_approved(p)]
                chosen = approved[-1] if approved else None
                if chosen and chosen["state"] == "reviewed":
                    await e.action(chosen["id"], "approve", "system:expression-reviewed", chosen["updated"])
                if chosen:
                    for p in reviewed:
                        if p["id"] != chosen["id"] and p["state"] in {"pending", "reviewed"}:
                            await e.action(
                                p["id"],
                                "reject",
                                "system:expression-superseded",
                                p["updated"],
                                "本轮选择另一已审查版本；保留本候选审查记录，不再自动覆盖。",
                            )

    async def review_pending(self, scope, persona, token):
        e = self.engine
        logical_pid = e.resolve_persona_id(scope, persona) if hasattr(e, "resolve_persona_id") else ""
        aliases = e.persona_aliases(scope, persona, persona_id=logical_pid) if hasattr(e, "persona_aliases") else {persona}
        await e.scenes.propose_adjustments(scope, persona, token, expression=True)
        rows = await asyncio.to_thread(
            e.store.pending_proposals_by_categories, scope, persona, EXPRESSION_CATEGORIES, 64, aliases
        )
        pending_ids = []
        for p in rows[:8]:
            if not self.enabled(scope, persona, persona_id=logical_pid) or token != e.scope_token(scope):
                break
            if not self.sources_allowed(scope, p.get("evidence", ())):
                continue
            current = next((r for r in e.cache if r["id"] == p["entry_id"]), None)
            if p["category"] == "expression_style" and (current["revision"] if current else 0) != p["base_revision"]:
                await e.action(p["id"], "reject", "system:stale-expression", p["updated"], "已有较新的表达版本，等待新证据生成。")
                continue
            if p["state"] == "reviewed":
                if p["mode"] == "llm" and e.mode(p["category"]) == "llm" and llm_approved(p):
                    await e.action(p["id"], "approve", "system:expression-review", p["updated"])
            elif not e.automatic_review_waiting(p, time.time()):
                pending_ids.append(p["id"])
        if pending_ids and self.enabled(scope, persona, persona_id=logical_pid) and token == e.scope_token(scope):
            await e.review_batch(
                pending_ids,
                valid=lambda: self.enabled(scope, persona, persona_id=logical_pid) and token == e.scope_token(scope),
                automatic=True,
            )
