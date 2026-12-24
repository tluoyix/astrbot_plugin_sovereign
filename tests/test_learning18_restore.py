"""Only synthetic, closed images. Reuse the exact portable phase-three DDL."""
from contextlib import closing
from io import BytesIO
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pytest

from astrbot_plugin_sovereign.scripts import learn18_restore as restore
from . import test_learning17_archive as phase3


def _args(sample, doc=None):
    controls = json.dumps(doc).encode() if doc is not None else None
    return dict(expected_sha256=phase3._sha(sample), as_of=phase3.NOW, anonymized=True,
                controls=controls, controls_sha256=phase3._sha(controls) if controls else None)


def _copy(image, sql=""):
    with closing(sqlite3.connect(":memory:")) as db:
        db.deserialize(image)
        db.executescript(sql)
        with closing(sqlite3.connect(":memory:")) as dest:
            db.backup(dest)
            return dest.serialize()


def _external(data):
    return dict(backup=data, backup_sha256=phase3._sha(data))


def _public(report):
    raw = json.dumps(report)
    assert all(secret not in raw for secret in (
        "private", "reviewer", phase3.MEMBER, phase3.SCOPE, phase3.ROLE, "sha256",
        "groups\"", "CREATE ", "sample-platform", "other-persona", "message_id"))
    assert not report["seal_allowed"] and not report["import_allowed"] and not report["stage_retained"]
    assert report["quarantined"] and report["source_unchanged"]


