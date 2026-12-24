"""Current frequency data follows local privacy. Earlier turn receipts stay frozen."""
import pytest

from astrbot_plugin_sovereign.core.sovereign import panel_expression as panel
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.store import Store
from . import test_expression_meaning
from .test_panel_expression import _prepare, _snapshot, _rows, _ingest, SCOPE

expression_setup = test_expression_meaning.setup


@pytest.mark.asyncio
async def test_external_commit_excludes_current_samples_without_rewriting_history(expression_setup, tmp_path, monkeypatch):
    host, _, engine = expression_setup
    await _ingest(host, engine, [("11", "卧槽卧槽")] * 9 + [("12", "天呐")] * 4)
    event, _ = await _prepare(host, monkeypatch, "prior")
    before = _snapshot(host, "prior")
    assert _rows(before)["卧槽"]["frequency"] == 9
    other = Store(tmp_path / "learning.sqlite3")
    try:
        other.set_local_privacy_mute("q:GroupMessage:42", "11", True)
        assert not engine.store.local_muted_members(SCOPE)
        with pytest.raises(RuntimeError):
            with other.transaction():
                other.set_local_privacy_mute(SCOPE, "11", True)
                raise RuntimeError("rollback")
        assert not engine.store.local_muted_members(SCOPE)
        other.set_local_privacy_mute(SCOPE, "11", True)
        assert engine.store.local_muted_members(SCOPE) == {"11"}
        assert _rows(_snapshot(host)["inventory"])["卧槽"]["frequency"] == 0
        assert _snapshot(host, "prior") == before
        other.set_local_privacy_mute(SCOPE, "11", False)
        assert _rows(_snapshot(host)["inventory"])["卧槽"]["frequency"] == 9
    finally:
        other.close()


@pytest.mark.asyncio
async def test_failed_privacy_read_hides_live_inventory(expression_setup, monkeypatch):
    host, _, engine = expression_setup

    def unavailable(scope):
        raise RuntimeError("unavailable")

    monkeypatch.setattr(engine.store, "local_muted_members", unavailable)
    assert not panel.snapshot(host.sovereign, umo=SCOPE)["available"]
