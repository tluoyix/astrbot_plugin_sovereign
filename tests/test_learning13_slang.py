from concurrent.futures import ThreadPoolExecutor

import pytest

from astrbot_plugin_sovereign.core.group_memory import GroupMemoryNotebook

ROOM = "p:GroupMessage:42"


def book(path):
    obj = GroupMemoryNotebook(path)
    obj.configure(slang_enabled=True)
    return obj


def test_parallel_claim_and_receipt_idempotency(tmp_path):
    a, b = book(tmp_path), book(tmp_path)
    b.list_all(ROOM)
    for obj in (a, b):
        obj.add_slang_trial(ROOM, phrase="好耶", approved=True, persona_id="A")
    assert not b.try_use_slang(ROOM, persona_id="B")
    assert not a.try_use_slang("other:GroupMessage:42", persona_id="A")
    with ThreadPoolExecutor(8) as pool:
        trials = list(pool.map(lambda obj: obj.try_use_slang(ROOM, persona_id="A"), [a, b] * 16))
        first, = [t for t in trials if t]
        assert first == "好耶"
        assert book(tmp_path).try_use_slang(ROOM, persona_id="A") is None
        assert not b.finish_slang_trial(ROOM, first.attempt, delivered=True, persona_id="B")
        assert not b.finish_slang_trial(ROOM, first.attempt, delivered=1, persona_id="A")
        assert b.finish_slang_trial(ROOM, first.attempt, delivered=False, persona_id="A")
        assert a.list_all(ROOM)["slang_trials"][0]["uses"] == 0
        second = a.try_use_slang(ROOM, persona_id="A")
        assert not a.finish_slang_trial(ROOM, first.attempt, delivered=True, persona_id="A")
        receipts = pool.map(lambda obj: obj.finish_slang_trial(
            ROOM, second.attempt, delivered=True, persona_id="A"), [a, b] * 16)
        assert sum(receipts) == 1
    assert book(tmp_path).list_all(ROOM)["slang_trials"][0]["uses"] == 1
    assert not a.try_use_slang(ROOM, persona_id="A")


def test_no_implicit_mapping_and_cold_retract(tmp_path):
    a = book(tmp_path)
    a.add_slang_trial(ROOM, phrase="旧词", approved=True)
    assert not a.try_use_slang(ROOM) and not a.try_use_slang(ROOM, persona_id="A")
    for word, approved in [("敏感政治", True), ("未审", False)]:
        with pytest.raises(ValueError):
            a.add_slang_trial(ROOM, phrase=word, approved=approved, persona_id="A")
    a.add_slang_trial(ROOM, phrase="新词", approved=True, persona_id="A")
    assert not GroupMemoryNotebook(tmp_path).try_use_slang(ROOM, persona_id="A")
    t = a.try_use_slang(ROOM, persona_id="A")
    a.retract_cold_slang(ROOM, "新词", persona_id="A")
    assert a.finish_slang_trial(ROOM, t.attempt, delivered=False, persona_id="A")
    assert not book(tmp_path).try_use_slang(ROOM, persona_id="A")
