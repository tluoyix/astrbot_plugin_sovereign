"""Offline SQLite rehearsal for an anonymized expression-history extract.

Only accepts bytes, never a path, Store or connection. Prepare the restricted
SCHEMA below in an empty, private database with application_id = SAMPLE_ID.
Populate all tables from synthetic or already anonymized data, preserving IDs,
edges and privacy controls consistently. The marker is an operator assertion,
not a detector of personal information. Never mark an operational database.
Pass the independently recorded SHA-256 and inspect the returned plan first.
Replay with confirm_plan equal to its plan_sha256 to exercise DELETE, verify
every surviving row, then roll back. No writable file or import interface.
Standalone use accepts this marked extract only on stdin. See --help.
"""
from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
from threading import RLock
from types import SimpleNamespace

if __package__:
    from ..core.sovereign.learning_derive.core.contract import digest
    from ..core.sovereign.learning_derive.core.history_preview import (
        _participants, _record, _unique_fields, preview_expression_history,
    )
else:
    # Load only the host-independent domain, without bootstrapping AstrBot.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "core" / "sovereign"))
    from learning_derive.core.contract import digest
    from learning_derive.core.history_preview import (
        _participants, _record, _unique_fields, preview_expression_history,
    )

LIMIT = 32 * 1024 * 1024
SAMPLE_ID = 0x4C313548
SCHEMA = {
    "profile_raw": "scope TEXT,source_id TEXT,created REAL,body TEXT,PRIMARY KEY(scope,source_id)",
    "profile_targets": "scope TEXT,source_id TEXT,created REAL,body TEXT,PRIMARY KEY(scope,source_id)",
    "profile_messages": "scope TEXT,persona TEXT,source_id TEXT,member TEXT,created REAL,body TEXT,"
                        "PRIMARY KEY(scope,persona,source_id)",
    "events": "id TEXT PRIMARY KEY,scope TEXT,persona TEXT,created REAL,body TEXT",
    "proposals": "id TEXT PRIMARY KEY,scope TEXT,persona TEXT,state TEXT,created REAL,updated REAL,body TEXT",
    "entries": "id TEXT PRIMARY KEY,body TEXT",
    "proposal_evidence_sources": "proposal TEXT,message_id TEXT,event_id TEXT,PRIMARY KEY(proposal,message_id)",
    "member_privacy_mutes": "scope TEXT,member TEXT,muted INTEGER,updated REAL,actor TEXT,PRIMARY KEY(scope,member)",
    "withdrawn_review_sources": "scope TEXT,member TEXT,message_id TEXT,PRIMARY KEY(scope,member,message_id)",
}
PROFILES = ("profile_messages", "profile_raw", "profile_targets")


def _snapshot(db):
    return {name: {row[0]: row[1:] for row in db.execute(f"SELECT rowid,* FROM {name}")}
            for name in SCHEMA}


def _protected(db):
    """Retain any source referenced by a review, event, entry or a different receipt."""
    refs = set()
    for mid, eid in db.execute("SELECT message_id,event_id FROM proposal_evidence_sources"):
        refs.update((mid, eid))

    def collect(value, profile, key=""):
        if isinstance(value, dict):
            for field, child in value.items():
                collect(child, profile, field)
        elif isinstance(value, list):
            for child in value:
                collect(child, profile, key)
        elif (key in ("reply_to", "previous_id", "context_id", "expression_id", "event_id",
                      "message_ids", "source_ids", "evidence_ids", "sample_ids")
              or (not profile and key in ("message_id", "source_id", "turn_id", "id"))):
            if value is not None and type(value) not in (str, int):
                raise ValueError("invalid reference")
            if value is None:
                return
            refs.add(str(value))
            if str(value).startswith("source:"):
                refs.add(str(value)[7:])

    for table in ("events", "proposals", "entries", *PROFILES):
        for (body,) in db.execute(f"SELECT body FROM {table}"):
            if not isinstance(body, str):
                raise ValueError("invalid history payload")
            row = json.loads(body, object_pairs_hook=_unique_fields)
            if not isinstance(row, dict):
                raise ValueError("invalid history record")
            collect(row, table in PROFILES)
    return refs


def _isolated(context):
    # Even a self-mention, broadcast or alternate list of contributors is held.
    return (context.get("mentions") == []
            and all(context.get(k, "") == "" for k in ("reply_to", "reply_sender_id"))
            and not any(k in context for k in ("message_ids", "source_ids", "evidence", "evidence_ids")))


def _single_source(scope, persona, member, mid, bound, raw, target):
    msg = _record(bound, scope)
    ctx = msg.get("context")
    if (not isinstance(mid, str) or mid.lower() in {"", "0", "all", "unknown", "none", "null", "*"}
            or mid != mid.strip()
            or msg.get("id") != "source:" + digest([scope, persona, mid])
            or msg.get("kind") != "observed" or msg.get("message_id") != mid
            or msg.get("member") != member or msg.get("persona") != persona
            or not isinstance(ctx, dict) or ctx.get("source_verified") is not True or not _isolated(ctx)
            or any(k in msg for k in ("mentions", "reply_to", "reply_sender_id", "message_ids", "evidence"))
            or not isinstance(msg.get("text"), str) or not msg["text"].strip()
            or ctx.get("character_scope", {}).get("umo", scope) != scope
            or _participants(msg) != {member}):
        return False
    if raw is None and target is None:
        return ctx.get("expression_only") is True
    if raw is None or target is None or ctx.get("expression_only"):
        return False
    receipt, binding = _record(raw, scope), _record(target, scope)
    if (receipt.get("source_id") != mid or receipt.get("member") != member
            or receipt.get("eligible") is not True or receipt.get("self_id") == member
            or not isinstance(receipt.get("self_id"), str) or not receipt["self_id"].strip()
            or "context" in receipt or "expression_binding" in receipt or not _isolated(receipt)
            or receipt.get("persona", persona) != persona
            or receipt.get("text") != msg.get("text")
            or _participants({**receipt, "context": receipt}) != {member}
            or binding.get("member") != member or binding.get("persona") != persona
            or set(binding) - {"scope", "persona", "member", "baseline", "host_version", "baseline_threshold",
                               "context", "source_id"}
            or set(binding.get("context", {})) - {"character_scope"}
            or binding.get("source_id", mid) != mid or _participants(binding) != {member}
            or binding.get("context", {}).get("character_scope", {}) != ctx.get("character_scope", {})):
        return False
    return True


