"""SQLite repository for World v4 subsystems: residents, invitations, ecology, activity feed, keepsakes, avatars."""

from __future__ import annotations

import time
from typing import Any

from .world_store import WorldSQLiteStore


class WorldSubsystemsStore:
    """Thin repository backed by `WorldSQLiteStore`'s connection for Schema v4 subsystem tables."""

    def __init__(self, store: WorldSQLiteStore) -> None:
        self.store = store

    # ---- Residents ----

    def list_residents(self, persona_id: str) -> list[dict[str, Any]]:
        rows = self.store.fetchall(
            "SELECT * FROM world_residents WHERE persona_id = ? ORDER BY enabled DESC, name ASC",
            (persona_id,),
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append({
                "id": r["resident_id"],
                "resident_id": r["resident_id"],
                "persona_id": r["persona_id"],
                "card_id": r["card_id"],
                "name": r["name"],
                "enabled": bool(r["enabled"]),
                "profile": self.store.loads_json(r["profile_json"], {}),
                "state": self.store.loads_json(r["state_json"], {}),
                "updated_at": float(r["updated_at"] or 0.0),
            })
        return out

    def get_resident(self, resident_id: str) -> dict[str, Any] | None:
        r = self.store.fetchone("SELECT * FROM world_residents WHERE resident_id = ?", (resident_id,))
        if not r:
            return None
        return {
            "id": r["resident_id"],
            "resident_id": r["resident_id"],
            "persona_id": r["persona_id"],
            "card_id": r["card_id"],
            "name": r["name"],
            "enabled": bool(r["enabled"]),
            "profile": self.store.loads_json(r["profile_json"], {}),
            "state": self.store.loads_json(r["state_json"], {}),
            "updated_at": float(r["updated_at"] or 0.0),
        }

    def save_resident(self, resident: dict[str, Any]) -> dict[str, Any]:
        rid = str(resident.get("resident_id") or resident.get("id") or "").strip()
        now = float(resident.get("updated_at") or time.time())
        self.store.execute(
            """INSERT OR REPLACE INTO world_residents
               (resident_id, persona_id, card_id, name, enabled, profile_json, state_json, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                rid,
                str(resident.get("persona_id") or "default"),
                str(resident.get("card_id") or ""),
                str(resident.get("name") or rid),
                1 if resident.get("enabled", True) else 0,
                self.store.dumps_json(resident.get("profile") if isinstance(resident.get("profile"), dict) else {}),
                self.store.dumps_json(resident.get("state") if isinstance(resident.get("state"), dict) else {}),
                now,
            ),
        )
        return self.get_resident(rid) or resident

    def set_resident_enabled(self, resident_id: str, enabled: bool) -> dict[str, Any] | None:
        self.store.execute(
            "UPDATE world_residents SET enabled = ?, updated_at = ? WHERE resident_id = ?",
            (1 if enabled else 0, time.time(), resident_id),
        )
        return self.get_resident(resident_id)

    def delete_resident(self, resident_id: str) -> bool:
        cur = self.store.execute("DELETE FROM world_residents WHERE resident_id = ?", (resident_id,))
        return cur.rowcount > 0

    # ---- Invitations & Visitor Policy ----

    def list_invitations(self, persona_id: str, *, limit: int = 80) -> list[dict[str, Any]]:
        rows = self.store.fetchall(
            "SELECT * FROM world_invitations WHERE persona_id = ? ORDER BY scheduled_at DESC, updated_at DESC LIMIT ?",
            (persona_id, max(1, min(int(limit), 200))),
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append({
                "id": r["invitation_id"],
                "invitation_id": r["invitation_id"],
                "persona_id": r["persona_id"],
                "host": r["host"],
                "guest": r["guest"],
                "place_id": r["place_id"],
                "when": float(r["scheduled_at"] or 0.0),
                "scheduled_at": float(r["scheduled_at"] or 0.0),
                "status": r["status"],
                "reason": r["reason"],
                "started_at": float(r["started_at"] or 0.0),
                "ends_at": float(r["ends_at"] or 0.0),
                "metadata": self.store.loads_json(r["metadata_json"], {}),
                "updated_at": float(r["updated_at"] or 0.0),
            })
        return out

    def get_invitation(self, invitation_id: str) -> dict[str, Any] | None:
        r = self.store.fetchone("SELECT * FROM world_invitations WHERE invitation_id = ?", (invitation_id,))
        if not r:
            return None
        return {
            "id": r["invitation_id"],
            "invitation_id": r["invitation_id"],
            "persona_id": r["persona_id"],
            "host": r["host"],
            "guest": r["guest"],
            "place_id": r["place_id"],
            "when": float(r["scheduled_at"] or 0.0),
            "scheduled_at": float(r["scheduled_at"] or 0.0),
            "status": r["status"],
            "reason": r["reason"],
            "started_at": float(r["started_at"] or 0.0),
            "ends_at": float(r["ends_at"] or 0.0),
            "metadata": self.store.loads_json(r["metadata_json"], {}),
            "updated_at": float(r["updated_at"] or 0.0),
        }

    def save_invitation(self, inv: dict[str, Any]) -> dict[str, Any]:
        iid = str(inv.get("invitation_id") or inv.get("id") or "").strip()
        now = float(inv.get("updated_at") or time.time())
        sched = float(inv.get("scheduled_at") or inv.get("when") or now)
        self.store.execute(
            """INSERT OR REPLACE INTO world_invitations
               (invitation_id, persona_id, host, guest, place_id, scheduled_at, status, reason, started_at, ends_at, metadata_json, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                iid,
                str(inv.get("persona_id") or "default"),
                str(inv.get("host") or ""),
                str(inv.get("guest") or ""),
                str(inv.get("place_id") or ""),
                sched,
                str(inv.get("status") or "pending"),
                str(inv.get("reason") or ""),
                float(inv.get("started_at") or 0.0),
                float(inv.get("ends_at") or 0.0),
                self.store.dumps_json(inv.get("metadata") if isinstance(inv.get("metadata"), dict) else {}),
                now,
            ),
        )
        return self.get_invitation(iid) or inv

    def get_visitor_policy(self, persona_id: str, *, default_mode: str = "auto") -> dict[str, Any]:
        r = self.store.fetchone("SELECT mode, updated_at FROM world_visitor_policy WHERE persona_id = ?", (persona_id,))
        if not r:
            return {"persona_id": persona_id, "mode": default_mode, "updated_at": 0.0}
        return {"persona_id": persona_id, "mode": str(r["mode"] or default_mode), "updated_at": float(r["updated_at"] or 0.0)}

    def save_visitor_policy(self, persona_id: str, mode: str) -> dict[str, Any]:
        now = time.time()
        self.store.execute(
            "INSERT OR REPLACE INTO world_visitor_policy(persona_id, mode, updated_at) VALUES (?, ?, ?)",
            (persona_id, mode, now),
        )
        return {"persona_id": persona_id, "mode": mode, "updated_at": now}

    # ---- Ecology ----

    def get_ecology(self, persona_id: str) -> tuple[int, dict[str, Any], float] | None:
        r = self.store.fetchone("SELECT revision, state_json, updated_at FROM world_ecology WHERE persona_id = ?", (persona_id,))
        if not r:
            return None
        return int(r["revision"] or 1), self.store.loads_json(r["state_json"], {}), float(r["updated_at"] or 0.0)

    def save_ecology(self, persona_id: str, revision: int, state: dict[str, Any], *, updated_at: float | None = None) -> None:
        ts = time.time() if updated_at is None else float(updated_at)
        self.store.execute(
            "INSERT OR REPLACE INTO world_ecology(persona_id, revision, state_json, updated_at) VALUES (?, ?, ?, ?)",
            (persona_id, int(revision), self.store.dumps_json(state), ts),
        )

    # ---- Activity Feed ----

    def append_activity(
        self,
        *,
        entry_id: str,
        persona_id: str,
        source: str,
        category: str,
        kind: str,
        summary: str,
        occurred_at: float,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.store.execute(
            """INSERT OR REPLACE INTO world_activity_feed
               (entry_id, persona_id, source, category, kind, summary, occurred_at, payload_json)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (entry_id, persona_id, source, category, kind, summary, float(occurred_at), self.store.dumps_json(payload or {})),
        )
        return {
            "entry_id": entry_id, "persona_id": persona_id, "source": source,
            "category": category, "kind": kind, "summary": summary,
            "occurred_at": float(occurred_at), "payload": payload or {},
        }

    def list_activity(
        self,
        persona_id: str,
        *,
        category: str = "all",
        query: str = "",
        limit: int = 30,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int, dict[str, int]]:
        where = ["persona_id = ?"]
        params: list[Any] = [persona_id]
        cat_clean = str(category or "all").strip().lower()
        if cat_clean and cat_clean != "all":
            where.append("category = ?")
            params.append(cat_clean)
        q_clean = str(query or "").strip()
        if q_clean:
            like = f"%{q_clean}%"
            where.append("(summary LIKE ? OR kind LIKE ? OR payload_json LIKE ?)")
            params.extend([like, like, like])
        clause = " AND ".join(where)
        total_row = self.store.fetchone(f"SELECT COUNT(*) AS cnt FROM world_activity_feed WHERE {clause}", params)
        total = int(total_row["cnt"]) if total_row else 0
        lim = max(1, min(int(limit), 100))
        off = max(0, int(offset))
        rows = self.store.fetchall(
            f"SELECT * FROM world_activity_feed WHERE {clause} ORDER BY occurred_at DESC LIMIT ? OFFSET ?",
            [*params, lim, off],
        )
        items = [
            {
                "entry_id": r["entry_id"],
                "persona_id": r["persona_id"],
                "source": r["source"],
                "category": r["category"],
                "kind": r["kind"],
                "summary": r["summary"],
                "occurred_at": float(r["occurred_at"] or 0.0),
                "payload": self.store.loads_json(r["payload_json"], {}),
            }
            for r in rows
        ]
        counts: dict[str, int] = {"all": 0, "projects": 0, "room": 0, "residents": 0, "movement": 0, "admin": 0}
        for cr in self.store.fetchall(
            "SELECT category, COUNT(*) AS cnt FROM world_activity_feed WHERE persona_id = ? GROUP BY category",
            (persona_id,),
        ):
            c_name = str(cr["category"] or "admin")
            c_val = int(cr["cnt"] or 0)
            counts[c_name] = counts.get(c_name, 0) + c_val
            counts["all"] += c_val
        return items, total, counts

    def prune_activity(self, persona_id: str, *, max_entries: int = 1200) -> None:
        self.store.execute(
            """DELETE FROM world_activity_feed WHERE persona_id = ? AND entry_id NOT IN (
               SELECT entry_id FROM world_activity_feed WHERE persona_id = ? ORDER BY occurred_at DESC LIMIT ?)""",
            (persona_id, persona_id, max(100, int(max_entries))),
        )

    # ---- Keepsakes (Slots + Archive) ----

    def get_keepsakes(self, persona_id: str) -> dict[str, Any] | None:
        r = self.store.fetchone(
            "SELECT revision, slots_json, archive_json, updated_at FROM world_keepsakes WHERE persona_id = ?",
            (persona_id,),
        )
        if not r:
            return None
        return {
            "persona_id": persona_id,
            "revision": int(r["revision"] or 1),
            "slots": self.store.loads_json(r["slots_json"], {}),
            "archive": self.store.loads_json(r["archive_json"], []),
            "updated_at": float(r["updated_at"] or 0.0),
        }

    def save_keepsakes(self, persona_id: str, revision: int, slots: dict[str, Any], archive: list[dict[str, Any]]) -> dict[str, Any]:
        now = time.time()
        self.store.execute(
            "INSERT OR REPLACE INTO world_keepsakes(persona_id, revision, slots_json, archive_json, updated_at) VALUES (?, ?, ?, ?, ?)",
            (persona_id, int(revision), self.store.dumps_json(slots), self.store.dumps_json(archive[-120:]), now),
        )
        return {"persona_id": persona_id, "revision": int(revision), "slots": slots, "archive": archive[-120:], "updated_at": now}

    # ---- Avatar Models & Selection ----

    def list_avatar_models(self) -> list[dict[str, Any]]:
        rows = self.store.fetchall("SELECT * FROM world_avatar_models ORDER BY updated_at DESC")
        return [
            {
                "model_id": r["model_id"],
                "id": r["model_id"],
                "name": r["name"],
                "format": r["format"],
                "meta": self.store.loads_json(r["meta_json"], {}),
                "updated_at": float(r["updated_at"] or 0.0),
            }
            for r in rows
        ]

    def save_avatar_model(self, model_id: str, name: str, fmt: str = "ysm", meta: dict[str, Any] | None = None) -> dict[str, Any]:
        now = time.time()
        self.store.execute(
            "INSERT OR REPLACE INTO world_avatar_models(model_id, name, format, meta_json, updated_at) VALUES (?, ?, ?, ?, ?)",
            (model_id, name, fmt, self.store.dumps_json(meta or {}), now),
        )
        return {"model_id": model_id, "id": model_id, "name": name, "format": fmt, "meta": meta or {}, "updated_at": now}

    def delete_avatar_model(self, model_id: str) -> bool:
        if model_id == "builtin":
            return False
        cur = self.store.execute("DELETE FROM world_avatar_models WHERE model_id = ?", (model_id,))
        return cur.rowcount > 0

    def get_avatar_selection(self, persona_id: str) -> dict[str, Any]:
        r = self.store.fetchone("SELECT * FROM world_avatar_selection WHERE persona_id = ?", (persona_id,))
        if not r:
            return {
                "persona_id": persona_id, "model_id": "builtin", "texture_index": 0,
                "home_room_id": "", "garden_room_id": "", "revision": 0, "updated_at": 0.0,
            }
        return {
            "persona_id": persona_id,
            "model_id": str(r["model_id"] or "builtin"),
            "texture_index": int(r["texture_index"] or 0),
            "home_room_id": str(r["home_room_id"] or ""),
            "garden_room_id": str(r["garden_room_id"] or ""),
            "revision": int(r["revision"] or 0),
            "updated_at": float(r["updated_at"] or 0.0),
        }

    def save_avatar_selection(self, persona_id: str, selection: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        rev = int(selection.get("revision") or 0) + 1
        self.store.execute(
            """INSERT OR REPLACE INTO world_avatar_selection
               (persona_id, model_id, texture_index, home_room_id, garden_room_id, revision, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                persona_id,
                str(selection.get("model_id") or "builtin"),
                max(0, int(selection.get("texture_index") or 0)),
                str(selection.get("home_room_id") or ""),
                str(selection.get("garden_room_id") or ""),
                rev,
                now,
            ),
        )
        return self.get_avatar_selection(persona_id)