def test_actual_backup_restore_and_bound_migration(monkeypatch):
    image, doc = phase3._sample()
    backup = _copy(image)
    assert image != backup
    params = _args(image, doc)
    old = phase3._run(image, doc)
    connect = sqlite3.connect
    calls = []

    class Observed(sqlite3.Connection):
        def backup(self, dest, **kwargs):
            calls.append(("backup", self, dest))
            return super().backup(dest, **kwargs)

        def deserialize(self, data, **kwargs):
            calls.append(("deserialize", self, data == backup))
            return super().deserialize(data, **kwargs)

    def memory_only(path, **kwargs):
        assert path == ":memory:"
        return connect(path, factory=Observed, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", memory_only)
    preview = restore.rehearse(image, **params)
    assert not preview["accepted"] and preview["plan_sha256"] == old["plan_sha256"]
    assert preview["restores_verified"] == 2
    assert len([x for x in calls if x[0] == "backup"]) == 1
    assert len({db for kind, db, match in calls if kind == "deserialize" and match}) >= 2
    params.update(_external(backup), confirm_plan=old["plan_sha256"])
    report = restore.rehearse(image, **params)
    assert report == restore.rehearse(image, **params)
    assert report["accepted"] and report["rollback_verified"] and report["replay_verified"]
    assert report["inserted"] == report["removed"] == 5
    assert report["repeat_inserted"] == report["repeat_removed"] == 0
    assert report["planned"] == {"history": 4, "preference": 1}
    assert report["objects"] == {"table": 27, "index": 22}
    assert report["rows_reviewed"] == 56 and report["groups_verified"] == 7
    assert report["fts_tables_verified"] == 2 and report["restores_verified"] == 3
    assert report["external_backup_verified"]
    assert report["decisions"] == old["decisions"]
    _public(restore.public_report(report))


EXTRA = """
PRAGMA application_id=123456;
CREATE TABLE private_extra(k PRIMARY KEY, v) WITHOUT ROWID;
INSERT INTO private_extra VALUES('x',1),('y',NULL),('z',X'00FF');
CREATE VIEW private_view AS SELECT v FROM private_extra;
CREATE TRIGGER private_trigger AFTER DELETE ON private_extra BEGIN DELETE FROM evidence; END;
CREATE TABLE member_privacy_mutes(scope,member,muted);
INSERT INTO member_privacy_mutes SELECT umo,sender_id,1 FROM evidence WHERE id=4;
CREATE TABLE withdrawn_review_sources(scope,member,message_id);
INSERT INTO withdrawn_review_sources SELECT umo,sender_id,message_id FROM evidence WHERE id=1;
"""


def test_extended_layout_with_optional_restrictions():
    image, doc = phase3._sample(EXTRA)
    params = _args(image, doc)
    preview = restore.rehearse(image, **params)
    report = restore.rehearse(image, **params, **_external(_copy(image)), confirm_plan=preview["plan_sha256"])
    assert report["planned"] == {"history": 2, "preference": 0}
    assert report["decisions"]["evidence"]["withdrawn"] == 2
    assert report["decisions"]["evidence"]["muted"] == 2
    assert report["objects"]["view"] == report["objects"]["trigger"] == 1
    _public(restore.public_report(report))


@pytest.mark.parametrize("sql", [
    "PRAGMA user_version=4", "PRAGMA application_id=9876",
    "DROP INDEX idx_traits_umo_status",
    "DROP INDEX idx_social_members_umo_msgs; CREATE INDEX idx_social_members_umo_msgs ON social_members(umo)",
    "DROP VIEW private_view", "DROP TRIGGER private_trigger",
    "UPDATE private_extra SET v=1.0 WHERE k='x'",
    "UPDATE private_extra SET v='' WHERE k='y'",
    "UPDATE private_extra SET v=X'00EE' WHERE k='z'",
    "UPDATE memory_settings SET value_json='[]'",
    "UPDATE sqlite_sequence SET seq=seq+1",
    "UPDATE evidence SET sender_name='changed' WHERE id=1",
    "UPDATE memories SET embedding=X'0123FE' WHERE id=1",
    "UPDATE evidence_fts SET content='different' WHERE rowid=1",
    "UPDATE privacy_meta SET revision=revision+1",
    "UPDATE privacy_hides SET note='changed'",
    "UPDATE member_privacy_mutes SET muted=0",
    "DELETE FROM withdrawn_review_sources",
    "UPDATE review_queue SET status='rejected' WHERE id=1",
    "UPDATE learning_trait_revisions SET revision=4 WHERE id=1",
    "UPDATE learning_trait_revisions SET trait_id=999 WHERE id=1",
    "UPDATE privacy_hides SET rowid=100",
])
def test_even_repinned_difference_rejected_before_staging(sql, monkeypatch):
    image, doc = phase3._sample(EXTRA)
    token = phase3._run(image, doc)["plan_sha256"]
    monkeypatch.setattr(restore.archive, "_Stage", lambda: pytest.fail("premature stage"))
    with pytest.raises(ValueError):
        restore.rehearse(image, **_args(image, doc), **_external(_copy(image, sql)), confirm_plan=token)


@pytest.mark.parametrize("sql", [
    "DROP TABLE chronicle_events", "DROP TABLE evidence_fts", "DROP INDEX idx_review_queue_domain",
    "DROP INDEX idx_review_queue_domain; CREATE INDEX idx_review_queue_domain "
    "ON review_queue(domain,status) WHERE status='approved'",
    "DELETE FROM learning_traits WHERE id=1", "UPDATE privacy_hides SET target_type='unknown'",
])
def test_invalid_source(sql):
    image, doc = phase3._sample(sql)
    with pytest.raises(ValueError):
        restore.rehearse(image, **_args(image, doc))


def test_no_rebinding_or_empty_confirmation(monkeypatch):
    image, doc = phase3._sample()
    params = _args(image, doc)
    old = phase3._run(image, doc)
    monkeypatch.setattr(restore.archive, "_Stage", lambda: pytest.fail("premature stage"))
    no_grant = restore.rehearse(image, **_args(image))
    assert not any(no_grant["planned"].values())
    with pytest.raises(ValueError):
        restore.rehearse(image, **_args(image), confirm_plan=no_grant["plan_sha256"])
    backup = _copy(image)
    for edit in (
        dict(anonymized=False), dict(as_of=True), dict(as_of=phase3.NOW+1), dict(expected_sha256="bad"),
        dict(controls_sha256="bad"), dict(backup=backup), dict(backup=backup, backup_sha256="bad"),
        _args(image, dict(doc, sample_sha256=phase3._sha(backup))), _args(image, dict(doc, complete=False)),
        _args(image, dict(doc, muted=[[phase3.SCOPE, phase3.MEMBER]])),
    ):
        with pytest.raises(ValueError):
            restore.rehearse(image, **(params | edit), confirm_plan=old["plan_sha256"])
    with pytest.raises(ValueError):
        restore.rehearse(backup, **(params | dict(expected_sha256=phase3._sha(backup))))


@pytest.mark.parametrize("page_size", [1024, 4096, 8192, 65536])
def test_empty_real_schema(page_size):
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(f"PRAGMA page_size={page_size}")
        db.executescript(phase3.DDL)
        image = db.serialize()
    result = restore.rehearse(image, **_args(image))
    assert result["rows_reviewed"] == result["groups_verified"] == 0
    assert not result["accepted"]


def test_second_restore_drift_and_read_only(monkeypatch):
    image, doc = phase3._sample()
    inspect = restore._inspect
    seen = []

    def drift(db):
        with pytest.raises(sqlite3.OperationalError):
            db.execute("DELETE FROM privacy_hides")
        result = inspect(db)
        seen.append(db)
        if len(seen) == 3:
            result["tables"].pop("social_members")
        return result

    monkeypatch.setattr(restore, "_inspect", drift)
    with pytest.raises(ValueError, match="restore mismatch"):
        restore.rehearse(image, **_args(image, doc))
    assert len(set(seen)) == 3


def test_migration_failure_is_atomic(monkeypatch):
    image, doc = phase3._sample()
    token = phase3._run(image, doc)["plan_sha256"]
    stage = restore.archive._Stage()
    baseline = stage.snapshot()
    stage.db.execute("""CREATE TRIGGER fail BEFORE INSERT ON preference
                        BEGIN SELECT RAISE(ABORT,'injected'); END""")
    monkeypatch.setattr(restore.archive, "_Stage", lambda: stage)
    with closing(stage.db):
        monkeypatch.setattr(stage, "close", lambda: None)
        with pytest.raises(sqlite3.IntegrityError):
            restore.rehearse(image, **_args(image, doc), confirm_plan=token)
        assert stage.snapshot() == baseline


def test_cli_closed_files_unchanged_and_public(tmp_path, monkeypatch, capsys):
    sample, doc = phase3._sample()
    raw = json.dumps(doc).encode()
    source = tmp_path / "private-source.db"
    other = tmp_path / "private-copy.db"
    source.write_bytes(sample)
    other.write_bytes(_copy(sample))
    initial = [(p.read_bytes(), p.stat().st_mtime_ns) for p in (source, other)]
    args = ["--anonymized-sample", str(source), "--expected-sha256", phase3._sha(sample),
            "--as-of", str(phase3.NOW), "--controls-sha256", phase3._sha(raw),
            "--anonymized-backup", str(other), "--backup-sha256", phase3._sha(other.read_bytes())]

    def call(*extra):
        monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=BytesIO(raw)))
        restore.main([*args, *extra])
        return json.loads(capsys.readouterr().out)

    token = call()["plan_sha256"]
    result = call("--confirm-plan", token, "--public")
    _public(result)
    assert result["accepted"] and result["external_backup_verified"]
    assert [(p.read_bytes(), p.stat().st_mtime_ns) for p in (source, other)] == initial
    assert set(tmp_path.iterdir()) == {source, other}

    def refused(*extra):
        with pytest.raises(SystemExit) as exc:
            call(*extra)
        captured = capsys.readouterr()
        assert exc.value.code == 2 and not captured.out and "private" not in captured.err

    refused("--confirm-plan", "private-bad")
    refused("--private-unknown")
    for path in (source, other):
        for suffix in ("-wal", "-journal", "-shm"):
            side = Path(str(path) + suffix)
            side.touch()
            refused()
            side.unlink()
    real = restore.rehearse

    def changed(*a, **kw):
        report = real(*a, **kw)
        source.write_bytes(other.read_bytes())
        return report

    monkeypatch.setattr(restore, "rehearse", changed)
    refused()


