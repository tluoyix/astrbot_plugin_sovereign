"""World v4 subsystems service: residents & invitations, garden ecology, activity feed, keepsakes archive, and avatars."""

from __future__ import annotations

import time
from typing import Any

from ..models import new_uid
from ..store import WorldSQLiteStore, WorldSubsystemsStore
from .scenes_stream import WorldEventBus

VISITOR_POLICY_MODES = ("auto", "pixel_avatar", "allow", "friends_only", "deny", "close")
INVITATION_STATUSES = ("pending", "accepted", "declined", "completed", "cancelled")
KEEP_SLOTS = ("windowsill_vase", "table_snack", "desk_charm", "bookshelf_memento", "entry_trinket")
BUILTIN_AVATAR = {
    "model_id": "builtin",
    "id": "builtin",
    "name": "默认角色",
    "format": "builtin",
    "meta": {"textures_count": 1, "warnings": []},
    "updated_at": 0.0,
}

_STAGE_ORDER = ("seedling", "growing", "budding", "blooming")


def classify_activity_category(kind: str, source: str = "") -> str:
    """Map v1 receipt/scene/map event kinds into the 5 UI categories."""
    k = str(kind or "").strip().lower()
    src = str(source or "").strip().lower()
    if k.startswith(("project.", "step.", "proposal.", "works.")):
        return "projects"
    if k.startswith(("resident.", "invitation.", "visit.", "speech.", "admin.resident")):
        return "residents"
    if k.startswith(("movement.", "life.depart", "life.locate", "map.")) or src == "map":
        return "movement"
    if k.startswith((
        "scene.", "action.", "admin.room", "admin.item", "admin.visual", "admin.arrange",
        "keepsake.", "garden.", "ecology.", "mailbox.",
    )):
        return "room"
    return "admin"


def _default_ecology() -> dict[str, Any]:
    return {
        "flowerbed": {
            "stage": "growing",
            "progress": 0.35,
            "watered_at": 0.0,
            "species": ["洋甘菊", "薄荷", "薰衣草"],
            "bloom_count": 0,
        },
        "veg_patch": {
            "stage": "seedling",
            "progress": 0.2,
            "watered_at": 0.0,
            "crops": ["卷心菜", "小南瓜"],
            "harvest_count": 0,
        },
        "pantry": {"洋甘菊": 2, "薄荷叶": 2, "卷心菜": 1, "小南瓜": 1},
        "recent_meals": [],
    }


def _stage_for_progress(progress: float) -> str:
    if progress >= 0.9:
        return "blooming"
    if progress >= 0.6:
        return "budding"
    if progress >= 0.3:
        return "growing"
    return "seedling"


