"""Virtual (Azgaar) & Real (WGS84) dual map service + simulated/Open-Meteo weather service."""

from __future__ import annotations

import hashlib
import json
import math
import random
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..defaults import CLIMATES, DEFAULT_TIMEZONE
from ..store import WorldSQLiteStore


def validate_coordinate(value: Any, limit: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not -limit <= value <= limit:
        raise ValueError(f"{name} 超出有效范围")
    return float(value)


def validate_timezone(tz_name: str) -> str:
    if not isinstance(tz_name, str) or len(tz_name) > 80:
        raise ValueError("无效时区")
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"未知时区：{tz_name}") from None
    return tz_name


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    lon1, lat1 = map(math.radians, a)
    lon2, lat2 = map(math.radians, b)
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371.0088 * 2 * math.asin(min(1.0, math.sqrt(h)))


def weather_condition(code: int) -> tuple[str, str]:
    if code == 0:
        return "晴", "clear"
    if code in (1, 2, 3):
        return ("多云" if code < 3 else "阴"), "cloud"
    if code in (45, 48):
        return "雾", "fog"
    if code in (71, 73, 75, 77, 85, 86):
        return "雪", "snow"
    if code in (95, 96, 99):
        return "雷雨", "rain"
    if code in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82):
        return "雨", "rain"
    return "未知", "unknown"


def simulate_weather(persona_id: str, now: float, *, climate: str = "temperate", tz_name: str = DEFAULT_TIMEZONE, seed: str = "") -> dict[str, Any]:
    zone = ZoneInfo(validate_timezone(tz_name))
    base, amp, rain_prob = CLIMATES.get(climate, CLIMATES["temperate"])

    def _at(stamp: float) -> dict[str, Any]:
        dt = datetime.fromtimestamp(stamp, zone)
        digest = hashlib.sha256(f"{persona_id}:{seed}:{climate}:{int(stamp // 10800)}".encode()).digest()
        rng = random.Random(digest)
        temp = base + amp * math.cos((dt.timetuple().tm_yday - 200) * 2 * math.pi / 365) + 3 * math.cos((dt.hour - 14) * math.pi / 12) + rng.uniform(-2, 2)
        wet = rng.random() < rain_prob
        code = (73 if temp < 1 else 61) if wet else rng.choice([0, 0, 1, 2, 3])
        label, effect = weather_condition(code)
        return {
            "time": stamp, "temperature": round(temp, 1), "apparent_temperature": round(temp - 1.0, 1),
            "precipitation": round(rng.uniform(0.2, 3.0), 1) if wet else 0.0,
            "wind_speed": round(rng.uniform(2.0, 18.0), 1),
            "weather_code": code, "label": label, "effect": effect, "is_day": 6 <= dt.hour < 18,
        }

    local = datetime.fromtimestamp(now, zone)
    return {
        "mode": "simulated",
        "climate": climate,
        "timezone": tz_name,
        "current": _at(now),
        "forecast": [_at(now + h * 3600) for h in (3, 6, 9, 12, 18, 24)],
        "sunrise": local.replace(hour=6, minute=0, second=0, microsecond=0).timestamp(),
        "sunset": local.replace(hour=18, minute=0, second=0, microsecond=0).timestamp(),
        "updated_at": now,
    }