def test_cross_process_receipt_must_match(monkeypatch):
    image, doc = phase3._sample()
    monkeypatch.setattr(restore.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=b"wrong"))
    with pytest.raises(ValueError, match="independent"):
        restore.rehearse(image, **_args(image, doc), cross_process=True)


def test_fts_content_disagrees_with_postings():
    image, doc = phase3._sample("UPDATE evidence_fts_content SET c0='different' WHERE id=1")
    # Newer SQLite may already reject this during PRAGMA integrity_check.
    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        restore.rehearse(image, **_args(image, doc))
    with closing(sqlite3.connect(":memory:")) as db:
        restore._load(db, image)
        with pytest.raises(sqlite3.DatabaseError):
            restore._backup(db)
        assert db.serialize() == image


def test_backup_cookie_and_truncated_image_rejected():
    image, doc = phase3._sample()
    good = _copy(image)
    for bad in (good[:40] + (99).to_bytes(4, "big") + good[44:], good[:90], good[:-4096]):
        with pytest.raises((ValueError, sqlite3.DatabaseError)):
            restore.rehearse(image, **_args(image, doc), **_external(bad))


def test_projection_drift_even_when_totals_are_equal(monkeypatch):
    image, doc = phase3._sample()
    plan = restore.archive._plan
    calls = 0

    def changed(*args):
        nonlocal calls
        calls += 1
        rows, report = plan(*args)
        if calls == 2:
            rows["history", 1] = b"changed"
        return rows, report

    monkeypatch.setattr(restore.archive, "_plan", changed)
    with pytest.raises(ValueError, match="projection mismatch"):
        restore.rehearse(image, **_args(image, doc))


