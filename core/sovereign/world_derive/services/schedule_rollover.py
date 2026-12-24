"""Daily schedule rollover, real-time slot execution, physiological body settling, and optional LLM enrichment."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from ..defaults import ACTIVITIES, DEFAULT_QUIET_HOURS, DEFAULT_TIMEZONE
from ..models import PersonaClockState, new_uid

_QUIET_RE = re.compile(r"^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$")
_HHMM_RE = re.compile(r"^(\d{1,2}):(\d{2})$")

_SLOT_RULES: tuple[tuple[tuple[str, ...], str, str, str], ...] = (
    (("睡", "眠", "熄灯", "入梦"), "sleeping", "小屋卧室", "安稳"),
    (("写作", "手稿", "构思", "修订", "草稿", "素描", "手账"), "writing", "小屋书房", "专注"),
    (("阅读", "读书", "书架", "翻阅", "见闻", "笔记"), "reading", "小屋书房", "沉静"),
    (("早饭", "早餐", "午饭", "午餐", "晚饭", "晚餐", "厨房", "料理", "泡茶", "花茶", "点心"), "eating", "小屋餐厅", "惬意"),
    (("花圃", "菜畦", "浇水", "院落", "庭院", "花园", "园艺"), "chores", "小屋庭院", "舒心"),
    (("散步", "采风", "出门", "街区", "逛", "海湾"), "walking", "镇上街区", "轻快"),
    (("洗漱", "整理", "收拾", "打扫", "家务"), "chores", "小屋客厅", "清爽"),
    (("游戏", "电玩", "棋"), "gaming", "小屋书房", "兴致勃勃"),
    (("小憩", "发呆", "听风", "放松", "休息"), "resting", "小屋窗边", "松弛"),
)


def tz_of(tz_name: str) -> ZoneInfo:
    try:
        return ZoneInfo(tz_name or DEFAULT_TIMEZONE)
    except Exception:
        return ZoneInfo(DEFAULT_TIMEZONE)


def today_date_str(now: float, tz_name: str = DEFAULT_TIMEZONE) -> str:
    return datetime.fromtimestamp(float(now), tz_of(tz_name)).strftime("%Y-%m-%d")


def fmt_hhmm(ts: float, tz_name: str = DEFAULT_TIMEZONE) -> str:
    return datetime.fromtimestamp(float(ts), tz_of(tz_name)).strftime("%H:%M")


def parse_slot_ts(date_str: str, hhmm: str, tz: ZoneInfo) -> float:
    m = _HHMM_RE.match(str(hhmm or "09:00").strip())
    hour = max(0, min(23, int(m.group(1)))) if m else 9
    minute = max(0, min(59, int(m.group(2)))) if m else 0
    dt = datetime.strptime(date_str, "%Y-%m-%d").replace(hour=hour, minute=minute, tzinfo=tz)
    return dt.timestamp()


def _parse_quiet_window(spec: str) -> tuple[str, str]:
    m = _QUIET_RE.match(str(spec or DEFAULT_QUIET_HOURS).strip())
    if not m:
        return ("00:00", "08:00")
    h1, m1, h2, m2 = (int(g) for g in m.groups())
    if not (0 <= h1 <= 23 and 0 <= m1 <= 59 and 0 <= h2 <= 23 and 0 <= m2 <= 59):
        return ("00:00", "08:00")
    return (f"{h1:02d}:{m1:02d}", f"{h2:02d}:{m2:02d}")


def infer_slot_meta(activity: str) -> tuple[str, str, str]:
    text = str(activity or "").strip()
    for keywords, code, loc, mood in _SLOT_RULES:
        if any(k in text for k in keywords):
            return code, loc, mood
    return "resting", "小屋书房", "平静"


def _normalize_meter(val: Any, default: float) -> float:
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    if num <= 1.05:
        num *= 100.0
    return max(5.0, min(100.0, num))


def _normalize_reasons(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, dict):
            txt = str(item.get("text") or item.get("reason") or item.get("kind") or "").strip()
        else:
            txt = str(item or "").strip()
        if txt and txt not in seen:
            seen.add(txt)
            out.append(txt)
    return out


def build_daily_plan_items(
    persona_id: str,
    date_str: str,
    *,
    tz_name: str = DEFAULT_TIMEZONE,
    quiet_hours: str = DEFAULT_QUIET_HOURS,
    active_projects: list[str] | None = None,
    book_titles: list[str] | None = None,
    weather_label: str = "",
    variant: int = 0,
) -> list[dict[str, Any]]:
    """Build a realistic persona-aware daily schedule for `date_str`, respecting `quiet_hours`."""
    tz = tz_of(tz_name)
    q_start, q_end = _parse_quiet_window(quiet_hours)
    wake_hhmm = q_end if q_start < q_end else "08:00"
    proj = (active_projects or [""])[0].strip()
    book = (book_titles or [""])[0].strip()
    digest = hashlib.sha256(f"{persona_id}:{date_str}:{variant}".encode()).digest()
    pick = digest[0] % 3

    is_rainy = any(w in str(weather_label or "") for w in ("雨", "雪", "雷"))
    morning_garden = "在窗边整理干花并观察窗外雨景" if is_rainy else "照料院落花圃与菜畦，顺手浇水除草"
    creative_slot = f"伏案续写与修订《{proj}》" if proj else ("整理随身素描本与零散灵感" if pick != 1 else "写一段今日观察随笔")
    reading_slot = f"泡一壶花茶，续读《{book}》并记笔记" if book else "翻阅书架旧书与近期见闻笔记"
    afternoon_outing = (
        "窗边听雨、冲一杯热饮并画速写"
        if is_rainy
        else ("去镇上街区慢慢散步采风", "在庭院藤椅上晒太阳并构思新片段", "出门逛逛书店与花铺")[pick]
    )
    evening_slot = f"晚间润色《{proj}》的细节段落" if proj else "在台灯下整理见闻摘录与听音乐"

    raw_slots: list[tuple[str, str, str]] = [
        ("00:00", wake_hhmm, "夜间熟睡"),
        (wake_hhmm, "08:40", "醒来洗漱、开窗透气并整理床铺"),
        ("08:40", "09:20", "准备并享用温热早餐与早茶"),
        ("09:20", "10:30", morning_garden),
        ("10:30", "12:00", creative_slot),
        ("12:00", "13:00", "用储藏室食材准备午饭并慢慢用餐"),
        ("13:00", "14:15", "午后小憩与发呆放空"),
        ("14:15", "15:45", reading_slot),
        ("15:45", "17:15", afternoon_outing),
        ("17:30", "18:30", "准备晚饭、收拾厨房并补充水分"),
        ("19:00", "21:00", evening_slot),
        ("21:00", "22:45", "整理今日世界手账、泡晚安花茶与放松"),
        ("22:45", "23:59", "睡前洗漱、拉好帘幕并准备入睡"),
    ]
    items: list[dict[str, Any]] = []
    for idx, (s_hhmm, e_hhmm, act) in enumerate(raw_slots):
        start_ts = parse_slot_ts(date_str, s_hhmm, tz)
        end_ts = parse_slot_ts(date_str, e_hhmm, tz)
        if end_ts <= start_ts:
            continue
        code, loc, mood = infer_slot_meta(act)
        items.append({
            "id": f"plan_{date_str.replace('-', '')}_{idx:02d}",
            "date": date_str,
            "start": start_ts,
            "end": end_ts,
            "start_label": s_hhmm,
            "end_label": e_hhmm,
            "activity": act,
            "fact_kind": "plan",
            "activity_code": code,
            "location": loc,
            "mood": mood,
        })
    return items


def _merge_agenda(existing: list[dict[str, Any]], incoming: list[dict[str, Any]], *, max_items: int = 300) -> list[dict[str, Any]]:
    by_id: dict[str, dict[str, Any]] = {}
    for raw in (*existing, *incoming):
        if not isinstance(raw, dict):
            continue
        item_id = str(raw.get("id") or "").strip() or new_uid("ag_")
        by_id[item_id] = {**raw, "id": item_id}
    ordered = sorted(by_id.values(), key=lambda x: (float(x.get("start") or 0.0), str(x.get("date") or "")))
    return ordered[-max_items:]


def rollover_daily_plan_if_needed(
    clock: PersonaClockState,
    *,
    now: float,
    active_projects: list[str] | None = None,
    book_titles: list[str] | None = None,
    weather_label: str = "",
    force: bool = False,
) -> bool:
    """Archive yesterday's plan into `agenda` and populate a fresh plan for today if stale or forced."""
    today = today_date_str(now, clock.timezone)
    has_today_items = bool(clock.daily_plan) and clock.plan_date == today
    if not force and has_today_items:
        return False

    # Preserve previous daily_plan items in agenda before replacing!
    prev_items = [x for x in clock.daily_plan if isinstance(x, dict)]
    if prev_items and clock.plan_date and clock.plan_date != today:
        clock.agenda = _merge_agenda(clock.agenda, prev_items, max_items=300)

    variant = int(clock.revision) + (1 if force else 0)
    fresh = build_daily_plan_items(
        clock.persona_id,
        today,
        tz_name=clock.timezone,
        quiet_hours=clock.quiet_hours,
        active_projects=active_projects,
        book_titles=book_titles,
        weather_label=weather_label,
        variant=variant,
    )
    clock.plan_date = today
    clock.daily_plan = fresh
    clock.agenda = _merge_agenda(clock.agenda, fresh, max_items=300)
    clock.revision += 1
    return True


