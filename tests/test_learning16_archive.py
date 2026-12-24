"""SQLite backup and denial precedence on in-memory synthetic rows only."""
from contextlib import closing
from hashlib import sha256
import json
import sqlite3

import pytest

from astrbot_plugin_sovereign.scripts import learn16_archive as audit


def test_full_backup_restore_replay(monkeypatch):
    original = sqlite3.connect

    def memory_only(name, *args, **kwargs):
        assert name == ":memory:"
        return original(name, *args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", memory_only)
    report = audit.rehearse()
    assert report["synthetic_only"] and report["source_unchanged"]
    assert report["restores_verified"] == 2 and report["rollback_verified"]
    assert report["quarantined"] and not report["seal_allowed"] and not report["import_allowed"]
    assert "sealing_not_authorized" in report["unresolved"]
    counts = report["table_counts"]
    assert set(audit.legacy.COLUMNS).issubset(counts)
    assert counts["memory_settings"] == counts["review_log"] == 1
    assert counts["learning_trait_revisions"] == 2
    assert counts["evidence"] == sum(report["totals"].values()) == 10
    assert report["evidence_decisions"] == {
        "1": "withdrawn", "2": "sample_grant_only", "3": "hidden", "4": "muted", "5": "no_grant",
        "6": "hidden", "7": "revoked", "8": "ambiguous_consent", "9": "identity_mismatch",
        "10": "incomplete_identity",
    }
    if report["fts5_verified"]:
        assert counts["memory_fts"] == 10
    else:
        assert "fts5_unavailable" in report["unresolved"]
    assert all(value not in str(report) for value in ("GroupMessage", "token2", "fixture", "synthetic token"))
    print("LEARN16_ARCHIVE", json.dumps(report, sort_keys=True))


@pytest.mark.parametrize("change", [
    "DROP INDEX source_identity", "DROP TRIGGER review_history", "PRAGMA user_version=17",
    "UPDATE memories SET embedding=X'00FF11' WHERE id=2", "DELETE FROM memory_settings",
    "DELETE FROM withdrawn_review_sources", "UPDATE member_privacy_mutes SET muted=0",
    "UPDATE learning_trait_revisions SET value_json='[]'", "DELETE FROM sample_consent",
    "UPDATE privacy_meta SET revision=5", "UPDATE review_log SET state='other'",
])
def test_changed_content_rejected_even_when_input_digest_is_recomputed(change):
    with closing(sqlite3.connect(":memory:")) as sample:
        audit._build(sample)
        expected = audit._inspect(sample)
        with sample:
            sample.execute(change)
        altered = sample.serialize()
    with pytest.raises(ValueError, match="restore mismatch"):
        audit._restore(altered, sha256(altered).hexdigest(), expected)


def test_wrong_digest_refuses_before_restore():
    with pytest.raises(ValueError, match="digest"):
        audit._restore(b"not a backup", "wrong", {})


@pytest.mark.parametrize("change,reason", [
    ("UPDATE sample_consent SET umo='p:GroupMessage:42' WHERE evidence_id=2", "identity_mismatch"),
    ("UPDATE sample_consent SET sender_id='99' WHERE evidence_id=2", "identity_mismatch"),
    ("UPDATE sample_consent SET message_id='other' WHERE evidence_id=2", "identity_mismatch"),
    ("UPDATE sample_consent SET revision=2 WHERE evidence_id=2", "ambiguous_consent"),
    ("UPDATE sample_consent SET decision='unknown' WHERE evidence_id=2", "ambiguous_consent"),
    ("UPDATE sample_consent SET decision='revoke' WHERE evidence_id=2", "revoked"),
    ("INSERT INTO privacy_hides VALUES('q:GroupMessage:42','message','901')", "hidden"),
    ("INSERT INTO member_privacy_mutes VALUES('q:GroupMessage:42','11',1)", "muted"),
    ("INSERT INTO withdrawn_review_sources VALUES('q:GroupMessage:42','11','901')", "withdrawn"),
])
def test_exact_consent_and_late_veto(change, reason):
    with closing(sqlite3.connect(":memory:")) as db:
        audit._build(db)
        with db:
            db.execute(change)
        decisions = audit._decisions(db)
        assert decisions["2"] == reason and decisions["1"] == "withdrawn"
