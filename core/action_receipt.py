"""Normalize owned action receipts before any delivery-dependent effects."""
from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

from .platform_bridge import SendResult, _comp_type_name, as_send_result
from .delivery_parts import indexed


def confirmed(result, fragment):
    """Accept partial delivery only for source components individually confirmed."""
    if not isinstance(result, SendResult):
        result = as_send_result(result)
    if not result.success:
        return result
    ambiguous = result.delivery_uncertain or bool(result.error)
    if result.parts is None:
        if ambiguous:
            return SendResult(False, error="unconfirmed_delivery", delivery_uncertain=True)
        return result
    size = 1 if isinstance(fragment, str) else len(getattr(fragment, "chain", ()))
    rows = indexed(result, size)
    if not rows:
        return SendResult(False, error="unconfirmed_delivery", delivery_uncertain=True)
    mids = tuple(dict.fromkeys(mid for _, ids in rows for mid in ids))
    return replace(result, parts=tuple(rows), message_ids=mids, message_id=mids[-1] if mids else None,
                   error=result.error or ("partial" if len(rows) != size or ambiguous else None))


def visible(fragment, result):
    """Never copy a whole-chain semantic description into a partial receipt."""
    if isinstance(fragment, str) or result.parts is None:
        return fragment
    chain = fragment.chain
    indices = tuple(i for i, _ in result.parts)
    if indices == tuple(range(len(chain))):
        return fragment
    return SimpleNamespace(chain=[chain[i] for i in indices])


def record(item, choice, result, fragment, *, is_poke):
    """Bounded structure only. Keep names, IDs and actual message text out of diagnostics."""
    if not choice:
        return
    if result.delivery_uncertain and not result.success:
        state = "unknown"
    elif not result.success:
        state = "failed"
    elif result.error or result.delivery_uncertain:
        state = "partial"
    else:
        state = "confirmed"
    parts = visible(fragment, result) if result.success else fragment
    if is_poke:
        kinds = ["poke"]
    elif isinstance(parts, str):
        kinds = ["narration" if choice.get("actual") == "narration" else "text"]
    else:
        kinds = list(dict.fromkeys(
            "text" if isinstance(c, str) or _comp_type_name(c).lower() in {"text", "plain"} else
            "meme" if _comp_type_name(c).lower() == "image" and "meme" in choice.get("actual", "") else "media"
            for c in getattr(parts, "chain", ())))
    rows = list(choice.get("action_receipts", ()))
    rows.append({"actions": kinds, "status": state, "identified": bool(result.success and result.message_id)})
    choice["action_receipts"] = rows[-16:]
    if state in {"unknown", "partial"}:
        choice["incomplete_delivery"] = True
    for node in item.outcome_nodes:
        if node is not None:
            node.metadata["reply_choice"] = dict(choice)
