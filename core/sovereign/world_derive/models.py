"""Domain dataclasses and normalization helpers for Character World v2."""

from __future__ import annotations

import math
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any


def new_uid(prefix: str = "") -> str:
    token = uuid.uuid4().hex[:12]
    return f"{prefix}{token}" if prefix else token


def as_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        parts: list[str] = []
        for chunk in value.replace("|", "\n").replace("，", ",").split("\n"):
            for item in chunk.split(","):
                if cleaned := item.strip():
                    parts.append(cleaned)
        return parts
    if isinstance(value, (list, tuple, set)):
        return [str(x).strip() for x in value if str(x or "").strip()]
    text = str(value).strip()
    return [text] if text else []


def compute_decayed_heat(
    heat_score: float,
    last_reinforced_at: float,
    now: float,
    half_life_days: float = 6.0,
) -> float:
    hl_seconds = max(3600.0, float(half_life_days) * 86400.0)
    elapsed = max(0.0, float(now) - float(last_reinforced_at))
    base = max(0.0, float(heat_score))
    return round(base * (0.5 ** (elapsed / hl_seconds)), 4)


def clean_float(value: Any, low: float, high: float, default: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    fval = float(value)
    if not math.isfinite(fval):
        return default
    return max(low, min(high, fval))


# ---------------- Persona Clock & Narrative ----------------


@dataclass(slots=True)
class PersonaClockState:
    """Single unified persona clock & narrative state machine."""

    persona_id: str
    state: str = "awake"  # awake | busy | idle | sleep
    activity_code: str = "resting"
    activity_label: str = "休息"
    mood: str = "平静"
    location: str = "小屋"
    outfit: str = "日常便服"
    summary: str = ""
    quiet_hours: str = "00:00-08:00"
    timezone: str = "Asia/Shanghai"
    busy_until: float = 0.0
    last_interaction_at: float = 0.0
    last_idle_read_at: float = 0.0
    plan_date: str = ""
    daily_plan: list[dict[str, Any]] = field(default_factory=list)
    agenda: list[dict[str, Any]] = field(default_factory=list)
    subjective_state: str = ""
    body: dict[str, Any] = field(default_factory=dict)
    growth: dict[str, Any] = field(default_factory=dict)
    timeline_keyframes: list[dict[str, Any]] = field(default_factory=list)
    revision: int = 1
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PersonaClockState:
        return cls(
            persona_id=str(data.get("persona_id") or "default"),
            state=str(data.get("state") or "awake"),
            activity_code=str(data.get("activity_code") or "resting"),
            activity_label=str(data.get("activity_label") or "休息"),
            mood=str(data.get("mood") or "平静"),
            location=str(data.get("location") or "小屋"),
            outfit=str(data.get("outfit") or "日常便服"),
            summary=str(data.get("summary") or ""),
            quiet_hours=str(data.get("quiet_hours") or "00:00-08:00"),
            timezone=str(data.get("timezone") or "Asia/Shanghai"),
            busy_until=float(data.get("busy_until") or 0.0),
            last_interaction_at=float(data.get("last_interaction_at") or 0.0),
            last_idle_read_at=float(data.get("last_idle_read_at") or 0.0),
            plan_date=str(data.get("plan_date") or ""),
            daily_plan=list(data.get("daily_plan") or []) if isinstance(data.get("daily_plan"), list) else [],
            agenda=list(data.get("agenda") or []) if isinstance(data.get("agenda"), list) else [],
            subjective_state=str(data.get("subjective_state") or ""),
            body=dict(data.get("body") or {}) if isinstance(data.get("body"), dict) else {},
            growth=dict(data.get("growth") or {}) if isinstance(data.get("growth"), dict) else {},
            timeline_keyframes=list(data.get("timeline_keyframes") or []) if isinstance(data.get("timeline_keyframes"), list) else [],
            revision=int(data.get("revision") or 1),
            updated_at=float(data["updated_at"]) if data.get("updated_at") is not None else time.time(),
        )


@dataclass(slots=True)
class LifeEvent:
    event_id: str = field(default_factory=lambda: new_uid("ev_"))
    persona_id: str = "default"
    kind: str = "observation"
    title: str = ""
    detail: str = ""
    cause_event_id: str = ""
    fact_kind: str = "fiction"
    occurred_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class OutreachIntent:
    intent_id: str = field(default_factory=lambda: new_uid("out_"))
    persona_id: str = "default"
    target_umo: str = ""
    topic: str = ""
    draft_text: str = ""
    status: str = "pending"  # pending | claimed | sent | cancelled | expired
    source_event_id: str = ""
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class CreativeProject:
    project_id: str = field(default_factory=lambda: new_uid("proj_"))
    persona_id: str = "default"
    title: str = ""
    outline: str = ""
    status: str = "active"  # active | paused | completed
    stage: str = "outline"  # outline | draft | revision | ready | completed | commitment
    kind: str = "story"  # story | commitment
    carrier_name: str = ""
    target_parts: int = 3
    parts: list[dict[str, Any]] = field(default_factory=list)
    chapters: list[dict[str, Any]] = field(default_factory=list)
    revision: int = 1
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CreativeProject:
        raw = data if isinstance(data, dict) else {}
        return cls(
            project_id=str(raw.get("project_id") or raw.get("id") or new_uid("proj_")),
            persona_id=str(raw.get("persona_id") or "default"),
            title=str(raw.get("title") or ""),
            outline=str(raw.get("outline") or ""),
            status=str(raw.get("status") or "active"),
            stage=str(raw.get("stage") or "outline"),
            kind=str(raw.get("kind") or ("commitment" if str(raw.get("stage") or "") == "commitment" else "story")),
            carrier_name=str(raw.get("carrier_name") or ""),
            target_parts=max(1, int(raw.get("target_parts") or 3)),
            parts=list(raw.get("parts") or []) if isinstance(raw.get("parts"), list) else [],
            chapters=list(raw.get("chapters") or raw.get("chapters_json") or []) if isinstance(raw.get("chapters") or raw.get("chapters_json"), list) else [],
            revision=int(raw.get("revision") or 1),
            created_at=float(raw.get("created_at") or time.time()),
            updated_at=float(raw.get("updated_at") or time.time()),
        )


# ---------------- Persona Cards & WorldBook ----------------


@dataclass(slots=True)
class CharacterCard:
    id: str = field(default_factory=lambda: new_uid("card_"))
    name: str = "未命名角色"
    description: str = ""
    personality: str = ""
    scenario: str = ""
    first_mes: str = ""
    mes_example: str = ""
    system_prompt: str = ""
    post_history_instructions: str = ""
    group_addendum: str = ""
    tags: list[str] = field(default_factory=list)
    linked_book_id: str = ""
    persona_id: str = ""
    source: str = "plugin"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CharacterCard:
        raw = data if isinstance(data, dict) else {}
        return cls(
            id=str(raw.get("id") or new_uid("card_")),
            name=str(raw.get("name") or "未命名角色").strip() or "未命名角色",
            description=str(raw.get("description") or "").strip(),
            personality=str(raw.get("personality") or "").strip(),
            scenario=str(raw.get("scenario") or "").strip(),
            first_mes=str(raw.get("first_mes") or raw.get("first_message") or "").strip(),
            mes_example=str(raw.get("mes_example") or raw.get("example_dialogue") or "").strip(),
            system_prompt=str(raw.get("system_prompt") or "").strip(),
            post_history_instructions=str(raw.get("post_history_instructions") or "").strip(),
            group_addendum=str(raw.get("group_addendum") or "").strip(),
            tags=as_str_list(raw.get("tags")),
            linked_book_id=str(raw.get("linked_book_id") or "").strip(),
            persona_id=str(raw.get("persona_id") or "").strip(),
            source=str(raw.get("source") or "plugin").strip(),
            created_at=float(raw.get("created_at") or time.time()),
            updated_at=float(raw.get("updated_at") or time.time()),
        )


@dataclass(slots=True)
class WorldEntry:
    uid: str = field(default_factory=lambda: new_uid("ent_"))
    name: str = ""
    keys: list[str] = field(default_factory=list)
    secondary_keys: list[str] = field(default_factory=list)
    content: str = ""
    scenarios: list[str] = field(default_factory=list)
    behavior: str = ""
    constant: bool = False
    enabled: bool = True
    priority: int = 100
    case_sensitive: bool = False
    match_whole_word: bool = False
    selective: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorldEntry:
        raw = data if isinstance(data, dict) else {}
        return cls(
            uid=str(raw.get("uid") or raw.get("id") or new_uid("ent_")),
            name=str(raw.get("name") or raw.get("comment") or raw.get("title") or "").strip(),
            keys=as_str_list(raw.get("keys", raw.get("key", []))),
            secondary_keys=as_str_list(raw.get("secondary_keys", raw.get("keysecondary", []))),
            content=str(raw.get("content") or raw.get("text") or "").strip(),
            scenarios=as_str_list(raw.get("scenarios", raw.get("scenario", []))),
            behavior=str(raw.get("behavior") or "").strip(),
            constant=bool(raw.get("constant", False)),
            enabled=not bool(raw.get("disable", False)) if "enabled" not in raw else bool(raw.get("enabled", True)),
            priority=int(raw.get("priority", raw.get("order", raw.get("insertion_order", 100)))),
            case_sensitive=bool(raw.get("case_sensitive", False)),
            match_whole_word=bool(raw.get("match_whole_word", False)),
            selective=bool(raw.get("selective", False)),
        )

    def display_name(self) -> str:
        return self.name or ("/".join(self.keys[:3]) if self.keys else self.uid)


@dataclass(slots=True)
class WorldBook:
    id: str = field(default_factory=lambda: new_uid("wb_"))
    name: str = "未命名世界书"
    description: str = ""
    enabled: bool = True
    auto_scenario: bool = True
    entries: list[WorldEntry] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "enabled": self.enabled,
            "auto_scenario": self.auto_scenario,
            "entries": [e.to_dict() for e in self.entries],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> WorldBook:
        raw = data if isinstance(data, dict) else {}
        entries_raw = raw.get("entries", [])
        entries: list[WorldEntry] = []
        if isinstance(entries_raw, dict):
            for k, v in entries_raw.items():
                if isinstance(v, dict):
                    e = WorldEntry.from_dict(v)
                    if not str(v.get("uid") or v.get("id") or "").strip():
                        e.uid = str(k)
                    entries.append(e)
        elif isinstance(entries_raw, list):
            entries = [WorldEntry.from_dict(i) for i in entries_raw if isinstance(i, dict)]
        return cls(
            id=str(raw.get("id") or new_uid("wb_")),
            name=str(raw.get("name") or raw.get("title") or "未命名世界书").strip() or "未命名世界书",
            description=str(raw.get("description") or "").strip(),
            enabled=bool(raw.get("enabled", True)),
            auto_scenario=bool(raw.get("auto_scenario", True)),
            entries=entries,
            created_at=float(raw.get("created_at") or time.time()),
            updated_at=float(raw.get("updated_at") or time.time()),
        )


# ---------------- Horizons (Per-Persona Isolated) ----------------


@dataclass(slots=True)
class HorizonSource:
    source_id: str = field(default_factory=lambda: new_uid("src_"))
    persona_id: str = "default"
    provider_id: str = "builtin:rss"
    source_kind: str = "rss"
    name: str = ""
    config: dict[str, Any] = field(default_factory=dict)
    cursor: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True
    cooldown_until: float = 0.0
    last_polled_at: float = 0.0
    last_error: str = ""
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class HorizonCandidate:
    candidate_id: str = field(default_factory=lambda: new_uid("cand_"))
    persona_id: str = "default"
    source_id: str = ""
    provider_id: str = ""
    source_kind: str = "rss"
    external_id: str = ""
    title: str = ""
    creator: str = ""
    summary: str = ""
    url: str = ""
    full_text: str = ""
    content_ready: bool = False
    status: str = "new"  # new | read | skipped
    published_at: float = field(default_factory=time.time)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class ReadingNote:
    note_id: str = field(default_factory=lambda: new_uid("note_"))
    persona_id: str = "default"
    candidate_id: str = ""
    source_kind: str = "rss"
    title: str = ""
    creator: str = ""
    digest: str = ""
    reflection: str = ""
    watch_mode: str = "metadata_only"
    review_state: str = "approved"  # pending_review | approved | rejected | held | revoked
    review_reason: str = ""
    fact_kind: str = "external_media"
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class StagedInterest:
    interest_id: str = field(default_factory=lambda: new_uid("int_"))
    persona_id: str = "default"
    topic: str = ""
    summary: str = ""
    heat_score: float = 1.0
    last_reinforced_at: float = field(default_factory=time.time)

    def to_dict(self, *, now: float | None = None, half_life_days: float = 6.0) -> dict[str, Any]:
        data = asdict(self)
        data["decayed_heat"] = compute_decayed_heat(
            self.heat_score, self.last_reinforced_at, time.time() if now is None else now, half_life_days
        )
        return data


@dataclass(slots=True)
class DiscussionTopic:
    topic_id: str = field(default_factory=lambda: new_uid("disc_"))
    persona_id: str = "default"
    group_id: str = ""
    note_id: str = ""
    topic: str = ""
    question: str = ""
    status: str = "open"  # open | used | dismissed
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
