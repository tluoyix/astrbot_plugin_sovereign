"""Independent recipient order, restart safety and source revocation."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from .test_narrative_coordination import SCOPE, coordinator, envelope
from ..core.narrative_receipts import disposition


class Sink:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    async def ingest_events(self, events):
        self.calls.append(events[0]["event_id"])
        return self.responses.pop(0)

    observe_events = ingest_events


@pytest.mark.asyncio
async def test_recipient_ack_cursor_and_restart(tmp_path):
    first = Sink([{"accepted": 0}, {"accepted": 1}, {"ok": True}])
    second = Sink([{"accepted": 1}, {"accepted": 1}])
    providers = {"livingmemory": first, "self_learning": second}
    manager = coordinator(tmp_path, providers)
    try:
        for eid in ["b", "a"]:
            manager.journal.enqueue(envelope(eid), tuple(providers), 1)
        await manager.dispatch()
        assert first.calls == ["b"] and second.calls == ["b", "a"]
        await manager.close_io()
        manager = coordinator(tmp_path, providers)
        await asyncio.gather(manager.dispatch(), manager.dispatch())
        assert first.calls == ["b", "b", "a"] and second.calls == ["b", "a"]
        assert not manager.journal.pending()
    finally:
        await manager.close_io()


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["before", "after", "mute", "off", "shadow", "account", "identity", "replayed"])
async def test_revocation_is_terminal(tmp_path, action):
    sink = Sink([{"accepted": 1}])
    providers = {"livingmemory": sink}
    manager = coordinator(tmp_path, providers)
    try:
        event = envelope()
        umo = SCOPE["umo"]
        if action == "before":
            await manager.revoke_source(umo, "1")
        if action == "account":
            event["data"]["account_id"] = "source"
            manager.plugin._sessions = {umo: NS(umo=umo, bot_id="other", is_recalled=lambda _: False)}
        manager.journal.enqueue(event, tuple(providers), 1)
        if action in {"after", "replayed"}:
            await manager.revoke_source(umo, "1")
            if action == "replayed":
                await manager.revoke_source(umo, "1")
        if action == "mute":
            event2 = envelope("two")
            event2["actor_id"] = "1"
            manager.journal.enqueue(event2, tuple(providers), 2)
            manager.plugin.get_series_privacy_muted = lambda *args: {"muted": True}
        if action == "off":
            manager.plugin._runtime_config.narrative_enabled = False
        if action == "shadow":
            manager.plugin.shadow_mode = True
        if action == "identity":
            manager._bundles[umo] = NS(scope=dict(SCOPE, persona_id="different"))
        await manager.dispatch()
        await manager.close_io()
        manager = coordinator(tmp_path, providers)
        await manager.dispatch()
        assert sink.calls == (["in:1"] if action == "mute" else [])
        assert not manager.journal.pending()
    finally:
        await manager.close_io()


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [{}, {"pending": True}, {"event_id": "wrong", "ok": True}, None])
async def test_unknown_remains_held_without_replay(tmp_path, raw):
    sink = Sink([raw, {"accepted": 1}])
    manager = coordinator(tmp_path, {"livingmemory": sink})
    try:
        for mid in ("1", "2"):
            manager.journal.enqueue(envelope(mid), ("livingmemory",), 1)
        await manager.dispatch()
        await manager.close_io()
        manager = coordinator(tmp_path, {"livingmemory": sink})
        await manager.dispatch()
        assert sink.calls == ["1"]
        assert len(manager.journal.pending()) == 2
    finally:
        await manager.close_io()


def test_portrait_backfill_does_not_reopen_ack(tmp_path):
    manager = coordinator(tmp_path)
    try:
        journal = manager.journal
        row = envelope()
        journal.enqueue(row, ("portrayal",), 1)
        journal.ack(row["event_id"], "portrayal")
        journal.backfill_portraits()
        assert not journal.pending()
        assert disposition({"available": True}, "a") == "unknown"
    finally:
        manager.journal.close()


@pytest.mark.asyncio
async def test_switch_off_then_on_cannot_revive_old_notifications(tmp_path):
    from ..core.sovereign.derive_lifecycle import scope_changed
    sink = Sink([{"ok": True}])
    manager = coordinator(tmp_path, {"livingmemory": sink})
    try:
        manager.plugin.narrative = manager
        cfg = NS(enabled=True, shadow_mode=False, takeover_all=True, takeover_groups=(), exclude_groups=(),
                 narrative_enabled=True, narrative_all_groups=True)
        off = NS(**{**vars(cfg), "enabled": False})
        manager.journal.enqueue(envelope(), ("livingmemory",), 1)
        scope_changed(manager.plugin, cfg, off)
        scope_changed(manager.plugin, off, cfg)
        await manager._io.drain()
        await manager.dispatch()
        assert not sink.calls and not manager.journal.pending()
        manager.journal.enqueue(envelope("fresh"), ("livingmemory",), 2)
        await manager.dispatch()
        assert sink.calls == ["fresh"]
    finally:
        await manager.close_io()


@pytest.mark.asyncio
async def test_one_bad_partner_does_not_block_other_commits(tmp_path):
    class Broken:
        async def ingest_events(self, events):
            raise TimeoutError()

    good = Sink([{"accepted": 1}])
    manager = coordinator(tmp_path, {"livingmemory": Broken(), "self_learning": good})
    try:
        manager.journal.enqueue(envelope(), ("livingmemory", "self_learning"), 1)
        await manager.dispatch()
        assert good.calls == ["in:1"]
        assert manager.journal.pending()[0][1] == ["livingmemory"]
    finally:
        await manager.close_io()
