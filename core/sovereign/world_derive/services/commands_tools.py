"""Chat commands and LLM tool handlers for the absorbed World core (Phase 2c).

Trimmed from Character World v2: cabin commands (小屋/投递/浇水/书架/探访) and
horizons commands/tools (安利/见闻退订/见闻恢复/共读进度) removed — cabin is out
of scope and horizons is owned by horizons_derive.
"""

from __future__ import annotations

from typing import Any

from .config_service import WorldConfigService
from .geography_weather import GeographyWeatherService
from .persona_clock import PersonaClockService
from .subsystems import WorldSubsystemsService
from .works_schedule import WorksScheduleService
from .worldbook import WorldBookService


class WorldCommandService:
    """Testable business logic for the retained World chat commands and LLM tool."""

    def __init__(
        self,
        *,
        clock: PersonaClockService,
        worldbook: WorldBookService,
        geo_weather: GeographyWeatherService,
        works_schedule: WorksScheduleService,
        subsystems: WorldSubsystemsService,
        config_service: WorldConfigService,
    ) -> None:
        self.clock = clock
        self.worldbook = worldbook
        self.geo_weather = geo_weather
        self.works_schedule = works_schedule
        self.subsystems = subsystems
        self.config_service = config_service

    def resolve_persona_id(self, persona_id: str = "") -> str:
        raw = str(persona_id or "").strip()
        if raw and raw != "default":
            return raw
        cfg_pid = str(self.config_service.effective().get("persona_id") or "").strip()
        if cfg_pid:
            return cfg_pid
        return raw or "default"

    def _cfg(self) -> dict[str, Any]:
        return self.config_service.effective()

    def catalog(self) -> dict[str, Any]:
        """Return structured metadata of the retained World commands and LLM tool."""
        commands = [
            {"name": "世界手账", "aliases": ["今日手账", "world_journal"], "usage": "/世界手账", "scope": "world", "desc": "查看今日角色日程、生理状态、创作与近况"},
            {"name": "角色世界", "aliases": ["dworld"], "usage": "/角色世界 [列表|角色卡|推进]", "scope": "admin", "desc": "查看或推进角色世界状态（管理员）"},
        ]
        tools = [
            {"name": "get_dynamics_world_state", "scope": "world", "desc": "获取角色当前作息状态、天气、今日日程与创作概览"},
        ]
        return {"commands": commands, "tools": tools, "commands_count": len(commands), "tools_count": len(tools)}

    # ---- World Chat Commands ----

    def cmd_world_journal(self, *, persona_id: str = "") -> str:
        pid = self.resolve_persona_id(persona_id)
        clk = self.clock.get_state(pid)
        sched = self.works_schedule.get_schedule(pid)
        works = self.works_schedule.get_works(pid)
        weather, _ = self.geo_weather.get_weather_cached(pid)
        cur_w = weather.get("current") or {}
        body = sched["body"]
        lines = [
            f"【今日世界手账 · {sched['selected_date']}】",
            f"状态：{clk.state} · {clk.activity_label}｜地点：{clk.location}｜心情：{clk.mood}",
        ]
        if cur_w.get("label"):
            lines.append(f"天气：{cur_w['label']} {cur_w.get('temperature', '--')}°C")
        if body.get("energy") is not None:
            e = round(float(body["energy"]) * 100) if float(body["energy"]) <= 1.0 else round(float(body["energy"]))
            lines.append(f"体能精力：{e}%｜状态注记：{'、'.join(body.get('reasons') or ['平稳'])}")
        if sched.get("subjective_state"):
            lines.append(f"心境：{sched['subjective_state'][:100]}")
        plan = sched.get("daily_plan") or []
        if plan:
            lines.append("今日日程：" + "；".join(f"{p.get('start_label', '')} {p.get('activity', '')}".strip() for p in plan[:5]))
        if works["projects"]:
            lines.append("写作作品：" + "、".join(f"《{p['title']}》({p.get('chapters_count', 0)}章)" for p in works["projects"][:3]))
        return "\n".join(lines)

    def cmd_world_admin(self, *, text: str = "", persona_id: str = "") -> str:
        pid = self.resolve_persona_id(persona_id)
        arg = str(text or "").strip()
        if arg in {"推进", "tick"}:
            st, is_idle = self.clock.advance_tick(pid)
            return f"已推进角色时钟：{st.state} · {st.activity_label}（idle={is_idle}）"
        if arg == "角色卡":
            cards = self.worldbook.store.list_cards()
            return f"角色卡（{len(cards)}）：{'、'.join(c.name for c in cards[:8]) or '无'}"
        if arg in {"列表", "list"}:
            books = self.worldbook.store.list_worldbooks()
            cards = self.worldbook.store.list_cards()
            return f"世界书（{len(books)}）：{'、'.join(b.name for b in books[:8]) or '无'}\n角色卡（{len(cards)}）：{'、'.join(c.name for c in cards[:8]) or '无'}"
        clk = self.clock.get_state(pid)
        return f"角色世界运行中｜角色：{pid}｜状态：{clk.state}({clk.activity_label})｜世界书：{len(self.worldbook.store.list_worldbooks())} 本"

    # ---- LLM Tool ----

    def tool_get_world_state(self, *, persona_id: str = "") -> str:
        pid = self.resolve_persona_id(persona_id)
        journal = self.cmd_world_journal(persona_id=pid)
        eco = self.subsystems.get_ecology(pid)
        ks = self.subsystems.get_keepsakes(pid)
        slot_titles = [s.get("title", "") for s in ks["slot_list"][:4] if s.get("title")]
        extra = (
            f"\n花园：花圃({eco['flowerbed']['stage']}) / 菜畦({eco['veg_patch']['stage']})"
            f"\n桌面与窗台陈列：{'、'.join(slot_titles) or '暂无'}"
        )
        return journal + extra