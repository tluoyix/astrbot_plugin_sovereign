"""Absorbed World core runtime (Phase 2c), wired strictly into the vendored internal sdk.

Trimmed from Character World v2 `DynamicsWorldRuntime`:
- cabin SceneService / PostcardRenderer removed (no cabin3d assets);
- HorizonsService removed (horizons owned by horizons_derive);
- sdk WorldAPI/static mounts removed (panel APIs registered on the sovereign
  host by `host_main.WorldSubsystem._register_panel_apis`);
- geo_weather keeps lightweight place/weather logic; azgaar dir is absent so
  `azgaar_available()` degrades to False (text-only, no map rendering).
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from .sdk import (
    ExtensionHandle,
    IdleTickEvent,
    PersonaChangedEvent,
    ReplyContext,
    TurnEvent,
    register_extension,
)
from .defaults import (
    API_PREFIX,
    DEFAULT_MAX_ENTRIES,
    DEFAULT_MAX_INJECT_CHARS,
    DEFAULT_QUIET_HOURS,
    DEFAULT_TIMEZONE,
    PLUGIN_ID,
    PLUGIN_VERSION,
)
from .services import (
    GeographyWeatherService,
    PersonaClockService,
    WorksScheduleService,
    WorldBookService,
    WorldCommandService,
    WorldConfigService,
    WorldEventBus,
    WorldSubsystemsService,
)
from .services.subsystems import VISITOR_POLICY_MODES
from .store import WorldSQLiteStore

# 吸收版不携带任何静态资产（azgaar/cabin3d 均排除）。目录刻意不存在：
# geo_weather.azgaar_available() 自然降级为 False，仅保留地点/天气文本。
STATIC_ASSETS_DIR = Path(__file__).resolve().parent / "static_assets"


class DynamicsWorldRuntime:
    """Unified absorbed runtime wiring PersonaClock, WorldBook, Geo/Weather, Subsystems and Commands."""

    def __init__(self, *, db_path: str | Path, config: dict[str, Any] | None = None, wall_now=None) -> None:
        self.wall_now = wall_now or time.time
        self.config = dict(config or {})
        self.store = WorldSQLiteStore(db_path, wall_now=self.wall_now)
        self.handle: ExtensionHandle = register_extension(
            PLUGIN_ID, PLUGIN_VERSION, title="角色世界", official=True, api_prefix=API_PREFIX,
            description="统一角色时钟与叙事、角色卡与世界书、轻量地点与天气（统御内部世界核心）",
        )
        self.bus = WorldEventBus()
        self.config_service = WorldConfigService(self.store, initial_config=self.config, on_apply=self._apply_live_config)
        self.config = self.config_service.effective()
        tz = str(self.config.get("timezone") or DEFAULT_TIMEZONE)
        self.clock = PersonaClockService(
            self.store, wall_now=self.wall_now, default_tz=tz, default_quiet_hours=str(self.config.get("quiet_hours") or DEFAULT_QUIET_HOURS),
        )
        self.worldbook = WorldBookService(
            self.store,
            max_entries=int(self.config.get("worldbook_max_entries") or DEFAULT_MAX_ENTRIES),
            max_chars=int(self.config.get("worldbook_max_chars") or DEFAULT_MAX_INJECT_CHARS),
        )
        self.geo_weather = GeographyWeatherService(self.store, azgaar_dir=STATIC_ASSETS_DIR / "azgaar", default_tz=tz)
        self.works_schedule = WorksScheduleService(self.store, self.clock)
        self.subsystems = WorldSubsystemsService(
            self.store, self.bus, default_visitor_policy=str(self.config.get("default_visitor_policy") or "auto"),
        )
        self.commands = WorldCommandService(
            clock=self.clock, worldbook=self.worldbook, geo_weather=self.geo_weather,
            works_schedule=self.works_schedule, subsystems=self.subsystems,
            config_service=self.config_service,
        )
        self._generation = 0
        self._closed = False
        self._jobs: set[asyncio.Task] = set()
        self._owner_current = None
        self._apply_live_config(self.config)
        self._queued_weather: set[str] = set()
        self._queued_schedule_llm: set[str] = set()
        self._pending_schedule_llm: dict[str, tuple[float, str]] = {}
        self._last_prune: dict[str, float] = {}
        self._last_idle_tick_at: float = 0.0
        self._heartbeat_task: asyncio.Task[Any] | None = None
        self._bind_hooks()

    def _apply_live_config(self, cfg: dict[str, Any]) -> None:
        self._generation += 1
        self.config = dict(cfg)
        self.clock.apply_config(cfg)
        self.worldbook.apply_config(cfg)
        self.geo_weather.apply_config(cfg)
        vp = str(cfg.get("default_visitor_policy") or "auto").strip()
        if vp in VISITOR_POLICY_MODES:
            self.subsystems.default_visitor_policy = vp

    def _bind_hooks(self) -> None:
        self.handle.on("on_turn_ingested", self.on_turn_ingested, priority=40)
        self.handle.on("on_idle_tick", self.on_idle_tick, priority=30)
        self.handle.on("on_persona_changed", self.on_persona_changed, priority=30)
        self.handle.use("before_reply_context", self.before_reply_context, priority=30)

    def _is_enabled(self) -> bool:
        return (not self._closed and not self.handle.disposed and bool(self.config.get("enabled", True))
                and (self._owner_current is None or self._owner_current()))

    def generation(self):
        return (self._generation, self.config.get("persona_id"),
                tuple(self.config.get("narrative_sessions") or ()))

    def _submit(self, job, *, name, timeout):
        if not self._is_enabled() or len(self._jobs) >= 16:
            return False
        stamp = self.generation()

        async def run():
            try:
                async with asyncio.timeout(timeout):
                    await job(lambda: self._is_enabled() and stamp == self.generation())
            except Exception as exc:
                from astrbot.api import logger
                logger.warning("[SovereignWorld] Deferred job failed type=%s", type(exc).__name__)

        task = asyncio.create_task(run(), name=name)
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)
        return True

    async def shutdown(self):
        self._closed = True
        tasks = list(self._jobs)
        if self._heartbeat_task is not None:
            tasks.append(self._heartbeat_task)
        self.stop_heartbeat()
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._jobs.clear()
        self._queued_weather.clear()
        self._queued_schedule_llm.clear()
        self._pending_schedule_llm.clear()
        self.dispose()

    def _resolve_event_persona(self, raw_persona_id: str) -> str:
        raw = str(raw_persona_id or "").strip()
        if raw and raw != "default":
            return raw
        cfg_pid = str(self.config.get("persona_id") or "").strip()
        return cfg_pid or raw or "default"

    def _has_running_loop(self) -> bool:
        try:
            asyncio.get_running_loop()
            return True
        except RuntimeError:
            return False

    def _has_chat_llm(self) -> bool:
        gw = getattr(self.handle.llm, "_gw", self.handle.llm)
        backends = getattr(gw, "_backends", None)
        return bool(isinstance(backends, dict) and backends.get("chat"))

    def _schedule_weather_refresh(self, persona_id: str, now: float | None = None) -> bool:
        if persona_id in self._queued_weather or not self._has_running_loop():
            return False
        self._queued_weather.add(persona_id)

        async def _job(current) -> None:
            try:
                if current():
                    await self.geo_weather.get_weather(persona_id, force_refresh=True, now=now, current=current)
            finally:
                self._queued_weather.discard(persona_id)

        if not self._submit(_job, name="world_weather", timeout=15.0):
            self._queued_weather.discard(persona_id)
            return False
        return True

    def _schedule_llm_schedule_enrich(self, persona_id: str, now: float, weather_label: str) -> bool:
        if not self._is_enabled() or persona_id in self._queued_schedule_llm:
            return False
        if not self._has_running_loop():
            self._pending_schedule_llm[persona_id] = (now, weather_label)
            return False
        if not self._has_chat_llm():
            return False
        self._pending_schedule_llm.pop(persona_id, None)
        self._queued_schedule_llm.add(persona_id)

        async def _job(current) -> None:
            try:
                if not current():
                    return
                from .services.schedule_rollover import enrich_daily_plan_with_llm

                card = self.worldbook.store.get_card_by_persona(persona_id)
                recent = [e["title"] for e in self.clock.list_events(persona_id, limit=5)]
                ok = await enrich_daily_plan_with_llm(
                    self.handle,
                    self.clock,
                    persona_id,
                    now=now,
                    card_name=card.name if card else persona_id,
                    card_desc=card.description if card else "",
                    active_projects=self.clock._active_project_titles(persona_id),
                    weather_label=weather_label,
                    recent_titles=recent,
                    current=lambda: current() and self.store.get_card_by_persona(persona_id) == card,
                )
                if ok and current():
                    st, _ = self.clock.advance_tick(persona_id, now=self.wall_now(), weather_label=weather_label)
                    self.bus.publish(persona_id, "schedule.updated", {"plan_date": st.plan_date, "count": len(st.daily_plan)})
            finally:
                self._queued_schedule_llm.discard(persona_id)

        if not self._submit(_job, name="world_schedule", timeout=30.0):
            self._queued_schedule_llm.discard(persona_id)
            return False
        return True

    def _target_personas(self, event_persona_id: str = "") -> list[str]:
        known = [p for p in self.store.list_personas() if p]
        ev_pid = self._resolve_event_persona(event_persona_id) if event_persona_id else ""
        if known:
            if ev_pid and ev_pid != "default" and ev_pid not in known:
                known.append(ev_pid)
            non_default = [p for p in known if p != "default"]
            return non_default or known
        return [ev_pid or "default"]

    def catch_up_all_personas(self, *, now: float | None = None) -> list[str]:
        """Advance all known personas immediately (startup catch-up / fallback heartbeat)."""
        if not self._is_enabled():
            return []
        ts = self.wall_now() if now is None else float(now)
        targets = [p for p in self.store.list_personas() if p]
        if not targets:
            return []
        non_default = [p for p in targets if p != "default"]
        active_targets = non_default or targets
        updated: list[str] = []
        for pid in active_targets:
            weather, wx_stale = self.geo_weather.get_weather_cached(pid, now=ts)
            w_lbl = str((weather.get("current") or {}).get("label") or "")
            clock_state, _, rolled_over = self.clock.advance_tick_detailed(pid, now=ts, weather_label=w_lbl)
            self.bus.publish(pid, "clock.tick", clock_state.to_dict())
            if rolled_over:
                self._schedule_llm_schedule_enrich(pid, ts, w_lbl)
            if wx_stale:
                self._schedule_weather_refresh(pid, now=ts)
            updated.append(pid)
        return updated

    def start_heartbeat(self, interval_seconds: float = 60.0) -> bool:
        """Start lightweight fallback heartbeat loop if an event loop is running."""
        if not self._is_enabled():
            return False
        if self._heartbeat_task is not None and not self._heartbeat_task.done():
            return True
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return False

        for pid, (ts_p, w_p) in list(self._pending_schedule_llm.items()):
            self._schedule_llm_schedule_enrich(pid, ts_p, w_p)

        async def _loop() -> None:
            while True:
                await asyncio.sleep(max(5.0, float(interval_seconds)))
                if self._closed or self.handle.disposed:
                    return
                if not self._is_enabled():
                    continue
                if (time.monotonic() - self._last_idle_tick_at) >= max(4.0, float(interval_seconds) - 5.0):
                    self.catch_up_all_personas()

        self._heartbeat_task = loop.create_task(_loop(), name="sovereign_world_clock_heartbeat")
        return True

    def stop_heartbeat(self) -> None:
        task = self._heartbeat_task
        self._heartbeat_task = None
        if task is not None and not task.done():
            task.cancel()

    async def on_turn_ingested(self, event: TurnEvent) -> None:
        if not self._is_enabled():
            return
        if not event.is_bot:
            self.clock.note_interaction(self._resolve_event_persona(event.persona_id), now=event.timestamp)

    async def on_idle_tick(self, event: IdleTickEvent) -> None:
        """Fast clock tick (<10ms); advances all known personas & schedules background weather/schedule."""
        if not self._is_enabled():
            return
        self._last_idle_tick_at = time.monotonic()
        self.start_heartbeat()
        targets = self._target_personas(event.persona_id)
        for persona_id in targets:
            weather, wx_stale = self.geo_weather.get_weather_cached(persona_id, now=event.now)
            w_lbl = str((weather.get("current") or {}).get("label") or "")
            clock_state, _is_idle, rolled_over = self.clock.advance_tick_detailed(
                persona_id, now=event.now, idle_seconds=event.idle_seconds, weather_label=w_lbl,
            )
            self.bus.publish(persona_id, "clock.tick", clock_state.to_dict())
            if rolled_over:
                self._schedule_llm_schedule_enrich(persona_id, event.now, w_lbl)
            if (event.now - self._last_prune.get(persona_id, 0.0)) >= 3600.0:
                self._last_prune[persona_id] = event.now
                self.store.prune_old_records(persona_id)
                self.subsystems.repo.prune_activity(persona_id)
            if wx_stale:
                self._schedule_weather_refresh(persona_id, now=event.now)

    async def on_persona_changed(self, event: PersonaChangedEvent) -> None:
        if not self._is_enabled():
            return
        self._generation += 1
        persona_id = self._resolve_event_persona(event.new_persona_id)
        self.clock.record_event(
            persona_id, kind="persona.changed",
            title=f"切换角色：{event.old_persona_id or '无'} -> {persona_id}", now=event.timestamp,
        )

    async def before_reply_context(self, ctx: ReplyContext) -> ReplyContext:
        """Strictly local/non-blocking context injection (world card/clock/worldbook/weather)."""
        if not self._is_enabled():
            return ctx
        persona_id = self._resolve_event_persona(ctx.persona_id)
        if card := self.worldbook.store.get_card_by_persona(persona_id):
            ctx.add_block("world_card", self.worldbook.build_card_prompt(card, is_group=bool(ctx.group_id)))
        ctx.add_block("world_clock", self.clock.build_context_block(persona_id))
        if self.worldbook.enabled:
            scan_text = self.worldbook.build_scan_text(ctx.trigger_text, ctx.history)
            wb_match = self.worldbook.match(
                scan_text,
                active_scenario=str(ctx.extra.get("scenario") or ""),
                book_ids=self.worldbook.resolve_persona_book_ids(persona_id),
            )
            if wb_text := self.worldbook.format_injection(wb_match):
                ctx.add_block("worldbook", wb_text)
        weather, wx_stale = self.geo_weather.get_weather_cached(persona_id)
        if wx_stale:
            self._schedule_weather_refresh(persona_id)
        cur = weather.get("current") or {}
        if cur.get("label"):
            ctx.add_block("world_weather", f"当前天气：{cur['label']} {cur.get('temperature', '--')}°C")
        return ctx

    def dispose(self) -> None:
        self._closed = True
        for task in tuple(self._jobs):
            if not task.done():
                task.cancel()
        self.stop_heartbeat()
        self.handle.dispose()
        self.store.close()