class WorldSubsystemsService:
    """Manages residents, visitor invitations, garden ecology, paginated activity feed, keepsakes, and avatars."""

    def __init__(
        self,
        store: WorldSQLiteStore,
        bus: WorldEventBus | None = None,
        *,
        default_visitor_policy: str = "auto",
    ) -> None:
        self.store = store
        self.repo = WorldSubsystemsStore(store)
        self.bus = bus or WorldEventBus()
        self.default_visitor_policy = default_visitor_policy if default_visitor_policy in VISITOR_POLICY_MODES else "auto"

    # ---- Activity Feed ----

    def record_activity(
        self,
        persona_id: str,
        *,
        kind: str,
        summary: str,
        source: str = "runtime",
        payload: dict[str, Any] | None = None,
        occurred_at: float | None = None,
    ) -> dict[str, Any]:
        ts = time.time() if occurred_at is None else float(occurred_at)
        entry = self.repo.append_activity(
            entry_id=new_uid("act_"),
            persona_id=persona_id,
            source=source,
            category=classify_activity_category(kind, source),
            kind=kind,
            summary=str(summary or kind)[:300],
            occurred_at=ts,
            payload=payload or {},
        )
        self.bus.publish(persona_id, "world.activity", entry)
        return entry

    def get_activity(
        self,
        persona_id: str,
        *,
        category: str = "all",
        query: str = "",
        limit: int = 30,
        offset: int = 0,
    ) -> dict[str, Any]:
        items, total, counts = self.repo.list_activity(
            persona_id, category=category, query=query, limit=limit, offset=offset,
        )
        return {
            "persona_id": persona_id,
            "category": str(category or "all").lower(),
            "items": items,
            "total": total,
            "limit": max(1, min(int(limit), 100)),
            "offset": max(0, int(offset)),
            "counts": counts,
        }

    # ---- Residents, Invitations & Visitor Policy ----

    def get_residents_bundle(self, persona_id: str) -> dict[str, Any]:
        residents = self.repo.list_residents(persona_id)
        name_map = {r["resident_id"]: r["name"] for r in residents}
        invitations = self.repo.list_invitations(persona_id)
        for inv in invitations:
            inv["host_name"] = name_map.get(inv["host"], inv["host"])
            inv["guest_name"] = name_map.get(inv["guest"], inv["guest"])
        policy = self.repo.get_visitor_policy(persona_id, default_mode=self.default_visitor_policy)
        enabled_cnt = sum(1 for r in residents if r.get("enabled"))
        active_inv = sum(1 for i in invitations if i.get("status") in {"pending", "accepted"})
        return {
            "persona_id": persona_id,
            "residents": residents,
            "invitations": invitations,
            "visitor_policy": policy,
            "policy_modes": list(VISITOR_POLICY_MODES),
            "stats": {
                "total": len(residents),
                "enabled": enabled_cnt,
                "invitations_total": len(invitations),
                "active_invitations": active_inv,
            },
        }

    def toggle_resident(self, persona_id: str, resident_id: str, enabled: bool) -> dict[str, Any]:
        updated = self.repo.set_resident_enabled(resident_id, bool(enabled))
        if updated is None:
            raise KeyError(f"Resident not found: {resident_id}")
        verb = "启用" if enabled else "停用"
        self.record_activity(
            persona_id,
            kind="admin.resident_enabled",
            summary=f"{verb}背景居民：{updated['name']}",
            payload={"resident_id": resident_id, "enabled": bool(enabled)},
        )
        return self.get_residents_bundle(persona_id)

    def upsert_resident(self, persona_id: str, data: dict[str, Any]) -> dict[str, Any]:
        name = str(data.get("name") or "").strip()[:60]
        if not name:
            raise ValueError("居民名称不能为空")
        rid = str(data.get("resident_id") or data.get("id") or "").strip() or new_uid("resident_")
        existing = self.repo.get_resident(rid) or {}
        profile = dict(existing.get("profile") or {})
        if isinstance(data.get("profile"), dict):
            profile.update(data["profile"])
        if data.get("description") is not None:
            profile["description"] = str(data["description"]).strip()[:800]
        if data.get("personality") is not None:
            profile["personality"] = str(data["personality"]).strip()[:1200]
        self.repo.save_resident({
            "resident_id": rid,
            "persona_id": persona_id,
            "card_id": str(data.get("card_id") if data.get("card_id") is not None else existing.get("card_id", "")),
            "name": name,
            "enabled": bool(data.get("enabled", existing.get("enabled", True))),
            "profile": profile,
            "state": data.get("state") if isinstance(data.get("state"), dict) else existing.get("state", {}),
            "updated_at": time.time(),
        })
        self.record_activity(persona_id, kind="admin.resident", summary=f"保存居民档案：{name}", payload={"resident_id": rid})
        return self.get_residents_bundle(persona_id)

    def delete_resident(self, persona_id: str, resident_id: str) -> dict[str, Any]:
        self.repo.delete_resident(resident_id)
        self.record_activity(persona_id, kind="admin.resident", summary=f"移除背景居民：{resident_id}", payload={"resident_id": resident_id})
        return self.get_residents_bundle(persona_id)

    def create_invitation(self, persona_id: str, data: dict[str, Any]) -> dict[str, Any]:
        host = str(data.get("host") or persona_id).strip()[:80]
        guest = str(data.get("guest") or "").strip()[:80]
        if not guest:
            raise ValueError("请指定受邀访客")
        iid = str(data.get("invitation_id") or data.get("id") or "").strip() or new_uid("invite_")
        now = time.time()
        self.repo.save_invitation({
            "invitation_id": iid,
            "persona_id": persona_id,
            "host": host,
            "guest": guest,
            "place_id": str(data.get("place_id") or "").strip()[:80],
            "scheduled_at": float(data.get("scheduled_at") or data.get("when") or now + 1800.0),
            "status": "pending",
            "reason": str(data.get("reason") or "邀请来小屋坐坐").strip()[:240],
            "started_at": 0.0,
            "ends_at": 0.0,
            "updated_at": now,
        })
        self.record_activity(persona_id, kind="invitation.proposed", summary=f"发起访客邀请：{guest}", payload={"invitation_id": iid, "guest": guest})
        return self.get_residents_bundle(persona_id)

    def respond_invitation(self, persona_id: str, invitation_id: str, *, status: str, reason: str = "") -> dict[str, Any]:
        if status not in INVITATION_STATUSES:
            raise ValueError(f"不支持的邀请状态：{status}")
        inv = self.repo.get_invitation(invitation_id)
        if inv is None:
            raise KeyError(f"Invitation not found: {invitation_id}")
        now = time.time()
        inv["status"] = status
        if reason:
            inv["reason"] = str(reason).strip()[:240]
        if status == "accepted" and not inv.get("started_at"):
            inv["started_at"] = now
        if status in {"completed", "declined", "cancelled"} and not inv.get("ends_at"):
            inv["ends_at"] = now
        inv["updated_at"] = now
        self.repo.save_invitation(inv)
        self.record_activity(
            persona_id,
            kind="invitation.responded",
            summary=f"邀请状态更新为 {status}：{inv.get('guest', invitation_id)}",
            payload={"invitation_id": invitation_id, "status": status},
        )
        return self.get_residents_bundle(persona_id)

    def set_visitor_policy(self, persona_id: str, mode: str) -> dict[str, Any]:
        clean = str(mode or "").strip()
        if clean not in VISITOR_POLICY_MODES:
            raise ValueError(f"不支持的访客策略：{clean}（可选：{', '.join(VISITOR_POLICY_MODES)}）")
        self.repo.save_visitor_policy(persona_id, clean)
        self.record_activity(persona_id, kind="admin.visitor_policy", summary=f"更新访客策略为：{clean}", payload={"mode": clean})
        return self.get_residents_bundle(persona_id)

    # ---- Garden / Ecology ----

    def get_ecology(self, persona_id: str) -> dict[str, Any]:
        row = self.repo.get_ecology(persona_id)
        if row is None:
            state = _default_ecology()
            now = time.time()
            self.repo.save_ecology(persona_id, 1, state, updated_at=now)
            rev, updated = 1, now
        else:
            rev, state, updated = row
        fb = dict(state.get("flowerbed") or _default_ecology()["flowerbed"])
        vp = dict(state.get("veg_patch") or _default_ecology()["veg_patch"])
        pantry = dict(state.get("pantry") or {})
        meals = list(state.get("recent_meals") or [])
        meals.sort(key=lambda m: float(m.get("at") or 0.0), reverse=True)
        return {
            "persona_id": persona_id,
            "revision": rev,
            "updated_at": updated,
            "flowerbed": fb,
            "veg_patch": vp,
            "pantry": pantry,
            "recent_meals": meals[:20],
        }

    def water_garden(self, persona_id: str, *, actor: str = "访客") -> dict[str, Any]:
        eco = self.get_ecology(persona_id)
        now = time.time()
        fb = eco["flowerbed"]
        vp = eco["veg_patch"]
        pantry = eco["pantry"]
        fb_prog = round(min(1.0, float(fb.get("progress") or 0.0) + 0.18), 4)
        vp_prog = round(min(1.0, float(vp.get("progress") or 0.0) + 0.16), 4)
        notes: list[str] = []
        if fb_prog >= 1.0:
            fb["bloom_count"] = int(fb.get("bloom_count") or 0) + 1
            fb_prog = 0.2
            for sp in (fb.get("species") or ["洋甘菊"])[:2]:
                pantry[sp] = int(pantry.get(sp) or 0) + 1
            notes.append("花圃盛开并采收花材")
        if vp_prog >= 1.0:
            vp["harvest_count"] = int(vp.get("harvest_count") or 0) + 1
            vp_prog = 0.15
            for cr in (vp.get("crops") or ["卷心菜"])[:2]:
                pantry[cr] = int(pantry.get(cr) or 0) + 1
            notes.append("菜畦成熟并采收蔬菜")
        fb["progress"], fb["stage"], fb["watered_at"] = fb_prog, _stage_for_progress(fb_prog), now
        vp["progress"], vp["stage"], vp["watered_at"] = vp_prog, _stage_for_progress(vp_prog), now
        rev = int(eco["revision"]) + 1
        self.repo.save_ecology(persona_id, rev, {"flowerbed": fb, "veg_patch": vp, "pantry": pantry, "recent_meals": eco["recent_meals"]}, updated_at=now)
        detail = f"{actor}为院落花圃与菜畦浇了水" + (f"（{'；'.join(notes)}）" if notes else "")
        self.record_activity(persona_id, kind="garden.watered", summary=detail, payload={"actor": actor, "notes": notes})
        return self.get_ecology(persona_id)

    def cook_meal(self, persona_id: str, *, title: str = "", kind: str = "meal") -> dict[str, Any]:
        eco = self.get_ecology(persona_id)
        pantry = eco["pantry"]
        available = [k for k, v in pantry.items() if int(v or 0) > 0]
        used = available[:2]
        for k in used:
            pantry[k] = max(0, int(pantry.get(k) or 0) - 1)
        now = time.time()
        meal_title = str(title or "").strip()[:60] or (
            f"{'花茶' if kind == 'tea' else '田园料理'}（{'、'.join(used)}）" if used else "清甜热茶"
        )
        meal = {
            "id": new_uid("food_"),
            "title": meal_title,
            "kind": "tea" if kind == "tea" else "meal",
            "ingredients": used,
            "at": now,
            "status": "prepared",
        }
        meals = [meal, *eco["recent_meals"]][:20]
        rev = int(eco["revision"]) + 1
        self.repo.save_ecology(persona_id, rev, {"flowerbed": eco["flowerbed"], "veg_patch": eco["veg_patch"], "pantry": pantry, "recent_meals": meals}, updated_at=now)
        self.record_activity(persona_id, kind="ecology.cooked", summary=f"在厨房制作了「{meal_title}」", payload=meal)
        return self.get_ecology(persona_id)

    # ---- Keepsakes Slots + Archive ----

    def get_keepsakes(self, persona_id: str) -> dict[str, Any]:
        rec = self.repo.get_keepsakes(persona_id)
        if rec is None:
            rec = {"persona_id": persona_id, "revision": 1, "slots": {}, "archive": [], "updated_at": 0.0}
        slots = dict(rec.get("slots") or {})
        archive = list(rec.get("archive") or [])
        archive.sort(key=lambda a: float(a.get("archived_at") or a.get("placed_at") or 0.0), reverse=True)
        scene = self.store.get_scene(persona_id) or {}
        legacy = list(scene.get("keepsakes") or [])
        slot_list = [
            {"slot": slot_name, **val} if isinstance(val, dict) else {"slot": slot_name, "title": str(val)}
            for slot_name, val in slots.items()
        ]
        slot_list.sort(key=lambda x: float(x.get("placed_at") or 0.0), reverse=True)
        return {
            "persona_id": persona_id,
            "revision": rec["revision"],
            "updated_at": rec["updated_at"],
            "slots": slots,
            "slot_list": slot_list,
            "archive": archive,
            "legacy_keepsakes": legacy,
            "available_slots": list(KEEP_SLOTS),
            "total_count": len(slot_list) + len(archive) + len(legacy),
        }

    def place_keepsake(
        self,
        persona_id: str,
        *,
        title: str,
        summary: str = "",
        slot: str = "table_snack",
        kind: str = "parcel",
        sender: str = "",
        color: str = "#88a280",
    ) -> dict[str, Any]:
        clean_title = str(title or "").strip()[:60]
        if not clean_title:
            raise ValueError("纪念品标题不能为空")
        clean_slot = str(slot or "table_snack").strip()[:40] or "table_snack"
        cur = self.get_keepsakes(persona_id)
        slots = dict(cur["slots"])
        archive = list(cur["archive"])
        now = time.time()
        if clean_slot in slots and isinstance(slots[clean_slot], dict):
            prev = dict(slots[clean_slot])
            prev["archived_at"] = now
            archive.insert(0, prev)
        item = {
            "id": new_uid("ks_"),
            "title": clean_title,
            "kind": str(kind or "parcel")[:32],
            "sender": str(sender or "")[:60],
            "summary": str(summary or "").strip()[:240],
            "color": str(color or "#88a280")[:24],
            "placed_at": now,
            "slot": clean_slot,
        }
        slots[clean_slot] = item
        self.repo.save_keepsakes(persona_id, int(cur["revision"]) + 1, slots, archive)
        self.record_activity(persona_id, kind="keepsake.placed", summary=f"在 {clean_slot} 陈列了「{clean_title}」", payload=item)
        return self.get_keepsakes(persona_id)

    def archive_keepsake(self, persona_id: str, *, slot: str) -> dict[str, Any]:
        cur = self.get_keepsakes(persona_id)
        slots = dict(cur["slots"])
        archive = list(cur["archive"])
        if slot in slots and isinstance(slots[slot], dict):
            item = dict(slots.pop(slot))
            item["archived_at"] = time.time()
            archive.insert(0, item)
            self.repo.save_keepsakes(persona_id, int(cur["revision"]) + 1, slots, archive)
            self.record_activity(persona_id, kind="keepsake.archived", summary=f"归档纪念品「{item.get('title', slot)}」", payload={"slot": slot})
        return self.get_keepsakes(persona_id)

    def restore_keepsake(self, persona_id: str, *, item_id: str, target_slot: str = "") -> dict[str, Any]:
        cur = self.get_keepsakes(persona_id)
        slots = dict(cur["slots"])
        archive = list(cur["archive"])
        idx = next((i for i, a in enumerate(archive) if str(a.get("id") or "") == item_id), -1)
        if idx < 0:
            raise KeyError(f"Archived keepsake not found: {item_id}")
        item = dict(archive.pop(idx))
        slot_name = str(target_slot or item.get("slot") or "table_snack").strip() or "table_snack"
        now = time.time()
        if slot_name in slots and isinstance(slots[slot_name], dict):
            prev = dict(slots[slot_name])
            prev["archived_at"] = now
            archive.insert(0, prev)
        item.pop("archived_at", None)
        item["slot"] = slot_name
        item["placed_at"] = now
        slots[slot_name] = item
        self.repo.save_keepsakes(persona_id, int(cur["revision"]) + 1, slots, archive)
        self.record_activity(persona_id, kind="keepsake.restored", summary=f"重新陈列纪念品「{item.get('title', item_id)}」", payload={"id": item_id, "slot": slot_name})
        return self.get_keepsakes(persona_id)

    def delete_keepsake(self, persona_id: str, *, item_id: str = "", slot: str = "") -> dict[str, Any]:
        cur = self.get_keepsakes(persona_id)
        slots = dict(cur["slots"])
        archive = list(cur["archive"])
        if slot and slot in slots:
            slots.pop(slot, None)
        elif item_id:
            for k in list(slots.keys()):
                if isinstance(slots[k], dict) and str(slots[k].get("id") or "") == item_id:
                    slots.pop(k, None)
            archive = [a for a in archive if str(a.get("id") or "") != item_id]
        self.repo.save_keepsakes(persona_id, int(cur["revision"]) + 1, slots, archive)
        return self.get_keepsakes(persona_id)

    # ---- Avatar Models & Selection ----

    def get_avatars(self, persona_id: str) -> dict[str, Any]:
        stored = self.repo.list_avatar_models()
        models = [BUILTIN_AVATAR, *[m for m in stored if m["model_id"] != "builtin"]]
        selection = self.repo.get_avatar_selection(persona_id)
        return {"persona_id": persona_id, "models": models, "selection": selection}

    def select_avatar(self, persona_id: str, data: dict[str, Any]) -> dict[str, Any]:
        cur = self.repo.get_avatar_selection(persona_id)
        model_id = str(data.get("model_id") or cur["model_id"] or "builtin").strip()
        known = {m["model_id"] for m in self.get_avatars(persona_id)["models"]}
        if model_id not in known:
            raise ValueError(f"未知形象模型：{model_id}")
        cur.update({
            "model_id": model_id,
            "texture_index": int(data.get("texture_index", cur["texture_index"])),
            "home_room_id": str(data.get("home_room_id", cur["home_room_id"])).strip(),
            "garden_room_id": str(data.get("garden_room_id", cur["garden_room_id"])).strip(),
        })
        self.repo.save_avatar_selection(persona_id, cur)
        self.record_activity(persona_id, kind="admin.visual", summary=f"切换 3D 形象模型：{model_id}", payload={"model_id": model_id})
        return self.get_avatars(persona_id)

    def register_avatar(self, persona_id: str, data: dict[str, Any]) -> dict[str, Any]:
        mid = str(data.get("model_id") or data.get("id") or "").strip()[:80] or new_uid("avatar_")
        name = str(data.get("name") or mid).strip()[:60]
        fmt = str(data.get("format") or "ysm").strip()[:24]
        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
        self.repo.save_avatar_model(mid, name, fmt, meta)
        return self.get_avatars(persona_id)

    def delete_avatar(self, persona_id: str, model_id: str) -> dict[str, Any]:
        if model_id == "builtin":
            raise ValueError("默认内置形象模型不可删除")
        self.repo.delete_avatar_model(model_id)
        sel = self.repo.get_avatar_selection(persona_id)
        if sel["model_id"] == model_id:
            sel["model_id"] = "builtin"
            self.repo.save_avatar_selection(persona_id, sel)
        return self.get_avatars(persona_id)
