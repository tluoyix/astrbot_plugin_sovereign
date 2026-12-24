"""WorldSubsystem(Star)：吸收的角色世界核心（Phase 2c，库收归完全自有）。

照 horizons_derive/learning_derive 吸收范式：剥 @filter/@command 装饰器，
命令/工具由统御 main.py 包装器委托；面板 API 挂 /astrbot_plugin_sovereign/world/*。

对外契约（horizons world_bridge 消费）：
- get_character_context(scope) → available/disabled/name/core_prompt/scope
- get_snapshot(scope) → managed/availability/paused/activity/spatial/humanlike
- get_dynamics_capabilities() → provider_id=astrbot_plugin_dynamics_world（识别用）
- record_horizon_reading(scope, payload) → 阅读书签轻量同步到 world store
- config.narrative_sessions → 会话暂停判定用会话清单
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from pathlib import Path
from typing import Any

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent
from astrbot.api.star import Context, Star, StarTools

from .api import WorldWebAPI
from .defaults import PLUGIN_VERSION, WORLD_PROVIDER_ID
from .models import ReadingNote
from .runtime import DynamicsWorldRuntime
from .services.persona_clock import is_in_quiet_hours

PLUGIN = "astrbot_plugin_sovereign"


def _strip_cmd_prefix(event: Any) -> str:
    raw = str(getattr(event, "message_str", "") or "").strip()
    parts = raw.split(None, 1)
    return parts[1].strip() if len(parts) > 1 else ""


class WorldSubsystem(Star):
    """角色世界核心：角色时钟、角色卡/世界书、轻量地点天气、世界子系统。

    不含小屋 cabin（cabin3d/明信片/花园浇水/信箱投递）与 azgaar 地图渲染；
    见闻由 horizons_derive 自有，绝不重复注册。
    """

    def __init__(
        self, context: Context, config: AstrBotConfig | dict[str, Any] | None = None
    ):
        super().__init__(context)
        self.context = context
        self.config = config if config is not None else {}
        self.world: DynamicsWorldRuntime | None = None
        self.wall_now = time.time
        self.web_api = WorldWebAPI(self)
        self.ready = False
        self.closed = False
        # 统御注入的人设回退（无角色卡时保证 world_connected）：
        # callable() -> (persona_id, prompt) 或 awaitable。
        self._persona_fallback: Any = None
        self._life = asyncio.Lock()
        self._epoch = 0

    def _resolve_data_dir(self) -> Path:
        override = getattr(self, "_data_dir_override", None)
        if override:
            return Path(override)
        try:
            return Path(StarTools.get_data_dir(PLUGIN))
        except Exception:
            try:
                return Path(StarTools.get_data_dir())
            except Exception:
                return Path(__file__).resolve().parent / "data"

    def _owner_current(self):
        owner = getattr(self._persona_fallback, "__self__", None)
        if owner is not None and getattr(owner, "_closing", False) is True:
            return False
        host = getattr(owner, "expression_host", None)
        return (not self.closed and bool(self.config.get("enabled", True))
                and getattr(owner, "internal_world", self) is self
                and getattr(host, "_shutting_down", False) is not True
                and getattr(host, "enabled", True) is not False)

    def _stamp(self, resolved, event=None):
        rt = self.world
        if not self.ready or not self._owner_current() or rt is None:
            return None
        if callable(getattr(rt, "_is_enabled", None)) and not rt._is_enabled():
            return None
        umo = resolved["umo"]
        actual = str(getattr(event, "unified_msg_origin", "") or "")
        if actual and actual != umo:
            return None
        owner = getattr(self._persona_fallback, "__self__", None)
        sessions = self.config.get("narrative_sessions")
        if umo:
            parts = umo.rsplit(":", 2)
            if (len(parts) != 3 or not parts[-1] or parts[0] != resolved["platform"]
                    or parts[1] not in {"GroupMessage", "FriendMessage"}):
                return None
            if parts[1] == "GroupMessage" and sessions is not None and umo not in sessions:
                return None
        host = getattr(owner, "expression_host", None)
        runtime = getattr(host, "_sessions", {}).get(umo)
        account = ""
        if event is not None and callable(getattr(event, "get_self_id", None)):
            try:
                account = str(event.get_self_id() or "")
            except Exception:
                return None
            if not account or runtime and account != str(runtime.bot_id):
                return None
        return (account, self._epoch, id(rt), getattr(rt, "_generation", 0),
                self.config.get("persona_id"), getattr(owner, "_persona_generation", 0),
                id(runtime), getattr(runtime, "epoch", None), getattr(runtime, "bot_id", None),
                tuple(resolved.items()))

    async def initialize(self) -> None:
        async with self._life:
            if self.ready or self.closed:
                return
            data_dir = self._resolve_data_dir()
            data_dir.mkdir(parents=True, exist_ok=True)
            db_path = data_dir / "dynamics_world.db"
            init = asyncio.create_task(asyncio.to_thread(
                DynamicsWorldRuntime, db_path=db_path, config=dict(self.config or {}), wall_now=self.wall_now))
            try:
                try:
                    self.world = await asyncio.shield(init)
                except asyncio.CancelledError:
                    self.world = await init
                    raise
                self.world._owner_current = self._owner_current
                if self.closed:
                    return
                if self.world._is_enabled():
                    await asyncio.to_thread(self.world.catch_up_all_personas)
                    self.world.start_heartbeat()
                if self.closed:
                    return
                try:
                    self._register_panel_apis()
                except Exception as exc:
                    logger.warning("[SovereignWorld] 世界面板 API 注册失败 type=%s", type(exc).__name__)
                self.ready = True
            except BaseException:
                if self.world is not None:
                    await self.world.shutdown()
                raise

    def _register_panel_apis(self) -> None:
        """世界面板 API 挂统御名下 world 命名空间（避免与统御主面板撞路径）。"""
        self.web_api.register()

    async def terminate(self) -> None:
        self.ready = False
        self.closed = True
        self._epoch += 1
        async with self._life:
            try:
                self.web_api.unregister()
            finally:
                if self.world is not None:
                    await self.world.shutdown()

    # ------------------------------------------------------------------
    # Companion Discovery & Capability Contracts (horizons world_bridge)
    # ------------------------------------------------------------------

    def get_dynamics_capabilities(self) -> dict[str, Any]:
        enabled = bool(self.config.get("enabled", True))
        is_ready = bool(self.ready and self._owner_current() and self.world is not None
                        and self.world._is_enabled())
        return {
            "schema_version": 1,
            "version": PLUGIN_VERSION,
            "provider_id": WORLD_PROVIDER_ID,
            "display_name": "角色世界",
            "enabled": enabled,
            "ready": is_ready,
            "capabilities": {"character": 1, "life": 1, "worldbook": 1},
        }

    def _resolve_scope(self, scope: Any) -> dict[str, str]:
        raw = scope if isinstance(scope, dict) else {}
        umo = str(raw.get("umo") or "").strip()
        platform = str(raw.get("platform") or "").strip()
        if not platform and ":" in umo:
            platform = umo.rsplit(":", 2)[0]
        pid = str(raw.get("persona_id") or "").strip()
        if not pid and self.world is not None:
            pid = self.world.commands.resolve_persona_id("")
        pid = pid or "default"
        inst = str(raw.get("instance_id") or "").strip() or pid
        return {"platform": platform, "umo": umo, "persona_id": pid, "instance_id": inst}

    async def _fallback_persona(self) -> tuple[str, str]:
        fn = self._persona_fallback
        if not callable(fn):
            return "", ""
        try:
            res = fn()
            if inspect.isawaitable(res):
                res = await asyncio.wait_for(res, timeout=3.0)
        except Exception:
            return "", ""
        if isinstance(res, dict):
            return str(res.get("persona_id") or ""), str(res.get("prompt") or "")
        if isinstance(res, (tuple, list)) and len(res) >= 2:
            return str(res[0] or ""), str(res[1] or "")
        return "", str(res or "")

    async def get_character_context(
        self, scope: Any, event: AstrMessageEvent | None = None
    ) -> dict[str, Any]:
        """角色卡上下文；无卡时回退统御人设 prompt（保证世界书空也 world_connected）。"""
        resolved = self._resolve_scope(scope)
        base = {
            "available": False,
            "disabled": not bool(self.config.get("enabled", True)),
            "name": resolved["persona_id"],
            "core_prompt": "",
            "scope": resolved,
            "persona_id": resolved["persona_id"],
            "instance_id": resolved["instance_id"],
        }
        stamp = self._stamp(resolved, event)
        if stamp is None:
            return base
        rt = self.world
        pid = resolved["persona_id"]
        is_group = ":GroupMessage:" in resolved["umo"]
        try:
            card = await asyncio.to_thread(rt.worldbook.store.get_card_by_persona, pid)
        except Exception:
            return base
        if self._stamp(self._resolve_scope(scope), event) != stamp:
            return base
        if card is not None:
            if str(getattr(card, "persona_id", "") or "").strip() != pid:
                return base
            prompt = rt.worldbook.build_card_prompt(card, is_group=is_group)
            base.update(
                {
                    "available": bool(prompt.strip()),
                    "name": card.name or pid,
                    "core_prompt": prompt[:2400],
                    "description": card.description[:1200],
                    "personality": card.personality[:800],
                }
            )
            return base
        fb_pid, fb_prompt = await self._fallback_persona()
        if fb_pid.strip() != pid or self._stamp(self._resolve_scope(scope), event) != stamp:
            base["reason"] = "persona_unavailable"
            return base
        # A card may have been added while the fallback was awaiting the host.
        try:
            if await asyncio.to_thread(rt.worldbook.store.get_card_by_persona, pid) is not None:
                return base
        except Exception:
            return base
        if self._stamp(self._resolve_scope(scope), event) != stamp:
            return base
        prompt = str(fb_prompt or "").strip()
        base.update(
            {
                "available": bool(prompt),
                "name": pid or fb_pid or "default",
                "core_prompt": prompt[:2400],
            }
        )
        return base

    def get_snapshot(self, scope: Any) -> dict[str, Any]:
        """角色时钟快照：managed/availability/activity/spatial/humanlike。"""
        resolved = self._resolve_scope(scope)
        if self._stamp(resolved) is None:
            return {"managed": False, "availability": "unknown", "paused": False}
        rt = self.world
        pid = resolved["persona_id"]
        clock = rt.clock.get_state(pid)
        asleep = clock.activity_code == "sleeping" or is_in_quiet_hours(
            self.wall_now(), clock.quiet_hours, clock.timezone
        )
        preferences: list[str] = []
        interests: list[dict[str, str]] = []
        try:
            card = rt.worldbook.store.get_card_by_persona(pid)
            if card is not None:
                preferences = [str(t) for t in (card.tags or []) if str(t or "").strip()][:6]
            interests = [
                {"topic": i.topic, "summary": i.summary}
                for i in rt.store.list_interests(pid)[:6]
                if i.topic
            ]
        except Exception:
            pass
        return {
            "managed": True,
            "availability": "asleep" if asleep else "available",
            "paused": False,
            "activity": clock.activity_label,
            "state": clock.state,
            "location": clock.location,
            "mood": clock.mood,
            "spatial": {"journey": False, "in_transit": False, "status": "settled"},
            "humanlike": {"preferences": preferences, "interests": interests},
            "scope": resolved,
        }

    def record_horizon_reading(self, scope: Any, payload: Any) -> dict[str, Any]:
        """horizons 阅读书签轻量同步：落 reading_notes（external_media）＋世界动态。"""
        if self._stamp(self._resolve_scope(scope)) is None:
            return {"ok": False, "reason": "not_ready"}
        rt = self.world
        resolved = self._resolve_scope(scope)
        pid = resolved["persona_id"]
        data = payload if isinstance(payload, dict) else {}
        import math

        log_id = data.get("log_id")
        revision = data.get("revision", 1)
        operation = data.get("operation", "upsert")
        if (not isinstance(scope, dict) or not isinstance(scope.get("persona_id"), str)
                or not scope["persona_id"].strip() or not isinstance(log_id, str)
                or not log_id.strip() or len(log_id) > 120 or log_id != log_id.strip()
                or type(revision) is not int or not 1 <= revision < 2**63
                or operation not in ("upsert", "revoke")):
            return {"ok": False, "reason": "invalid_reading_receipt"}
        try:
            ts = float(data.get("occurred_at", self.wall_now()))
            if not math.isfinite(ts):
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            return {"ok": False, "reason": "invalid_reading_time"}
        note = ReadingNote(
            note_id="",
            persona_id=pid,
            candidate_id=str(data.get("candidate_id") or "")[:120],
            source_kind=str(data.get("source_kind") or "manual")[:40],
            title=str(data.get("title") or "")[:160],
            creator=str(data.get("creator") or "")[:80],
            digest=str(data.get("digest") or "")[:200],
            reflection=str(data.get("reflection") or "")[:150],
            watch_mode="metadata_only",
            review_state="approved",
            review_reason="horizons_sync",
            fact_kind="external_media",
            created_at=ts,
        )
        try:
            result = rt.store.apply_horizon(note, log_id, revision, operation)
        except Exception as exc:
            return {"ok": False, "reason": type(exc).__name__}
        entry = result.pop("entry", None)
        if entry:
            try:
                rt.subsystems.bus.publish(pid, "world.activity", entry)
            except Exception:
                # The durable feed is authoritative. A UI listener cannot undo it.
                pass
        return result

    # ------------------------------------------------------------------
    # Explicit local book/card matching. Turn preparation does not call this.
    # ------------------------------------------------------------------

    def get_reply_extra(
        self,
        *,
        persona_id: str = "",
        trigger_text: str = "",
        history: list[dict[str, Any]] | None = None,
        umo: str = "",
    ) -> str:
        """世界角色卡 prompt＋时钟＋世界书匹配＋天气的紧凑渲染（纯本地读，无 I/O 副作用）。"""
        resolved = self._resolve_scope(dict(persona_id=persona_id, umo=umo))
        if self._stamp(resolved) is None:
            return ""
        rt = self.world
        if not rt._is_enabled():
            return ""
        try:
            pid = rt.commands.resolve_persona_id(persona_id)
            blocks: list[str] = []
            card = rt.worldbook.store.get_card_by_persona(pid)
            if card is not None:
                blocks.append(
                    rt.worldbook.build_card_prompt(card, is_group=":GroupMessage:" in str(umo or ""))
                )
            blocks.append(rt.clock.build_context_block(pid))
            if rt.worldbook.enabled:
                scan_text = rt.worldbook.build_scan_text(trigger_text, history)
                wb_match = rt.worldbook.match(
                    scan_text,
                    book_ids=rt.worldbook.resolve_persona_book_ids(pid),
                )
                if wb_text := rt.worldbook.format_injection(wb_match):
                    blocks.append(wb_text)
            weather, _ = rt.geo_weather.get_weather_cached(pid)
            cur = weather.get("current") or {}
            if cur.get("label"):
                blocks.append(f"当前天气：{cur['label']} {cur.get('temperature', '--')}°C")
            body = "\n\n".join(b for b in blocks if b)
            return f"【角色世界 · 角色生活参考】\n{body}" if body else ""
        except Exception:
            return ""

    # ------------------------------------------------------------------
    # Commands & LLM tool (decorator-free; main.py wrappers delegate here)
    # ------------------------------------------------------------------

    async def cmd_world_journal(self, event: AstrMessageEvent):
        """查看今日角色日程、生理状态、创作与近况。用法：/世界手账"""
        scope = {"umo": str(getattr(event, "unified_msg_origin", "") or "")}
        resolved = self._resolve_scope(scope)
        stamp = self._stamp(resolved, event)
        if stamp is None:
            yield event.plain_result("角色世界尚未就绪，请稍后再试。")
            return
        text = await asyncio.to_thread(self.world.commands.cmd_world_journal, persona_id=resolved["persona_id"])
        if stamp == self._stamp(self._resolve_scope(scope), event):
            yield event.plain_result(text)

    async def cmd_world_admin(self, event: AstrMessageEvent):
        """查看或推进角色世界状态（管理员）。用法：/角色世界 [列表|推进]"""
        scope = {"umo": str(getattr(event, "unified_msg_origin", "") or "")}
        resolved = self._resolve_scope(scope)
        stamp = self._stamp(resolved, event)
        if stamp is None:
            yield event.plain_result("角色世界尚未就绪，请稍后再试。")
            return
        text = await asyncio.to_thread(
            self.world.commands.cmd_world_admin, text=_strip_cmd_prefix(event), persona_id=resolved["persona_id"]
        )
        if stamp == self._stamp(self._resolve_scope(scope), event):
            yield event.plain_result(text)

    async def tool_get_world_state(self, event: AstrMessageEvent) -> str:
        """获取角色当前的角色世界状态：作息活动、地点心情、天气、今日日程与创作概览。"""
        from .. import turn_evidence
        if not turn_evidence.world_requested(event, (getattr(self, "config", None) or {}).get("self_name", "")):
            return turn_evidence.UNAVAILABLE
        scope = {"umo": str(getattr(event, "unified_msg_origin", "") or "")}
        resolved = self._resolve_scope(scope)
        stamp = self._stamp(resolved, event)
        if stamp is None:
            return json.dumps(
                {"available": False, "reason": "角色世界尚未就绪"}, ensure_ascii=False
            )
        text = await asyncio.to_thread(self.world.commands.tool_get_world_state, persona_id=resolved["persona_id"])
        return text if stamp == self._stamp(self._resolve_scope(scope), event) else turn_evidence.UNAVAILABLE