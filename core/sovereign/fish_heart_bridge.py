"""Read the public Fish Heart protocol for one admitted group reply.

All callbacks are synchronous in-memory queries. Never retain the plugin or
raw responses. A query timestamp alone cannot date the emotion.
"""
from __future__ import annotations

import inspect
import math
from dataclasses import dataclass, field
from weakref import ref

PLUGIN = "astrbot_plugin_fish_heart"
MAX_TICK_AGE = 90 * 60  # two default 45-minute intervals; not a cache TTL
MAX_QUERY_AGE = 30
CLOCK_SKEW = 2


@dataclass(frozen=True)
class Tone:
    """Only a closed vocabulary may leave the adapter."""

    mood: str = ""
    rest: str = ""


@dataclass
class Observation:
    """Allowlisted diagnostics. Never reconstruct a cue from the channel dictionaries."""

    reason: str | None = "snapshot_unavailable"
    scope: str | None = None
    tick_ts: float | None = None
    tick_source: str | None = None
    rechecked: bool = False
    emotion: dict | None = None
    sleep: dict | None = None
    query_expires_at: float | None = None
    _service_ref: ref | None = field(default=None, repr=False, compare=False)


def _call(service, name, **kwargs):
    """Never retry a failed scoped query without its identity."""
    try:
        fn = getattr(service, name, None)
        if not callable(fn) or inspect.iscoroutinefunction(fn):
            return {}
        value = fn(**kwargs)
        if inspect.iscoroutine(value):
            value.close()
        if not isinstance(value, dict):
            return {}
        # Later callbacks can update a shared provider dict in place. The cue
        # and its evidence must describe the same validated channel values.
        record = dict(value)
        if name == "emotion_snapshot" and isinstance(record.get("drives"), dict):
            record["drives"] = dict(record["drives"])
        return record
    except Exception:
        return {}


def _recent(value, now, limit):
    return (type(value) in (float, int) and math.isfinite(value) and value > 0
            and -CLOCK_SKEW <= now - value <= limit)


def _snapshot_error(record, query, now, tick_ts=None):
    """The panel and tone must accept the same scope and timestamps."""
    if record is None:
        return "unsupported"
    if (record.get("enabled") is not True or record.get("umo", query["umo"]) != query["umo"]
            or record.get("persona_id", query["persona_id"]) != query["persona_id"]):
        return "invalid_snapshot"
    stamp = record.get("ts")
    if not _recent(stamp, now, MAX_QUERY_AGE):
        if type(stamp) in (int, float) and 0 < stamp < now - MAX_QUERY_AGE:
            return "query_expired"
        return "invalid_snapshot"
    if tick_ts is not None and stamp + CLOCK_SKEW < tick_ts:
        return "before_heartbeat"
    return None


def _tick(service, query, now, observation=None):
    data = _call(service, "heartbeat_snapshot", **query)
    token = data.get("tick_id")
    error = _snapshot_error(data, query, now)
    if (error == "query_expired" and observation is not None
            and data.get("persona_id") == query["persona_id"]):
        observation.reason = "heartbeat_query_expired"
    if (error is None and data.get("state") == "completed"
            and data.get("persona_id") == query["persona_id"]
            and isinstance(token, str) and token.strip()):
        stamp = data.get("tick_ts")
        if _recent(stamp, now, MAX_TICK_AGE) and stamp <= data["ts"] + CLOCK_SKEW:
            if observation is not None and type(data) is dict:
                source = data.get("source")
                if type(source) is str and source == "natural":
                    observation.tick_source = "natural"
            return token, stamp, data["ts"]
        if (observation is not None and type(stamp) in (int, float)
                and math.isfinite(stamp) and 0 < stamp < now - MAX_TICK_AGE):
            observation.reason = "heartbeat_expired"
            observation.tick_ts = stamp
    return None


