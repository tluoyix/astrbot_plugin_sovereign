"""Offline group ingress checks for host and deferred attachment lifetimes."""
from copy import copy
from unittest.mock import AsyncMock, Mock

import pytest

import astrbot_plugin_sovereign.main as plugin
from .test_peer_precheck import SELF, UMO, event, setup as setup


pytestmark = pytest.mark.asyncio


class Image:
    file = "synthetic.png"


def group_input(host, monkeypatch, *, merged, mention=True):
    async def quiet(_event):
        yield None

    monkeypatch.setattr(host.sovereign, "merge_enabled", lambda: merged)
    monkeypatch.setattr(host.sovereign, "adjudicate", quiet)
    monkeypatch.setattr(host, "_is_fast_path_turn", lambda *_: False)
    item = event("帮忙看看这张图片", *([SELF] if mention else []))
    item.message_obj.message.append(Image())
    return item


async def test_inline_merge_flushes_original_without_copy(setup, monkeypatch):
    host, _, _ = setup
    try:
        item = group_input(host, monkeypatch, merged=True, mention=False)
        preserve, flush = Mock(), AsyncMock()
        monkeypatch.setattr(plugin, "preserve_event_media", preserve)
        monkeypatch.setattr(host, "on_turn_flushed", flush)
        await host.on_group_message(item)
        preserve.assert_not_called()
        flush.assert_awaited_once()
        result = flush.await_args.args[0]
        assert result.raw_events[0] is item
        assert not host._media_leases
        host.debounce.finish_result(result)
    finally:
        await host.terminate()


@pytest.mark.parametrize("mention", [False, True])
async def test_deferred_ingest_owns_media_even_when_woken(setup, monkeypatch, mention):
    host, _, _ = setup
    try:
        item = group_input(host, monkeypatch, merged=False, mention=mention)
        duplicate = copy(item)
        lease = duplicate._sovereign_media_cleanup = Mock(alive=True)
        snapshot = object()

        def preserve(original, *, archive, session):
            assert original is item and archive is host.media_archive and session == UMO
            original._sovereign_boundary_policy_snapshot = snapshot
            return duplicate

        monkeypatch.setattr(plugin, "preserve_event_media", preserve)
        ingest = AsyncMock()
        monkeypatch.setattr(host.debounce, "ingest", ingest)
        await host.on_group_message(item)
        ingest.assert_awaited_once()
        kwargs = ingest.await_args.kwargs
        assert kwargs["event"] is duplicate
        assert duplicate._sovereign_boundary_policy_snapshot is snapshot
        assert kwargs["defer_callback"] is True
        assert kwargs["immediate"] is mention
        assert lease in host._media_leases
        lease.assert_not_called()
    finally:
        await host.terminate()
    lease.assert_called_once()


async def test_copy_failure_falls_back_to_text_without_mutating_host(setup, monkeypatch):
    host, _, _ = setup
    try:
        item = group_input(host, monkeypatch, merged=False)
        text = item.message_str
        monkeypatch.setattr(plugin, "preserve_event_media", Mock(side_effect=OSError))
        ingest = AsyncMock()
        monkeypatch.setattr(host.debounce, "ingest", ingest)
        await host.on_group_message(item)
        ingest.assert_awaited_once()
        fallback = ingest.await_args.kwargs["event"]
        assert fallback is not item and fallback.message_str == text + "\n[附件暂时不可读取]"
        assert not any(isinstance(part, Image) for part in fallback.get_messages())
        assert item.message_str == text and any(isinstance(part, Image) for part in item.get_messages())
        assert host._metrics["media_copy_failed"] == 1
        assert not host._media_leases
    finally:
        await host.terminate()


@pytest.mark.parametrize("merged, copied", [(True, False), (False, False), (False, True)])
async def test_epoch_change_releases_only_owned_media(setup, monkeypatch, merged, copied):
    host, runtime, _ = setup
    try:
        item = group_input(host, monkeypatch, merged=merged)
        duplicate = copy(item) if copied else item
        ingest, release = AsyncMock(), Mock()
        monkeypatch.setattr(host.debounce, "ingest", ingest)
        monkeypatch.setattr(plugin, "release_event_media", release)
        monkeypatch.setattr(plugin, "preserve_event_media", Mock(return_value=duplicate))

        def invalidate(*_):
            runtime.invalidate()
            return "at"

        def buffered_turn(*_):
            # Invalidate after the final epoch capture, before the handoff.
            monkeypatch.setattr(host, "_wake_kind", invalidate)
            return False

        monkeypatch.setattr(host, "_is_fast_path_turn", buffered_turn)
        await host.on_group_message(item)
        ingest.assert_not_awaited()
        if copied:
            release.assert_called_once_with(duplicate)
        else:
            release.assert_not_called()
        assert not host._media_leases
    finally:
        await host.terminate()
