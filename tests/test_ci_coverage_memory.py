"""Persistence, one-shot reminders and consent boundaries of memory stores."""
import json
import time
from unittest.mock import Mock
import pytest
from astrbot_plugin_sovereign.core import group_memory as gm, mood_memory as mm, persist


def test_notebook_persistence_and_removal(tmp_path):
    book = gm.GroupMemoryNotebook(tmp_path)
    anniversary = book.add_anniversary("room", title="birthday", month=9, day=9)
    reminder = book.add_reminder("room", text="meeting", due_at=10)
    loaded = gm.GroupMemoryNotebook(tmp_path)
    assert loaded.list_all("room")["anniversaries"] == [anniversary]
    assert loaded.list_all("other")["reminders"] == []
    assert loaded.remove_anniversary("room", anniversary["id"])
    assert not loaded.remove_anniversary("room", "absent")
    assert loaded.remove_reminder("room", reminder["id"])
    assert not loaded.remove_reminder("room", "absent")
    assert gm.GroupMemoryNotebook(tmp_path).list_all("room")["reminders"] == []


def test_notebook_invalid_storage_and_write_failure_preserve_committed_state(tmp_path, monkeypatch):
    book = gm.GroupMemoryNotebook(tmp_path)
    book._path("room").write_text("broken", encoding="utf-8")
    with pytest.raises(ValueError):
        book.list_all("room")
    book._path("room").unlink()
    assert book.list_all("room")["reminders"] == []
    monkeypatch.setattr(gm, "atomic_write_json", Mock(side_effect=OSError))
    with pytest.raises(OSError):
        book.add_reminder("room", text="meeting", due_at=10)
    assert book.list_all("room")["reminders"] == []


def test_notebook_disabled_validation_and_mute(tmp_path):
    book = gm.GroupMemoryNotebook(tmp_path)
    for title, month, day in [("", 1, 1), ("bad", 13, 1)]:
        with pytest.raises(ValueError):
            book.add_anniversary("room", title=title, month=month, day=day)
    with pytest.raises(ValueError):
        book.add_reminder("room", text="", due_at=10)
    today = time.localtime(100)
    book.add_anniversary("room", title="today", month=today.tm_mon, day=today.tm_mday)
    assert len(book.due_anniversaries("room", now=100)) == 1
    book.add_reminder("room", text="meeting", due_at=10)
    book.mute_tonight("room", now=100)
    assert book.due_anniversaries("room", now=101) == []
    assert book.pop_due_reminders("room", now=101) == []
    book.configure(enabled=False)
    assert book.due_anniversaries("room") == book.pop_due_reminders("room") == []
    for call in (lambda: book.add_reminder("room", text="a", due_at=1),
                 lambda: book.add_anniversary("room", title="a", month=1, day=1)):
        with pytest.raises(RuntimeError):
            call()


@pytest.mark.asyncio
async def test_slang_local_approval_and_one_use(tmp_path):
    book = gm.GroupMemoryNotebook(tmp_path)
    with pytest.raises(RuntimeError):
        await book.add_slang_trial_async("room", phrase="nice")
    book.configure(slang_enabled=True)
    for value in (False, 1, "yes"):
        with pytest.raises(ValueError, match="unapproved"):
            await book.add_slang_trial_async("room", phrase="nice", approved=value)
    with pytest.raises(ValueError, match="sensitive"):
        await book.add_slang_trial_async("room", phrase="政治", approved=True)
    assert not book.list_all("room")["slang_trials"]
    item = book.add_slang_trial("room", phrase="nice", approved=True)
    second = await book.add_slang_trial_async("room", phrase="great", approved=True)
    assert book.try_use_slang("room") == "nice"
    book.retract_cold_slang("room", "great")
    assert book.try_use_slang("room") is None
    assert book.remove_slang("room", item["id"])
    assert book.remove_slang("room", second["id"])
    assert not book.remove_slang("room", "absent")
    with pytest.raises(ValueError, match="unapproved"):
        await book.add_slang_trial_async("room", phrase="unknown")
    with pytest.raises(ValueError, match="unapproved"):
        book.add_slang_trial("room", phrase="unknown")
    book.mute_tonight("room", now=100)
    assert book.try_use_slang("room", now=101) is None


def test_mood_reload_retention_and_corrupt_file(tmp_path, monkeypatch):
    store = mm.MoodMemoryStore(tmp_path)
    store.configure(enabled=True)
    store.remember("room", "peer", ["coding"], now=100)
    loaded = mm.MoodMemoryStore(tmp_path)
    loaded.configure(enabled=True)
    assert loaded.recall("room", "peer", now=100)[0]["tag"] == "coding"
    loaded._path("corrupt").write_text("broken", encoding="utf-8")
    with pytest.raises(ValueError):
        loaded.recall("corrupt", "peer")
    data = {"peers": {str(i): {"last_seen": i} for i in range(201)}}
    loaded._save("many", data)
    # Cap the committed snapshot. Neither the input nor the last good cache
    # may be mutated by a failed write.
    assert len(data["peers"]) == 201
    persisted = mm.MoodMemoryStore(tmp_path)._load("many")
    assert set(persisted["peers"]) == {str(i) for i in range(1, 201)}
    assert loaded._load("many") == persisted
    monkeypatch.setattr(mm, "atomic_write_json", Mock(side_effect=OSError))
    with pytest.raises(OSError):
        loaded.remember("room", "peer", ["testing"], now=100)
    for reader in (loaded, mm.MoodMemoryStore(tmp_path)):
        reader.configure(enabled=True)
        assert {r["tag"] for r in reader.recall("room", "peer", now=100)} == {"coding"}


def test_mood_local_sanitization_and_forget(tmp_path):
    store = mm.MoodMemoryStore(tmp_path)
    store.configure(enabled=True)
    store._save("room", {"peers": {"peer": {"tags": [
        {"tag": "conflict"}, {"tag": "music", "weight": "bad"},
        {"tag": "music", "weight": float("nan")}, {"tag": "coding", "weight": 2}]}}})
    assert store.recall("room", "peer", now=100) == [{"tag": "coding", "weight": 1, "source": "local"}]
    assert store.recall("room", "peer", now=100, limit=0) == []
    store.forget("room", "peer", tag="coding")
    store.remember("room", "peer", ["coding"], now=200)
    assert store.recall("room", "peer", now=200) == []
    store.forget("room")
    store.remember("room", "another", ["coding"])
    assert not store.recall("room", "another")


@pytest.mark.asyncio
async def test_async_mood_disabled_and_mute_do_not_fetch(tmp_path, monkeypatch):
    store = mm.MoodMemoryStore(tmp_path)
    monkeypatch.setattr(mm, "read_umo_json", Mock(side_effect=AssertionError("disabled read")))
    assert await store.refresh_async("room", "peer") == []
    store.configure(enabled=True)
    store._save("room", {"mute_until": time.time() + 60})
    assert await store.refresh_async("room", "peer") == []


def test_atomic_replace_failure_preserves_original_and_removes_temp(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    persist.atomic_write_json(target, {"old": True})
    monkeypatch.setattr(persist.os, "replace", Mock(side_effect=OSError("disk unavailable")))
    with pytest.raises(OSError):
        persist.atomic_write_json(target, {"new": True})
    assert json.loads(target.read_text()) == {"old": True}
    assert not target.with_name("state.json.tmp").exists()
