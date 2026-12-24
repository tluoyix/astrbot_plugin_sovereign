"""Count-only source reconciliation for a retired, quiescent learning.db.

An optional independent, inactive historical witness can corroborate an event.
Never supply a running learning database. No writes, raw identifiers, prompts,
message contents, implied consent or automatic persona repair.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import stat

if __package__:
    from . import learn18_inventory as inventory
else:
    import learn18_inventory as inventory


_WITNESS = {
    "events": {"id", "scope", "persona", "body"},
    "profile_messages": {"scope", "persona", "source_id", "member", "body"},
    "profile_targets": {"scope", "source_id", "body"},
    "member_privacy_mutes": {"scope", "member", "muted"},
    "withdrawn_review_sources": {"scope", "member", "message_id"},
}


def _safe_path(path):
    if path.drive.startswith(chr(92)) or any(":" in part or part.rstrip(" .") != part
                                              for part in path.parts[1:]):
        raise ValueError("ambiguous path")
    inventory._plain(path)
    try:
        path.with_name(path.name + "-wal2").lstat()
    except FileNotFoundError:
        return
    raise ValueError("journal present")


def _witness_stamp(path):
    _safe_path(path)
    # The historical standalone plugin used the same basename as the current
    # embedded learner. Never open the current learner as a witness.
    if path.name.lower() != "learning.sqlite3":
        return inventory._stamp(path)
    if path.parent.name.lower() != "astrbot_plugin_dynamics_learning":
        raise ValueError("only the retired owner can use this basename")
    meta = inventory._plain(path).lstat()
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or not 0 < meta.st_size <= inventory.MAX_BYTES:
        raise ValueError("invalid witness")
    for suffix in inventory.SIDECARS:
        try:
            path.with_name(path.name + suffix).lstat()
        except FileNotFoundError:
            continue
        raise ValueError("active witness")
    return meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns


def _require_tables(db):
    types = {r[1]: r[2] for r in db.execute("PRAGMA witness.table_list") if r[0] == "witness"}
    for name, required in _WITNESS.items():
        if types.get(name) != "table":
            raise ValueError("missing witness table")
        columns = db.execute(f"PRAGMA witness.table_xinfo({name})").fetchall()
        if not required <= {row[1] for row in columns if row[6] == 0}:
            raise ValueError("incomplete witness")


def _count(db, statement):
    return db.execute(statement).fetchone()[0]


def _source_counts(db):
    # Fixed JSON paths only. No extraction of text or the persona summary.
    sql = """
        WITH old AS (
            SELECT id, umo, sender_id, persona_id, message_id, hidden,
                   CASE WHEN json_valid(metadata_json) THEN metadata_json ELSE '{}' END AS meta,
                   json_valid(metadata_json) AS valid,
                   count(*) OVER (PARTITION BY umo COLLATE BINARY, message_id COLLATE BINARY) AS copies
            FROM main.evidence
        )
        SELECT count(*),
          count(*) FILTER (WHERE NOT coalesce(valid,0)),
          count(*) FILTER (WHERE json_type(meta,'$.context.message_ids')='array'
              AND json_array_length(meta,'$.context.message_ids')=1
              AND json_type(meta,'$.context.message_ids[0]')='text'
              AND json_extract(meta,'$.context.message_ids[0]')=message_id COLLATE BINARY),
          count(*) FILTER (WHERE json_type(meta,'$.context.character_scope.persona_id')='text'
              AND trim(json_extract(meta,'$.context.character_scope.persona_id'))<>''),
          count(*) FILTER (WHERE copies>1),
          count(*) FILTER (WHERE hidden IS NOT 0 OR EXISTS (
            SELECT 1 FROM main.privacy_hides h WHERE h.umo=old.umo COLLATE BINARY AND (
              h.target_type='member' AND h.target_id=old.sender_id COLLATE BINARY OR
              h.target_type='message' AND h.target_id=old.message_id COLLATE BINARY OR
              h.target_type='evidence' AND h.target_id=cast(old.id AS TEXT) OR
              h.target_type='persona' AND (trim(coalesce(old.persona_id,''))=''
                                          OR h.target_id=old.persona_id COLLATE BINARY))))
        FROM old
    """
    row = db.execute(sql).fetchone()
    return dict(zip(("total", "invalid_metadata", "single_message_consistent", "embedded_persona_hints",
                     "duplicate_message_rows", "restriction_hits"), row))


def _valid_keys():
    # Only these fixed column names can enter SQL. Keep all IDs in SQLite.
    return " AND ".join(
        f"(typeof({key})='text' AND length({key}) BETWEEN 1 AND 256 "
        f"AND trim({key})={key} AND instr({key},char(0))=0 "
        f"AND lower({key}) NOT IN ('0','*','unknown','none','all','null'))"
        for key in ("fp", "pid", "instance", "platform", "sender_id", "message_id")
    )


def _match(db):
    # A member name, group number, current persona, or timestamp alone never
    # establishes a link. Compare exact platform-qualified scope, author and id.
    _require_tables(db)
    query = """
        WITH src AS (
            SELECT id,umo,sender_id,message_id,persona_id,hidden,role,
                   CASE WHEN json_valid(metadata_json) THEN metadata_json ELSE '{}' END meta,
                   count(*) OVER (PARTITION BY umo COLLATE BINARY,message_id COLLATE BINARY) AS copies
            FROM main.evidence
        ), links AS (
            SELECT scope,source_id mid,member,persona fp,
                   CASE WHEN json_valid(body) THEN body ELSE '{}' END doc,
                   'profile' kind FROM witness.profile_messages
            UNION ALL
            SELECT scope,source_id,json_extract(body,'$.member'),json_extract(body,'$.persona'),
                   body,'target' FROM witness.profile_targets WHERE json_valid(body)
            UNION ALL
            SELECT scope,json_extract(body,'$.message_id'),json_extract(body,'$.member'),persona,
                   body,'event' FROM witness.events WHERE json_valid(body)
        ), paired AS (
            SELECT s.id,s.umo,s.sender_id,s.message_id,s.persona_id,s.hidden,s.copies,s.meta,s.role,
                   l.member,l.kind,l.fp,l.doc,
                   json_extract(l.doc,'$.context.character_scope.persona_id') pid,
                   json_extract(l.doc,'$.context.character_scope.instance_id') instance,
                   json_extract(l.doc,'$.context.character_scope.platform') platform
            FROM src s LEFT JOIN links l ON s.umo COLLATE BINARY=l.scope
                   AND s.message_id COLLATE BINARY=l.mid
        ), candidates AS (
            SELECT id,umo,sender_id,message_id,copies,hidden,
                   count(kind) hits,
                   count(*) FILTER (WHERE kind IS NOT NULL AND member COLLATE BINARY=sender_id) exact_hits,
                   count(*) FILTER (WHERE kind IS NOT NULL AND member COLLATE BINARY IS NOT sender_id) conflicts,
                   count(DISTINCT json_array(fp,pid,instance)) FILTER (WHERE kind IS NOT NULL) identities,
                   count(*) FILTER (WHERE kind IS NOT NULL AND member COLLATE BINARY=sender_id
                       AND __VALID_KEYS__ AND role='user' AND json_type(meta)='object'
                       AND (json_type(meta,'$.context.message_ids') IS NULL OR (
                           json_type(meta,'$.context.message_ids')='array'
                           AND json_array_length(meta,'$.context.message_ids')=1
                           AND json_extract(meta,'$.context.message_ids[0]')=message_id COLLATE BINARY))
                       AND (json_type(meta,'$.context.character_scope') IS NULL OR (
                           json_extract(meta,'$.context.character_scope.persona_id')=pid COLLATE BINARY
                           AND json_extract(meta,'$.context.character_scope.platform')=platform COLLATE BINARY
                           AND json_extract(meta,'$.context.character_scope.instance_id')=instance COLLATE BINARY
                           AND json_extract(meta,'$.context.character_scope.umo')=umo COLLATE BINARY))
                       AND NOT EXISTS (SELECT 1 FROM json_tree(meta) mt WHERE mt.key IS NOT NULL
                                       GROUP BY mt.parent,mt.key HAVING count(*)>1)
                       AND instr(umo,platform||':GroupMessage:')=1 AND instr(umo,':FriendMessage:')=0
                       AND instr(umo,':PrivateMessage:')=0 AND instr(platform,':GroupMessage:')=0
                       AND length(umo)>length(platform)+14 AND instr(substr(umo,length(platform)+15),':')=0
                       AND instr(umo,' ')=0 AND instr(umo,'::')=0
                       AND substr(umo,1,1)<>':' AND instr(umo,char(10))=0
                       AND instr(umo,char(13))=0 AND instr(umo,char(9))=0
                       AND json_extract(doc,'$.scope')=umo COLLATE BINARY
                       AND json_extract(doc,'$.context.character_scope.umo')=umo COLLATE BINARY
                       AND json_extract(doc,'$.member')=sender_id COLLATE BINARY
                       AND json_extract(doc,'$.persona')=fp COLLATE BINARY
                       AND (coalesce(persona_id,'')='' OR persona_id=pid COLLATE BINARY)
                       AND (kind='target' OR json_extract(doc,'$.message_id')=message_id COLLATE BINARY)
                       AND (kind<>'profile' OR json_type(doc,'$.context.source_verified')='true')
                       AND NOT EXISTS (
                          SELECT 1 FROM json_tree(doc) jt WHERE jt.key IS NOT NULL
                          GROUP BY jt.parent,jt.key HAVING count(*)>1)
                   ) corroborated
            FROM paired GROUP BY id
        ), checked AS (
            SELECT *, EXISTS(SELECT 1 FROM witness.member_privacy_mutes m
                       WHERE m.scope=umo COLLATE BINARY AND m.member=sender_id COLLATE BINARY
                       AND m.muted IS NOT 0) muted,
                      EXISTS(SELECT 1 FROM witness.withdrawn_review_sources w
                       WHERE w.scope=umo COLLATE BINARY AND w.member=sender_id COLLATE BINARY
                       AND w.message_id=c.message_id COLLATE BINARY) withdrawn
            FROM candidates c
        )
        SELECT count(*), count(*) FILTER (WHERE hits=0),
               count(*) FILTER (WHERE exact_hits>0), count(*) FILTER (WHERE conflicts>0),
               count(*) FILTER (WHERE muted), count(*) FILTER (WHERE withdrawn),
               count(*) FILTER (WHERE identities>1),
               count(*) FILTER (WHERE corroborated=hits AND hits>0 AND identities=1 AND copies=1
                                AND hidden=0 AND NOT muted AND NOT withdrawn)
        FROM checked
    """
    row = db.execute(query.replace("__VALID_KEYS__", _valid_keys())).fetchone()
    out = dict(zip(("checked", "no_message_match", "exact_identity_keys", "conflicting_author",
                    "muted", "withdrawn", "multiple_personas", "review_hints"), row))
    out["unreadable_documents"] = sum(
        _count(db, f"SELECT count(*) FROM witness.{table} WHERE coalesce(json_valid(body),0)=0")
        for table in ("events", "profile_messages", "profile_targets")
    )
    return out


def reconcile(candidate, witness=None):
    source = Path(candidate).absolute()
    _safe_path(source)
    before = inventory._stamp(source)
    ref = Path(witness).absolute() if witness is not None else None
    if ref is not None:
        ref_before = _witness_stamp(ref)
        if ref.samefile(source):
            raise ValueError("independent witness required")
    with closing(sqlite3.connect(source.as_uri()+"?mode=ro&immutable=1", uri=True, timeout=0)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        if ref is not None:
            db.execute("ATTACH DATABASE ? AS witness", (ref.as_uri()+"?mode=ro&immutable=1",))
        snapshot = inventory._summary(db)
        records = _source_counts(db)
        matched = _match(db) if ref is not None else None
        if records["total"] != snapshot["evidence_rows"] or (
                matched is not None and matched["checked"] != records["total"]):
            raise ValueError("count mismatch")
    _safe_path(source)
    if inventory._stamp(source) != before or (ref is not None and _witness_stamp(ref) != ref_before):
        raise ValueError("input changed")
    if matched and (records["restriction_hits"] or matched["unreadable_documents"]
                    or records["invalid_metadata"]):
        matched["review_hints"] = 0
    return dict(source=records, blank_identifiers=snapshot["blank_identifiers"], witness=matched,
                held_for_review=records["total"], metadata_unchanged=True, identity_repaired=False,
                consent_verified=False, import_allowed=False, seal_allowed=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--candidate", required=True, type=Path)
    parser.add_argument("--historical-witness", type=Path)
    args = parser.parse_args()
    try:
        report = reconcile(args.candidate, args.historical_witness)
    except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
        parser.error("reconciliation unavailable for these inputs")
    print(json.dumps(report, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
