"""Run two independent offline pytest sessions with the same fresh race ID and roles a,b."""
import json
import os
import re
import time

import pytest

from astrbot_plugin_sovereign.core.notebook_lock import notebook_lock
from .test_learning13_slang import ROOM, book


def test_lock_is_exclusive_and_released_on_error(tmp_path):
    with pytest.raises(TimeoutError):
        with notebook_lock(tmp_path):
            with notebook_lock(tmp_path, timeout=0):
                pytest.fail("second owner")
    with notebook_lock(tmp_path, timeout=0):
        pass


def test_same_notebook_race(tmp_path):
    # No subprocess inside QA. For integration use two learncheck.py processes
    # with separate --basetemp directories under p14/tmp. Default is a local replay.
    run = os.getenv("LEARN14_RACE")
    role = os.getenv("LEARN14_ROLE", "a")
    assert role in ("a", "b")
    if run:
        assert re.fullmatch("[a-z0-9]{8,32}", run)
        shared = tmp_path.parents[1] / ("learn14race-" + run)
        assert shared.parent.name == "tmp"
    else:
        shared = tmp_path
    shared.mkdir(exist_ok=True)

    def exchange(step, value):
        path = shared / (step + role)
        with path.open("x", encoding="utf-8") as f:
            json.dump(value, f)
        path.rename(path.with_suffix(".ready"))
        if not run:
            return [value]
        files = [shared / (step + side + ".ready") for side in "ab"]
        deadline = time.monotonic() + 35
        while not all(f.exists() for f in files):
            assert time.monotonic() < deadline, step
            time.sleep(0.02)
        return [json.loads(f.read_text(encoding="utf-8")) for f in files]

    obj = book(shared)
    if role == "a":
        obj.add_slang_trial(ROOM, phrase="稳稳的", approved=True, persona_id="A")
    assert len(set(exchange("pid", os.getpid()))) == (2 if run else 1)
    assert obj.list_all(ROOM)["slang_trials"][0]["uses"] == 0
    exchange("start", True)
    offer = obj.try_use_slang(ROOM, persona_id="A")
    attempts = exchange("claim", getattr(offer, "attempt", None))
    attempt, = filter(None, attempts)
    obj.add_reminder(ROOM, text=role, due_at=10)
    exchange("saved", True)
    assert not obj.try_use_slang(ROOM, persona_id="A")
    exchange("receipt", True)
    ok = obj.finish_slang_trial(ROOM, attempt, persona_id="A", delivered=True)
    assert sum(exchange("done", ok)) == 1
    state = obj.list_all(ROOM)
    assert len(state["reminders"]) == len(attempts)
    assert state["slang_trials"][0]["uses"] == 1
    assert not book(shared).try_use_slang(ROOM, persona_id="A")
    if role == "a":
        obj.add_slang_trial(ROOM, phrase="拉满", approved=True, persona_id="A")
        current = obj.try_use_slang(ROOM, persona_id="A")
        assert obj.trial_current(ROOM, current, "A")
    exchange("reserved", True)
    if role == "b" or not run:
        book(shared).retract_cold_slang(ROOM, "拉满", persona_id="A")
    exchange("retracted", True)
    if role == "a":
        assert not obj.trial_current(ROOM, current, "A")
        assert obj.finish_slang_trial(ROOM, current.attempt, delivered=False, persona_id="A")
        assert not obj.try_use_slang(ROOM, persona_id="A")
