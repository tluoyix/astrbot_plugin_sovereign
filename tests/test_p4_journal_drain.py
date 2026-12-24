"""Shutdown must wait for the writes it owns, even when a caller goes away."""
import asyncio
import threading
from unittest.mock import Mock

import pytest

from astrbot_plugin_sovereign.core.journal_io import JournalIO


@pytest.mark.asyncio
async def test_drain_collects_followup_from_an_already_completed_batch():
    io = JournalIO(Mock())
    done = asyncio.get_running_loop().create_future()
    done.set_result(None)
    io.tasks.add(done)
    writes = []
    done.add_done_callback(lambda _: io.submit("cancel_unsent", writes.append, "cancelled"))
    await io.drain()
    assert not io.tasks and writes == ["cancelled"]


@pytest.mark.asyncio
async def test_cancelled_caller_preserves_inflight_io_and_drains_queued_work():
    io = JournalIO(Mock())
    entered = asyncio.Event()
    release = threading.Event()
    loop = asyncio.get_running_loop()
    writes = []

    def save():
        loop.call_soon_threadsafe(entered.set)
        if not release.wait(5):
            raise TimeoutError()
        writes.append("first")

    caller = asyncio.create_task(io.call("save", save))
    try:
        await asyncio.wait_for(entered.wait(), 2)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        closing = asyncio.create_task(io.drain())
        await asyncio.sleep(0)
        assert not closing.done() and io.lock.locked()
        io.submit("late", writes.append, "second")
    finally:
        release.set()
    await asyncio.wait_for(closing, 3)
    assert writes == ["first", "second"] and not io.tasks
    assert not io.lock.locked()