def _append_keyframe(clock: PersonaClockState, *, now: float, weather_label: str, kind: str = "state.transition") -> None:
    entry = {
        "id": new_uid("kf_"),
        "occurred": float(now),
        "kind": kind,
        "payload": {
            "clock_label": fmt_hhmm(now, clock.timezone),
            "weather_label": str(weather_label or ""),
            "place_name": clock.location,
            "pose": clock.activity_code,
            "summary": f"{clock.activity_label}（{clock.mood}）",
        },
    }
    frames = [f for f in clock.timeline_keyframes if isinstance(f, dict)]
    frames.insert(0, entry)
    frames.sort(key=lambda f: float(f.get("occurred") or f.get("occurred_at") or 0.0), reverse=True)
    clock.timeline_keyframes = frames[:80]


def settle_body_and_active_slot(
    clock: PersonaClockState,
    *,
    now: float,
    is_quiet: bool,
    weather_label: str = "",
    rolled_over: bool = False,
) -> bool:
    """Sync active daily_plan slot (or quiet-hours sleep), settle physiological body meters, and log keyframes."""
    prev_sig = (clock.state, clock.activity_label, clock.location)
    body = dict(clock.body or {})
    energy = _normalize_meter(body.get("energy"), 80.0)
    satiety = _normalize_meter(body.get("satiety"), 65.0)
    hydration = _normalize_meter(body.get("hydration"), 70.0)
    settled_at = float(body.get("settled_at") or clock.updated_at or now)
    elapsed_hours = max(0.0, min(12.0, (float(now) - settled_at) / 3600.0))
    reasons: list[str] = []

    if is_quiet:
        clock.state = "sleep"
        clock.activity_code = "sleeping"
        clock.activity_label = "深夜熟睡"
        clock.location = "小屋卧室"
        clock.outfit = "睡衣"
        clock.mood = "安稳"
        clock.summary = "夜深人静，正在卧室安稳熟睡。"
        clock.subjective_state = "夜色安静，正裹着被子沉沉熟睡，精力在一寸寸恢复。"
        if elapsed_hours > 0.0:
            energy = min(100.0, energy + 12.0 * elapsed_hours)
            satiety = max(10.0, satiety - 2.5 * elapsed_hours)
            hydration = max(15.0, hydration - 2.0 * elapsed_hours)
        reasons.append("深夜熟睡缓慢恢复精力")
    else:
        active_slot = next(
            (s for s in clock.daily_plan if isinstance(s, dict) and float(s.get("start") or 0) <= now < float(s.get("end") or 0)),
            None,
        )
        if active_slot is not None:
            act_text = str(active_slot.get("activity") or "").strip()
            code, loc, mood = infer_slot_meta(act_text)
            clock.activity_code = str(active_slot.get("activity_code") or code)
            clock.activity_label = act_text[:36] or ACTIVITIES.get(clock.activity_code, "休息")
            clock.location = str(active_slot.get("location") or loc)
            clock.mood = str(active_slot.get("mood") or mood)
            if clock.outfit == "睡衣":
                clock.outfit = "日常常服"
            clock.summary = f"正在{clock.location}{clock.activity_label}。"
            if rolled_over or prev_sig != (clock.state, clock.activity_label, clock.location) or "熟睡" in clock.subjective_state or not clock.subjective_state:
                clock.subjective_state = f"此刻在{clock.location}，正按今日节奏{clock.activity_label}，心境{clock.mood}。"
        elif clock.outfit == "睡衣":
            clock.outfit = "日常常服"

        if elapsed_hours > 0.0:
            if clock.activity_code == "eating":
                satiety = min(100.0, satiety + 32.0 * max(0.3, elapsed_hours))
                hydration = min(100.0, hydration + 24.0 * max(0.3, elapsed_hours))
                energy = min(100.0, energy + 4.0 * elapsed_hours)
                reasons.append("用餐饮茶补充了饱腹与水分")
            elif clock.activity_code == "resting":
                energy = min(100.0, energy + 6.0 * elapsed_hours)
                satiety = max(10.0, satiety - 3.5 * elapsed_hours)
                hydration = max(15.0, hydration - 3.0 * elapsed_hours)
                reasons.append("短暂小憩缓解了疲倦")
            else:
                energy = max(15.0, energy - 5.5 * elapsed_hours)
                satiety = max(10.0, satiety - 5.0 * elapsed_hours)
                hydration = max(15.0, hydration - 4.5 * elapsed_hours)
                reasons.append(f"日常活动（{clock.activity_label[:16]}）消耗精力")
        else:
            reasons = _normalize_reasons(body.get("reasons")) or ["作息平稳"]

    if satiety < 25.0 and "有点饿了" not in reasons:
        reasons.append("有点饿了")
    if hydration < 30.0 and "需要补充水分" not in reasons:
        reasons.append("需要补充水分")

    clock.body = {
        "energy": round(energy, 1),
        "satiety": round(satiety, 1),
        "hydration": round(hydration, 1),
        "settled_at": float(now),
        "basis": "live_clock_tick",
        "reasons": reasons[:4],
    }

    changed = rolled_over or (prev_sig != (clock.state, clock.activity_label, clock.location))
    if changed:
        _append_keyframe(clock, now=now, weather_label=weather_label, kind="schedule.rollover" if rolled_over else "state.transition")
    return changed


