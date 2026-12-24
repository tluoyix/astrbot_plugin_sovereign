"""Count-only review of expression history. No purge path, export or policy changes."""
from __future__ import annotations

from collections import Counter
import json

from .contract import clean_persona_id
from .profiles import account_id, source_members


def _unique_fields(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _record(payload, scope):
    row = json.loads(payload, object_pairs_hook=_unique_fields)
    if not isinstance(row, dict) or row.get("scope") != scope:
        raise ValueError("scope mismatch")
    return row


def _participants(row):
    ctx = row.get("context", {})
    if not isinstance(ctx, dict) or not isinstance(ctx.get("mentions", []), list):
        raise ValueError("invalid participant list")
    if (not account_id(row.get("member")) or account_id(row["member"]) != row["member"]
            or row["member"] == "all" or any(not account_id(v) for v in ctx.get("mentions", []))):
        raise ValueError("invalid identity")
    if (ctx.get("reply_to") or ctx.get("reply_sender_id")) and not account_id(ctx.get("reply_sender_id")):
        raise ValueError("unresolved quote")
    return source_members(row)


def _receipt_counts(counts, scope, persona, member, key, raw_body, target_body, conflict):
    """Raw IDs are group scoped. Without a verified pair never infer a persona."""
    tables = [name for name, body in (("profile_raw", raw_body), ("profile_targets", target_body))
              if body is not None]
    try:
        target = _record(target_body, scope) if target_body is not None else {}
        role = target.get("persona")
        if target:
            if not isinstance(role, str) or not role or clean_persona_id(role) != role:
                raise ValueError("unbound target")
            if role != persona and not conflict:
                return
            identity = target.get("context", {}).get("character_scope", {})
            if (not isinstance(identity, dict) or identity.get("umo", scope) != scope
                    or target.get("source_id", key) != key or not account_id(key)
                    or not account_id(target.get("member")) or account_id(target["member"]) != target["member"]):
                raise ValueError("target mismatch")
        raw = _record(raw_body, scope) if raw_body is not None else {}
        participants = set()
        if raw:
            if (raw.get("source_id") != key or not account_id(key) or "context" in raw
                    or raw.get("self_id") == raw.get("member")
                    or raw.get("persona", role) != role or raw.get("expression_binding")):
                raise ValueError("invalid raw receipt")
            participants = _participants({**raw, "context": raw})
        if member not in participants and member != target.get("member"):
            return
        if conflict or not raw or not target or raw["member"] != target["member"]:
            raise ValueError("unresolved binding")
        counts["profile_raw"]["direct" if member == raw["member"] else "associated"] += 1
        if member == target["member"]:
            counts["profile_targets"]["direct"] += 1
    except (TypeError, ValueError, AttributeError, RecursionError):
        for name in tables:
            counts[name]["review"] += 1


def preview_expression_history(store, *, scope, persona, member):
    """Use one SQLite read snapshot and return aggregate counts only.

    persona is the exact source fingerprint. Expression proposals may be stored
    under a logical persona ID. Follow their evidence, never a group number,
    alias or matching text. Unbound raw rows are group-level review counts
    only. Audit logs and backups remain outside this preview. Counts are per table and must not be added as people.
    """
    if not all(isinstance(v, str) and v and v.strip() == v for v in (scope, persona, member)):
        raise ValueError("exact identity required")
    platform, sep, group = scope.rpartition(":GroupMessage:")
    if (not platform or not sep or not group or ":" in group or ":GroupMessage:" in platform
            or any(not part.strip() or part.strip() != part or part in {"*", "all"}
                   or any(ord(c) < 32 for c in part) for part in (platform, group, persona, member))
            or account_id(member) != member or clean_persona_id(persona) != persona):
        raise ValueError("exact group, persona and member required")
    counts = {name: Counter(direct=0, associated=0, review=0)
              for name in ("profile_raw", "profile_targets", "profile_messages", "events", "proposals", "entries")}
    query = """
        WITH receipts AS (
          SELECT source_id FROM profile_raw WHERE scope=:scope
          UNION SELECT source_id FROM profile_targets WHERE scope=:scope
        )
        SELECT 'receipts', k.source_id, EXISTS(
            SELECT 1 FROM profile_messages m WHERE m.scope=:scope AND m.source_id=k.source_id
              AND (m.persona IS NOT json_extract(CASE WHEN json_valid(t.body) THEN t.body END,'$.persona')
                OR m.member IS NOT json_extract(CASE WHEN json_valid(t.body) THEN t.body END,'$.member'))
          ), CASE WHEN r.rowid IS NOT NULL THEN coalesce(r.body,'') END,
             CASE WHEN t.rowid IS NOT NULL THEN coalesce(t.body,'') END
          FROM receipts k LEFT JOIN profile_raw r ON r.scope=:scope AND r.source_id IS k.source_id
          LEFT JOIN profile_targets t ON t.scope=:scope AND t.source_id IS k.source_id
        UNION ALL
        SELECT 'profile_messages', source_id, member, body, NULL FROM profile_messages
          WHERE scope=:scope AND persona=:persona
        UNION ALL
        SELECT 'events', id, NULL, body, NULL FROM events WHERE scope=:scope AND persona=:persona
        UNION ALL
        SELECT 'proposals', p.id, p.persona, p.body, e.body FROM proposals p
          LEFT JOIN entries e ON e.id=json_extract(CASE WHEN json_valid(p.body) THEN p.body END,'$.entry_id')
            AND json_extract(CASE WHEN json_valid(e.body) THEN e.body END,'$.proposal_id')=p.id
          WHERE p.scope=:scope
    """
    with store.lock:
        for table, key, owner, payload, linked in store.db.execute(query, dict(scope=scope, persona=persona)):
            if table == "receipts":
                _receipt_counts(counts, scope, persona, member, key, payload, linked, owner)
                continue
            relevant = table != "proposals" or owner == persona
            try:
                row = _record(payload, scope)
                if table != "proposals":
                    if row.get("persona") != persona or (table == "events" and row.get("id") != key):
                        raise ValueError("identity mismatch")
                    if table == "profile_messages" and (row.get("member") != owner or row.get("message_id") != key):
                        raise ValueError("source mismatch")
                    participants = _participants(row)
                    if member in participants:
                        counts[table]["direct" if row["member"] == member else "associated"] += 1
                    continue

                evidence = row.get("evidence")
                if not isinstance(evidence, list) or not evidence:
                    raise ValueError("missing evidence")
                if owner != persona and not any(isinstance(e, dict) and e.get("persona") == persona
                                                and e.get("scope") == scope for e in evidence):
                    continue
                relevant = True
                if (row.get("id") != key or row.get("persona") != owner
                        or any(not isinstance(e, dict) or e.get("scope") != scope
                               or e.get("persona") != persona for e in evidence)):
                    raise ValueError("mixed provenance")
                participants = set().union(*(_participants(e) for e in evidence))
                direct = row.get("member") == member or any(e["member"] == member for e in evidence)
                if not direct and member not in participants:
                    continue
                kind = "direct" if direct else "associated"
                counts[table][kind] += 1
                if linked:
                    entry = _record(linked, scope)
                    if (isinstance(entry, dict) and entry.get("scope") == scope and entry.get("persona") == owner
                            and entry.get("id") == row.get("entry_id") and entry.get("proposal_id") == key):
                        counts["entries"][kind] += 1
                    else:
                        counts["entries"]["review"] += 1
            except (TypeError, ValueError, AttributeError, RecursionError):
                if relevant:
                    counts[table]["review"] += 1
                    if linked:
                        counts["entries"]["review"] += 1
    return dict(preview_only=True, deletion_allowed=False, counts={k: dict(v) for k, v in counts.items()})