class GeographyWeatherService:
    """Manages virtual (Azgaar) & real (WGS84) maps and cached simulated/Open-Meteo weather."""

    def __init__(self, store: WorldSQLiteStore, *, azgaar_dir: Path, default_tz: str = DEFAULT_TIMEZONE) -> None:
        self.store = store
        self.azgaar_dir = Path(azgaar_dir)
        self.default_tz = default_tz
        self.default_mode: str = "simulated"
        self.default_climate: str = "temperate"
        self.cache_ttl_seconds: float = 1800.0

    def apply_config(self, cfg: dict[str, Any]) -> None:
        self.default_tz = str(cfg.get("timezone") or DEFAULT_TIMEZONE)
        mode = str(cfg.get("weather_mode") or "simulated").strip()
        self.default_mode = mode if mode in {"simulated", "open_meteo"} else "simulated"
        clim = str(cfg.get("weather_climate") or "temperate").strip()
        self.default_climate = clim if clim in CLIMATES else "temperate"
        self.cache_ttl_seconds = max(60.0, float(cfg.get("weather_cache_ttl_seconds") or 1800.0))

    def azgaar_available(self) -> bool:
        return (self.azgaar_dir / "index.html").is_file()

    def get_map(self, persona_id: str) -> dict[str, Any]:
        doc = self.store.get_map(persona_id)
        if doc is None:
            doc = self._default_virtual_map(persona_id)
            self.store.save_map(persona_id, "virtual", 1, doc)
        return {**doc, "azgaar_available": self.azgaar_available()}

    def _default_virtual_map(self, persona_id: str) -> dict[str, Any]:
        seed = hashlib.sha256(persona_id.encode()).hexdigest()[:10]
        return {
            "map_type": "virtual",
            "revision": 1,
            "seed": seed,
            "width": 1200,
            "height": 800,
            "timezone": self.default_tz,
            "places": [
                {"id": "home", "name": "小屋", "x": 600.0, "y": 400.0, "kind": "home"},
                {"id": "town_square", "name": "镇中心广场", "x": 740.0, "y": 340.0, "kind": "town"},
                {"id": "harbor", "name": "海湾码头", "x": 420.0, "y": 540.0, "kind": "landmark"},
            ],
            "actor_place_id": "home",
        }

    def configure_virtual_map(self, persona_id: str, *, seed: str = "", places: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        cur = self.get_map(persona_id)
        rev = int(cur.get("revision", 0)) + 1
        doc = {
            "map_type": "virtual",
            "revision": rev,
            "seed": str(seed or cur.get("seed") or hashlib.sha256(f"{persona_id}:{rev}".encode()).hexdigest()[:10])[:40],
            "width": 1200,
            "height": 800,
            "timezone": cur.get("timezone") or self.default_tz,
            "places": places if places is not None else cur.get("places") or self._default_virtual_map(persona_id)["places"],
            "actor_place_id": cur.get("actor_place_id") or "home",
        }
        self.store.save_map(persona_id, "virtual", rev, doc)
        return {**doc, "azgaar_available": self.azgaar_available()}

    def configure_real_map(
        self,
        persona_id: str,
        *,
        name: str,
        latitude: float,
        longitude: float,
        tz_name: str = "",
        walking_kmh: float = 4.5,
    ) -> dict[str, Any]:
        lat = validate_coordinate(latitude, 85.0, "纬度")
        lon = validate_coordinate(longitude, 180.0, "经度")
        zone = validate_timezone(tz_name or self.default_tz)
        clean_name = str(name or "").strip()[:60]
        if not clean_name:
            raise ValueError("请填写地点名称")
        speed = max(1.0, min(15.0, float(walking_kmh)))
        cur = self.store.get_map(persona_id) or {}
        rev = int(cur.get("revision", 0)) + 1
        doc = {
            "map_type": "real",
            "revision": rev,
            "name": clean_name,
            "center": [lon, lat],
            "timezone": zone,
            "walking_kmh": speed,
            "places": [{"id": "home", "name": clean_name, "x": lon, "y": lat, "kind": "home"}],
            "actor_place_id": "home",
        }
        self.store.save_map(persona_id, "real", rev, doc)
        return {**doc, "azgaar_available": self.azgaar_available()}

    def upload_azgaar_map(self, persona_id: str, *, raw_map: str, seed: str = "", name: str = "") -> dict[str, Any]:
        text = str(raw_map or "")
        if len(text) > 8 * 1024 * 1024:
            raise ValueError("Azgaar .map 文件超出 8MB 上限")
        cur = self.get_map(persona_id)
        rev = int(cur.get("revision", 0)) + 1
        doc = {
            **cur,
            "map_type": "virtual",
            "revision": rev,
            "seed": str(seed or cur.get("seed") or "custom")[:40],
            "name": str(name or cur.get("name") or "自定义 Azgaar 地图")[:60],
            "azgaar_map_data": text,
        }
        doc.pop("azgaar_available", None)
        self.store.save_map(persona_id, "virtual", rev, doc)
        return {**doc, "azgaar_map_size": len(text), "azgaar_available": self.azgaar_available()}

    def reset_map(self, persona_id: str) -> dict[str, Any]:
        doc = self._default_virtual_map(persona_id)
        cur = self.store.get_map(persona_id) or {}
        doc["revision"] = int(cur.get("revision", 0)) + 1
        self.store.save_map(persona_id, "virtual", doc["revision"], doc)
        return {**doc, "azgaar_available": self.azgaar_available()}

    def upsert_place(self, persona_id: str, *, place_id: str, name: str, x: float, y: float, kind: str = "landmark") -> dict[str, Any]:
        clean_name = str(name or "").strip()[:60]
        if not clean_name:
            raise ValueError("地点名称不能为空")
        doc = self.get_map(persona_id)
        doc.pop("azgaar_available", None)
        places = [p for p in (doc.get("places") or []) if p.get("id") != place_id]
        places.append({"id": place_id or hashlib.sha256(clean_name.encode()).hexdigest()[:8], "name": clean_name, "x": float(x), "y": float(y), "kind": str(kind or "landmark")[:24]})
        doc["places"] = places[:64]
        doc["revision"] = int(doc.get("revision", 0)) + 1
        self.store.save_map(persona_id, str(doc.get("map_type") or "virtual"), doc["revision"], doc)
        return {**doc, "azgaar_available": self.azgaar_available()}

    def delete_place(self, persona_id: str, *, place_id: str) -> dict[str, Any]:
        doc = self.get_map(persona_id)
        doc.pop("azgaar_available", None)
        doc["places"] = [p for p in (doc.get("places") or []) if p.get("id") != place_id]
        doc["revision"] = int(doc.get("revision", 0)) + 1
        self.store.save_map(persona_id, str(doc.get("map_type") or "virtual"), doc["revision"], doc)
        return {**doc, "azgaar_available": self.azgaar_available()}

    def plan_route(self, persona_id: str, *, destination_id: str) -> dict[str, Any]:
        doc = self.get_map(persona_id)
        places = {p["id"]: p for p in doc.get("places") or []}
        start = places.get(doc.get("actor_place_id") or "home")
        end = places.get(destination_id)
        if not start or not end:
            raise KeyError("起点或目的地不存在")
        if doc.get("map_type") == "real":
            dist = distance_km((start["x"], start["y"]), (end["x"], end["y"]))
            duration = max(60.0, dist / float(doc.get("walking_kmh", 4.5)) * 3600.0)
        else:
            dist = math.hypot(end["x"] - start["x"], end["y"] - start["y"]) / 40.0
            duration = max(60.0, dist * 480.0)
        doc["actor_place_id"] = destination_id
        doc["revision"] = int(doc.get("revision", 1)) + 1
        self.store.save_map(persona_id, doc["map_type"], doc["revision"], doc)
        return {
            "from": start["name"],
            "to": end["name"],
            "distance_km": round(dist, 2),
            "duration_seconds": round(duration, 1),
            "map_type": doc["map_type"],
        }

    def get_weather_cached(self, persona_id: str, *, now: float | None = None) -> tuple[dict[str, Any], bool]:
        """Non-blocking cache/simulated weather lookup (ZERO network I/O); returns `(snapshot, needs_refresh)`."""
        ts = time.time() if now is None else float(now)
        settings, cached = self.store.get_weather_record(persona_id)
        mode = str(settings.get("mode") or self.default_mode)
        climate = str(settings.get("climate") or self.default_climate)
        tz_name = str(settings.get("timezone") or self.default_tz)
        if cached:
            stale = (ts - float(cached.get("updated_at") or 0)) >= self.cache_ttl_seconds
            if not stale:
                return cached, False
            if mode == "open_meteo":
                return cached, True
        snap = simulate_weather(persona_id, ts, climate=climate, tz_name=tz_name)
        self.store.save_weather_record(persona_id, settings, snap)
        return snap, (mode == "open_meteo")

    async def get_weather(self, persona_id: str, *, force_refresh: bool = False, now: float | None = None, current=None) -> dict[str, Any]:
        ts = time.time() if now is None else float(now)
        settings, cached = self.store.get_weather_record(persona_id)
        if cached and not force_refresh and (ts - float(cached.get("updated_at") or 0)) < self.cache_ttl_seconds:
            return cached
        mode = str(settings.get("mode") or self.default_mode)
        climate = str(settings.get("climate") or self.default_climate)
        tz_name = str(settings.get("timezone") or self.default_tz)
        if mode == "open_meteo" and settings.get("latitude") is not None and settings.get("longitude") is not None:
            try:
                snap = await self._fetch_open_meteo(float(settings["latitude"]), float(settings["longitude"]), tz_name, ts)
            except Exception:
                snap = simulate_weather(persona_id, ts, climate=climate, tz_name=tz_name)
            if current is not None and not current():
                return {}
            if self.store.get_weather_record(persona_id) != (settings, cached):
                return {}
            self.store.save_weather_record(persona_id, settings, snap)
            return snap
        snap = simulate_weather(persona_id, ts, climate=climate, tz_name=tz_name)
        self.store.save_weather_record(persona_id, settings, snap)
        return snap

    def configure_weather(
        self,
        persona_id: str,
        *,
        mode: str = "simulated",
        climate: str = "temperate",
        tz_name: str = "",
        latitude: float | None = None,
        longitude: float | None = None,
    ) -> dict[str, Any]:
        if mode not in {"simulated", "open_meteo"}:
            raise ValueError("天气模式仅支持 simulated / open_meteo")
        if climate not in CLIMATES:
            raise ValueError(f"不支持的气候类型：{climate}")
        zone = validate_timezone(tz_name or self.default_tz)
        settings: dict[str, Any] = {"mode": mode, "climate": climate, "timezone": zone}
        if latitude is not None and longitude is not None:
            settings["latitude"] = validate_coordinate(latitude, 85.0, "纬度")
            settings["longitude"] = validate_coordinate(longitude, 180.0, "经度")
        snap = simulate_weather(persona_id, time.time(), climate=climate, tz_name=zone)
        self.store.save_weather_record(persona_id, settings, snap)
        return {"settings": settings, "weather": snap}

    async def _fetch_open_meteo(self, lat: float, lon: float, tz_name: str, now: float) -> dict[str, Any]:
        import aiohttp

        params = {
            "latitude": lat, "longitude": lon, "timezone": tz_name,
            "current": "temperature_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m,is_day",
        }
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8)) as session:
            async with session.get("https://api.open-meteo.com/v1/forecast", params=params, allow_redirects=False) as resp:
                if resp.status != 200:
                    raise RuntimeError(f"Open-Meteo HTTP {resp.status}")
                data = json.loads(await resp.text())
        cur = data.get("current") or {}
        code = int(cur.get("weather_code", 0))
        label, effect = weather_condition(code)
        return {
            "mode": "open_meteo",
            "timezone": tz_name,
            "current": {
                "time": now, "temperature": cur.get("temperature_2m"), "apparent_temperature": cur.get("apparent_temperature"),
                "precipitation": cur.get("precipitation", 0.0), "wind_speed": cur.get("wind_speed_10m", 0.0),
                "weather_code": code, "label": label, "effect": effect, "is_day": bool(cur.get("is_day", 1)),
            },
            "forecast": [],
            "updated_at": now,
        }
