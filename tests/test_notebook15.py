import hashlib
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

from astrbot_plugin_sovereign.core.plugin_web_mixin import PluginWebAndAdminMixin
from astrbot_plugin_sovereign.core import web_api as web
from .test_ci_coverage_web import api  # noqa: F401
import pytest

from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.contract import candidate
from .test_expression_sources import SCOPE, group  # noqa: F401
from .test_learning13_slang import book


@pytest.fixture
def review(group, tmp_path):
    _, _, engine = group
    obj = book(tmp_path)
    old = obj.add_slang_trial(SCOPE, phrase="咕咕", approved=True)
    fp = hashlib.sha256(b"A\0prompt").hexdigest()
    engine.current_personas[SCOPE] = fp
    engine.character_scopes[SCOPE, fp] = dict(umo=SCOPE, persona_id="A", platform="p")
    source = dict(id="src", member="11", scope=SCOPE, persona=fp, persona_id="A",
                  message_id="901", baseline="b", host_version="v", text="咕咕", context={"mentions": ["17"]})
    raw = dict(category="jargon", key="咕咕", member="", value="临时推迟", reason="人工核对", evidence_ids=["src"])
    store = engine.store
    p = store.propose(candidate(raw, [source], None), "human", "test")
    store.apply(p["id"], "human:owner", p["updated"])
    obj.configure(slang_enabled=False)
    plugin = PluginWebAndAdminMixin()
    plugin.group_memory = obj
    plugin._shutting_down = False
    plugin.sovereign = NS(internal_learning=NS(engine=engine), _permitted=lambda scope: scope == SCOPE,
                          learning_persona=lambda: NS(persona_id="A", prompt="prompt"))
    return plugin, engine, dict(action="preview_legacy_slang", umo=SCOPE, id=old["id"])


async def send(plugin, body):
    return await plugin.notebook_mutate_async(body["action"], body)


@pytest.mark.asyncio
async def test_explicit_receipt_with_no_grant_and_forget(review):
    plugin, engine, body = review
    obj = plugin.group_memory
    original = obj._path(SCOPE).read_bytes()
    changes = engine.store.db.total_changes
    assert plugin.notebook_list(SCOPE)["slang_trials"][0]["legacy_review"] == "pending"
    word = await send(plugin, body)
    assert set(word) == {"phrase", "meaning", "revision", "entry_id"}
    assert original == obj._path(SCOPE).read_bytes()
    confirm = dict(body, **word, action="confirm_legacy_slang", confirmed=True)
    assert await send(plugin, confirm) == {"recorded": True}
    saved = obj._path(SCOPE).read_bytes()
    assert b"human:dashboard_admin" in saved
    assert await send(plugin, confirm) == {"recorded": True}
    assert saved == obj._path(SCOPE).read_bytes()
    view = plugin.notebook_list(SCOPE)
    assert view["slang_trials"][0]["legacy_review"] == "recorded"
    assert all(k not in str(view) for k in ("actor", "attempt", "entry_id", "临时推迟"))
    obj.configure(slang_enabled=True)
    assert not obj.try_use_slang(SCOPE, persona_id="A")
    assert obj.remove_slang(SCOPE, body["id"])
    assert b"dashboard_admin" not in obj._path(SCOPE).read_bytes()
    assert engine.store.db.total_changes == changes


@pytest.mark.asyncio
@pytest.mark.parametrize("change", [
    dict(actor="human:X"), dict(persona_id="A"), dict(confirmed=1), dict(confirmed=False),
    dict(revision=2), dict(id="other"), dict(meaning="猜测"), dict(phrase=None),
    dict(umo="p:GroupMessage:43"), dict(session_key=SCOPE), "withdraw", "mute", "prompt", "offline",
])
async def test_revalidate_at_commit(review, change):
    plugin, engine, body = review
    path = plugin.group_memory._path(SCOPE)
    original = path.read_bytes()
    word = await send(plugin, body)
    confirm = dict(body, **word, action="confirm_legacy_slang", confirmed=True)
    if change == "withdraw":
        engine.store.source_withdrawals.record(SCOPE, "11", "901")
    elif change == "mute":
        engine.store.set_local_privacy_mute(SCOPE, "17", True)
    elif change == "prompt":
        plugin.sovereign.learning_persona = lambda: NS(persona_id="A", prompt="changed")
    elif change == "offline":
        plugin.sovereign.internal_learning = None
    else:
        confirm.update(change)
    with pytest.raises(ValueError):
        await send(plugin, confirm)
    if isinstance(change, str):
        with pytest.raises(ValueError):
            await send(plugin, body)
    assert path.read_bytes() == original


@pytest.mark.asyncio
async def test_web_guard_blocks_before_preview_or_commit(api, review, monkeypatch):
    plugin, _, body = review
    api.plugin = plugin
    request = AsyncMock(return_value=body)
    monkeypatch.setattr(web, "request_json", request)
    api._narrative_admin_allowed.return_value = False
    assert (await api.notebook_post())["status_code"] == 403
    api._narrative_admin_allowed.assert_awaited_once_with(check_csrf=True)
    request.assert_not_awaited()
    api._narrative_admin_allowed.return_value = True
    assert "临时推迟" in str(await api.notebook_post())
    body.update(action="confirm_legacy_slang", actor="human:forged")
    assert (await api.notebook_post())["status_code"] == 400


@pytest.mark.asyncio
async def test_ambiguous_after_preview_keeps_notebook_pending(review):
    plugin, engine, body = review
    word = await send(plugin, body)
    engine.store.db.execute(
        "INSERT INTO entries(id,body) SELECT 'other-id',body FROM entries WHERE id=?", (word["entry_id"],))
    with pytest.raises(ValueError):
        await send(plugin, dict(body, **word, action="confirm_legacy_slang", confirmed=True))
    assert plugin.notebook_list(SCOPE)["slang_trials"][0]["legacy_review"] == "pending"