def verify_cli_processes():
    """Standalone companion check. learncheck's offline hook forbids Popen."""
    sample, doc = phase3._sample()
    raw = json.dumps(doc).encode()
    backup = _copy(sample)
    script = Path(restore.__file__).resolve()
    with TemporaryDirectory(dir=script.parents[2] / "tmp", prefix="rest18-cli-") as directory:
        source = Path(directory) / "private-source.db"
        other = Path(directory) / "private-backup.db"
        source.write_bytes(sample)
        other.write_bytes(backup)
        before = [p.stat().st_mtime_ns for p in (source, other)]
        args = ["--anonymized-sample", str(source), "--expected-sha256", phase3._sha(sample),
                "--as-of", str(phase3.NOW), "--controls-sha256", phase3._sha(raw)]

        def invoke(program, *extra, reject=False):
            result = subprocess.run([sys.executable, "-B", "-E", "-s", "-S", str(program), *args, *extra],
                                    input=raw, capture_output=True, timeout=120)
            if reject:
                assert result.returncode == 2 and not result.stdout
                assert b"private" not in result.stderr
                return
            assert result.returncode == 0 and not result.stderr
            return json.loads(result.stdout)

        old = invoke(script.with_name("learn17_archive.py"))
        common = ["--cross-process", "--anonymized-backup", str(other), "--backup-sha256", phase3._sha(backup)]
        preview = invoke(script, *common)
        assert old["plan_sha256"] == preview["plan_sha256"] and not preview["accepted"]
        confirm = ["--confirm-plan", old["plan_sha256"], "--public"]
        accepted = invoke(script, *common, *confirm)
        _public(accepted)
        assert accepted["cross_process_verified"] and accepted["external_backup_verified"]
        assert accepted["rollback_verified"] and accepted["replay_verified"]
        assert accepted == invoke(script, *common, *confirm)
        invoke(script, *common, "--confirm-plan", "stale", reject=True)
        assert [p.stat().st_mtime_ns for p in (source, other)] == before
        assert source.read_bytes() == sample and other.read_bytes() == backup
        assert set(Path(directory).iterdir()) == {source, other}
        changed = _copy(sample, "UPDATE privacy_meta SET revision=88")
        other.write_bytes(changed)
        invoke(script, *common[:-1], phase3._sha(changed), *confirm, reject=True)
        print(json.dumps(accepted, sort_keys=True))
