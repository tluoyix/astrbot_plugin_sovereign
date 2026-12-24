"""Compare Logic's addressee with native addressing without choosing a recipient.

Only a transient turn budget holds identity evidence. The detached panel sees
fixed labels, never the Logic brief, member IDs, or message IDs.
"""
from __future__ import annotations

from ..platform_bridge import _poke_target_id
from . import reply_target
from .budget import attached


def prepare(core, event, budget, brief):
    budget._reply_target = None
    try:
        record = reply_target.resolve(core, event, budget.umo, brief)
        if record["status"] == "confirmed":
            # Recall of the trigger or a supporting quote invalidates this observation.
            for mid in [record["message_id"], *record["support_ids"]]:
                budget.panel.source(mid)
            budget._reply_target = record
        budget.panel.logic["target"] = record["status"]
    except Exception:
        # Optional observations cannot prevent a legitimate response.
        budget._reply_target = None


def recheck(core, event, budget, brief):
    record = budget._reply_target
    if record:
        try:
            if reply_target.is_current(core, event, budget.umo, brief, record):
                return
        except Exception:
            pass
        budget._reply_target = None
        budget.panel.logic["target"] = "stale"


def addressing(event, payload):
    """Observe the envelope after quote removal. Never consume an iterator."""
    try:
        turn = attached(event)
        if not turn or not turn._reply_target or turn.panel.trace != str(event.get_extra("sovereign_trace")):
            return None
        record = turn._reply_target
        chain = getattr(payload, "chain", payload)
        if not isinstance(chain, (list, tuple)) or not chain:
            return None
        matched = uncertain = False
        for comp in chain:
            kind = type(comp).__name__.lower()
            raw = getattr(comp, "type", None)
            codes = {kind, str(getattr(raw, "value", raw) or "").lower()}
            if codes & {"atall", "at_all"}:
                return "conflict", len(chain)
            if codes & {"at", "poke", "mention"}:
                uid = (_poke_target_id(comp) if "poke" in codes else
                       str(getattr(comp, "qq", None) or getattr(comp, "user_id", "") or ""))
                if not uid:
                    uncertain = True
                elif uid != record["target_uid"]:
                    return "conflict", len(chain)
                else:
                    matched = True
            elif "reply" in codes:
                if str(getattr(comp, "id", "")) == record["message_id"]:
                    matched = True
                else:
                    # A different quoted message may still have the same author.
                    uncertain = True
        return ("unknown" if uncertain else "matched" if matched else "unspecified"), len(chain)
    except Exception:
        return None


def receipt(core, event, observation, outcome):
    """Record a comparison only for this turn and the observed native send."""
    try:
        turn = attached(event)
        if not turn or not turn._reply_target or not outcome.success:
            return
        if (turn.panel.trace != core._trace(event) or turn.panel.owner is not core._turns.panel.owner
                or not turn.issued or turn.panel.language != "handoff"):
            return
        zones = event.get_extra("sovereign_merge_zones") or {}
        recheck(core, event, turn, zones.get("idea", ""))
        if not turn._reply_target:
            return
        turn._reply_target = None
        if not observation:
            return
        result, size = observation
        if result not in {"matched", "conflict", "unknown", "unspecified"}:
            return
        # A OneBot success can represent just one delivered component.
        if (outcome.error or outcome.delivery_uncertain or
                (outcome.parts is not None and
                 tuple(index for index, _ in outcome.parts) != tuple(range(size)))):
            result = "unknown"
        turn.panel.logic["native_address"] = result
    except Exception:
        return