def _plan(db, scope, persona, member):
    protected = _protected(db)
    reasons = Counter()
    plan = {table: [] for table in PROFILES}
    query = """
        SELECT m.source_id,m.rowid,m.body,r.rowid,r.body,t.rowid,t.body,
          EXISTS(SELECT 1 FROM profile_messages x WHERE x.scope=m.scope
                 AND x.source_id=m.source_id AND x.rowid!=m.rowid)
        FROM profile_messages m
        LEFT JOIN profile_raw r ON r.scope=m.scope AND r.source_id=m.source_id
        LEFT JOIN profile_targets t ON t.scope=m.scope AND t.source_id=m.source_id
        WHERE m.scope=? AND m.persona=? AND m.member=? ORDER BY m.rowid
    """
    for mid, idx, bound, rid, raw, tid, target, shared in db.execute(query, (scope, persona, member)):
        if shared:
            reasons["shared_source"] += 1
            continue
        if mid in protected or "source:" + digest([scope, persona, mid]) in protected:
            reasons["referenced"] += 1
            continue
        try:
            clean = _single_source(scope, persona, member, mid, bound, raw, target)
        except (ValueError, TypeError, AttributeError, RecursionError):
            clean = False
        if not clean or (rid is not None and raw is None) or (tid is not None and target is None):
            reasons["unverified_or_mixed"] += 1
            continue
        plan["profile_messages"].append(idx)
        if rid is not None:
            plan["profile_raw"].append(rid)
            plan["profile_targets"].append(tid)
    return plan, dict(reasons)


def rehearse_history(sample: bytes, *, expected_sha256, scope, persona, member, anonymized=False,
                      confirm_plan=None):
    if (anonymized is not True or type(sample) is not bytes or len(sample) > LIMIT
            or sample[:16] != b"SQLite format 3\0" or sample[18:20] != b"\x01\x01"
            or int.from_bytes(sample[68:72], "big") != SAMPLE_ID
            or hashlib.sha256(sample).hexdigest() != expected_sha256):
        raise ValueError("expected pinned, anonymized offline extract")
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(sample)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA journal_mode=MEMORY")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA query_only=ON")
        schema = dict(db.execute("SELECT name,sql FROM sqlite_master WHERE sql IS NOT NULL"))
        if (schema != {k: f"CREATE TABLE {k}({v})" for k, v in SCHEMA.items()}
                or db.execute("PRAGMA integrity_check(1)").fetchone() != ("ok",)):
            raise ValueError("unexpected sample schema or integrity failure")
        store = SimpleNamespace(db=db, lock=RLock())
        identity = dict(scope=scope, persona=persona, member=member)
        preview = preview_expression_history(store, **identity)
        plan, held = _plan(db, scope, persona, member)
        token = digest(["learn15-v1", expected_sha256, identity, plan, held])
        report = dict(sample_sha256=expected_sha256, plan_sha256=token, preview=preview,
                      eligible={k: len(v) for k, v in plan.items()}, held_sources=held,
                      deletion_allowed=False, applied_in_memory=False, rollback_verified=False)
        if confirm_plan is None:
            return report
        if type(confirm_plan) is not str or confirm_plan != token or not plan["profile_messages"]:
            raise ValueError("empty or unconfirmed plan")
        before = _snapshot(db)
        expected = {name: rows.copy() for name, rows in before.items()}
        db.execute("PRAGMA query_only=OFF")
        db.execute("BEGIN")
        try:
            for table, keys in plan.items():
                for key in keys:
                    expected[table].pop(key)
                    db.execute(f"DELETE FROM {table} WHERE rowid=?", (key,))
            if _snapshot(db) != expected or any(_plan(db, scope, persona, member)[0].values()):
                raise ValueError("unexpected changes or incomplete plan")
            report.update(applied_in_memory=True, after=preview_expression_history(store, **identity),
                          survivors_sha256=digest(expected))
        finally:
            db.rollback()
        if _snapshot(db) != before:
            raise ValueError("rollback mismatch")
        return dict(report, rollback_verified=True)



def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--anonymized-stdin", action="store_true", required=True)
    for name in ("expected-sha256", "scope", "persona", "member"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--confirm-plan", help="digest from a previous preview of these exact bytes and identity")
    args = parser.parse_args()
    try:
        result = rehearse_history(sys.stdin.buffer.read(LIMIT + 1), expected_sha256=args.expected_sha256,
                                   scope=args.scope, persona=args.persona, member=args.member,
                                   anonymized=args.anonymized_stdin, confirm_plan=args.confirm_plan)
    except (ValueError, TypeError, sqlite3.Error, RecursionError):
        parser.error("invalid or unconfirmed rehearsal input")
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
