"""Unified WAL SQLite store for Persona Clock, Worldbook, Map, Weather, Scenes, and Horizons."""

from __future__ import annotations

import hashlib
import sqlite3
import time
from pathlib import Path
from typing import Any

from ..sdk import SQLiteStore

from ..models import (
    CharacterCard,
    CreativeProject,
    DiscussionTopic,
    HorizonCandidate,
    HorizonSource,
    LifeEvent,
    OutreachIntent,
    PersonaClockState,
    ReadingNote,
    StagedInterest,
    WorldBook,
)
from .schema import SCHEMA_SQL, SCHEMA_V2_SQL, SCHEMA_V3_SQL, SCHEMA_V4_SQL, SCHEMA_V5_SQL


class WorldSQLiteStore(SQLiteStore):
    """Single SQLite store backing all Character World & Horizons features."""

    def __init__(self, db_path: str | Path, *, wall_now=None) -> None:
        self.wall_now = wall_now or time.time
        super().__init__(db_path, schema_version=5)
        self.init()

    def _apply_schema(self, conn: sqlite3.Connection, current_version: int) -> None:
        if current_version < 1:
            conn.executescript(SCHEMA_SQL)
        if current_version < 2:
            conn.executescript(SCHEMA_V2_SQL)
        if current_version < 3:
            conn.executescript(SCHEMA_V3_SQL)
        if current_version < 4:
            conn.executescript(SCHEMA_V4_SQL)
        if current_version < 5:
            conn.executescript(SCHEMA_V5_SQL)

    def get_config_overrides(self) -> dict[str, Any]:
        return {r["key"]: self.loads_json(r["value_json"], None) for r in self.fetchall("SELECT key, value_json FROM world_config")}

    def save_config_overrides(self, data: dict[str, Any]) -> None:
        now = time.time()
        with self.transaction() as conn:
            conn.execute("DELETE FROM world_config")
            conn.executemany(
                "INSERT INTO world_config VALUES (?, ?, ?)",
                [(str(k), self.dumps_json(v), now) for k, v in data.items()],
            )

    # ---- Persona Discovery ----

    def list_personas(self) -> list[str]:
        """Return all distinct non-empty persona_ids present across World & Horizons tables."""
        tables = (
            "persona_clock", "life_events", "character_cards", "world_maps", "room_scenes",
            "creative_projects", "horizon_sources", "horizon_books", "reading_notes",
            "staged_interests", "discussion_topics",
        )
        seen: list[str] = []
        seen_set: set[str] = set()
        for tbl in tables:
            for r in self.fetchall(f"SELECT DISTINCT persona_id FROM {tbl} WHERE persona_id != '' ORDER BY persona_id"):
                pid = str(r["persona_id"] or "").strip()
                if pid and pid not in seen_set:
                    seen_set.add(pid)
                    seen.append(pid)
        non_default = [p for p in seen if p != "default"]
        return non_default + (["default"] if "default" in seen_set else [])

    # ---- Persona Clock & Narrative ----

    def get_clock(self, persona_id: str, *, default_tz=None, default_quiet_hours=None) -> PersonaClockState:
        row = self.fetchone("SELECT state_json FROM persona_clock WHERE persona_id = ?", (persona_id,))
        if not row:
            state = PersonaClockState(persona_id=persona_id, updated_at=self.wall_now())
            if default_tz:
                state.timezone = default_tz
            if default_quiet_hours:
                state.quiet_hours = default_quiet_hours
            return state
        return PersonaClockState.from_dict(self.loads_json(row["state_json"], {"persona_id": persona_id}))

    def save_clock(self, clock: PersonaClockState, *, now: float | None = None) -> PersonaClockState:
        clock.updated_at = self.wall_now() if now is None else float(now)
        self.execute(
            "INSERT OR REPLACE INTO persona_clock(persona_id, state_json, updated_at) VALUES (?, ?, ?)",
            (clock.persona_id, self.dumps_json(clock.to_dict()), clock.updated_at),
        )
        return clock

    def add_life_event(self, event: LifeEvent) -> LifeEvent:
        self.execute(
            "INSERT INTO life_events VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                event.event_id, event.persona_id, event.kind, event.title, event.detail,
                event.cause_event_id, event.fact_kind, event.occurred_at, self.dumps_json(event.metadata),
            ),
        )
        return event

    def list_life_events(
        self, persona_id: str, *, kind: str = "", query: str = "", limit: int = 30, offset: int = 0
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM life_events WHERE persona_id = ?"
        params: list[Any] = [persona_id]
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        if query:
            like = f"%{query}%"
            sql += " AND (title LIKE ? OR detail LIKE ?)"
            params.extend([like, like])
        sql += " ORDER BY occurred_at DESC LIMIT ? OFFSET ?"
        params.extend([max(1, min(limit, 200)), max(0, int(offset))])
        rows = self.fetchall(sql, params)
        for r in rows:
            r["metadata"] = self.loads_json(r.pop("metadata_json", "{}"), {})
        return rows

    def count_life_events(self, persona_id: str, *, kind: str = "", query: str = "") -> int:
        sql = "SELECT COUNT(*) AS cnt FROM life_events WHERE persona_id = ?"
        params: list[Any] = [persona_id]
        if kind:
            sql += " AND kind = ?"
            params.append(kind)
        if query:
            like = f"%{query}%"
            sql += " AND (title LIKE ? OR detail LIKE ?)"
            params.extend([like, like])
        row = self.fetchone(sql, params)
        return int(row["cnt"]) if row else 0

    def delete_life_event(self, event_id: str) -> bool:
        return self.execute("DELETE FROM life_events WHERE event_id = ?", (event_id,)).rowcount > 0

    def delete_outreach(self, intent_id: str) -> bool:
        return self.execute("DELETE FROM outreach_intents WHERE intent_id = ?", (intent_id,)).rowcount > 0

    def delete_project(self, project_id: str) -> bool:
        return self.execute("DELETE FROM creative_projects WHERE project_id = ?", (project_id,)).rowcount > 0

    def save_postcard(self, item: dict[str, Any]) -> dict[str, Any]:
        self.execute(
            "INSERT OR REPLACE INTO postcards VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                item["postcard_id"], item["persona_id"], item.get("shot", "auto"), item.get("caption", ""),
                item.get("renderer", "svg_fallback"), item.get("mime", "image/png"),
                item["data_url"], float(item.get("created_at") or time.time()),
            ),
        )
        self.execute(
            """DELETE FROM postcards WHERE persona_id = ? AND postcard_id NOT IN (
               SELECT postcard_id FROM postcards WHERE persona_id = ? ORDER BY created_at DESC LIMIT 30)""",
            (item["persona_id"], item["persona_id"]),
        )
        return item

    def list_postcards(self, persona_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
        return self.fetchall(
            "SELECT * FROM postcards WHERE persona_id = ? ORDER BY created_at DESC LIMIT ?",
            (persona_id, max(1, min(limit, 50))),
        )

    def delete_postcard(self, postcard_id: str) -> bool:
        return self.execute("DELETE FROM postcards WHERE postcard_id = ?", (postcard_id,)).rowcount > 0

    def save_outreach(self, intent: OutreachIntent) -> OutreachIntent:
        self.execute(
            "INSERT OR REPLACE INTO outreach_intents VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                intent.intent_id, intent.persona_id, intent.target_umo, intent.topic,
                intent.draft_text, intent.status, intent.source_event_id, intent.created_at, intent.expires_at,
            ),
        )
        return intent

    def list_outreach(self, persona_id: str, *, status: str = "") -> list[dict[str, Any]]:
        if status:
            return self.fetchall(
                "SELECT * FROM outreach_intents WHERE persona_id = ? AND status = ? ORDER BY created_at DESC LIMIT 50",
                (persona_id, status),
            )
        return self.fetchall(
            "SELECT * FROM outreach_intents WHERE persona_id = ? ORDER BY created_at DESC LIMIT 50",
            (persona_id,),
        )

    def save_project(self, project: CreativeProject) -> CreativeProject:
        project.updated_at = time.time()
        self.execute(
            "INSERT OR REPLACE INTO creative_projects VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                project.project_id, project.persona_id, project.title, project.status,
                project.stage, self.dumps_json(project.to_dict()), project.updated_at,
            ),
        )
        return project

    def list_projects(self, persona_id: str) -> list[dict[str, Any]]:
        rows = self.fetchall(
            "SELECT project_json FROM creative_projects WHERE persona_id = ? ORDER BY updated_at DESC LIMIT 50",
            (persona_id,),
        )
        return [self.loads_json(r["project_json"], {}) for r in rows]

    def get_project(self, project_id: str) -> CreativeProject | None:
        row = self.fetchone("SELECT project_json FROM creative_projects WHERE project_id = ?", (project_id,))
        if not row:
            return None
        return CreativeProject.from_dict(self.loads_json(row["project_json"], {}))

    # ---- Character Cards & WorldBooks ----

    def save_card(self, card: CharacterCard) -> CharacterCard:
        card.updated_at = time.time()
        self.execute(
            "INSERT OR REPLACE INTO character_cards VALUES (?, ?, ?, ?, ?)",
            (card.id, card.persona_id, card.name, self.dumps_json(card.to_dict()), card.updated_at),
        )
        return card

    def list_cards(self) -> list[CharacterCard]:
        rows = self.fetchall("SELECT card_json FROM character_cards ORDER BY updated_at DESC")
        return [CharacterCard.from_dict(self.loads_json(r["card_json"], {})) for r in rows]

    @property
    def cards(self) -> dict[str, dict[str, Any]]:
        """Read-only card map for horizons world_bridge.discover_personas (card_id → card dict)."""
        return {c.id: {**c.to_dict(), "card_id": c.id} for c in self.list_cards()}

    def get_card(self, card_id: str) -> CharacterCard | None:
        row = self.fetchone("SELECT card_json FROM character_cards WHERE card_id = ?", (card_id,))
        return CharacterCard.from_dict(self.loads_json(row["card_json"], {})) if row else None

    def get_card_by_persona(self, persona_id: str) -> CharacterCard | None:
        row = self.fetchone(
            "SELECT card_json FROM character_cards WHERE persona_id = ? ORDER BY updated_at DESC LIMIT 1",
            (persona_id,),
        )
        return CharacterCard.from_dict(self.loads_json(row["card_json"], {})) if row else None

    def delete_card(self, card_id: str) -> bool:
        return self.execute("DELETE FROM character_cards WHERE card_id = ?", (card_id,)).rowcount > 0

    def save_worldbook(self, book: WorldBook) -> WorldBook:
        book.updated_at = time.time()
        self.execute(
            "INSERT OR REPLACE INTO worldbooks VALUES (?, ?, ?, ?, ?)",
            (book.id, book.name, int(book.enabled), self.dumps_json(book.to_dict()), book.updated_at),
        )
        return book

    def list_worldbooks(self) -> list[WorldBook]:
        rows = self.fetchall("SELECT book_json FROM worldbooks ORDER BY updated_at DESC")
        return [WorldBook.from_dict(self.loads_json(r["book_json"], {})) for r in rows]

    def get_worldbook(self, book_id: str) -> WorldBook | None:
        row = self.fetchone("SELECT book_json FROM worldbooks WHERE book_id = ?", (book_id,))
        return WorldBook.from_dict(self.loads_json(row["book_json"], {})) if row else None

    def delete_worldbook(self, book_id: str) -> bool:
        return self.execute("DELETE FROM worldbooks WHERE book_id = ?", (book_id,)).rowcount > 0

    # ---- Map, Weather, Room Scenes ----

    def get_map(self, persona_id: str) -> dict[str, Any] | None:
        row = self.fetchone("SELECT map_json FROM world_maps WHERE persona_id = ?", (persona_id,))
        return self.loads_json(row["map_json"], None) if row else None

    def save_map(self, persona_id: str, mode: str, revision: int, doc: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        self.execute(
            "INSERT OR REPLACE INTO world_maps VALUES (?, ?, ?, ?, ?)",
            (persona_id, mode, revision, self.dumps_json(doc), now),
        )
        return doc

    def get_weather_record(self, persona_id: str) -> tuple[dict[str, Any], dict[str, Any] | None]:
        row = self.fetchone("SELECT settings_json, snapshot_json FROM weather_cache WHERE persona_id = ?", (persona_id,))
        if not row:
            return {}, None
        return self.loads_json(row["settings_json"], {}), self.loads_json(row["snapshot_json"], None)

    def save_weather_record(self, persona_id: str, settings: dict[str, Any], snapshot: dict[str, Any]) -> None:
        self.execute(
            "INSERT OR REPLACE INTO weather_cache VALUES (?, ?, ?, ?)",
            (persona_id, self.dumps_json(settings), self.dumps_json(snapshot), time.time()),
        )

    def get_scene(self, persona_id: str) -> dict[str, Any] | None:
        row = self.fetchone("SELECT scene_json FROM room_scenes WHERE persona_id = ?", (persona_id,))
        return self.loads_json(row["scene_json"], None) if row else None

    def save_scene(self, persona_id: str, revision: int, state: dict[str, Any]) -> dict[str, Any]:
        self.execute(
            "INSERT OR REPLACE INTO room_scenes VALUES (?, ?, ?, ?)",
            (persona_id, revision, self.dumps_json(state), time.time()),
        )
        return state

    # ---- Horizons (Per-Persona Isolated) ----

    def save_horizon_source(self, src: HorizonSource) -> HorizonSource:
        self.execute(
            "INSERT OR REPLACE INTO horizon_sources VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                src.source_id, src.persona_id, src.provider_id, src.source_kind, src.name,
                self.dumps_json(src.config), self.dumps_json(src.cursor), int(src.enabled),
                src.cooldown_until, src.last_polled_at, src.last_error, src.created_at,
            ),
        )
        return src

    def list_horizon_sources(self, persona_id: str) -> list[HorizonSource]:
        rows = self.fetchall(
            "SELECT * FROM horizon_sources WHERE persona_id = ? ORDER BY created_at DESC",
            (persona_id,),
        )
        return [
            HorizonSource(
                source_id=r["source_id"], persona_id=r["persona_id"], provider_id=r["provider_id"],
                source_kind=r["source_kind"], name=r["name"],
                config=self.loads_json(r["config_json"], {}), cursor=self.loads_json(r["cursor_json"], {}),
                enabled=bool(r["enabled"]), cooldown_until=float(r["cooldown_until"]),
                last_polled_at=float(r["last_polled_at"]), last_error=r["last_error"], created_at=float(r["created_at"]),
            )
            for r in rows
        ]

    def get_horizon_source(self, source_id: str) -> HorizonSource | None:
        r = self.fetchone("SELECT * FROM horizon_sources WHERE source_id = ?", (source_id,))
        if not r:
            return None
        return HorizonSource(
            source_id=r["source_id"], persona_id=r["persona_id"], provider_id=r["provider_id"],
            source_kind=r["source_kind"], name=r["name"],
            config=self.loads_json(r["config_json"], {}), cursor=self.loads_json(r["cursor_json"], {}),
            enabled=bool(r["enabled"]), cooldown_until=float(r["cooldown_until"]),
            last_polled_at=float(r["last_polled_at"]), last_error=r["last_error"], created_at=float(r["created_at"]),
        )

    def delete_horizon_source(self, source_id: str) -> bool:
        return self.execute("DELETE FROM horizon_sources WHERE source_id = ?", (source_id,)).rowcount > 0

    def upsert_candidate(self, cand: HorizonCandidate) -> HorizonCandidate:
        self.execute(
            """INSERT INTO horizon_candidates VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(persona_id, source_id, external_id) DO UPDATE SET
               title=excluded.title, summary=excluded.summary,
               full_text=CASE WHEN excluded.full_text != '' THEN excluded.full_text ELSE horizon_candidates.full_text END,
               content_ready=MAX(horizon_candidates.content_ready, excluded.content_ready)""",
            (
                cand.candidate_id, cand.persona_id, cand.source_id, cand.provider_id, cand.source_kind,
                cand.external_id, cand.title, cand.creator, cand.summary, cand.url, cand.full_text,
                int(cand.content_ready), cand.status, cand.published_at, self.dumps_json(cand.meta),
            ),
        )
        return cand

    def list_candidates(self, persona_id: str, *, status: str = "new", limit: int = 30) -> list[HorizonCandidate]:
        sql = "SELECT * FROM horizon_candidates WHERE persona_id = ?"
        params: list[Any] = [persona_id]
        if status:
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY published_at DESC LIMIT ?"
        params.append(max(1, min(limit, 200)))
        rows = self.fetchall(sql, params)
        return [
            HorizonCandidate(
                candidate_id=r["candidate_id"], persona_id=r["persona_id"], source_id=r["source_id"],
                provider_id=r["provider_id"], source_kind=r["source_kind"], external_id=r["external_id"],
                title=r["title"], creator=r["creator"], summary=r["summary"], url=r["url"],
                full_text=r["full_text"], content_ready=bool(r["content_ready"]), status=r["status"],
                published_at=float(r["published_at"]), meta=self.loads_json(r["meta_json"], {}),
            )
            for r in rows
        ]

    def get_candidate(self, candidate_id: str) -> HorizonCandidate | None:
        r = self.fetchone("SELECT * FROM horizon_candidates WHERE candidate_id = ?", (candidate_id,))
        if not r:
            return None
        return HorizonCandidate(
            candidate_id=r["candidate_id"], persona_id=r["persona_id"], source_id=r["source_id"],
            provider_id=r["provider_id"], source_kind=r["source_kind"], external_id=r["external_id"],
            title=r["title"], creator=r["creator"], summary=r["summary"], url=r["url"],
            full_text=r["full_text"], content_ready=bool(r["content_ready"]), status=r["status"],
            published_at=float(r["published_at"]), meta=self.loads_json(r["meta_json"], {}),
        )

    def delete_candidate(self, candidate_id: str) -> bool:
        return self.execute("DELETE FROM horizon_candidates WHERE candidate_id = ?", (candidate_id,)).rowcount > 0

    def get_book_chapters_meta(self, book_id: str) -> dict[str, Any] | None:
        r = self.fetchone("SELECT * FROM horizon_books WHERE book_id = ?", (book_id,))
        if not r:
            return None
        chapters = self.loads_json(r["chapters_json"], [])
        return {
            "book_id": r["book_id"], "persona_id": r["persona_id"], "title": r["title"],
            "author": r["author"], "source_kind": r["source_kind"], "status": r["status"],
            "chapter_index": r["chapter_index"], "total_chapters": r["total_chapters"],
            "continuity": self.loads_json(r["continuity_json"], {}), "updated_at": r["updated_at"],
            "chapters_meta": [
                {"index": i, "label": str(ch.get("label") or f"第{i + 1}章"), "chars": len(str(ch.get("text") or ""))}
                for i, ch in enumerate(chapters) if isinstance(ch, dict)
            ],
        }

    def delete_book(self, book_id: str) -> bool:
        return self.execute("DELETE FROM horizon_books WHERE book_id = ?", (book_id,)).rowcount > 0

    def delete_note(self, note_id: str) -> bool:
        return self.execute("DELETE FROM reading_notes WHERE note_id = ?", (note_id,)).rowcount > 0

    def boost_interest(self, interest_id: str, *, delta: float = 0.8) -> dict[str, Any] | None:
        row = self.fetchone("SELECT * FROM staged_interests WHERE interest_id = ?", (interest_id,))
        if not row:
            return None
        now = time.time()
        new_heat = max(0.1, min(5.0, float(row["heat_score"]) + float(delta)))
        self.execute(
            "UPDATE staged_interests SET heat_score = ?, last_reinforced_at = ? WHERE interest_id = ?",
            (new_heat, now, interest_id),
        )
        return {**row, "heat_score": new_heat, "last_reinforced_at": now}

    def delete_interest(self, interest_id: str) -> bool:
        return self.execute("DELETE FROM staged_interests WHERE interest_id = ?", (interest_id,)).rowcount > 0

    def delete_discussion(self, topic_id: str) -> bool:
        return self.execute("DELETE FROM discussion_topics WHERE topic_id = ?", (topic_id,)).rowcount > 0

    def update_discussion(self, topic_id: str, *, topic: str | None = None, question: str | None = None, status: str | None = None) -> dict[str, Any] | None:
        row = self.fetchone("SELECT * FROM discussion_topics WHERE topic_id = ?", (topic_id,))
        if not row:
            return None
        new_topic = row["topic"] if topic is None else str(topic).strip()[:40]
        new_q = row["question"] if question is None else str(question).strip()[:120]
        new_st = row["status"] if status is None else str(status).strip()
        if new_st not in {"open", "used", "dismissed"}:
            raise ValueError(f"Unsupported discussion status: {new_st}")
        self.execute(
            "UPDATE discussion_topics SET topic = ?, question = ?, status = ? WHERE topic_id = ?",
            (new_topic, new_q, new_st, topic_id),
        )
        return {**row, "topic": new_topic, "question": new_q, "status": new_st}

    def set_candidate_status(self, candidate_id: str, status: str) -> None:
        self.execute("UPDATE horizon_candidates SET status = ? WHERE candidate_id = ?", (status, candidate_id))

    def save_book(self, persona_id: str, book: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        self.execute(
            "INSERT OR REPLACE INTO horizon_books VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                book["book_id"], persona_id, book["title"], book.get("author", ""),
                book.get("source_kind", "ebook"), book.get("status", "reading"),
                int(book.get("chapter_index", 0)), int(book.get("total_chapters", 0)),
                self.dumps_json(book.get("continuity", {})), self.dumps_json(book.get("chapters", [])), now,
            ),
        )
        return {**{k: v for k, v in book.items() if k != "chapters"}, "updated_at": now}

    def list_books(self, persona_id: str) -> list[dict[str, Any]]:
        """List book metadata WITHOUT loading large `chapters_json` blobs."""
        rows = self.fetchall(
            """SELECT book_id, persona_id, title, author, source_kind, status,
                      chapter_index, total_chapters, continuity_json, updated_at
               FROM horizon_books WHERE persona_id = ? ORDER BY updated_at DESC""",
            (persona_id,),
        )
        return [
            {
                "book_id": r["book_id"], "persona_id": r["persona_id"], "title": r["title"],
                "author": r["author"], "source_kind": r["source_kind"], "status": r["status"],
                "chapter_index": r["chapter_index"], "total_chapters": r["total_chapters"],
                "continuity": self.loads_json(r["continuity_json"], {}), "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    def get_book_chapter(self, book_id: str, chapter_index: int) -> dict[str, str] | None:
        row = self.fetchone("SELECT chapters_json FROM horizon_books WHERE book_id = ?", (book_id,))
        if not row:
            return None
        chapters = self.loads_json(row["chapters_json"], [])
        if 0 <= chapter_index < len(chapters) and isinstance(chapters[chapter_index], dict):
            return chapters[chapter_index]
        return None

    def update_book_progress(
        self, book_id: str, *, chapter_index: int, status: str, continuity: dict[str, Any]
    ) -> None:
        self.execute(
            "UPDATE horizon_books SET chapter_index = ?, status = ?, continuity_json = ?, updated_at = ? WHERE book_id = ?",
            (int(chapter_index), status, self.dumps_json(continuity), time.time(), book_id),
        )

    def get_note(self, persona_id: str, note_id: str) -> ReadingNote | None:
        row = self.fetchone(
            "SELECT * FROM reading_notes WHERE persona_id = ? AND note_id = ?",
            (persona_id, note_id),
        )
        return ReadingNote(**row) if row else None

    def prune_old_records(
        self, persona_id: str, *, max_events: int = 200, max_candidates: int = 200, max_discussions: int = 60
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                """DELETE FROM life_events WHERE persona_id = ? AND event_id NOT IN (
                   SELECT event_id FROM life_events WHERE persona_id = ? ORDER BY occurred_at DESC LIMIT ?)""",
                (persona_id, persona_id, max_events),
            )
            conn.execute(
                """DELETE FROM horizon_candidates WHERE persona_id = ? AND status != 'new' AND candidate_id NOT IN (
                   SELECT candidate_id FROM horizon_candidates WHERE persona_id = ? ORDER BY published_at DESC LIMIT ?)""",
                (persona_id, persona_id, max_candidates),
            )
            conn.execute(
                """DELETE FROM discussion_topics WHERE persona_id = ? AND topic_id NOT IN (
                   SELECT topic_id FROM discussion_topics WHERE persona_id = ? ORDER BY created_at DESC LIMIT ?)""",
                (persona_id, persona_id, max_discussions),
            )

    def apply_horizon(self, note: ReadingNote, log_id: str, revision: int, operation: str) -> dict:
        """Commit the bookmark, its feed entry and the receipt in one transaction."""
        pid = note.persona_id
        suffix = hashlib.sha256(self.dumps_json([pid, log_id]).encode()).hexdigest()
        entry_id = "horizon_" + suffix
        note_id = "hz_v2_" + suffix
        with self.transaction(immediate=True) as conn:
            old = conn.execute(
                "SELECT * FROM horizon_receipts WHERE persona_id=? AND log_id=?", (pid, log_id)
            ).fetchone()
            if old:
                note_id = old["note_id"]
                # A revoke wins ties, including after outbox housekeeping reset a revision.
                # A revoked proposal never becomes active again under the same log id.
                if (old["operation"] == "revoke" or revision < old["revision"] or
                        (operation != "revoke" and revision == old["revision"])):
                    return dict(ok=True, changed=False, note_id=note_id, persona_id=pid,
                                revision=old["revision"], operation=old["operation"])
            else:
                # Adopt v4 notes only for this persona with the original source marker.
                legacy_id = "hz_" + log_id
                legacy = conn.execute(
                    "SELECT 1 FROM reading_notes WHERE persona_id=? AND note_id=? AND review_reason=?",
                    (pid, legacy_id, "horizons_sync"),
                ).fetchone()
                if legacy:
                    note_id = legacy_id
                    for row in conn.execute(
                        "SELECT entry_id,payload_json FROM world_activity_feed "
                        "WHERE persona_id=? AND source='horizons' AND kind='horizons.reading'", (pid,)
                    ).fetchall():
                        meta = self.loads_json(row["payload_json"], {})
                        if isinstance(meta, dict) and meta.get("log_id") == log_id and meta.get("note_id") == legacy_id:
                            conn.execute("DELETE FROM world_activity_feed WHERE entry_id=?", (row["entry_id"],))
            entry = None
            if operation == "revoke":
                conn.execute("DELETE FROM reading_notes WHERE note_id=? AND persona_id=? AND review_reason=?",
                             (note_id, pid, "horizons_sync"))
                conn.execute("DELETE FROM world_activity_feed WHERE entry_id=? AND persona_id=?", (entry_id, pid))
            else:
                conn.execute(
                    "INSERT OR REPLACE INTO reading_notes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (note_id, pid, note.candidate_id, note.source_kind, note.title, note.creator,
                     note.digest, note.reflection, note.watch_mode, note.review_state, note.review_reason,
                     note.fact_kind, note.created_at),
                )
                summary = f"见闻精读：《{note.title}》" if note.title else "见闻精读记录"
                payload = {"log_id": log_id, "note_id": note_id, "revision": revision}
                entry = dict(entry_id=entry_id, persona_id=pid, source="horizons", category="admin",
                             kind="horizons.reading", summary=summary, occurred_at=note.created_at, payload=payload)
                conn.execute(
                    "INSERT OR REPLACE INTO world_activity_feed "
                    "(entry_id,persona_id,source,category,kind,summary,occurred_at,payload_json) "
                    "VALUES (?,?,'horizons','admin','horizons.reading',?,?,?)",
                    (entry_id, pid, summary, note.created_at, self.dumps_json(payload)),
                )
            conn.execute(
                "INSERT OR REPLACE INTO horizon_receipts VALUES (?,?,?,?,?)",
                (pid, log_id, revision, operation, note_id),
            )
        return dict(ok=True, changed=True, note_id=note_id, persona_id=pid,
                    operation=operation, revision=revision, entry=entry)

    def save_note(self, note: ReadingNote) -> ReadingNote:
        self.execute(
            "INSERT OR REPLACE INTO reading_notes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                note.note_id, note.persona_id, note.candidate_id, note.source_kind, note.title, note.creator,
                note.digest, note.reflection, note.watch_mode, note.review_state, note.review_reason,
                note.fact_kind, note.created_at,
            ),
        )
        return note

    def list_notes(self, persona_id: str, *, review_state: str = "", limit: int = 40) -> list[ReadingNote]:
        sql = "SELECT * FROM reading_notes WHERE persona_id = ?"
        params: list[Any] = [persona_id]
        if review_state:
            sql += " AND review_state = ?"
            params.append(review_state)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, min(limit, 200)))
        return [ReadingNote(**r) for r in self.fetchall(sql, params)]

    def count_notes_since(self, persona_id: str, since_ts: float) -> int:
        row = self.fetchone(
            "SELECT COUNT(*) AS cnt FROM reading_notes WHERE persona_id = ? AND created_at >= ?",
            (persona_id, since_ts),
        )
        return int(row["cnt"]) if row else 0

    def upsert_interest(self, interest: StagedInterest) -> StagedInterest:
        self.execute(
            """INSERT INTO staged_interests VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(persona_id, topic) DO UPDATE SET
               summary=excluded.summary, heat_score=MIN(5.0, staged_interests.heat_score + 0.6),
               last_reinforced_at=excluded.last_reinforced_at""",
            (
                interest.interest_id, interest.persona_id, interest.topic,
                interest.summary, interest.heat_score, interest.last_reinforced_at,
            ),
        )
        return interest

    def list_interests(self, persona_id: str) -> list[StagedInterest]:
        rows = self.fetchall(
            "SELECT * FROM staged_interests WHERE persona_id = ? ORDER BY last_reinforced_at DESC LIMIT 30",
            (persona_id,),
        )
        return [StagedInterest(**r) for r in rows]

    def save_discussion(self, disc: DiscussionTopic) -> DiscussionTopic:
        self.execute(
            "INSERT OR REPLACE INTO discussion_topics VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                disc.topic_id, disc.persona_id, disc.group_id, disc.note_id,
                disc.topic, disc.question, disc.status, disc.created_at,
            ),
        )
        return disc

    def list_discussions(self, persona_id: str, *, group_id: str = "", status: str = "open") -> list[DiscussionTopic]:
        sql = "SELECT * FROM discussion_topics WHERE persona_id = ?"
        params: list[Any] = [persona_id]
        if group_id:
            sql += " AND (group_id = ? OR group_id = '')"
            params.append(group_id)
        if status:
            sql += " AND status = ?"
            params.append(status)
        sql += " ORDER BY created_at DESC LIMIT 30"
        return [DiscussionTopic(**r) for r in self.fetchall(sql, params)]
