"""Read-only phase-three inventory and isolated migration acceptance.

Use --anonymized-sample FILE --expected-sha256 HEX --as-of UNIX_SECONDS on
a closed, anonymized rollback-journal copy (32 MiB maximum). Never supply an operational file.
Without controls all candidates are held. With --controls-sha256 HEX pass a
separately verified UTF-8 JSON document on stdin, using this exact shape:

{"sample_sha256":"...", "as_of":123, "complete":true,
 "muted":[["scope","member"]], "withdrawn":[["scope","member","message"]],
 "decisions":[{"evidence_id":1,"umo":"scope","persona_id":"role",
 "sender_id":"member","message_id":"message","revision":1,"decision":"grant",
 "expires":456,"purposes":["history","preference"]}]}

Times are Unix seconds. Revisions start at 1. A revoke always vetoes reuse.
Completeness, anonymization and authorization are operator attestations only.
Repeat with --confirm-plan HEX from preview to exercise both routes, replay
and undo. No output database, live adapter, raw identifiers or text in reports.
Group tokens hash the canonical JSON [sample_sha256, *identity_prefix].
Only single-owner histories and preference chains with complete matching
review receipts qualify. TTL starts at creation. Nonempty metadata is held.
An unknown group component is null. Staging is capped at 32 MiB.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path
import sqlite3
import sys

if __package__:
    from . import learn13_archive as legacy
else:
    import learn13_archive as legacy


LIMIT = 32 * 1024 * 1024
ROUTES = ("history", "preference")
TABLES = {
    "evidence": "id umo group_id persona_id sender_id sender_name role text message_id timestamp extracted "
                "hidden metadata_json",
    "memories": "id umo persona_id atom_type content entities_json evidence_ids_json importance confidence "
                "decay_type ttl_days reinforcement_count status superseded_by embedding created_at "
                "last_accessed_at metadata_json",
    "review_queue": "id umo persona_id domain kind target_id title payload_json before_json evidence_ids_json "
                    "reason status actor created_at updated_at",
    "learning_traits": "id umo persona_id member_id category trait_key value_json evidence_ids_json revision "
                       "status updated_at",
    "learning_trait_revisions": "id trait_id revision value_json evidence_ids_json reason actor created_at",
    "privacy_hides": "umo target_type target_id actor note created_at",
    "privacy_meta": "umo revision updated_at",
}
OPTIONAL = ("member_privacy_mutes", "withdrawn_review_sources")
IDENTITY = ("umo", "persona_id", "sender_id", "message_id")


def _digest(obj):
    return sha256(legacy.encode(obj)).hexdigest()


def _unique(items):
    result = dict(items)
    if len(items) != len(result):
        raise ValueError("duplicate field")
    return result


def _json(raw):
    if not isinstance(raw, str):
        return None
    try:
        value = json.loads(raw, object_pairs_hook=_unique)
        legacy.encode(value)  # Reject NaN, infinity and invalid surrogate pairs.
        return value
    except (ValueError, RecursionError):
        return None


def _id(value):
    return type(value) is int and value > 0


def _valid(*values):
    return all(isinstance(v, str) and v == v.strip() and v.isprintable() and
               v.casefold() not in {"", "0", "*", "all", "unknown", "none", "null", "__none__", "[%none]"}
               for v in values)


def _time(value):
    return type(value) in (int, float) and 0 < value < 1e12 and math.isfinite(value)


def _refs(row):
    ids = _json(row["evidence_ids_json"])
    if isinstance(ids, list) and ids and all(map(_id, ids)) and len(set(ids)) == len(ids):
        return tuple(ids)
    return ()


def _read(sample, pin):
    if (type(sample) is not bytes or len(sample) > LIMIT or sample[:16] != b"SQLite format 3\0"
            or sample[18:20] != b"\x01\x01" or sha256(sample).hexdigest() != pin):
        raise ValueError("expected pinned closed sample")
    tables = {}
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(sample)
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        schema = dict(db.execute("SELECT name,sql FROM sqlite_schema WHERE type='table'"))
        if not TABLES.keys() <= schema.keys() or db.execute("PRAGMA integrity_check(1)").fetchone() != ("ok",):
            raise ValueError("incomplete or damaged unified schema")
        for name, kind in db.execute("SELECT name,type FROM sqlite_schema"):
            if name.lower() in (*TABLES, *OPTIONAL) and (name != name.lower() or kind != "table"):
                raise ValueError("ambiguous legacy object")
        for name in (*TABLES, *OPTIONAL):
            if name not in schema:
                continue
            if not schema[name].upper().startswith("CREATE TABLE"):
                raise ValueError("ordinary table required")
            info = db.execute(f"PRAGMA table_xinfo({name})").fetchall()
            if any(r[6] for r in info):
                raise ValueError("unexpected computed column")
            columns = [r[1] for r in info]
            if name in TABLES and columns != TABLES[name].split():
                raise ValueError("unexpected legacy columns")
            fields = TABLES.get(name, legacy.COLUMNS[name]).split()
            if not set(fields) <= set(columns):
                raise ValueError("missing restriction columns")
            # Do not materialize embeddings, nicknames or unrelated configuration.
            fields = [f for f in fields if f not in {"embedding", "sender_name", "title", "note"}]
            rows = [dict(zip(fields, r)) for r in db.execute(f"SELECT {','.join(fields)} FROM {name}")]
            if "id" in fields:
                if any(not _id(r["id"]) for r in rows) or len({r["id"] for r in rows}) != len(rows):
                    raise ValueError("ambiguous source ids")
                rows.sort(key=lambda r: r["id"])
            tables[name] = rows
        omitted = len(schema.keys() - tables.keys())
        if db.serialize() != sample:
            raise ValueError("source image changed")
    return tables, omitted


def _controls(raw, checksum, pin, now):
    if raw is None and checksum is None:
        return defaultdict(list), set(), set()
    if type(raw) is not bytes or len(raw) > LIMIT or sha256(raw).hexdigest() != checksum:
        raise ValueError("controls digest mismatch")
    doc = _json(raw.decode("utf-8"))
    if (not isinstance(doc, dict) or set(doc) != {"sample_sha256", "as_of", "complete", "decisions",
                                                 "muted", "withdrawn"}
            or doc["sample_sha256"] != pin or doc["complete"] is not True
            or not _id(doc["as_of"]) or doc["as_of"] != now
            or not all(isinstance(doc[k], list) for k in ("muted", "withdrawn", "decisions"))):
        raise ValueError("incomplete or stale controls")
    ledger = defaultdict(list)
    for d in doc["decisions"]:
        if (not isinstance(d, dict) or set(d) != {*IDENTITY, "evidence_id", "revision", "decision",
                                                "expires", "purposes"} or not _id(d["evidence_id"])
                or not _id(d["revision"]) or not _time(d["expires"])
                or d["decision"] not in ("grant", "revoke") or not isinstance(d["purposes"], list)
                or any(p not in ROUTES for p in d["purposes"])):
            raise ValueError("invalid decision")
        ledger[d["evidence_id"]].append(d)
    for name, size in (("muted", 2), ("withdrawn", 3)):
        if any(not isinstance(x, list) or len(x) != size or not _valid(*x) for x in doc[name]):
            raise ValueError("invalid restriction")
    return ledger, set(map(tuple, doc["muted"])), set(map(tuple, doc["withdrawn"]))


def _sources(tables, controls, now):
    ledger, muted, withdrawn = controls
    for r in tables.get(OPTIONAL[0], []):
        if not _valid(r["scope"], r["member"]):
            raise ValueError("invalid mute")
        if r["muted"] != 0:
            muted.add((r["scope"], r["member"]))
    for r in tables.get(OPTIONAL[1], []):
        if not _valid(r["scope"], r["member"], r["message_id"]):
            raise ValueError("invalid withdrawal")
        withdrawn.add((r["scope"], r["member"], r["message_id"]))
    hides = set()
    for r in tables["privacy_hides"]:
        if (not _valid(r["umo"], r["target_id"]) or r["target_type"] not in
                ("member", "message", "evidence", "memory", "trait", "review", "persona")):
            raise ValueError("unresolved privacy rule")
        if r["target_type"] in ("memory", "trait", "evidence", "review"):
            key = r["target_id"]
            if not key.isascii() or not key.isdigit() or key.startswith("0"):
                raise ValueError("ambiguous privacy target")
        hides.add((r["umo"], r["target_type"], r["target_id"]))
    rows = {e["id"]: e for e in tables["evidence"]}
    if ledger.keys() - rows.keys():
        raise ValueError("orphan consent")
    copies = Counter((e["umo"], e["message_id"]) for e in rows.values())
    reasons, rights = {}, {}
    for idx, e in rows.items():
        identity = scope, role, member, mid = tuple(e[k] for k in IDENTITY)
        events = sorted(ledger[idx], key=lambda g: g["revision"])
        allowed = ()
        if not _valid(*identity):
            reason = "incomplete_identity"
        elif (scope, member, mid) in withdrawn:
            reason = "withdrawn"
        elif (scope, member) in muted:
            reason = "muted"
        elif e["hidden"] != 0 or any((scope, kind, key) in hides for kind, key in
                                    (("member", member), ("message", mid), ("persona", role),
                                     ("evidence", str(idx)))):
            reason = "hidden"
        elif any(g["decision"] == "revoke" for g in events):
            reason = "revoked"
        elif copies[scope, mid] != 1:
            reason = "duplicate_message"
        elif (e["role"] != "user" or not _time(e["timestamp"]) or e["timestamp"] > now
              or not isinstance(e["text"], str) or not e["text"].strip() or _json(e["metadata_json"]) != {}):
            reason = "unverified_source"
        elif not events:
            reason = "no_grant"
        elif any(g["revision"] != i or tuple(g[k] for k in IDENTITY) != identity
                 for i, g in enumerate(events, 1)):
            reason = "consent_conflict"
        elif events[-1]["expires"] <= now:
            reason = "grant_expired"
        elif not events[-1]["purposes"]:
            reason = "no_grant"
        else:
            reason, allowed = "verified_source", events[-1]["purposes"]
        reasons[idx], rights[idx] = reason, allowed
    return rows, reasons, rights, hides


def _owner(row):
    return row["umo"], row["persona_id"], row["member_id"]


def _resolve(row, evidence):
    refs = _refs(row)
    sources = [evidence[i] for i in refs if i in evidence]
    owners = {(e["umo"], e["persona_id"], e["sender_id"]) for e in sources}
    if (refs and len(refs) == len(sources) and len(owners) == 1
            and next(iter(owners))[:2] == (row["umo"], row["persona_id"])):
        return next(iter(owners)), refs
    return (row["umo"], row["persona_id"], ""), ()


def _memory(row, owner, refs, sources, conflicts, now):
    evidence, reasons, rights, hides = sources
    if (row["umo"], "memory", str(row["id"])) in hides:
        return "hidden"
    if row["status"] != "active":
        return row["status"] if row["status"] in (
            "withdrawn", "revoked", "expired", "hidden", "superseded", "rolled_back") else "inactive"
    if row["superseded_by"] is not None or row["id"] in conflicts:
        return "version_conflict"
    if not refs or not _valid(*owner):
        return "ambiguous_sources"
    for i in refs:
        if "history" not in rights[i]:
            return reasons[i] if not rights[i] else "purpose_denied"
    created, touched, days = row["created_at"], row["last_accessed_at"], row["ttl_days"]
    if (not all(map(_time, (created, touched, days))) or not created <= touched <= now
            or any(evidence[i]["timestamp"] > created for i in refs)
            or _json(row["metadata_json"]) != {} or not isinstance(row["content"], str)
            or not row["content"].strip()):
        return "unverified_history"
    # Conservative rehearsal cutoff. Reads never renew a record for this migration.
    if created + days * 86400 <= now:
        return "expired"
    return "history"


def _preference(trait, revs, reviews, sources, now):
    evidence, reasons, rights, hides = sources
    owner = _owner(trait)
    if (owner[0], "trait", str(trait["id"])) in hides:
        return "hidden"
    if trait["status"] != "active":
        return trait["status"] if trait["status"] in (
            "hidden", "expired", "revoked", "withdrawn", "rolled_back") else "inactive"
    if trait["category"] != "preference":
        return "other_category"
    if not _valid(*owner, trait["trait_key"]):
        return "incomplete_identity"
    if any(q["status"] != "approved" for q in reviews):
        return "review_veto"
    if not _id(trait["revision"]) or len(revs) != trait["revision"] or any(
            not _id(v["revision"]) for v in revs):
        return "version_conflict"
    if len(reviews) != len(revs):
        return "review_missing_or_ambiguous"
    by_revision = {}
    for q in reviews:
        before = _json(q["before_json"])
        prior = before.get("revision") if isinstance(before, dict) else None
        number = 1 if before == {} else prior + 1 if _id(prior) else None
        if (number is None or number in by_revision or (q["umo"], q["persona_id"]) != owner[:2]
                or q["target_id"] != str(trait["id"])
                or q["domain"] != "learning" or q["kind"] != "learning_trait"
                or not _valid(q["actor"]) or q["actor"].casefold() in {"system", "auto", "bot"}
                or (q["umo"], "review", str(q["id"])) in hides):
            return "review_conflict"
        by_revision[number] = q
    previous = {}
    for number, v in enumerate(sorted(revs, key=lambda x: x["revision"]), 1):
        q = by_revision.get(number)
        value, refs = _json(v["value_json"]), _refs(v)
        if (v["revision"] != number or not isinstance(value, dict) or not value
                or not isinstance(v["reason"], str) or "rollback" in v["reason"].casefold()
                or not _time(v["created_at"]) or v["created_at"] < previous.get("updated_at", 0)):
            return "version_conflict"
        if not refs or _resolve(v | _trait_identity(trait), evidence)[0] != owner:
            return "ambiguous_sources"
        for i in refs:
            if "preference" not in rights[i]:
                return reasons[i] if not rights[i] else "purpose_denied"
        payload = dict(category="preference", member_id=owner[2], trait_key=trait["trait_key"],
                       value=value, evidence_ids=list(refs))
        if (not q or _refs(q) != refs or v["actor"] != q["actor"] or v["reason"] != q["reason"]
                or not all(map(_time, (q["created_at"], q["updated_at"])))
                or not max(evidence[i]["timestamp"] for i in refs) <= q["created_at"]
                <= v["created_at"] <= q["updated_at"] <= now
                or legacy.encode(_json(q["payload_json"])) != legacy.encode(payload)
                or legacy.encode(_json(q["before_json"])) != legacy.encode(previous)):
            return "review_conflict"
        previous = dict(payload, id=trait["id"], **_trait_identity(trait), status="active",
                        revision=number, updated_at=v["created_at"])
    if (trait["updated_at"] != previous["updated_at"] or _refs(trait) != tuple(previous["evidence_ids"])
            or legacy.encode(_json(trait["value_json"])) != legacy.encode(previous["value"])):
        return "version_conflict"
    return "preference"


def _trait_identity(trait):
    return {"umo": trait["umo"], "persona_id": trait["persona_id"]}


def _tokens(pin, owner):
    return tuple(_digest([pin, *owner[:i+1]]) if part else None for i, part in enumerate(owner))


def _plan(tables, sources, pin, now):
    evidence, reasons, _, _ = sources
    groups = defaultdict(lambda: defaultdict(Counter))
    totals = defaultdict(Counter)
    staged = {}
    staged_bytes = 0
    traits = {r["id"]: r for r in tables["learning_traits"]}
    revisions, reviews = defaultdict(list), defaultdict(list)
    memories = {r["id"]: r for r in tables["memories"]}
    resolved = {k: _resolve(r, evidence) for k, r in memories.items()}
    conflicts = set()
    edges = {}
    for key, m in memories.items():
        target = m["superseded_by"]
        if target is not None and (not _id(target) or target not in memories or key == target
                                   or m["status"] != "superseded" or not resolved[key][1]
                                   or resolved[key][0] != resolved.get(target, (None,))[0]):
            conflicts.update((key, target))
        elif target is not None:
            edges[key] = target
    # A cycle made only of superseded rows still needs to be visible at inventory.
    while edges:
        node = next(iter(edges))
        path = {}
        while node in edges:
            path[node] = len(path)
            node = edges.pop(node)
        if node in path:
            conflicts.update(list(path)[path[node]:])

    def record(table, owner, reason):
        if any(not isinstance(v, str) for v in owner):
            raise ValueError("invalid identity type")
        groups[owner][table][reason] += 1
        totals[table][reason] += 1

    def stage(route, owner, row, refs, **payload):
        nonlocal staged_bytes
        links = [dict(id=i, message_id=evidence[i]["message_id"], timestamp=evidence[i]["timestamp"])
                 for i in refs]
        if route == "history":
            for link in links:
                link["text"] = evidence[link["id"]]["text"]
        body = legacy.encode(dict(owner=owner, source_id=row["id"], evidence=links, **payload))
        staged_bytes += len(body)
        if staged_bytes > LIMIT:
            raise ValueError("projection exceeds rehearsal limit")
        staged[route, row["id"]] = body

    for k, e in evidence.items():
        record("evidence", (e["umo"], e["persona_id"], e["sender_id"]), reasons[k])
    for k, m in memories.items():
        owner, refs = resolved[k]
        result = _memory(m, owner, refs, sources, conflicts, now)
        record("memories", owner, result)
        if result == "history":
            stage(result, owner, m, refs, content=m["content"], created_at=m["created_at"],
                  expires=m["created_at"] + m["ttl_days"] * 86400)
    for v in tables["learning_trait_revisions"]:
        key = v["trait_id"]
        if not _id(key) or key not in traits:
            record("learning_trait_revisions", ("", "", ""), "orphan_revision")
            continue
        revisions[key].append(v)
        record("learning_trait_revisions", _owner(traits[key]), "revision")
    trait_keys = {(*_owner(t), t["category"], t["trait_key"]): str(k) for k, t in traits.items()}
    for q in tables["review_queue"]:
        owner, _ = _resolve(q, evidence)
        target = q["target_id"]
        if q["domain"] == "learning" or q["kind"] == "learning_trait":
            reviews[target].append(q)
            # Do not lose a veto when a conflicting receipt lost its target id.
            data = _json(q["payload_json"])
            if isinstance(data, dict):
                identity = (q["umo"], q["persona_id"], data.get("member_id"),
                            data.get("category"), data.get("trait_key"))
                linked = trait_keys.get(identity) if _valid(*identity) else None
                if linked and linked != target and q["status"] != "pending":
                    reviews[linked].append(q)
        state = q["status"] if q["status"] in (
            "approved", "pending", "rejected", "rolled_back", "withdrawn", "revoked") else "other"
        record("review_queue", owner, state)
    keys = Counter((*_owner(t), t["category"], t["trait_key"]) for t in traits.values())
    for k, t in traits.items():
        owner = _owner(t)
        if keys[(*owner, t["category"], t["trait_key"])] != 1:
            result = "version_conflict"
        else:
            result = _preference(t, revisions[k], reviews[str(k)], sources, now)
        record("learning_traits", owner, result)
        if result == "preference":
            stage(result, owner, t, _refs(t), trait_key=t["trait_key"], value=_json(t["value_json"]),
                  revision=t["revision"], reviews=sorted(q["id"] for q in reviews[str(k)]))
    for r in tables["privacy_hides"]:
        member = r["target_id"] if r["target_type"] == "member" else ""
        record("privacy_hides", (r["umo"], "", member), "hidden")
    for r in tables["privacy_meta"]:
        record("privacy_meta", (r["umo"], "", ""), "privacy_revision")
    for name in OPTIONAL:
        for r in tables.get(name, []):
            record(name, (r["scope"], "", r["member"]), "restriction")

    def group(owner, counts):
        tokens = _tokens(pin, owner)
        planned = dict(history=counts.get("memories", {}).get("history", 0),
                       preference=counts.get("learning_traits", {}).get("preference", 0))
        return dict(scope=tokens[0], persona=tokens[1], member=tokens[2], planned=planned,
                    counts={k: sum(v.values()) for k, v in counts.items()}, decisions=dict(counts))

    detail = [group(owner, counts) for owner, counts in sorted(groups.items())]
    counts = {name: len(rows) for name, rows in tables.items()}
    if any(sum(g["counts"].get(name, 0) for g in detail) != count for name, count in counts.items()):
        raise ValueError("group totals differ")
    planned = {route: sum(r == route for r, _ in staged) for route in ROUTES}
    if planned != dict(history=totals["memories"]["history"], preference=totals["learning_traits"]["preference"]):
        raise ValueError("route totals differ")
    return staged, dict(groups=detail, counts=counts, decisions=dict(totals), planned=planned,
                        conflicting_memory_ids=len(conflicts & memories.keys()), reconciled=True)


def _manifest(rows):
    return _digest([(r, i, sha256(body).hexdigest()) for (r, i), body in sorted(rows.items())])


class _Stage:
    """Two disposable destinations. No constructor accepts a database or path."""

    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.execute("PRAGMA temp_store=MEMORY")
        self.db.execute("CREATE TABLE batches(batch TEXT PRIMARY KEY, manifest TEXT NOT NULL)")
        for route in ROUTES:
            self.db.execute(f"CREATE TABLE {route}(batch TEXT, source INTEGER, body BLOB NOT NULL,"
                            "PRIMARY KEY(batch,source)) WITHOUT ROWID")

    def close(self):
        self.db.close()

    def snapshot(self):
        receipts = dict(self.db.execute("SELECT batch,manifest FROM batches"))
        records = {(batch, route, key): body for route in ROUTES for batch, key, body in
                   self.db.execute(f"SELECT batch,source,body FROM {route}")}
        return receipts, records

    def change(self, batch, rows, *, undo=False):
        if not rows or any(r not in ROUTES or not _id(i) for r, i in rows):
            raise ValueError("empty or invalid plan")
        digest = _manifest(rows)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            receipts, records = self.snapshot()
            expected = {(batch, r, i): body for (r, i), body in rows.items()}
            actual = {k: body for k, body in records.items() if k[0] == batch}
            present = batch in receipts
            if (present and receipts[batch] != digest) or actual != (expected if present else {}):
                raise ValueError("stage drift")
            if (present and not undo) or (not present and undo):
                return 0
            if undo:
                for (_, r, key), body in expected.items():
                    changed = self.db.execute(f"DELETE FROM {r} WHERE batch=? AND source=? AND body=?",
                                              (batch, key, body)).rowcount
                    if changed != 1:
                        raise ValueError("rollback mismatch")
                    del records[batch, r, key]
                self.db.execute("DELETE FROM batches WHERE batch=?", (batch,))
                del receipts[batch]
            else:
                self.db.execute("INSERT INTO batches VALUES(?,?)", (batch, digest))
                receipts[batch] = digest
                for (r, i), body in rows.items():
                    self.db.execute(f"INSERT INTO {r} VALUES(?,?,?)", (batch, i, body))
                records.update(expected)
            if self.snapshot() != (receipts, records):
                raise ValueError("unexpected staging changes")
        return len(rows)


def _accept(token, rows, groups, pin):
    with closing(_Stage()) as stage:
        before = stage.snapshot()
        inserted = stage.change(token, rows)
        after = stage.snapshot()
        committed = Counter()
        for (batch, route, key), body in after[1].items():
            record = json.loads(body)
            if batch != token or record["source_id"] != key:
                raise ValueError("staged identity mismatch")
            committed[_tokens(pin, record["owner"]), route] += 1
        for group in groups:
            owner = (group["scope"], group["persona"], group["member"])
            actual = {route: committed.pop((owner, route), 0) for route in ROUTES}
            if actual != group["planned"]:
                raise ValueError("group staging mismatch")
            group["staged"] = actual
        if committed:
            raise ValueError("unexpected staged owner")
        repeated = stage.change(token, rows)
        if inserted != len(rows) or repeated or after != stage.snapshot():
            raise ValueError("repeat changed staged data")
        removed = stage.change(token, rows, undo=True)
        repeated_undo = stage.change(token, rows, undo=True)
        if removed != inserted or repeated_undo or stage.snapshot() != before:
            raise ValueError("rollback mismatch")
        stage.change(token, rows)
        if stage.snapshot() != after:
            raise ValueError("replay mismatch")
        stage.change(token, rows, undo=True)
        if stage.snapshot() != before:
            raise ValueError("replay cleanup mismatch")
    for group in groups:
        group["removed"] = group["staged"].copy()
    return dict(inserted=inserted, repeat_inserted=repeated, removed=removed, repeat_removed=repeated_undo,
                rollback_verified=True, replay_verified=True, stage_retained=False)


def rehearse(sample: bytes, *, expected_sha256, as_of, anonymized=False, controls=None,
             controls_sha256=None, confirm_plan=None):
    """Preview by default. Confirmation is tied to the exact inputs, time and two destinations."""
    if anonymized is not True or not _id(as_of) or not _time(as_of):
        raise ValueError("anonymized copy and explicit cutoff required")
    ledger = _controls(controls, controls_sha256, expected_sha256, as_of)
    tables, omitted = _read(sample, expected_sha256)
    sources = _sources(tables, ledger, as_of)
    rows, report = _plan(tables, sources, expected_sha256, as_of)
    token = _digest(["learn17-v1", expected_sha256, controls_sha256, as_of, _manifest(rows), report])
    report.update(sample_sha256=expected_sha256, controls_sha256=controls_sha256, as_of=as_of,
                  plan_sha256=token, manifest_sha256=_manifest(rows), omitted_tables=omitted,
                  quarantined=True, seal_allowed=False, import_allowed=False, source_unchanged=True,
                  accepted=False, rollback_verified=False, replay_verified=False, stage_retained=False,
                  unresolved=["real_inventory", "authorization_and_withdrawals", "production_restore",
                              "external_dependencies", "no_sealing_or_import"])
    if confirm_plan is not None:
        if confirm_plan != token or not rows:
            raise ValueError("empty or unconfirmed plan")
        report.update(accepted=True, **_accept(token, rows, report["groups"], expected_sha256))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    parser.add_argument("--anonymized-sample", type=Path, required=True)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--as-of", type=int, required=True)
    parser.add_argument("--controls-sha256", help="read pinned JSON controls from stdin")
    parser.add_argument("--confirm-plan", help="preview plan_sha256 for migration and rollback rehearsal")
    args = parser.parse_args()
    try:
        path = args.anonymized_sample
        if path.stat().st_size > LIMIT or legacy._sample_digest(path) != args.expected_sha256:
            raise ValueError("unexpected sample")
        with path.open("rb") as stream:
            data = stream.read(LIMIT + 1)
        controls = sys.stdin.buffer.read(LIMIT + 1) if args.controls_sha256 is not None else None
        report = rehearse(data, expected_sha256=args.expected_sha256, as_of=args.as_of, anonymized=True,
                          controls=controls, controls_sha256=args.controls_sha256, confirm_plan=args.confirm_plan)
        if legacy._sample_digest(path) != args.expected_sha256:
            raise ValueError("sample changed")
    except (OSError, ValueError, TypeError, sqlite3.Error, RecursionError, OverflowError):
        parser.error("invalid, changed or unconfirmed offline sample or controls")
    print(legacy.encode(report).decode("utf-8"))


if __name__ == "__main__":
    main()
