"""Manual-only notebook reconciliation. Links are audit receipts, never trial grants."""
import json
import math
import time

from .contract import clean_persona_id, event_persona_id
from .profiles import account_id, source_members


def checked_link(engine, scope, *, phrase, persona, persona_id, entry_id, revision,
                 meaning, actor, confirmed=False):
    """Caller authenticates the human. Require their exact selection, never find a best match."""
    if confirmed is not True or not isinstance(actor, str) or actor.strip() != actor or not actor.startswith(
            "human:") or not actor[6:].strip():
        raise ValueError("explicit human review required")
    return dict(_validate_meaning(engine, scope, phrase, persona, persona_id, entry_id, revision, meaning),
                actor=actor)


def preview_meaning(engine, scope, phrase, persona, persona_id):
    """Show only one exact eligible meaning. Ambiguous or missing evidence stays pending."""
    entry_id, revision, meaning = _unique_meaning(engine.store, scope, phrase, persona)
    _validate_meaning(engine, scope, phrase, persona, persona_id, entry_id, revision, meaning)
    return dict(phrase=phrase, meaning=meaning, entry_id=entry_id, revision=revision)


def _unique_meaning(store, scope, phrase, persona):
    with store.lock:
        matches = store.db.execute("""
            SELECT id, json_extract(body,'$.revision'), json_extract(body,'$.value')
              FROM entries WHERE json_extract(body,'$.scope')=? AND json_extract(body,'$.persona')=?
               AND json_extract(body,'$.key')=? AND json_extract(body,'$.category')='jargon'
               AND json_extract(body,'$.active')=1 LIMIT 2
        """, (scope, persona, phrase)).fetchall()
    if len(matches) != 1:
        raise ValueError("no unique meaning")
    return tuple(matches[0])


def _validate_meaning(engine, scope, phrase, persona, persona_id, entry_id, revision, meaning):
    platform, sep, group = scope.rpartition(":GroupMessage:")
    if (not all(isinstance(v, str) and v.strip() == v and v
            for v in (platform, sep, group, phrase, persona, persona_id, entry_id, meaning))
            or ":" in group
            or clean_persona_id(persona_id) != persona_id or clean_persona_id(persona) != persona
            or type(revision) is not int or revision < 1 or meaning == phrase):
        raise ValueError("explicit human review required")
    identity = engine.character_scopes.get((scope, persona)) or {}
    if (not engine.allowed(scope) or engine.current_personas.get(scope) != persona
            or identity.get("umo") != scope or identity.get("persona_id") != persona_id
            or identity.get("platform", platform) != platform):
        raise ValueError("unverified character")
    store = engine.store
    with store.lock:
        if _unique_meaning(store, scope, phrase, persona) != (entry_id, revision, meaning):
            raise ValueError("changed meaning")
        row = store.db.execute("""
            SELECT e.body,p.body FROM entries e JOIN proposals p
              ON p.id=json_extract(e.body,'$.proposal_id')
            WHERE e.id=? AND p.scope=? AND p.persona=? AND p.state='applied'
        """, (entry_id, scope, persona)).fetchone()
        if not row:
            raise ValueError("missing applied meaning")
        entry, proposal = map(json.loads, row)
        for item in (entry, proposal):
            if (item.get("category") != "jargon" or item.get("member") != ""
                    or item.get("scope") != scope or item.get("persona") != persona
                    or item.get("persona_id", persona_id) != persona_id
                    or item.get("key") != phrase or item.get("value") != meaning):
                raise ValueError("meaning mismatch")
        expiry = entry.get("expires")
        if (entry.get("active") is not True or type(expiry) not in (float, int)
                or not math.isfinite(expiry) or expiry <= time.time()
                or entry.get("id") != entry_id or entry.get("revision") != revision
                or not proposal.get("id") or entry.get("proposal_id") != proposal["id"]
                or proposal.get("entry_id") != entry_id or proposal.get("state") != "applied"
                or proposal.get("applied_revision") != revision):
            raise ValueError("stale meaning")
        evidence = proposal.get("evidence")
        if (not isinstance(evidence, list) or not evidence or any(
                not isinstance(e, dict) or e.get("scope") != scope or e.get("persona") != persona
                or event_persona_id(e) != persona_id or not account_id(e.get("message_id"))
                or not account_id(e.get("member")) or not isinstance(e.get("context", {}), dict)
                or not isinstance(e.get("context", {}).get("mentions", []), list)
                or (e.get("context", {}).get("reply_to") and not account_id(e["context"].get("reply_sender_id")))
                or any(not account_id(uid) for uid in e.get("context", {}).get("mentions", []))
                or any(not uid or engine.is_privacy_muted(scope, uid) for uid in source_members(e))
                for e in evidence) or store.source_withdrawals.has_withdrawn(scope, evidence)):
            raise ValueError("unverified source")
    return dict(scope=scope, persona=persona, persona_id=persona_id, entry_id=entry_id,
                revision=revision, proposal_id=proposal["id"])
