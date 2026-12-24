"""Read-only, bounded display of live working-memory evidence on the session loop."""
from __future__ import annotations

import hashlib
import json
import math
import re

_MAX_CHANGES = 12
_UMO = re.compile(r"[^:\s]+:(GroupMessage|PrivateMessage|FriendMessage):([^\s:]+)")
# Never echo arbitrary substrings, IDs, routing labels or private model context.
_TERMS = re.compile(r"核对|整理|发送|检查|提交|提醒|确认|配置|设置|版本|清单|时间|文件|日期|计划|地址|进度")
_SENSITIVE = re.compile(
    r"密钥|密码|令牌|提示词|思考|推理|验证码|隐私|token|prompt|secret|bearer|password|api.?key"
    r"|reasoning|think|https?://|[@<>_\x00-\x1f]|[a-z0-9]{6}", re.I
)


def _summary(text: str, label: str) -> str:
    if _SENSITIVE.search(text):
        return label
    terms = list(dict.fromkeys(_TERMS.findall(text)))[:3]
    return " · ".join(terms) or label


def _unavailable(reason):
    return {"available": False, "reason": reason, "data": {}}


def _display(projection, trace):
    view, sources = projection.view, projection.sources
    used = set()
    events = list(projection.changes)

    def ref(mid):
        used.add(mid)
        return f"m{sources[mid].version}"

    def item(fact, status, label):
        if fact is None:
            return None
        if status in ("requested", "open", "awaiting_confirmation", "delivered"):
            events.append((status, fact.message_id, fact.trigger_id))
        return {"source_ref": ref(fact.message_id), "status": status, "basis": fact.basis,
                "summary": _summary(fact.text, label)}

    data = {
        "schema_version": 1, "version": projection.version, "epoch": view.epoch,
        "scope_kind": view.scope_kind, "mode": "current" if trace is None else "trace",
        "trace": trace, "anchor_ref": ref(view.anchor.message_id),
        "participants": [ref(p.message_id) for p in view.participants],
        "current_topic": item(view.current_topic, "current", "会话话题"),
        "goal": item(view.goal, "requested", "明确目标"),
        "open_questions": [item(f, "open", "未决问题") for f in view.open_questions],
        "pending_confirmations": [item(f, "awaiting_confirmation", "待确认") for f in view.pending_confirmations],
        "pending_items": [item(f, "pending", "待处理") for f in view.pending_items],
        "commitments": [item(f, "delivered", "已送达承诺") for f in view.commitments],
    }

    def order(mid):
        return sources[mid].timestamp, sources[mid].version

    events.sort(key=lambda e: order(e[1]), reverse=True)
    data["changes"] = [
        {"kind": kind, "source_ref": ref(mid), "target_ref": ref(target) if target else None}
        for kind, mid, target in events[:_MAX_CHANGES]
    ]
    # A reference is local to this runtime and epoch. Include the triggering
    # source of each used receipt, never the rest of the session's DAG.
    used.update({sources[mid].trigger for mid in used if sources[mid].trigger})
    rows, members = [], {}
    for mid in sorted(used, key=order):
        source = sources[mid]
        author = "assistant" if source.trigger else members.setdefault(source.owner, f"p{len(members) + 1}")
        rows.append({
            "ref": ref(mid), "version": source.version,
            "role": "assistant" if source.trigger else "member", "author_ref": author,
            "dag_timestamp": source.timestamp, "wall_timestamp": source.wall_time,
            "trigger_ref": ref(source.trigger) if source.trigger else None,
            "trace": sources[source.trigger or mid].trace,
        })
    data["sources"] = rows
    # A queue or visibility change does not necessarily advance the memory
    # revision. Identify the public state without mutating the runtime counter.
    encoded = json.dumps(data, allow_nan=False, sort_keys=True, separators=(",", ":"))
    data["state_id"] = hashlib.sha256(encoded.encode()).hexdigest()[:16]
    return data


def snapshot(core, *, umo: str, trace: str | None = None) -> dict:
    """Return only verified local evidence. Never create, refresh or look up a member."""
    match = _UMO.fullmatch(umo) if isinstance(umo, str) and len(umo) <= 512 and umo.isprintable() else None
    if not match:
        return _unavailable("invalid_umo")
    if trace is not None and (not isinstance(trace, str) or not re.fullmatch(r"[0-9]{1,24}", trace)):
        return _unavailable("invalid_trace")
    try:
        host = getattr(core, "expression_host", None)
        if host is None or getattr(host, "sovereign", core) is not core:
            return _unavailable("runtime_unavailable")
        rt = host._sessions.get(umo)
        if rt is None:
            return _unavailable("session_missing")
        kind, target = match.groups()
        group = kind == "GroupMessage"
        if (rt.session_key != umo or rt.umo != umo or not rt.bot_id or rt.dag is None
                or type(rt.epoch) is not int
                or rt.dag.session_id != umo or rt.scope_kind != ("group" if group else "private")
                or rt.group_id != (target if group else "")):
            return _unavailable("scope_mismatch")
        now = host.time_service.time()
        if type(now) not in (float, int) or not math.isfinite(now):
            return _unavailable("clock_unavailable")
        projection = rt.working_memory_panel(now=now, trace=trace)
        if projection is None:
            return _unavailable("no_evidence" if trace is None else "trace_unavailable")
        if not group and any(s.owner != target for s in projection.sources.values()):
            return _unavailable("scope_mismatch")
        return {"available": True, "reason": None, "data": _display(projection, trace)}
    except Exception:
        # Diagnostics cannot break the rest of the panel or leak exception text.
        return _unavailable("memory_unavailable")
