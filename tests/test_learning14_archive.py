from contextlib import closing
import hashlib
import json
import sqlite3
import sys

import pytest

from astrbot_plugin_sovereign.scripts import learn13_archive as archive
from .test_learning13_archive import sample


def test_read_only_inventory_and_exact_archive_verification(tmp_path, monkeypatch, capsys):
    db = sample(tmp_path)
    initial = db.read_bytes()
    digest = hashlib.sha256(initial).hexdigest()
    before = set(tmp_path.iterdir())
    args = ["learn13_archive", "--anonymized-sample", str(db)]
    monkeypatch.setattr(sys, "argv", [*args, "--inventory-only"])
    archive.main()
    result = json.loads(capsys.readouterr().out)
    assert result["sample_sha256"] == digest
    assert sum(result["counts"].values()) == sum(result["reasons"].values()) == 11
    assert result["warnings"] == {"broken_successor": 1, "restricted_evidence": 2}
    assert result["missing_tables"] == ["privacy_meta"]
    assert not result["archive_verified"] and not result["import_allowed"]
    assert not any(token in str(result) for token in ("GroupMessage", "excluded", "AP8=", "invalid"))
    assert set(tmp_path.iterdir()) == before
    out = archive.rehearse(db, tmp_path)
    monkeypatch.setattr(sys, "argv", [*args, "--verify-archive", str(out), "--expected-sha256", digest])
    archive.main()
    verified = json.loads(capsys.readouterr().out)
    assert verified["archive_verified"] and verified["quarantined"]
    assert verified["archive_sha256"] == hashlib.sha256(out.read_bytes()).hexdigest()
    assert db.read_bytes() == initial and set(tmp_path.iterdir()) == before | {out}


@pytest.mark.parametrize("case", ["missing", "tampered", "renamed", "source", "excluded"])
def test_verifier_never_repairs_or_deletes(tmp_path, case):
    db = sample(tmp_path)
    digest = archive.inspect_sample(db)["sample_sha256"]
    out = archive.rehearse(db, tmp_path)
    if case == "missing":
        out = tmp_path / "absent.json"
    elif case == "tampered":
        out.write_bytes(out.read_bytes().replace(b"expired", b"changed"))
    elif case == "renamed":
        out = out.rename(tmp_path / "other.json")
    else:
        with closing(sqlite3.connect(db)) as con, con:
            con.execute("UPDATE evidence SET hidden=1" if case == "source" else
                        "UPDATE memory_settings SET value_json='other'")
    before = {f.name: f.read_bytes() for f in tmp_path.iterdir()}
    with pytest.raises(ValueError):
        archive.inspect_sample(db, archive=out, expected_sha256=digest if case == "excluded" else None)
    assert {f.name: f.read_bytes() for f in tmp_path.iterdir()} == before


def test_refuse_wal_even_without_sidecars(tmp_path):
    db = sample(tmp_path)
    with closing(sqlite3.connect(db)) as con:
        assert con.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    assert list(tmp_path.iterdir()) == [db]
    with pytest.raises(ValueError, match="standalone"):
        archive.inspect_sample(db)
    assert list(tmp_path.iterdir()) == [db]


def test_reconcile_cycles_cross_session_and_invalid_revisions(tmp_path):
    db = sample(tmp_path)
    with closing(sqlite3.connect(db)) as con, con:
        con.executescript("""
            INSERT INTO memories VALUES(8,'p:GroupMessage:42','A','expired','[1]',7,NULL),
                (9,'q:GroupMessage:42','A','expired','[1]',8,NULL);
            UPDATE learning_traits SET revision=3;
            INSERT INTO learning_trait_revisions VALUES(8,5,1,'[1]','{}'),(9,6,1,'[2]','{}');
        """)
    assert archive.inspect_sample(db)["warnings"] == {
        "invalid_revision": 1, "orphan_revision": 1, "missing_current_revision": 1,
        "successor_cycle": 1, "broken_successor": 1, "restricted_evidence": 2,
    }
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("INSERT INTO evidence SELECT * FROM evidence WHERE id=1")
    with pytest.raises(ValueError, match="ambiguous"):
        archive.inspect_sample(db)
