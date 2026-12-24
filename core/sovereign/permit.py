"""One permission per live merged turn. Only the room gate can propose a reply."""

from __future__ import annotations

from dataclasses import dataclass
import re

from .budget import attached

_PAUSE = re.compile(r"^(?:请|你|麻烦你|大家|先)*\s*(?:别|不要|不用|暂不|停止)(?:急着)?(?:回(?:答|复|我)?|说话|插话|发言|接话)(?:[了吧啊呀]|[，,。.!！\s]|$)")
_HOLD = re.compile(r"(?:我还没(?:说|讲|发)完|等我(?:说|讲|发)完|先听我说完|我分[几两三四五]条发|下一条再说)[。！!…\s]*$")
_OPEN = re.compile(r"(?:，还有|,还有|另外还有|然后就是|具体来说[：:]|我想问(?:个问题|一下)?[，,:：]?|一方面[，,:：]?|说到一半|先说第一点[：:])$")
_REQUEST = re.compile(
    r"^(?:请(?:问|你)?|麻烦|帮(?:我|忙)|能否|能不能|可不可以|解释|翻译|查一?下|总结|介绍|写一|算一|给我|"
    r"你好|您好|早上好|晚上好|在吗|谢谢|辛苦了|晚安)|[?？]$"
)


def without_alias(body, names):
    body = body.strip()
    for name in sorted((str(n).strip() for n in names if n), key=len, reverse=True):
        if name and body.casefold().startswith(name.casefold()):
            suffix = body[len(name):]
            if not suffix or suffix[0] in "，,：:、！!？?。 \n\t":
                return suffix.lstrip("，,：:、！!？?。 \n\t"), True
    return body, False


def fragment(text, names):
    body, _ = without_alias(text, names)
    if _PAUSE.search(body):
        return "stop"
    if (_HOLD.search(body) or _OPEN.search(body) or body.count(chr(96) * 3) % 2
            or any(body.count(left) > body.count(right) for left, right in (("（", "）"), ("【", "】"), ("(", ")")))):
        return "wait"
    return ""


@dataclass(frozen=True)
class Evidence:
    wake: str
    disposition: str
    rule: object
    thread: object
    generation: int
    persona: int
    stop: int
    author: str
    probe: object = None

    @property
    def addressed(self):
        return self.wake in {"at", "quote", "poke"}


def classify(core, event, session, parsed, intent, thread):
    """The adapter flag alone is not a mention. An alias is not a platform ID."""
    host = core.expression_host
    text = event.get_message_str() or ""
    names = getattr(host, "bot_names", ()) or ()
    body, named = without_alias(text, names)
    wake = host._wake_kind(parsed, session)
    if wake == "name" and not named:
        wake = "candidate"
    peer = any(str(i) not in ("", session.bot_id) for i in getattr(parsed, "platform_mentions", ()))
    quote = getattr(parsed, "reply_sender_id", "")
    other = peer or bool(quote and str(quote) != session.bot_id)
    request = fragment(text, names)
    if not request:
        if wake in ("at", "quote", "poke"):
            request = "direct"
        elif other and not named:
            request = "peer"
        elif intent.silent:
            request = "rule_silent"
        elif named and _REQUEST.search(body):
            request = "direct"
        else:
            request = "ambiguous"
    from .. import peer_precheck
    probe = peer_precheck.current(core, event)
    if probe is not None and probe.filter_enabled and request == "ambiguous":
        probe.skipped = True
        request = "peer"
    return Evidence(wake, request, intent, thread, core._mode_generation, core._persona_generation,
                    session.topic_stop_revisions.get(parsed.sender_id, 0), parsed.sender_id, probe)


def record(budget, outcome, reason):
    # Only finite codes. No event, user identifiers, question or tool payload.
    if budget is not None and hasattr(budget, "panel"):
        budget.panel.permit = {"outcome": outcome, "reason": reason}
        budget.panel.mark("gate", "allow" if outcome == "allow" else "withhold")


def stage(core, event, session, parsed, intent, thread, budget):
    evidence = classify(core, event, session, parsed, intent, thread)
    budget.evidence = evidence
    budget.panel.mark("question", "direct" if evidence.disposition == "direct" else "skipped")
    event.set_extra("sovereign_intent", intent)
    event.set_extra("sovereign_verdict", None)
    return evidence


def history_for(core, event, turn):
    ids = {str(n.msg_id) for n in turn.turn_nodes or (turn.node,)}
    rows = core._ledger.lines(event.unified_msg_origin)
    anchor = next((i for i, row in enumerate(rows) if str(row.message_id) in ids), None)
    if anchor is None:
        return []
    return [row for row in rows[:anchor] if not row.unsent and not turn.runtime.is_recalled(row.message_id)][-12:]


def authorize_local(core, event, turn, budget):
    """A positive candidate here is not an issued host request."""
    evidence = getattr(budget, "evidence", None)
    if evidence is None:
        return "legacy"
    if evidence.generation != core._mode_generation or evidence.persona != core._persona_generation:
        return "stale"
    if evidence.disposition in ("stop", "wait"):
        return evidence.disposition
    if len(turn.turn_nodes) > 1:
        if any(core._is_addressed(e) for e in turn.result.raw_events):
            return "direct"
        body, named = without_alias(turn.analysis_text, core.expression_host.bot_names)
        if named and _REQUEST.search(body):
            return "direct"
        return "ambiguous"
    if evidence.disposition == "rule_silent" and evidence.rule.reason == "media_only":
        # The media gate alone owns privacy and explicit image requests.
        return "direct"
    return evidence.disposition


async def resolve(host, core, event, turn, budget, current, reads):
    """Called outside the lock after local arbitration, before any generation work."""
    umo = event.unified_msg_origin
    now = host.time_service.wall_time()
    state = authorize_local(core, event, turn, budget)
    if state in ("stale", "peer", "rule_silent", "wait", "stop"):
        return False, state
    if getattr(budget, "evidence", None) is not None:
        evidence = budget.evidence
        if state == "ambiguous":
            reserve = 2 + int(bool(core.cfg.get("veto_enabled")))
            if core.cfg.get("jev_backend") == "model" and budget.remaining > reserve:
                from ..peer_precheck import resume
                with resume(host, evidence.probe):
                    intent, model = await core._model_intent(
                        event, umo, now, evidence.rule, evidence.thread, False,
                        history=history_for(core, event, turn), merged_text=turn.analysis_text,
                    )
                if not current():
                    budget.panel.mark("question", "outdated")
                    return False, "stale"
                budget.panel.mark("question", "valid" if model else "fallback" if "jev" in budget.panel.fallbacks else "skipped")
                event.set_extra("sovereign_intent", intent)
                budget.panel.mark("advice", "withhold" if intent.silent else "allow")
                if intent.silent:
                    return False, "wait" if model and model.reason_code.endswith("waiting_for_completion") else "jev_decline"
                if model is None and evidence.wake in ("name", "candidate"):
                    return False, "uncertain"
            elif core.cfg.get("jev_backend") == "model":
                budget.panel.mark("question", "skipped")
                return False, "reserve"
            else:
                budget.panel.mark("question", "rules")
        elif state == "direct":
            budget.panel.mark("question", "direct")
        if not current():
            return False, "stale"
    veto, _ = await core.participation_veto(event, umo, now, reads=reads)
    if not current():
        return False, "stale"
    if veto:
        return False, "veto"
    return True, state


def admitted_address(core, event):
    evidence = getattr(attached(event), "evidence", None)
    return evidence.addressed if evidence is not None else core._is_addressed(event)
