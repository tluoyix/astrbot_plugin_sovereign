"""A working optional bridge must not change takeover ownership."""

from types import SimpleNamespace
import time
from unittest.mock import AsyncMock, Mock

import pytest

from astrbot_plugin_sovereign.core.agent_bridge import AstrBotAgentBridge
from astrbot_plugin_sovereign.core.arbiter import ArbitrationResult
from astrbot_plugin_sovereign.core.session_runtime import uses_persona
from . import test_peer_precheck as ingress
from .test_plugin_lifecycle import _plugin


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [False, True], ids=["bridge-off", "bridge-on"])
@pytest.mark.parametrize("veto", [False, True])
@pytest.mark.parametrize("mention", [False, True])
async def test_takeover_group_entry(monkeypatch, available, veto, mention):
    monkeypatch.setattr(AstrBotAgentBridge, "check", lambda self: available)
    host = _plugin(dict(
        sovereign_mode="takeover", sovereign_dry_run=False, sovereign_chain_merge=True,
        sovereign_group_allow=["group_100"], sovereign_veto_enabled=True,
        sovereign_jev_provider_id="synthetic", sovereign_persona_text="助手",
        sovereign_foreign_hard_veto=False, sovereign_baseline_enabled=False,
        bot_names=["助手"], daily_rhythm_enabled=False, natural_reply_rhythm_enabled=False,
    ))
    try:
        core = host.sovereign
        event = ingress.event("帮忙看看？", *([ingress.SELF] if mention else []), mid="turn")
        host._get_or_create_runtime(
            ingress.UMO, group_id="group_100", umo=ingress.UMO, bot_id=ingress.SELF,
        )
        state = core.rt.state(ingress.UMO, time.time())
        state.energy.value, state.last_spoke_ts = 100., 0.
        monkeypatch.setattr(core.rt, "_rng", lambda: 0.)
        seen = []

        async def no_provider(item):
            seen.append(item)
            item.set_extra("sovereign_trace", "12345")
            yield None

        monkeypatch.setattr(core, "adjudicate", no_provider)
        monkeypatch.setattr(host.arbiter, "evaluate", Mock(return_value=ArbitrationResult(True, .92, .6, "ok")))
        monkeypatch.setattr(core, "merge_override", Mock(wraps=core.merge_override))
        monkeypatch.setattr(core, "participation_veto", AsyncMock(return_value=(veto, "test" if veto else "")))
        monkeypatch.setattr(core, "prepare_for_turn", AsyncMock(return_value=None))
        monkeypatch.setattr(host.persona_engine, "submit", AsyncMock(return_value=None))

        await host.on_group_message(event)
        counts = dict(
            adjudicate=len(seen),
            evaluate=host.arbiter.evaluate.call_count,
            merge_override=core.merge_override.call_count,
            participation_veto=core.participation_veto.await_count,
            prepare_for_turn=core.prepare_for_turn.await_count,
            persona_submit=host.persona_engine.submit.await_count,
        )
        print(f"takeover bridge={available} {counts}")
        assert seen == [event]
        assert not event.replies_sent and not host.context.agent_prompts
        assert counts == dict(
            adjudicate=1, evaluate=1, merge_override=1, participation_veto=1,
            prepare_for_turn=int(not veto), persona_submit=0,
        )
    finally:
        await host.terminate()


@pytest.mark.parametrize("mode,kind,allowed,expected", [
    ("off", "group", True, True),
    ("shadow", "group", True, True),
    ("takeover", "private", True, True),
    ("takeover", "group", False, True),
    ("takeover", "group", True, False),
])
def test_optional_bridge_scope(mode, kind, allowed, expected):
    core = SimpleNamespace(
        cfg={"mode": mode}, _permitted=lambda umo: allowed, merge_enabled=lambda: True,
    )
    runtime = SimpleNamespace(scope_kind=kind, umo="adapter:GroupMessage:demo")
    host = SimpleNamespace(sovereign=core, _persona_mode=lambda: True)
    assert uses_persona(host, runtime) == expected
    host._persona_mode = lambda: False
    assert not uses_persona(host, runtime)
