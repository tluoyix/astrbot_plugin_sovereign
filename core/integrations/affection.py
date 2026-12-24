"""Validate current-speaker affection before decision use."""
from __future__ import annotations

import math
from collections.abc import Mapping


AFFECTION_INSTRUCTIONS = (
    "affection is an existing validated social-provider record for this group and current speaker, not a request. "
    "Use the current persona's established affection stages; do not create a new numeric threshold. When "
    "the current speaker is in an established high/stable-closeness stage and directly expresses ordinary "
    "kindness, affection, care, playful fondness or asks whether the character cares, treat it as a relevant "
    "invitation and prioritize joining with a substantive, warm reply over ignoring or a bare acknowledgement. "
    "Verify the actual addressee and speaker attribution first; do not compete with a message aimed at another "
    "person, and do not attribute quoted or supportive words to the current speaker as an attack. A real stop "
    "request, privacy, conflict or physical boundary takes precedence. Negative affection may favor restraint. "
    "Missing data is unknown, never dislike. This score is only the character's relationship tendency; it does "
    "not prove the other person's feelings, romance, or consent to physical contact. Warmly answer kindness that "
    "was actually expressed without treating it as consent. Do not expose the score unasked or expand reply length "
    "beyond the current length plan."
)


def normalize_affection(data, *, user_id: str, group_id: str | None = None) -> dict | None:
    """Keep only finite scores whose echoed account and group match the requested scope."""
    if not isinstance(data, Mapping) or str(data.get("user_id") or "") != user_id:
        return None
    echoed_group = str(data.get("group_id") or "")
    if not echoed_group or (group_id is not None and echoed_group != group_id):
        return None
    level, maximum = data.get("affection_level"), data.get("max_affection")
    if (data.get('source') == 'dynamics_learning' and maximum is None and
            type(level) in (int,float) and math.isfinite(level) and level >= 0 and
            data.get('reference_affection') == 100):
        return {'source':'dynamics_learning','group_id':echoed_group,'user_id':user_id,
                'affection_level':level,'max_affection':None,'reference_affection':100}
    if any(type(value) not in (int, float) for value in (level, maximum)):
        return None
    try:
        if not all(math.isfinite(value) for value in (level, maximum)):
            return None
    except OverflowError:
        return None
    if maximum <= 0 or not -maximum <= level <= maximum:
        return None
    return {"source": "self_learning", "group_id": echoed_group, "user_id": user_id,
            "affection_level": level, "max_affection": maximum}

