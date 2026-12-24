"""Closed synthetic extracts only, with no access to operational stores."""
from contextlib import closing
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import runpy
import sys
from types import SimpleNamespace
import sqlite3

import pytest

from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.contract import digest, encode
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.history_preview import preview_expression_history
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.profiles import native_message
from astrbot_plugin_sovereign.scripts import learn15_history as drill
from .test_expression_sources import SCOPE, group, message  # noqa: F401
from .test_learning13_sources import linked

ROLE = "role-anonymous"
WHO = dict(scope=SCOPE, persona=ROLE, member="10101")


def test_raw_and_target_are_group_scoped_review_until_paired(group):
    store = group[2].store
    raw = native_message(linked("80670")[0])
    store.profiles.observe(raw)
    target = dict(scope=SCOPE, persona=ROLE, member="11", kind="observed", context={},
                  message_id="80671", received_at=5, baseline={}, host_version="x", baseline_threshold=0)
    store.profiles.bind(target)

    def check(member="11", scope=SCOPE, persona=ROLE):
        before = store.db.total_changes
        store.db.execute("PRAGMA query_only=ON")
        try:
            report = preview_expression_history(store, scope=scope, persona=persona, member=member)
            assert all(x not in str(report) for x in ("80670", SCOPE, ROLE, raw["text"]))
            assert not report["deletion_allowed"] and before == store.db.total_changes
            return report["counts"]
        finally:
            store.db.execute("PRAGMA query_only=OFF")

    assert check()["profile_targets"]["review"] == 1
    for uid in ("11", "16", "17"):
        assert check(uid)["profile_raw"] == dict(review=1, direct=0, associated=0)
    assert not any(sum(c.values()) for c in check(scope="other:GroupMessage:42").values())
    assert not any(sum(c.values()) for c in check("77").values())
    store.profiles.bind(dict(target, message_id="80670"))
    assert check()["profile_raw"]["direct"] == check()["profile_targets"]["direct"] == 1
    assert check("17")["profile_raw"]["associated"] == 1
    assert not any(sum(c.values()) for c in check(persona="another").values())
    with store.db:
        store.db.execute("UPDATE profile_targets SET body=json_set(body,'$.member','55') WHERE source_id='80670'")
    assert check()["profile_raw"]["review"] == 1
    with store.db:
        store.db.execute("UPDATE profile_raw SET body='{'")
    assert check()["profile_raw"]["review"] == 1


def sample(extra="", *, marker=drill.SAMPLE_ID):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(f"PRAGMA application_id={marker}")
        for table, columns in drill.SCHEMA.items():
            db.execute(f"CREATE TABLE {table}({columns})")
        for mid in ("paired", "solo", "mixed", "shared", "used", "pending", "unbound", "wrong", "elsewhere"):
            scope = "q:GroupMessage:42" if mid == "elsewhere" else SCOPE
            member = WHO["member"]
            ctx = dict(source_verified=True, mentions=["20202"] if mid == "mixed" else [],
                       expression_only=mid != "paired")
            row = dict(scope=scope, member=member, persona=ROLE, id="source:" + digest([scope, ROLE, mid]),
                       kind="observed", message_id=mid, context=ctx, text="example-only")
            if mid in ("paired", "unbound"):
                raw = dict(scope=scope, member=member, source_id=mid, self_id="robot", mentions=[],
                           text=row["text"], eligible=True)
                db.execute("INSERT INTO profile_raw VALUES(?,?,1,?)", (scope, mid, encode(raw)))
                if mid == "unbound":
                    continue
                db.execute("INSERT INTO profile_targets VALUES(?,?,1,?)", (scope, mid, encode(WHO)))
            if mid == "wrong":
                row["member"] = "20202"
            db.execute("INSERT INTO profile_messages VALUES(?,?,?,?,1,?)", (scope, ROLE, mid, member, encode(row)))
            if mid == "shared":
                db.execute("INSERT INTO profile_messages VALUES(?,?,?,?,1,?)",
                           (scope, "another", mid, member, encode(dict(row, persona="another"))))
        db.execute("INSERT INTO proposal_evidence_sources VALUES('p','used','some_event')")
        db.execute("INSERT INTO proposals VALUES('p',?,?,'pending',1,1,?)", (
            SCOPE, ROLE, encode(dict(id="p", scope=SCOPE, persona=ROLE, evidence=[
                dict(WHO, message_id="pending"), dict(WHO, persona="other", message_id="other-evidence")]))))
        db.execute("INSERT INTO member_privacy_mutes VALUES(?,?,1,1,'test')", (SCOPE, WHO["member"]))
        db.execute("INSERT INTO withdrawn_review_sources VALUES(?,?,'paired')", (SCOPE, WHO["member"]))
        db.executescript(extra)
        return db.serialize()


def run(data, **changes):
    args = dict(WHO, expected_sha256=sha256(data).hexdigest(), anonymized=True)
    return drill.rehearse_history(data, **{**args, **changes})


