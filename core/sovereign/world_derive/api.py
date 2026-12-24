"""Dashboard-authenticated Web API for the absorbed World core workbench.

Trimmed/adapted from Character World v2 `api.py`: scene/postcard/horizons routes
and azgaar/cabin3d static mounts removed; sdk `ExtensionHandle.register_api`
replaced by sovereign host registration under `/astrbot_plugin_sovereign/world/*`
(same pattern as horizons_derive/core/web_api.py).
"""

from __future__ import annotations

import json
import time
from typing import Any

from astrbot.api import logger
from astrbot.api.web import json_response, request

from .api_subsystems import WorldSubsystemsAPIHandlers
from .defaults import API_PREFIX
from .models import new_uid

_MAX_STD_BODY = 256 * 1024


def _err(message: str, status_code: int = 400):
    msg = str(message or "请求失败")[:300]
    return json_response(
        {"status": "error", "ok": False, "message": msg, "error": msg, "data": None},
        status_code=status_code,
    )


def _query_dict() -> dict[str, str]:
    targets = [request, getattr(request, "_request", None)]
    for target in targets:
        if target is None:
            continue
        for attr in ("query_params", "query", "args"):
            try:
                holder = getattr(target, attr, None)
            except Exception:
                continue
            if holder is not None and hasattr(holder, "items"):
                try:
                    return {str(k): str(v) for k, v in holder.items()}
                except Exception:
                    continue
    return {}


