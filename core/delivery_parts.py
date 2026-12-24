"""Verified platform IDs and their visible text, grouped by dispatch.

Each group is one host send. Each pair in a group is (platform IDs, text).
An unaligned list of IDs identifies an indivisible text block.
"""
from .turn_limits import MAX_TURN_CHARS


def indexed(outcome, size):
    """Share one index/ID check across native callbacks and owned sends."""
    rows = outcome.parts
    if not isinstance(rows, (tuple, list)):
        return ()
    seen, verified = set(), []
    ambiguous = bool(outcome.delivery_uncertain or outcome.error or len(rows) != size)
    for row in rows:
        if not isinstance(row, (tuple, list)) or len(row) != 2:
            ambiguous = True
            continue
        index, ids = row
        if (type(index) is not int or not 0 <= index < size or index in seen
                or not isinstance(ids, (tuple, list))):
            ambiguous = True
            continue
        mids = tuple(dict.fromkeys(str(i).strip() for i in ids
                                   if type(i) in (str, int) and str(i).strip() not in ("", "0")))
        if ids and not mids:
            ambiguous = True
            continue
        seen.add(index)
        verified.append((index, mids))
    return tuple((i, ids) for i, ids in verified if ids or not ambiguous)


def confirmed(outcome, parts):
    if not outcome.success:
        return ()
    if outcome.parts is None:
        if outcome.delivery_uncertain or outcome.error:
            return ()
        ids = outcome.message_ids or ((outcome.message_id,) if outcome.message_id else ())
        return ((tuple(str(i) for i in ids if i), "".join(parts)),)
    return tuple((ids, parts[i]) for i, ids in indexed(outcome, len(parts)))


def components(outcome, parts, kinds):
    """Keep only confirmed (ids, text, kind) facts. No media payload or caption."""
    if not outcome.success:
        return ()
    if outcome.parts is None:
        if outcome.delivery_uncertain or outcome.error:
            return ()
        ids = outcome.message_ids or ((outcome.message_id,) if outcome.message_id else ())
        rows = enumerate([tuple(str(i) for i in ids if i)] * len(parts))
    else:
        rows = indexed(outcome, len(parts))
    return tuple((ids, parts[i], kinds[i]) for i, ids in rows if kinds[i])


def projections(groups):
    pairs = tuple(tuple((ids, body) for ids, body, _ in group) for group in groups)
    media = tuple((ids, kind) for group in groups for ids, _, kind in group if kind != "text")
    if sum(len(body) for group in pairs for _, body in group) + len(pairs) > MAX_TURN_CHARS:
        pairs = (((identities(pairs), render(pairs)),),)
    return pairs, media


def render(groups):
    messages = ("".join(text for _, text in group) for group in groups)
    return "\n".join(s for s in messages if s.strip())[:MAX_TURN_CHARS].strip()


def identities(groups):
    return tuple(dict.fromkeys(mid for group in groups for ids, _ in group for mid in ids))


def without(groups, recalled):
    return tuple(kept for group in groups
                 if (kept := tuple((ids, text) for ids, text in group if not any(recalled(i) for i in ids))))