def test_in_memory_exercise_reconciles_every_survivor_and_rolls_back():
    data = sample()
    first = run(data)
    assert first["eligible"] == dict(profile_messages=2, profile_raw=1, profile_targets=1)
    assert first["held_sources"] == dict(shared_source=1, referenced=2, unverified_or_mixed=2)
    assert not first["applied_in_memory"] and not first["deletion_allowed"]
    token = first["plan_sha256"]
    result = run(data, confirm_plan=token)
    print("LEARN15_HISTORY", json.dumps(result, sort_keys=True))
    assert result["applied_in_memory"] and result["rollback_verified"]
    assert result["after"]["counts"]["profile_raw"] == dict(direct=0, associated=0, review=1)
    assert result["after"]["counts"]["proposals"]["review"] == 1
    assert all(t not in json.dumps(result) for t in ("example-only", ROLE, SCOPE, "paired", "GroupMessage"))
    assert result == run(data, confirm_plan=token) and first == run(data)
    for changes in (dict(persona="other"), dict(member="20202"), dict(scope="q:GroupMessage:42")):
        with pytest.raises(ValueError):
            run(data, confirm_plan=token, **changes)
    with pytest.raises(ValueError):
        run(sample("UPDATE member_privacy_mutes SET muted=0"), confirm_plan=token)


@pytest.mark.parametrize("changes", [
    {"anonymized": False}, {"anonymized": 1}, {"confirm_plan": "yes"}, {"expected_sha256": "invalid"},
    {"persona": "__none__"}, {"member": "all"}, {"scope": "42"},
])
def test_reject_unpinned_or_ambiguous(changes):
    with pytest.raises(ValueError):
        run(sample(), **changes)


def test_reject_store_path_live_header_and_side_effects():
    data = sample()
    for bad in ("online.sqlite", sample(marker=0), data[:18] + b"\x02\x02" + data[20:],
                sample("CREATE TRIGGER cascade AFTER DELETE ON profile_messages BEGIN DELETE FROM profile_raw; END"),
                sample("CREATE VIEW alias AS SELECT * FROM profile_messages")):
        with pytest.raises(ValueError):
            drill.rehearse_history(bad, expected_sha256=sha256(data if isinstance(bad, str) else bad).hexdigest(),
                                    anonymized=True, **WHO)


def test_injected_failure_rolls_back_before_close(monkeypatch):
    data = sample()
    token = run(data)["plan_sha256"]
    snapshots = []
    original = drill._snapshot

    def fail(db):
        snapshots.append(original(db))
        if len(snapshots) == 2:
            raise ValueError("injected")
        db.set_trace_callback(trace.append)
        return snapshots[-1]

    trace = []
    monkeypatch.setattr(drill, "_snapshot", fail)
    with pytest.raises(ValueError, match="injected"):
        run(data, confirm_plan=token)
    assert len(snapshots[0]["profile_messages"]) == len(snapshots[1]["profile_messages"]) + 2
    assert "ROLLBACK" in trace



@pytest.mark.parametrize("extra", [
    """UPDATE profile_raw SET body=json_set(body,'$.mentions',json('["777"]')) WHERE source_id='paired'""",
    """UPDATE profile_targets SET body=json_set(body,'$.context.message_ids',json('["other"]'))""",
    """UPDATE proposals SET body=json_set(body,'$.value.source_ids',json('["paired"]'))""",
    """INSERT INTO events VALUES('ev','p:GroupMessage:42','role-anonymous',1,
        '{"scope":"p:GroupMessage:42","context":{"message_ids":["paired"]}}')""",
    """UPDATE profile_messages SET body=json_set(body,'$.context.reply_to','paired') WHERE source_id='mixed'""",
    """UPDATE profile_messages SET body=json_set(body,'$.context.source_verified',1) WHERE source_id='paired'""",
    """UPDATE profile_targets SET body=json_set(body,'$.member','20202')""",
    """DELETE FROM profile_targets""",
])
def test_linked_or_ambiguous_pair_never_partially_cleared(extra):
    data = sample(extra)
    plan = run(data)
    assert plan["eligible"] == dict(profile_messages=1, profile_raw=0, profile_targets=0)
    assert run(data, confirm_plan=plan["plan_sha256"])["rollback_verified"]


def test_empty_and_duplicate_keys_fail_closed():
    data = sample()
    empty = run(data, member="other")
    with pytest.raises(ValueError, match="empty"):
        run(data, member="other", confirm_plan=empty["plan_sha256"])
    with pytest.raises(ValueError, match="duplicate"):
        run(sample("""UPDATE profile_raw SET body='{"member":"A","member":"B"}'"""))



def test_standalone_offline_stdin_without_host_bootstrap(monkeypatch, capsys):
    data = sample()
    args = ["learn15_history", "--anonymized-stdin", "--scope", SCOPE, "--persona", ROLE,
            "--member", WHO["member"], "--expected-sha256", sha256(data).hexdigest()]
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=BytesIO(data)))
    runpy.run_path(str(Path(drill.__file__)), run_name="__main__")
    output = json.loads(capsys.readouterr().out)
    assert output == run(data) and not output["applied_in_memory"]
