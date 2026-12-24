"""Use real SDK service descriptors with local, non-generating model doubles."""
import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.config_panel import ConfigPanel
from astrbot_plugin_sovereign.core.native_decision import selected_decision_client
from astrbot_plugin_sovereign.core.systemone import catalog_bridge
from astrbot_plugin_sovereign.core.systemone.routing import RoutedSystemOneClient


@pytest.mark.parametrize("manager_list", [False, True])
def test_model_inventory_follows_current_registration_without_inference(manager_list):
    def provider(key, model, native):
        return NS(provider_config={"id": key, "model": model, "key": ["never-publish"]},
                  is_systemone_provider=native, ask=AsyncMock(), text_chat=AsyncMock())

    reply = provider("reply", "ordinary", False)
    old = provider("decision", "old", True)
    replacement = provider("decision", "new", True)
    separate = [replacement]
    mixed = [old, reply]
    ctx = NS(get_all_providers=lambda: mixed, get_all_decision_providers=Mock(return_value=separate))
    if manager_list:
        ctx.provider_manager = NS(decision_provider_insts=separate)
    host = NS(context=ctx, jev=NS(is_systemone_router=True))
    panel = ConfigPanel(host)
    view = panel.list_available_providers()
    assert view["systemone"] == view["decision"]
    assert [(x["id"], x["model"]) for x in view["decision"]] == [("decision", "new")]
    assert [x["id"] for x in view["chat"]] == ["reply"]
    assert "never-publish" not in str(view)
    assert ctx.get_all_decision_providers.call_count == int(not manager_list)
    mixed.remove(old)
    separate.clear()
    assert panel.list_available_providers()["decision"] == []
    for item in (old, reply, replacement):
        item.ask.assert_not_called()
        item.text_chat.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["systemone_catalog", "openai_decisions"])
@pytest.mark.parametrize("change", ["stable", "source_removed", "source_edited", "adapter_replaced", "timeout"])
async def test_catalog_rechecks_selected_source_before_return(monkeypatch, kind, change):
    cls = catalog_bridge.ProviderConfigService
    forwarded = AsyncMock(return_value={"models": ["host"]})

    async def original(service, source_id):
        return await forwarded(service, source_id)

    monkeypatch.setattr(cls, "list_provider_source_models", original)
    source = {"type": kind, "id": "selected", "model": "old"}
    sources = {"selected": source, "foreign": {"type": "chat"}}
    service = NS(_find_provider_source=sources.get)
    started, release = asyncio.Event(), asyncio.Event()

    async def models():
        started.set()
        await release.wait()
        if change == "timeout":
            raise TimeoutError
        return ["synthetic-catalog-model"]

    instance = NS(get_models=AsyncMock(side_effect=models), terminate=AsyncMock(), ask=AsyncMock())
    adapter = Mock(is_sovereign_builtin=True, return_value=instance)
    meta = NS(cls_type=adapter)
    monkeypatch.setitem(catalog_bridge.provider_cls_map, kind, meta)
    first = catalog_bridge.install()
    wrapper = catalog_bridge.install()
    try:
        catalog_bridge.uninstall(first)
        assert cls.list_provider_source_models is wrapper
        assert await wrapper(service, "foreign") == {"models": ["host"]}
        forwarded.assert_awaited_once_with(service, "foreign")
        adapter.assert_not_called()
        pending = asyncio.create_task(wrapper(service, "selected"))
        await asyncio.wait_for(started.wait(), 2)
        if change == "source_removed":
            sources.clear()
        if change == "source_edited":
            source["model"] = "new"
            assert adapter.call_args.args[0]["model"] == "old"
        if change == "adapter_replaced":
            meta.cls_type = object
        release.set()
        if change == "stable":
            result = await pending
            assert result["models"] == ["synthetic-catalog-model"]
            assert result["provider_source_id"] == "selected"
        elif change == "timeout":
            with pytest.raises(TimeoutError):
                await pending
        else:
            with pytest.raises(ValueError, match="source changed"):
                await pending
        instance.get_models.assert_awaited_once_with()
        instance.terminate.assert_awaited_once_with()
        instance.ask.assert_not_called()
        forwarded.assert_awaited_once()
    finally:
        release.set()
        catalog_bridge.uninstall(wrapper)
    assert cls.list_provider_source_models is original


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "timeout", "incomplete", "changed", "valid"])
async def test_selected_native_provider_never_asks_an_idle_backend(case):
    from astrbot.core.provider.entities import DecisionBooleanAnswer

    providers = {}
    cfg = NS(decision_provider_id="chosen", decision_backend="jev")
    ctx = NS(get_provider_by_id=providers.get, llm_generate=AsyncMock())
    idle = NS(evaluate=AsyncMock())
    host = NS(context=ctx, _runtime_config=cfg, llm_decision=idle)
    fallback = NS(evaluate=AsyncMock())
    router = host.jev = RoutedSystemOneClient(host, fallback)
    assert selected_decision_client(host) is router
    questions = {"join": {"type": "noul", "instructions": "Join this turn?"}}

    async def ask(typed, state, *, request_max_retries):
        assert set(typed) == {"join"} and state == "synthetic" and request_max_retries == 0
        if case == "timeout":
            raise TimeoutError
        if case == "incomplete":
            return {}
        if case == "changed":
            providers["chosen"] = NS(is_systemone_provider=True, get_model=lambda: "fresh", ask=AsyncMock())
        return {"join": DecisionBooleanAnswer(probability=0.75)}

    peer = NS(is_systemone_provider=True, get_model=lambda: "selected", ask=AsyncMock(side_effect=ask))
    if case != "missing":
        providers["chosen"] = peer
    result = await router.evaluate(state="synthetic", questions=questions, timeout=1)
    status = router.snapshot()
    if case == "valid":
        assert result == {"join": {"type": "noul", "noul": 0.75}}
        assert status["available"] is True and status["status"] == "available"
    else:
        assert result is None and status["available"] is False
        assert (status["status"], status["detail"]) == {
            "missing": ("missing", "invalid_systemone_provider"),
            "timeout": ("degraded", "timeout"),
            "incomplete": ("degraded", "invalid_decision_answers"),
            "changed": ("configured", "not_called"),
        }[case]
    if case == "changed":
        assert status["model"] == "fresh"
        providers["chosen"].ask.assert_not_called()
    assert peer.ask.await_count == int(case != "missing")
    cfg.decision_backend = "llm"
    assert selected_decision_client(host) is idle
    idle.evaluate.assert_not_called()
    fallback.evaluate.assert_not_called()
    ctx.llm_generate.assert_not_called()