def _mood(data):
    # Deliberately ignore relationship, blame, identity and free-text fields.
    drives = data.get("drives")
    if not isinstance(drives, dict):
        return ""
    fatigue, stress, joy = (drives.get(k) for k in ("fatigue", "stress", "joy"))
    if not all(type(n) in (int, float) and 0 <= n <= 100 for n in (fatigue, stress, joy)):
        return ""
    if fatigue >= 65:
        return "略显疲倦"
    if stress >= 55 or data.get("should_be_quiet") is True:
        return "语气收敛"
    if joy >= 65 and stress < 30 and data.get("mode") == "calm":
        return "稍显轻快"
    return ""


def _rest(data):
    if data.get("state") == "asleep" and data.get("asleep") is True:
        return "带点困意"
    if data.get("state") == "awake" and data.get("asleep") is False and data.get("delayed") is True:
        return "语气放缓"
    return ""


def _project(observation, emotion, sleep, emotion_error, sleep_error, tone):
    """Keep only protocol fields used by this bridge, including neutral samples."""
    error = emotion_error
    if error is None:
        drives = emotion.get("drives")
        dimensions = {}
        if isinstance(drives, dict):
            for key in ("joy", "stress", "fatigue"):
                value = drives.get(key)
                if type(value) in (int, float) and 0 <= value <= 100:
                    dimensions[key] = value
        # B2 only recognizes this mode. Never pass through mode_cn or unknown labels.
        mode = "calm" if emotion.get("mode") == "calm" else None
        if dimensions or mode:
            quiet = emotion.get("should_be_quiet")
            observation.emotion = {
                "ts": emotion["ts"], "mode": mode, "mood": tone.mood or None,
                "should_be_quiet": quiet if type(quiet) is bool else None,
                "dimensions": dimensions, "fatigue": dimensions.get("fatigue"),
                "reason": None if len(dimensions) == 3 else "partial_drives",
            }
        else:
            error = "invalid_emotion"
    if error:
        observation.emotion = {"reason": error}

    error = sleep_error
    if error is None:
        asleep, delayed = sleep.get("asleep"), sleep.get("delayed")
        if type(asleep) is bool and sleep.get("state") == ("asleep" if asleep else "awake"):
            observation.sleep = {
                "ts": sleep["ts"], "state": "asleep" if asleep else "awake",
                "asleep": asleep, "delayed": delayed if type(delayed) is bool else None,
                "reason": None,
            }
        else:
            error = "invalid_sleep"
    if error:
        observation.sleep = {"reason": error}
    observation.reason = (None if "ts" in observation.emotion or "ts" in observation.sleep
                          else "no_valid_channels")


def _allows(names):
    return isinstance(names, (list, tuple)) and (list(names) == ["*"] or PLUGIN in names)


def event_allows(event, umo):
    names = getattr(event, "plugins_name", None)
    if event.unified_msg_origin != umo or (names is not None and not _allows(names)):
        return False
    group_id = getattr(event, "get_group_id", None)
    return not callable(group_id) or str(group_id()) == umo.rsplit(":", 1)[1]


def _service(context, event, umo):
    if not event_allows(event, umo):
        return None
    cfg = context.get_config(umo=umo)
    disabled = cfg.get("disabled_plugins", [])
    if (not _allows(cfg.get("plugin_set", ["*"])) or not isinstance(disabled, (list, tuple))
            or PLUGIN in disabled):
        return None
    meta = context.get_registered_star(PLUGIN)
    if (getattr(meta, "activated", False) is not True or getattr(meta, "enabled", True) is not True
            or getattr(meta, "name", PLUGIN) != PLUGIN):
        return None
    owner = getattr(meta, "star_cls", None)
    if (isinstance(owner, type) or any(getattr(owner, flag, False) is True
                                      for flag in ("_terminating", "_shutting_down", "_closed"))):
        return None
    return owner


def reuse_error(context, event, umo, sample, tone):
    """Recheck admission of a previously validated cue, without polling any snapshot."""
    if not (tone.rest or tone.mood):
        return None
    try:
        service = sample._service_ref() if sample._service_ref else None
        if service is None or _service(context, event, umo) is not service:
            return "service_changed"
        caps = _call(service, "fish_heart_capabilities")
        multi = sample.scope == "persona"
        if (caps.get("enabled") is not True or caps.get("multi_persona") is not multi
                or (tone.rest and caps.get("sleep") is not True)
                or (tone.mood and caps.get("emotion") is not True)):
            return "snapshot_changed"
    except Exception:
        return "service_unavailable"
    return None


