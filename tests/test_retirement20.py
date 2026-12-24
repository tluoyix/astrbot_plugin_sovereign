"""Synthetic private directory and deterministic source/ZIP release contracts."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
from unittest.mock import Mock
import zipfile

import pytest

from astrbot_plugin_sovereign.scripts import (
    check_release, check_series_ci, learn20_retirement as hold, retirement_guard as guard,
    series_release_tool,
)
from .test_learning17_archive import DDL
from .test_learning19_backup import SDK_SQL


def runtime(tmp_path):
    tree = tmp_path / "plugins" / hold.CORE
    core = tree / "core" / "sovereign"
    (core / "learning_derive").mkdir(parents=True)
    (tree / "main.py").write_text("raise RuntimeError('never import monitored code')", encoding="utf8")
    (core / "runtime.py").write_text("from .learning_derive.host_main import LearningSubsystem", encoding="utf8")
    (core / "learning_derive" / "host_main.py").write_text('path = folder / "learning.sqlite3"', encoding="utf8")
    return tree


def setup(tmp_path, sql=""):
    tree = runtime(tmp_path)
    folder = tmp_path / "plugin_data" / hold.CORE
    folder.mkdir(parents=True)
    candidate = folder / "learning.db"
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(DDL + SDK_SQL)
        for i in range(3):
            db.execute("INSERT INTO evidence(umo,persona_id,sender_id,message_id,text,timestamp) VALUES(?,?,?,?,?,?)",
                       ("sensitive-group", "", "sensitive-member", str(i), "sensitive body", 33))
        db.commit()
        db.executescript(sql)
        candidate.write_bytes(db.serialize())
    return tree, candidate, folder / hold.MARKER


def test_default_read_only_record_recheck_and_no_copy(tmp_path, monkeypatch):
    tree, db, mark = setup(tmp_path)
    before = db.read_bytes()
    state = hold.backup._stamp(db)
    monkeypatch.setattr(hold.backup, "verify", Mock(side_effect=AssertionError("unexpected database copy")))
    with pytest.raises(ValueError):
        hold.review(db, expected_rows=3)
    assert not mark.exists()
    review = hold.review(db, expected_rows=3, record=True)
    assert review["marker_created"] and review["marker_verified"]
    assert not review["external_backup_verified"] and review["held"] == 3
    assert not any(review[k] for k in hold.DENY)
    data = json.loads(mark.read_text("ascii"))
    assert data["source_sha256"] == hashlib.sha256(before).hexdigest()
    assert data["retention"] == "indefinite" and data["handling"] == "retain_in_place"
    assert not any(data[k] for k in ("legacy_use", "migration", "training", "recall", "replication", "deletion"))
    assert "sensitive" not in str(data) and data["source_sha256"] not in str(review)
    assert str(db) not in str(review) and "sensitive" not in str(review)
    modified = mark.stat().st_mtime_ns
    for flag in (True, False):
        verified = hold.review(db, expected_rows=3, record=flag)
        assert not verified["marker_created"] and verified["marker_verified"]
    assert mark.stat().st_mtime_ns == modified
    assert set(db.parent.iterdir()) == {db, mark}
    assert db.read_bytes() == before and hold.backup._stamp(db) == state
    assert guard.audit(tree)["release_ready"]


@pytest.mark.parametrize("problem", ["different_db", "different_policy", "old_package_import", "journal",
                                      "view", "mismatch", "active_name", "current_missing", "legacy_path"])
def test_manual_review_required_on_drift(tmp_path, problem):
    tree, db, mark = setup(tmp_path)
    hold.review(db, expected_rows=3, record=True)
    rows = 3
    if problem == "different_db":
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("UPDATE evidence SET text='changed' WHERE id=2")
            conn.commit()
    elif problem == "different_policy":
        mark.write_bytes(mark.read_bytes().replace(b"indefinite", b"unexpected"))
    elif problem == "old_package_import":
        (tree / "main.py").write_text("from .core.sovereign.learning import LearningService", encoding="utf8")
    elif problem == "journal":
        db.with_name("learning.db-wal").touch()
    elif problem == "view":
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE VIEW added AS SELECT id FROM evidence")
    elif problem == "mismatch":
        rows = 4
    elif problem == "active_name":
        db = db.with_name("learning.sqlite3")
    elif problem == "current_missing":
        (tree / "core/sovereign/runtime.py").write_text("pass", encoding="utf8")
    else:
        db = tmp_path / "learning.db"
    prior = mark.read_bytes()
    for flag in (False, True):
        with pytest.raises(ValueError):
            hold.review(db, expected_rows=rows, record=flag)
        assert mark.read_bytes() == prior


@pytest.mark.parametrize("sql", [
    "UPDATE evidence SET persona_id='existing' WHERE id=1",
    "INSERT INTO privacy_meta(umo,revision,updated_at) VALUES ('test',1,1)",
    "DELETE FROM evidence WHERE id=1",
])
def test_no_marker_for_different_cohort(tmp_path, sql):
    _, db, marker = setup(tmp_path, sql)
    with pytest.raises(ValueError):
        hold.review(db, expected_rows=3, record=True)
    assert not marker.exists()


@pytest.mark.parametrize("mode", ["race", "sync_failure", "late_wal", "interrupted"])
def test_no_overwrite_and_clean_staging(tmp_path, monkeypatch, mode):
    _, db, marker = setup(tmp_path)
    if mode == "race":
        def collision(source, dest):
            assert not Path(source).read_bytes().startswith(b"SQLite")
            Path(dest).write_bytes(b"existing")
            raise FileExistsError
        monkeypatch.setattr(hold.os, "link", collision)
    elif mode == "sync_failure":
        monkeypatch.setattr(hold.os, "fsync", Mock(side_effect=OSError("private-message")))
    elif mode == "late_wal":
        old = hold.os.fsync
        def late(fd):
            old(fd)
            db.with_name("learning.db-wal").touch()
        monkeypatch.setattr(hold.os, "fsync", late)
    else:
        monkeypatch.setattr(hold.os, "link", Mock(side_effect=OSError("private-message")))
    with pytest.raises(ValueError) as exc:
        hold.review(db, expected_rows=3, record=True)
    assert "private" not in str(exc.value)
    assert not list(db.parent.glob(".retirement-*"))
    if mode == "race":
        assert marker.read_bytes() == b"existing"
    else:
        assert not marker.exists()


@pytest.mark.parametrize("bad", [[], ["--unknown", "sensitive"], ["--candidate", "secret"],
                                  ["--candidate", "sensitive", "--expected-rows", "3"]])
def test_cli_rejection_is_private(bad, capsys):
    assert hold.main(bad) == 2
    result = capsys.readouterr()
    assert not result.err and "sensitive" not in result.out and "secret" not in result.out
    assert not json.loads(result.out)["marker_verified"]


def test_cli_requires_explicit_record_and_unique_arguments(tmp_path, capsys):
    _, db, mark = setup(tmp_path)
    args = ["--candidate", str(db), "--expected-rows", "3"]
    assert hold.main(args) == 2 and not mark.exists()
    assert hold.main(args + ["--expected-rows", "3", "--record-in-place"]) == 2 and not mark.exists()
    assert hold.main(args + ["--record-in-place"]) == 0 and mark.exists()
    assert hold.main(args) == 0
    stdout = capsys.readouterr().out
    assert str(db) not in stdout and "source_sha256" not in stdout


@pytest.mark.parametrize("code", [
    "from .learning import Something", "from . import learning",
    "import plugin.core.sovereign.learning.service as old",
    "from .core.sovereign import learning as retired",
    "importlib.import_module('.learning' + '.store')",
    "store = UnifiedMemoryStore(x)", "service = x.LearningService(store)",
    'db = root / ("learning" + ".db")', 'p = "a/b/dynamics_memory.db"',
    'p = r"a\\b\\learning.db"', 'db = f"{root}/learning.db"',
])
def test_reactivation_detected(code):
    assert guard.references(code.encode())


def test_current_learning_and_livingmemory_remain_valid():
    for code in ("from .learning_derive import host_main", "from . import dynamics_learning",
                 "from .core.integrations.dynamics_learning import provider", "internal.learning(core)",
                 "import astrbot_plugin_livingmemory", 'x = "decision-learning.sqlite3"'):
        assert guard.references(code.encode()) == []


def test_stale_sources_excluded_and_rejected_by_ci(tmp_path):
    tree = runtime(tmp_path)
    old = tree / "core/sovereign/learning"
    old.mkdir()
    (old / "__init__.py").write_text("from .service import LearningService", encoding="utf8")
    assert guard.audit(tree)["isolated"] and not guard.audit(tree)["release_ready"]
    assert guard.release_errors(tree)
    assert not any(f.is_relative_to(old) for f in check_release.iter_release_files(tree))
    for name in ("core/sovereign/learning/store.py", "core/sovereign/learning.py",
                 "CORE/SOVEREIGN/LEARNING/__init__.py", "data/learning.db.retired.json",
                 "prewire-backup-20261213-234428/core/sovereign/runtime.py"):
        assert guard.forbidden_member(name)
        assert not series_release_tool._source_allowed(tree, tree / name)
        archive = tmp_path / "old.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(hold.CORE + "/" + name, b"example")
        assert check_series_ci.check_archive_hygiene(archive, hold.CORE)
    assert not guard.forbidden_member("core/sovereign/learning_derive/host_main.py")


def test_bad_or_old_code_cannot_pass_release(tmp_path):
    tree = runtime(tmp_path)
    assert not guard.release_errors(tree)
    (tree / "main.py").write_text("incomplete(", encoding="utf8")
    assert guard.release_errors(tree)
