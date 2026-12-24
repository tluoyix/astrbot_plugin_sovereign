"""Single Unified Persona Clock & Narrative State Machine for Sovereign v2."""

from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ..defaults import (
    ACTIVITIES,
    CLOCK_STATES,
    DEFAULT_QUIET_HOURS,
    DEFAULT_TIMEZONE,
    OUTREACH_STATUSES,
)
from ..models import CreativeProject, LifeEvent, OutreachIntent, PersonaClockState
from ..store import WorldSQLiteStore
from .schedule_rollover import rollover_daily_plan_if_needed, settle_body_and_active_slot

_QUIET_RE = re.compile(r"^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$")


def parse_quiet_hours(spec: str) -> tuple[int, int] | None:
    raw = str(spec or "").strip()
    if not raw or raw.lower() in {"off", "none", "disabled"}:
        return None
    m = _QUIET_RE.match(raw)
    if not m:
        return (0, 480)
    h1, m1, h2, m2 = (int(g) for g in m.groups())
    if not (0 <= h1 <= 23 and 0 <= m1 <= 59 and 0 <= h2 <= 24 and 0 <= m2 <= 59 and (h2 < 24 or m2 == 0)):
        return (0, 480)
    start, end = h1 * 60 + m1, h2 * 60 + m2
    return None if start == end else (start, end)


def is_in_quiet_hours(now: float, spec: str = DEFAULT_QUIET_HOURS, tz_name: str = DEFAULT_TIMEZONE) -> bool:
    parsed = parse_quiet_hours(spec)
    if parsed is None:
        return False
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo(DEFAULT_TIMEZONE)
    local = datetime.fromtimestamp(now, tz)
    minute = local.hour * 60 + local.minute
    start, end = parsed
    return (start <= minute < end) if start < end else (minute >= start or minute < end)