async def _read_json_body(max_bytes: int = _MAX_STD_BODY) -> dict[str, Any]:
    raw_req = getattr(request, "_request", None)
    if raw_req is not None and callable(getattr(raw_req, "body", None)):
        raw_bytes = await raw_req.body()
        if len(raw_bytes) > max_bytes:
            raise ValueError("请求体体积超出上限")
        if not raw_bytes:
            return {}
        data = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data
    if callable(getattr(request, "get_data", None)):
        raw_bytes = await request.get_data()
        if len(raw_bytes) > max_bytes:
            raise ValueError("请求体体积超出上限")
        if not raw_bytes:
            return {}
        data = json.loads(raw_bytes.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data
    loader = getattr(request, "json", None)
    if callable(loader):
        payload = loader()
        if hasattr(payload, "__await__"):
            payload = await payload
        if payload is None:
            return {}
        if not isinstance(payload, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return payload
    return {}


def _merge_inputs(params: dict[str, Any] | None, body: dict[str, Any] | None, kwargs: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    q = dict(params or kwargs.get("query") or {})
    b = dict(body or {})
    for k, v in kwargs.items():
        if k not in {"query", "request"} and k not in q:
            q[k] = v
    return q, b


def _pid(params: dict[str, Any], body: dict[str, Any]) -> str:
    return str(body.get("persona_id") or params.get("persona_id") or "default").strip() or "default"


class WorldWebAPI:
    """Registers and serves `/astrbot_plugin_sovereign/world/*` endpoints on the host."""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self.routes: list[tuple[str, Any, list[str], str]] = []

    # ------------------------------------------------------------------
    # Host registration / auth plumbing
    # ------------------------------------------------------------------

    def register(self) -> None:
        from .series_workspace import register_panel_api

        rt = self.plugin.world
        self.subsystems_api = WorldSubsystemsAPIHandlers(
            rt.subsystems, rt.commands, resolve_persona_id=self._resolve_persona_id,
        )
        specs = [
            ("overview", self.overview, ["GET"], "角色世界总览"),
            ("clock", self.get_clock, ["GET"], "获取角色时钟状态、生活事件与外联意图"),
            ("clock", self.update_clock, ["POST"], "更新角色时钟状态或触发时钟步进"),
            ("events", self.list_events, ["GET"], "分页与筛选生活事件及日记"),
            ("events", self.mutate_event, ["POST"], "记录或删除因果生活事件"),
            ("outreach", self.list_outreach, ["GET"], "获取外联意图队列"),
            ("outreach", self.mutate_outreach, ["POST"], "创建、审批、发送、取消或删除外联意图"),
            ("projects", self.list_projects, ["GET"], "获取创作项目列表"),
            ("projects/detail", self.get_project_detail, ["GET"], "获取创作项目完整章节详情"),
            ("projects", self.mutate_project, ["POST"], "新建、续写、修订、暂停、定稿或删除创作项目"),
            ("works", self.get_works, ["GET"], "获取生活写作作品、手稿与聊天约定"),
            ("schedule", self.get_schedule, ["GET"], "获取今日日程、历史作息、生理状态与关键帧"),
            ("schedule", self.mutate_schedule, ["POST"], "新增、编辑或删除角色日程项"),
            ("cards", self.list_cards, ["GET"], "获取角色卡列表"),
            ("cards/export", self.export_card, ["GET"], "导出角色卡为 SillyTavern V2 JSON"),
            ("cards", self.mutate_card, ["POST"], "创建、导入（SillyTavern V1/V2）或删除角色卡"),
            ("worldbooks", self.list_worldbooks, ["GET"], "获取世界书列表"),
            ("worldbooks", self.mutate_worldbook, ["POST"], "保存、删除世界书或预览条目匹配"),
            ("worldbooks/entry", self.mutate_worldbook_entry, ["POST"], "增删改或启停世界书条目"),
            ("worldbooks/batch_toggle", self.batch_toggle_worldbook, ["POST"], "批量启用或停用世界书条目"),
            ("config", self.get_config, ["GET"], "获取角色世界配置及结构"),
            ("config", self.update_config, ["POST"], "更新或重置角色世界配置"),
            ("map", self.get_map, ["GET"], "获取轻量地点/现实地图状态（无 azgaar 渲染）"),
            ("map", self.mutate_map, ["POST"], "配置地点、现实坐标与路线规划"),
            ("weather", self.get_weather, ["GET"], "获取缓存或实时天气快照"),
            ("weather", self.update_weather, ["POST"], "配置天气来源与气候参数"),
            ("activity", self.subsystems_api.get_activity, ["GET"], "分页筛选世界动态回执流"),
            ("commands", self.subsystems_api.get_commands, ["GET"], "获取角色世界已注册的聊天命令与 LLM 工具清单"),
            ("stream", self.stream_snapshot, ["GET"], "获取世界状态增量事件流与快照"),
        ]
        self.routes = []
        for endpoint, handler, methods, desc in specs:
            path = f"{API_PREFIX}/{endpoint}"
            wrapped = self._host_handler(handler, write="POST" in methods)
            register_panel_api(
                self.plugin, self.plugin.context.register_web_api, path, wrapped, methods, desc,
            )
            self.routes.append((path, wrapped, methods, desc))

    def unregister(self) -> None:
        registered = getattr(self.plugin.context, "registered_web_apis", None)
        if isinstance(registered, list):
            # 注册的是闭包包装器（无 __self__），按 handler 身份摘除自己的路由。
            mine = {handler for _, handler, _, _ in self.routes}
            registered[:] = [
                r for r in registered if not (len(r) > 1 and r[1] in mine)
            ]

    async def _authorize(self, *, check_csrf: bool = False) -> str:
        from .series_panels import require_series_admin

        username = await require_series_admin(
            self.plugin.context, request, check_csrf=check_csrf
        )
        return f"human:{username}"

    def _host_handler(self, fn, *, write: bool = False):
        async def endpoint():
            try:
                await self._authorize(check_csrf=write)
                if self.plugin.closed or self.plugin.world is None:
                    return _err("角色世界尚未就绪", status_code=503)
                q = _query_dict()
                b = await _read_json_body() if write else {}
                result = await fn(q, b)
                return json_response(result)
            except PermissionError:
                return _err("需要 Dashboard 管理员登录", status_code=403)
            except (ValueError, KeyError) as exc:
                return _err(str(exc), status_code=400)
            except Exception as exc:
                logger.warning("[SovereignWorld] Web API failed type=%s", type(exc).__name__)
                return _err(f"请求失败：{type(exc).__name__}", status_code=400)

        return endpoint

    # ------------------------------------------------------------------
    # Snapshot & persona resolution
    # ------------------------------------------------------------------

    def _resolve_persona_id(self, q: dict[str, Any], b: dict[str, Any]) -> str:
        rt = self.plugin.world
        raw_pid = str(b.get("persona_id") or q.get("persona_id") or "").strip()
        personas = rt.store.list_personas()
        if not raw_pid or (raw_pid == "default" and personas and "default" not in personas):
            return personas[0] if personas else "default"
        return raw_pid

    async def build_snapshot(self, persona_id: str) -> dict[str, Any]:
        rt = self.plugin.world
        personas = rt.store.list_personas()
        effective_pid = persona_id
        if effective_pid == "default" and personas and "default" not in personas:
            effective_pid = personas[0]
        clock_state = rt.clock.get_state(effective_pid).to_dict()
        map_state = rt.geo_weather.get_map(effective_pid)
        weather_state = await rt.geo_weather.get_weather(effective_pid)
        card = rt.worldbook.store.get_card_by_persona(effective_pid)
        works_info = rt.works_schedule.get_works(effective_pid)
        sched_info = rt.works_schedule.get_schedule(effective_pid)
        res_info = rt.subsystems.get_residents_bundle(effective_pid)
        eco_info = rt.subsystems.get_ecology(effective_pid)
        ks_info = rt.subsystems.get_keepsakes(effective_pid)
        _, _, act_counts = rt.subsystems.repo.list_activity(effective_pid, limit=1, offset=0)
        cmd_info = rt.commands.catalog()
        return {
            "persona_id": effective_pid,
            "personas": personas or [effective_pid],
            "character": card.to_dict() if card else {"name": effective_pid},
            "clock": clock_state,
            "subjective_state": sched_info["subjective_state"],
            "body": sched_info["body"],
            "growth": sched_info["growth"],
            "plan_date": sched_info["plan_date"],
            "works_count": works_info["works_count"],
            "schedule_count": sched_info["schedule_count"],
            "residents_count": res_info["stats"]["total"],
            "enabled_residents_count": res_info["stats"]["enabled"],
            "invitations_count": res_info["stats"]["invitations_total"],
            "visitor_policy": res_info["visitor_policy"]["mode"],
            "ecology_summary": {
                "flowerbed_stage": eco_info["flowerbed"].get("stage", "growing"),
                "veg_stage": eco_info["veg_patch"].get("stage", "seedling"),
                "bloom_count": eco_info["flowerbed"].get("bloom_count", 0),
                "harvest_count": eco_info["veg_patch"].get("harvest_count", 0),
                "pantry_items": sum(int(v or 0) for v in (eco_info.get("pantry") or {}).values()),
            },
            "keepsakes_count": ks_info["total_count"],
            "activity_count": act_counts.get("all", 0),
            "commands_count": cmd_info["commands_count"],
            "tools_count": cmd_info["tools_count"],
            "map": map_state,
            "weather": weather_state,
            "environment": weather_state,
            "projects": rt.store.list_projects(effective_pid),
            "events": rt.clock.list_events(effective_pid, limit=15),
            "outreach": rt.store.list_outreach(effective_pid),
            "azgaar_available": bool(rt.geo_weather.azgaar_available()),
        }

    # ------------------------------------------------------------------
    # Handlers (trimmed V2 shapes: params/body in, {"ok", "data"} out)
    # ------------------------------------------------------------------

    async def overview(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        return {"ok": True, "data": await self.build_snapshot(self._resolve_persona_id(q, b))}

    async def get_clock(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        pid = _pid(q, b)
        rt = self.plugin.world
        return {
            "ok": True,
            "data": {
                "clock": rt.clock.get_state(pid).to_dict(),
                "events": rt.clock.list_events(pid, limit=25),
                "outreach": rt.store.list_outreach(pid),
            },
        }

    async def update_clock(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        pid = _pid(q, b)
        rt = self.plugin.world
        if b.get("action") == "tick":
            state, is_idle = rt.clock.advance_tick(pid, idle_seconds=float(b.get("idle_seconds") or 0.0))
            rt.bus.publish(pid, "clock.tick", state.to_dict())
            return {"ok": True, "data": {"clock": state.to_dict(), "is_idle": is_idle}}
        state = rt.clock.transition(
            pid, state=b.get("state"), activity_code=b.get("activity_code"), mood=b.get("mood"),
            location=b.get("location"), outfit=b.get("outfit"), summary=b.get("summary"),
            quiet_hours=b.get("quiet_hours"), timezone=b.get("timezone"), busy_seconds=b.get("busy_seconds"),
        )
        rt.bus.publish(pid, "clock.updated", state.to_dict())
        return {"ok": True, "data": {"clock": state.to_dict()}}

    async def list_events(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        pid = _pid(q, b)
        rt = self.plugin.world
        kind = str(q.get("kind") or "").strip()
        query_text = str(q.get("q") or "").strip()
        limit = int(q.get("limit") or 40)
        offset = int(q.get("offset") or 0)
        items = rt.store.list_life_events(pid, kind=kind, query=query_text, limit=limit, offset=offset)
        total = rt.store.count_life_events(pid, kind=kind, query=query_text)
        return {"ok": True, "data": {"items": items, "total": total, "limit": limit, "offset": offset}}

    async def mutate_event(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        pid = _pid(q, b)
        rt = self.plugin.world
        if b.get("action") == "delete":
            return {"ok": True, "data": {"deleted": rt.store.delete_life_event(str(b.get("event_id") or ""))}}
        ev = rt.clock.record_event(
            pid, kind=str(b.get("kind") or "observation"), title=str(b.get("title") or "生活事件"),
            detail=str(b.get("detail") or ""), cause_event_id=str(b.get("cause_event_id") or ""),
        )
        rt.bus.publish(pid, "life.event", ev.to_dict())
        return {"ok": True, "data": ev.to_dict()}

    async def list_outreach(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        return {"ok": True, "data": {"items": rt.store.list_outreach(_pid(q, b), status=str(q.get("status") or ""))}}

    async def mutate_outreach(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        pid = _pid(q, b)
        rt = self.plugin.world
        action = str(b.get("action") or "create")
        if action == "delete":
            return {"ok": True, "data": {"deleted": rt.store.delete_outreach(str(b.get("intent_id") or ""))}}
        if action in {"approve", "claim", "send", "cancel", "expire"}:
            status_map = {"approve": "claimed", "claim": "claimed", "send": "sent", "cancel": "cancelled", "expire": "expired"}
            updated = rt.clock.update_outreach_status(pid, str(b.get("intent_id") or ""), status_map[action])
            return {"ok": updated is not None, "data": updated}
        intent = rt.clock.propose_outreach(
            pid, target_umo=str(b.get("target_umo") or ""), topic=str(b.get("topic") or "主动联络"),
            draft_text=str(b.get("draft_text") or ""), source_event_id=str(b.get("source_event_id") or ""),
        )
        return {"ok": True, "data": intent.to_dict()}

    async def list_projects(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        return {"ok": True, "data": {"items": rt.store.list_projects(_pid(q, b))}}

    async def get_project_detail(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        proj = rt.store.get_project(str(q.get("project_id") or b.get("project_id") or ""))
        if proj is None:
            raise KeyError("Project not found")
        return {"ok": True, "data": proj.to_dict()}

    async def mutate_project(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        pid = _pid(q, b)
        rt = self.plugin.world
        action = str(b.get("action") or "start")
        if action == "delete":
            return {"ok": True, "data": {"deleted": rt.store.delete_project(str(b.get("project_id") or ""))}}
        if action == "start":
            proj = rt.clock.start_project(pid, title=str(b.get("title") or ""), outline=str(b.get("outline") or ""), target_parts=int(b.get("target_parts") or 3))
        else:
            proj = rt.clock.advance_project(
                str(b.get("project_id") or ""), action=action, title=str(b.get("title") or ""),
                text=str(b.get("text") or ""), section=int(b.get("section") or 1),
            )
        return {"ok": True, "data": proj.to_dict()}

    async def get_works(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        return {"ok": True, "data": rt.works_schedule.get_works(self._resolve_persona_id(q, b))}

    async def get_schedule(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        return {"ok": True, "data": rt.works_schedule.get_schedule(self._resolve_persona_id(q, b), date=str(q.get("date") or b.get("date") or ""))}

    async def mutate_schedule(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        pid = self._resolve_persona_id(q, b)
        action = str(b.get("action") or "upsert")
        if action == "regenerate":
            weather, _ = rt.geo_weather.get_weather_cached(pid)
            w_lbl = str((weather.get("current") or {}).get("label") or "")
            rt.clock.regenerate_today_plan(pid, weather_label=w_lbl)
            llm_enriched = False
            if bool(b.get("use_llm", True)) and rt._has_chat_llm():
                from .services.schedule_rollover import enrich_daily_plan_with_llm

                card = rt.worldbook.store.get_card_by_persona(pid)
                recent = [e["title"] for e in rt.clock.list_events(pid, limit=5)]
                llm_enriched = await enrich_daily_plan_with_llm(
                    rt.handle,
                    rt.clock,
                    pid,
                    now=time.time(),
                    card_name=card.name if card else pid,
                    card_desc=card.description if card else "",
                    active_projects=rt.clock._active_project_titles(pid),
                    weather_label=w_lbl,
                    recent_titles=recent,
                )
                if llm_enriched:
                    rt.clock.advance_tick(pid, weather_label=w_lbl)
            data = rt.works_schedule.get_schedule(pid)
            data["llm_enriched"] = llm_enriched
            rt.bus.publish(pid, "schedule.updated", {"plan_date": data["plan_date"], "count": data["schedule_count"]})
            return {"ok": True, "data": data}
        item = b.get("item") if isinstance(b.get("item"), dict) else b
        data = rt.works_schedule.mutate_schedule(pid, action=action, item=item)
        rt.bus.publish(pid, "schedule.updated", {"plan_date": data["plan_date"], "count": data["schedule_count"]})
        return {"ok": True, "data": data}

    async def list_cards(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        rt = self.plugin.world
        return {"ok": True, "data": {"items": [c.to_dict() for c in rt.worldbook.store.list_cards()]}}

    async def export_card(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        return {"ok": True, "data": rt.worldbook.export_card_tavern_v2(str(q.get("card_id") or b.get("card_id") or ""))}

    async def mutate_card(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        _, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        if b.get("action") == "delete":
            return {"ok": True, "data": {"deleted": rt.worldbook.store.delete_card(str(b.get("card_id") or ""))}}
        payload = b.get("card") if isinstance(b.get("card"), dict) else b
        return {"ok": True, "data": rt.worldbook.save_card(payload)}

    async def list_worldbooks(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        rt = self.plugin.world
        return {"ok": True, "data": {"items": [wb.to_dict() for wb in rt.worldbook.store.list_worldbooks()]}}

    async def mutate_worldbook(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        _, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        action = str(b.get("action") or "save")
        if action == "delete":
            return {"ok": True, "data": {"deleted": rt.worldbook.store.delete_worldbook(str(b.get("book_id") or ""))}}
        if action == "preview":
            draft = b.get("draft_config") if isinstance(b.get("draft_config"), dict) else {}
            eff_cfg = rt.config_service.effective()
            lim_entries = int(draft.get("worldbook_max_entries", eff_cfg.get("worldbook_max_entries", rt.worldbook.max_entries)))
            lim_const = int(draft.get("max_constant_entries", eff_cfg.get("max_constant_entries", rt.worldbook.max_constant_entries)))
            lim_chars = max(200, int(draft.get("worldbook_max_chars", eff_cfg.get("worldbook_max_chars", rt.worldbook.max_chars))))
            inject_mode = str(draft.get("inject_mode", eff_cfg.get("inject_mode", "extra")))
            res = rt.worldbook.match(
                str(b.get("text") or ""),
                active_scenario=str(b.get("scenario") or ""),
                max_entries=lim_entries,
                max_constant_entries=lim_const,
                max_chars=lim_chars,
            )
            preview = rt.worldbook.format_injection(res)
            used_chars = len(preview)
            const_count = sum(1 for m in res.matched if m.entry.constant)
            kw_count = len(res.matched) - const_count
            return {
                "ok": True,
                "data": {
                    "auto_scenario": res.auto_scenario,
                    "matched_uids": [m.entry.uid for m in res.matched],
                    "preview": preview,
                    "used_chars": used_chars,
                    "max_chars": lim_chars,
                    "budget_pct": round(min(100.0, (used_chars / lim_chars) * 100.0), 1) if lim_chars > 0 else 0.0,
                    "inject_mode": inject_mode,
                    "constant_count": const_count,
                    "keyword_count": kw_count,
                },
            }
        payload = b.get("book") if isinstance(b.get("book"), dict) else b
        return {"ok": True, "data": rt.worldbook.save_worldbook(payload)}

    async def mutate_worldbook_entry(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        _, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        book_id = str(b.get("book_id") or "").strip()
        action = str(b.get("action") or "upsert")
        entry_data = b.get("entry") if isinstance(b.get("entry"), dict) else b
        return {"ok": True, "data": rt.worldbook.mutate_worldbook_entry(book_id, action=action, entry_data=entry_data)}

    async def batch_toggle_worldbook(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        _, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        book_id = str(b.get("book_id") or "").strip()
        uids = [str(u) for u in (b.get("uids") or []) if str(u or "").strip()]
        enabled = bool(b.get("enabled", True))
        return {"ok": True, "data": rt.worldbook.batch_toggle_entries(book_id, uids=uids, enabled=enabled)}

    async def get_config(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        rt = self.plugin.world
        return {"ok": True, "data": rt.config_service.payload()}

    async def update_config(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        _, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        if b.get("reset") is True or b.get("action") == "reset":
            gid = str(b.get("group_id") or "").strip() or None
            return {"ok": True, "data": rt.config_service.reset(group_id=gid)}
        incoming = b.get("config") if isinstance(b.get("config"), dict) else b
        return {"ok": True, "data": rt.config_service.update(incoming)}

    async def get_map(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        return {"ok": True, "data": rt.geo_weather.get_map(_pid(q, b))}

    async def mutate_map(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        pid = _pid(q, b)
        rt = self.plugin.world
        action = str(b.get("action") or "")
        if action == "route":
            route = rt.geo_weather.plan_route(pid, destination_id=str(b.get("destination_id") or ""))
            rt.bus.publish(pid, "map.route", route)
            return {"ok": True, "data": route}
        if action == "reset":
            return {"ok": True, "data": rt.geo_weather.reset_map(pid)}
        if action == "upsert_place":
            return {"ok": True, "data": rt.geo_weather.upsert_place(pid, place_id=str(b.get("place_id") or ""), name=str(b.get("name") or ""), x=float(b.get("x") or 0), y=float(b.get("y") or 0), kind=str(b.get("kind") or "landmark"))}
        if action == "delete_place":
            return {"ok": True, "data": rt.geo_weather.delete_place(pid, place_id=str(b.get("place_id") or ""))}
        if b.get("mode") == "real":
            if "latitude" not in b or "longitude" not in b or b["latitude"] is None or b["longitude"] is None:
                raise ValueError("配置现实地图需要提供 latitude 与 longitude")
            try:
                lat, lon = float(b["latitude"]), float(b["longitude"])
            except (TypeError, ValueError) as exc:
                raise ValueError("latitude 与 longitude 必须为有效数字") from exc
            return {"ok": True, "data": rt.geo_weather.configure_real_map(pid, name=str(b.get("name") or ""), latitude=lat, longitude=lon, tz_name=str(b.get("timezone") or ""), walking_kmh=float(b.get("walking_kmh") or 4.5))}
        return {"ok": True, "data": rt.geo_weather.configure_virtual_map(pid, seed=str(b.get("seed") or ""), places=b.get("places"))}

    async def get_weather(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        force = str(q.get("refresh") or "").lower() in {"1", "true", "yes"}
        return {"ok": True, "data": await rt.geo_weather.get_weather(_pid(q, b), force_refresh=force)}

    async def update_weather(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        return {"ok": True, "data": rt.geo_weather.configure_weather(_pid(q, b), mode=str(b.get("mode") or "simulated"), climate=str(b.get("climate") or "temperate"), tz_name=str(b.get("timezone") or ""), latitude=b.get("latitude"), longitude=b.get("longitude"))}

    async def stream_snapshot(self, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None, **kwargs: Any) -> dict[str, Any]:
        q, b = _merge_inputs(params, body, kwargs)
        rt = self.plugin.world
        pid = _pid(q, b)
        try:
            since_seq = int(q.get("since_seq") or 0)
        except (TypeError, ValueError):
            since_seq = 0
        seq, events = rt.bus.poll_events(pid, since_seq=since_seq)
        was_reset = since_seq > seq
        if was_reset:
            events = []
        return {
            "ok": True,
            "data": {
                "seq": seq, "reset": was_reset, "events": events,
                "snapshot": await self.build_snapshot(pid) if (since_seq <= 0 or was_reset or events) else None,
                "stream_supported": True,
            },
        }