def read(context, event, *, umo: str, persona_id: str, now: float,
         observation: Observation | None = None) -> Tone:
    """Read one consistent scoped snapshot, or return no external tone.

    A single heart explicitly reports an empty persona ID. It has only
    character-level tendencies, never facts about this group or sender.
    """
    if observation is not None:
        # A caller may supply the same output object after a failed or partial lookup.
        observation.__init__()

    def unavailable(reason):
        if observation is not None:
            observation.reason = reason
        return Tone()

    try:
        parts = umo.split(":")
        if (len(parts) != 3 or parts[1] != "GroupMessage" or not all(p.strip() == p and p for p in parts)
                or not math.isfinite(now)):
            return unavailable("invalid_umo")
        service = _service(context, event, umo)
        if service is None:
            return unavailable("service_unavailable")
        caps = _call(service, "fish_heart_capabilities")
        multi = caps.get("multi_persona")
        if caps.get("enabled") is not True or type(multi) is not bool:
            return unavailable("capabilities_unavailable")
        if (not isinstance(persona_id, str) or not persona_id.strip()
                or persona_id != persona_id.strip() or persona_id.startswith("[%")):
            return unavailable("unknown_persona")
        query = {"persona_id": persona_id if multi else "", "umo": umo}
        if observation is not None:
            observation.scope = "persona" if multi else "character"
            observation.reason = "heartbeat_unavailable"
        tick = _tick(service, query, now, observation)
        if tick is None:
            return Tone()
        if observation is not None:
            observation.tick_ts = tick[1]
            observation.reason = "snapshot_unavailable"
        mood = rest = ""
        sleep = emotion = None
        sleep_error = emotion_error = "unsupported"
        oldest = min(now, tick[2])
        if caps.get("sleep") is True:
            sleep = _call(service, "sleep_snapshot", **query)
            sleep_error = _snapshot_error(sleep, query, now, tick[1])
            if sleep_error is None:
                oldest = min(oldest, sleep["ts"])
                rest = _rest(sleep)
        if caps.get("emotion") is True:
            emotion = _call(service, "emotion_snapshot", **query)
            emotion_error = _snapshot_error(emotion, query, now, tick[1])
            if emotion_error is None:
                oldest = min(oldest, emotion["ts"])
                mood = _mood(emotion)
        # Preserve B2's exact call budget. No second query for neutral observations.
        current = None
        if mood or rest:
            if _service(context, event, umo) is not service:
                return unavailable("service_changed")
            current = _call(service, "fish_heart_capabilities")
            if (current.get("enabled") is not True or current.get("multi_persona") is not multi
                    or (mood and current.get("emotion") is not True)
                    or (rest and current.get("sleep") is not True)):
                return unavailable("snapshot_changed")
            checked = _tick(service, query, now)
            if checked is None or checked[:2] != tick[:2]:
                return unavailable("snapshot_changed")
            oldest = min(oldest, checked[2])
        tone = Tone(mood, rest)
        if observation is not None:
            try:
                observation.query_expires_at = oldest + MAX_QUERY_AGE
                if current is not None:
                    observation.rechecked = True
                    try:
                        observation._service_ref = ref(service)
                    except TypeError:
                        pass  # A non-weakrefable service cannot authorize later reuse.
                    if current.get("emotion") is not True:
                        emotion_error = "unsupported"
                    if current.get("sleep") is not True:
                        sleep_error = "unsupported"
                _project(observation, emotion, sleep, emotion_error, sleep_error, tone)
            except Exception:
                # Diagnostics cannot suppress a previously validated tone.
                observation.reason = "projection_failed"
                observation.emotion = observation.sleep = None
        return tone
    except Exception:
        # Plugin upgrades, invalid data and unavailable host services are optional.
        return unavailable("snapshot_unavailable")