class PersonaClockService:
    """Manages persona awake/busy/idle/sleep transitions, causal life events, outreach, and creative projects."""

    def __init__(
        self,
        store: WorldSQLiteStore,
        *,
        default_tz: str = DEFAULT_TIMEZONE,
        default_quiet_hours: str = DEFAULT_QUIET_HOURS,
        idle_threshold_seconds: float = 900.0,
        wall_now=None,
    ) -> None:
        self.store = store
        self.wall_now = wall_now or time.time
        self.default_tz = default_tz
        self.default_quiet_hours = default_quiet_hours
        self.idle_threshold_seconds = max(60.0, float(idle_threshold_seconds))
        self.max_active_projects: int = 4
        self.default_target_parts: int = 3
        self.outreach_hourly_budget: int = 6

    def apply_config(self, cfg: dict[str, Any]) -> None:
        self.default_tz = str(cfg.get("timezone") or DEFAULT_TIMEZONE)
        self.default_quiet_hours = str(cfg.get("quiet_hours") or DEFAULT_QUIET_HOURS)
        self.idle_threshold_seconds = max(60.0, float(cfg.get("idle_threshold_seconds") or 900.0))
        self.max_active_projects = max(1, min(12, int(cfg.get("creative_max_active_projects") or 4)))
        self.default_target_parts = max(1, min(8, int(cfg.get("creative_default_target_parts") or 3)))
        self.outreach_hourly_budget = max(0, int(cfg.get("narrative_outreach_hourly_budget") or 6))

    def get_state(self, persona_id: str) -> PersonaClockState:
        clock = self.store.get_clock(persona_id, default_tz=self.default_tz,
                                     default_quiet_hours=self.default_quiet_hours)
        if not clock.timezone:
            clock.timezone = self.default_tz
        if not clock.quiet_hours:
            clock.quiet_hours = self.default_quiet_hours
        return clock

    def transition(
        self,
        persona_id: str,
        *,
        state: str | None = None,
        activity_code: str | None = None,
        mood: str | None = None,
        location: str | None = None,
        outfit: str | None = None,
        summary: str | None = None,
        quiet_hours: str | None = None,
        timezone: str | None = None,
        busy_seconds: float | None = None,
        now: float | None = None,
    ) -> PersonaClockState:
        ts = self.wall_now() if now is None else float(now)
        clock = self.get_state(persona_id)
        if state is not None:
            if state not in CLOCK_STATES:
                raise ValueError(f"Unsupported persona clock state: {state}")
            clock.state = state
        if activity_code is not None:
            clock.activity_code = activity_code if activity_code in ACTIVITIES else "unknown"
            clock.activity_label = ACTIVITIES[clock.activity_code]
        if mood is not None:
            clock.mood = str(mood).strip()[:40] or clock.mood
        if location is not None:
            clock.location = str(location).strip()[:60] or clock.location
        if outfit is not None:
            clock.outfit = str(outfit).strip()[:80] or clock.outfit
        if summary is not None:
            clock.summary = str(summary).strip()[:240]
        if quiet_hours is not None:
            clock.quiet_hours = str(quiet_hours).strip()[:32]
        if timezone is not None:
            tz_clean = str(timezone).strip()[:80]
            if tz_clean:
                ZoneInfo(tz_clean)
                clock.timezone = tz_clean
        if busy_seconds is not None:
            clock.busy_until = ts + max(0.0, float(busy_seconds))
            if busy_seconds > 0:
                clock.state = "busy"
        clock.revision += 1
        clock.updated_at = ts
        return self.store.save_clock(clock, now=ts)

    def note_interaction(self, persona_id: str, *, now: float | None = None) -> PersonaClockState:
        ts = self.wall_now() if now is None else float(now)
        clock = self.get_state(persona_id)
        clock.last_interaction_at = ts
        if clock.state == "idle":
            clock.state = "awake"
            clock.activity_code = "resting"
            clock.activity_label = ACTIVITIES["resting"]
        clock.revision += 1
        clock.updated_at = ts
        return self.store.save_clock(clock, now=ts)

    def _active_project_titles(self, persona_id: str) -> list[str]:
        return [
            str(p.get("title") or "").strip()
            for p in self.store.list_projects(persona_id)
            if p.get("status") == "active" and str(p.get("kind") or "").lower() != "commitment"
        ]

    def _active_book_titles(self, persona_id: str) -> list[str]:
        return [str(b.get("title") or "").strip() for b in self.store.list_books(persona_id) if str(b.get("title") or "").strip()]

    def advance_tick_detailed(
        self,
        persona_id: str,
        *,
        now: float | None = None,
        idle_seconds: float = 0.0,
        weather_label: str = "",
    ) -> tuple[PersonaClockState, bool, bool]:
        """Advance clock state machine, roll over stale daily_plan, settle body & active slot; returns `(state, is_idle, rolled_over)`."""
        ts = self.wall_now() if now is None else float(now)
        clock = self.get_state(persona_id)
        prev_state = clock.state
        rolled_over = rollover_daily_plan_if_needed(
            clock,
            now=ts,
            active_projects=self._active_project_titles(persona_id),
            book_titles=self._active_book_titles(persona_id),
            weather_label=weather_label,
        )
        quiet = is_in_quiet_hours(ts, clock.quiet_hours, clock.timezone)
        if quiet:
            clock.state = "sleep"
            clock.activity_code = "sleeping"
            clock.activity_label = "深夜熟睡"
            clock.busy_until = 0.0
        elif clock.busy_until > ts:
            clock.state = "busy"
        else:
            since_chat = max(float(idle_seconds), ts - clock.last_interaction_at if clock.last_interaction_at else float(idle_seconds))
            if since_chat >= self.idle_threshold_seconds:
                clock.state = "idle"
                if clock.activity_code in {"sleeping", "unknown"}:
                    clock.activity_code = "idle"
                    clock.activity_label = ACTIVITIES["idle"]
            else:
                clock.state = "awake"
                if clock.activity_code == "sleeping":
                    clock.activity_code = "resting"
                    clock.activity_label = ACTIVITIES["resting"]

        settle_body_and_active_slot(clock, now=ts, is_quiet=quiet, weather_label=weather_label, rolled_over=rolled_over)
        if clock.state != prev_state:
            clock.revision += 1
            self.record_event(
                persona_id,
                kind="clock.transition",
                title=f"状态切换：{prev_state} -> {clock.state}",
                detail=f"当前活动：{clock.activity_label}，地点：{clock.location}",
                now=ts,
            )
        if rolled_over:
            self.record_event(
                persona_id,
                kind="schedule.rollover",
                title=f"生成今日日程（{clock.plan_date}）",
                detail=f"共规划 {len(clock.daily_plan)} 个时段，当前状态：{clock.activity_label}",
                now=ts,
            )
        clock.updated_at = ts
        self.store.save_clock(clock, now=ts)
        return clock, (clock.state == "idle"), rolled_over

    def advance_tick(
        self,
        persona_id: str,
        *,
        now: float | None = None,
        idle_seconds: float = 0.0,
        weather_label: str = "",
    ) -> tuple[PersonaClockState, bool]:
        """Advance clock state machine on `on_idle_tick`; returns `(state, entered_idle_awake)`."""
        clock, is_idle, _ = self.advance_tick_detailed(persona_id, now=now, idle_seconds=idle_seconds, weather_label=weather_label)
        return clock, is_idle

    def regenerate_today_plan(self, persona_id: str, *, now: float | None = None, weather_label: str = "") -> PersonaClockState:
        """Force-generate a fresh daily schedule for today, preserving older agenda history."""
        ts = self.wall_now() if now is None else float(now)
        clock = self.get_state(persona_id)
        rollover_daily_plan_if_needed(
            clock,
            now=ts,
            active_projects=self._active_project_titles(persona_id),
            book_titles=self._active_book_titles(persona_id),
            weather_label=weather_label,
            force=True,
        )
        quiet = is_in_quiet_hours(ts, clock.quiet_hours, clock.timezone)
        settle_body_and_active_slot(clock, now=ts, is_quiet=quiet, weather_label=weather_label, rolled_over=True)
        clock.updated_at = ts
        self.store.save_clock(clock, now=ts)
        self.record_event(persona_id, kind="schedule.regenerate", title=f"重新生成今日日程（{clock.plan_date}）", now=ts)
        return clock

    # ---- Causal Life Events ----

    def record_event(
        self,
        persona_id: str,
        *,
        kind: str,
        title: str,
        detail: str = "",
        cause_event_id: str = "",
        fact_kind: str = "fiction",
        metadata: dict[str, Any] | None = None,
        now: float | None = None,
    ) -> LifeEvent:
        ev = LifeEvent(
            persona_id=persona_id,
            kind=str(kind or "observation")[:60],
            title=str(title or "生活事件").strip()[:120],
            detail=str(detail or "").strip()[:500],
            cause_event_id=str(cause_event_id or "").strip(),
            fact_kind=str(fact_kind or "fiction"),
            occurred_at=self.wall_now() if now is None else float(now),
            metadata=dict(metadata or {}),
        )
        return self.store.add_life_event(ev)

    def list_events(self, persona_id: str, *, limit: int = 30) -> list[dict[str, Any]]:
        return self.store.list_life_events(persona_id, limit=limit)

    # ---- Outreach Intents ----

    def propose_outreach(
        self,
        persona_id: str,
        *,
        target_umo: str,
        topic: str,
        draft_text: str,
        source_event_id: str = "",
        ttl_seconds: float = 7200.0,
    ) -> OutreachIntent:
        now = self.wall_now()
        if self.outreach_hourly_budget > 0:
            recent = [r for r in self.store.list_outreach(persona_id) if (now - float(r.get("created_at") or 0.0)) < 3600.0]
            if len(recent) >= self.outreach_hourly_budget:
                raise ValueError(f"本小时外联意图已达上限（{self.outreach_hourly_budget}）")
        intent = OutreachIntent(
            persona_id=persona_id,
            target_umo=str(target_umo or "").strip(),
            topic=str(topic or "").strip()[:120],
            draft_text=str(draft_text or "").strip()[:500],
            status="pending",
            source_event_id=source_event_id,
            created_at=now,
            expires_at=now + max(60.0, float(ttl_seconds)),
        )
        return self.store.save_outreach(intent)

    def update_outreach_status(self, persona_id: str, intent_id: str, status: str) -> dict[str, Any] | None:
        if status not in OUTREACH_STATUSES:
            raise ValueError(f"Unsupported outreach status: {status}")
        rows = self.store.list_outreach(persona_id)
        for r in rows:
            if r["intent_id"] == intent_id:
                intent = OutreachIntent(**{**r, "status": status})
                self.store.save_outreach(intent)
                return intent.to_dict()
        return None

    # ---- Creative Projects ----

    def start_project(self, persona_id: str, *, title: str, outline: str = "", target_parts: int | None = None) -> CreativeProject:
        clean_title = str(title or "").strip()[:80]
        if not clean_title:
            raise ValueError("请填写创作项目标题")
        active = [p for p in self.store.list_projects(persona_id) if p.get("status") == "active"]
        if len(active) >= self.max_active_projects:
            raise ValueError(f"最多同时进行 {self.max_active_projects} 个创作项目，请先完成或暂停已有项目")
        parts_goal = self.default_target_parts if target_parts is None else int(target_parts)
        proj = CreativeProject(
            persona_id=persona_id,
            title=clean_title,
            outline=str(outline or "").strip()[:600],
            status="active",
            stage="outline",
            target_parts=max(1, min(parts_goal, 8)),
        )
        self.store.save_project(proj)
        self.record_event(persona_id, kind="project.start", title=f"建立创作项目《{clean_title}》", detail=proj.outline[:200])
        return proj

    def advance_project(self, project_id: str, *, action: str, title: str = "", text: str = "", section: int = 1) -> CreativeProject:
        proj = self.store.get_project(project_id)
        if proj is None:
            raise KeyError(f"Project not found: {project_id}")
        if action == "pause":
            proj.status = "paused"
        elif action == "resume":
            proj.status = "active"
        elif action == "write":
            if proj.status != "active":
                raise ValueError("项目未处于进行中状态")
            if len(proj.parts) >= proj.target_parts:
                raise ValueError("初稿段落已齐，请修订或定稿")
            num = len(proj.parts) + 1
            proj.parts.append({"number": num, "title": title or f"第{num}段", "text": text[:1000], "revised": False})
            proj.stage = "revision" if len(proj.parts) >= proj.target_parts else "draft"
        elif action == "revise":
            idx = max(1, int(section)) - 1
            if idx >= len(proj.parts):
                raise ValueError("段落编号不存在")
            proj.parts[idx]["text"] = text[:1000]
            proj.parts[idx]["revised"] = True
            proj.stage = "ready" if all(p.get("revised") for p in proj.parts) else "revision"
        elif action == "finish":
            proj.status = "completed"
            proj.stage = "completed"
        elif action == "update_outline":
            if title.strip():
                proj.title = title.strip()[:80]
            if text:
                proj.outline = text.strip()[:600]
        else:
            raise ValueError(f"Unsupported project action: {action}")
        proj.revision += 1
        self.store.save_project(proj)
        self.record_event(proj.persona_id, kind=f"project.{action}", title=f"创作项目《{proj.title}》：{action}")
        return proj

    def build_context_block(self, persona_id: str) -> str:
        clock = self.get_state(persona_id)
        events = self.list_events(persona_id, limit=3)
        projects = [p for p in self.store.list_projects(persona_id) if p.get("status") == "active"]
        lines = [
            f"状态：{clock.state}（活动：{clock.activity_label}）",
            f"地点：{clock.location}｜心情：{clock.mood}｜穿搭：{clock.outfit}",
        ]
        if clock.summary:
            lines.append(f"近况：{clock.summary}")
        if projects:
            proj_txt = "、".join(f"《{p['title']}》({p['stage']})" for p in projects[:2])
            lines.append(f"进行中创作：{proj_txt}")
        if events:
            ev_txt = "；".join(e["title"] for e in events[:3])
            lines.append(f"近期生活动态：{ev_txt}")
        return "\n".join(lines)
