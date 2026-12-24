"""No member reads, no plaintext paths or claims of absence."""
import json
import zipfile
from unittest.mock import Mock

import pytest

from astrbot_plugin_sovereign.scripts import learn19_catalog as catalog


def test_archive_inventory_reads_only_member_names(tmp_path, monkeypatch):
    area = tmp_path / "private-label"
    area.mkdir()
    (area / "learning.db").write_bytes(b"not a real store")
    (area / "learning.sqlite3").touch()
    (area / "learning.db-shm").touch()
    (area / "attachments").mkdir()
    (area / "attachments" / "learning.db").touch()
    path = area / "private-source.zip"
    with zipfile.ZipFile(path, "w") as z:
        for name in ["private-label/learning.db", "sub/dynamics_memory.db.bak", "raw/copy.sqlite",
                     "backup.7z", "normal.py", "bad/../other.db", "x" + chr(92) + "LEARNING.DB"]:
            z.writestr(name, b"never read or extract")
    monkeypatch.setattr(zipfile.ZipFile, "open", Mock(side_effect=AssertionError("member read")))
    result = catalog.catalog([area, path])
    assert result["zip_directories_checked"] == 1
    assert result["members_by_kind"] == dict(legacy_name=2, legacy_name_with_suffix=1,
                                              archive=1, possible_copy=2)
    assert result["files_by_kind"] == dict(legacy_name=1, journal=1, archive=1, other_known_store=1)
    assert result["limitations"] == {"nested_archive": 1, "excluded_directory": 1}
    assert not result["absence_proven"] and not result["archive_members_opened"]
    assert not result["seal_allowed"] and not result["import_allowed"]
    assert "private" not in json.dumps(result) and not (area / "other.db").exists()


def test_cannot_promote_partial_or_missing_search_to_clear(tmp_path, monkeypatch):
    with pytest.raises(ValueError):
        catalog.catalog([])
    with pytest.raises(ValueError):
        catalog.catalog([tmp_path.anchor])
    (tmp_path / "missing.zip").write_bytes(b"broken")
    (tmp_path / "spare.tgz").touch()
    result = catalog.catalog([tmp_path, tmp_path / "absent"])
    assert result["limitations"] == {"unavailable_root": 1, "unreadable_zip": 1, "other_archive": 1}
    assert not result["external_backup_verified"]
    monkeypatch.setattr(catalog, "MAX_ZIP", 2)
    assert catalog.catalog([tmp_path])["limitations"]["oversized_zip"] == 1
    monkeypatch.setattr(catalog, "MAX_FILES", 1)
    assert catalog.catalog([tmp_path])["limitations"]["entry_limit"]


def test_directory_depth_limit_and_unknown_name(tmp_path, monkeypatch):
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "renamed.bak").touch()
    assert catalog.catalog([tmp_path])["files_by_kind"] == {"possible_copy": 1}
    monkeypatch.setattr(catalog, "MAX_DEPTH", 0)
    assert catalog.catalog([tmp_path])["limitations"]["depth_limit"] == 1