async def enrich_daily_plan_with_llm(
    handle: Any,
    clock_service: Any,
    persona_id: str,
    *,
    now: float,
    card_name: str = "",
    card_desc: str = "",
    active_projects: list[str] | None = None,
    weather_label: str = "",
    recent_titles: list[str] | None = None,
    timeout: float = 25.0,
    current=None,
) -> bool:
    """Optionally upgrade today's `daily_plan` using LLM in-character; returns True if applied."""
    clock = clock_service.get_state(persona_id)
    today = today_date_str(now, clock.timezone)
    q_start, q_end = _parse_quiet_window(clock.quiet_hours)
    prompt = (
        f"请为角色「{card_name or persona_id}」规划 {today} 的生活日程（8~11个时段，时间连续不重叠）。\n"
        f"作息安静时段：{q_start}-{q_end}（此段为夜间熟睡）。天气：{weather_label or '晴'}。\n"
        f"进行中创作：{'、'.join(active_projects or []) or '无'}。\n"
        f"近期动态：{'；'.join(recent_titles or []) or '平静日常'}。\n"
        f"角色简介：{card_desc[:220] or '温柔细腻的创作者'}\n"
        '仅输出严格 JSON：{"items": [{"start": "00:00", "end": "08:00", "activity": "夜间熟睡"}, ...]}'
    )
    try:
        raw = await handle.llm.chat(prompt, system="你是角色生活作息编排助手，只输出严格 JSON 对象。", timeout=timeout)
        txt = str(raw or "").strip()
        if m := re.fullmatch(r"```(?:json)?\s*([\s\S]*?)\s*```", txt, re.I):
            txt = m.group(1).strip()
        if not txt.startswith("{"):
            s, e = txt.find("{"), txt.rfind("}")
            if 0 <= s < e:
                txt = txt[s : e + 1]
        parsed = json.loads(txt)
        raw_items = parsed.get("items") if isinstance(parsed, dict) else None
        if not isinstance(raw_items, list) or len(raw_items) < 4:
            return False
    except Exception:
        return False

    tz = tz_of(clock.timezone)
    built: list[dict[str, Any]] = []
    for idx, row in enumerate(raw_items[:16]):
        if not isinstance(row, dict):
            continue
        s_hhmm = str(row.get("start") or row.get("start_label") or "").strip()
        e_hhmm = str(row.get("end") or row.get("end_label") or "").strip()
        act = str(row.get("activity") or "").strip()[:120]
        if not (_HHMM_RE.match(s_hhmm) and _HHMM_RE.match(e_hhmm) and act):
            continue
        st = parse_slot_ts(today, s_hhmm, tz)
        en = parse_slot_ts(today, e_hhmm, tz)
        if en <= st:
            continue
        code, loc, mood = infer_slot_meta(act)
        built.append({
            "id": f"plan_{today.replace('-', '')}_llm_{idx:02d}",
            "date": today,
            "start": st,
            "end": en,
            "start_label": s_hhmm,
            "end_label": e_hhmm,
            "activity": act,
            "fact_kind": "plan",
            "activity_code": code,
            "location": loc,
            "mood": mood,
        })
    if len(built) < 4:
        return False
    built.sort(key=lambda x: x["start"])
    if current is not None and not current():
        return False
    fresh_clock = clock_service.get_state(persona_id)
    # A delayed plan must not replace manual edits, a new timezone or tomorrow's schedule.
    if (fresh_clock.revision != clock.revision or fresh_clock.timezone != clock.timezone
            or today_date_str(clock_service.wall_now(), fresh_clock.timezone) != today):
        return False
    fresh_clock.plan_date = today
    fresh_clock.daily_plan = built
    fresh_clock.agenda = _merge_agenda(fresh_clock.agenda, built, max_items=300)
    fresh_clock.revision += 1
    clock_service.store.save_clock(fresh_clock)
    return True
