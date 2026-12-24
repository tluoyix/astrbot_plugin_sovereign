from types import SimpleNamespace as NS
import json
import time

import pytest

from astrbot_plugin_sovereign.core.config_panel import ConfigPanel
from astrbot_plugin_sovereign.core.sovereign import panel_budget, jev_bridge, participation
from .test_sovereign_jev_merge import build as build, _Event, _ModelContext, _run, _crowd, _full_energy, _at_me, UMO


def normalized(rows):
    return ConfigPanel(NS())._normalize_config_update_value(
        "sovereign_jev_group_floors", rows, {"type": "list"})


@pytest.mark.parametrize("value", [
    "42|ambient|0.5", "qq:FriendMessage:42|ambient|0.5", "qq:GroupMessage:*|ambient|0.5",
    UMO + "|poke|0.5", UMO + "|name|50", UMO + "|name|true", UMO + "|name|nan",
    UMO + "|quote|-0.1", UMO + "|quote|1.1", UMO + "|name|0.2|active", [True], {},
    [UMO + "|name|0.1", UMO + "|name|0.7|apply"], [UMO + "|name|0.4"] * 513,
])
def test_reject_invalid_panel_entries_without_echoing_scope(value):
    with pytest.raises(ValueError) as error:
        normalized(value)
    assert UMO not in str(error.value)


@pytest.mark.parametrize("bad", [False, "NaN", -1, "100", None])
def test_reject_invalid_global(bad):
    with pytest.raises(ValueError):
        ConfigPanel(NS())._normalize_config_update_value("sovereign_jev_join_floor", bad, {"type": "float"})


def test_panel_multiline_and_exact_wake():
    lines = normalized(f"{UMO}|ambient|0.30|apply\n{UMO}|quote|0.60\n{UMO}|name|1|apply")
    assert len(lines) == 3 and not normalized("")
    cfg = dict(jev_join_floor=0, jev_group_floors=lines, self_name="安安")

    def read(text, scope=UMO, quote=None):
        turn = jev_bridge.build_turn([], text=text, author="1", session_key=scope, now=1,
                                     quote=quote, message_id="q")
        return participation.select(cfg, turn)

    assert read("晚安安").effective == .30
    assert read("安安，你好").effective == 1
    assert read("安安，你好", quote=("q", "3")).wake == "name"
    quote = read("安安，你好", quote=("p", "3"))
    assert quote.mode == "shadow" and quote.candidate == .60 and quote.effective == 0
    assert read("安安，你好", scope="other:GroupMessage:200000002").mode == "global"
    assert read("安安，你好", scope="助手:FriendMessage:200000002").effective == 0
    cfg["jev_group_floors"] += ["bad"]
    assert read("晚安安").mode == "invalid" and read("晚安安").effective == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,expected", [("shadow", False), ("apply", True), ("", False)])
async def test_one_questionnaire_two_decisions(build, mode, expected):
    ctx = _ModelContext(join=.65)
    line = UMO + "|ambient|0.6" + ("|" + mode if mode else "")
    core = build(ctx, mode="takeover", dry_run=False, jev_group_floors=[line])
    event = _Event("今天有什么新鲜事")
    event.set_extra("sovereign_trace", "1234")
    intent, model = await core._model_intent(event, UMO, time.time(), NS(target="bot"), None, False)
    assert len(ctx.calls) == 1 and core.jev_model == 1 and not core.jev_fallback
    assert model and (not intent.silent) is expected
    view = panel_budget.snapshot(core, umo=UMO)["data"]
    assert view["calls"] == ["jev"]
    report = view["jev_threshold"]
    assert report["effective"] == (.6 if expected else .7)
    assert report["baseline_join"] is False and report["candidate_join"] is True
    assert UMO not in json.dumps(report, ensure_ascii=False)
    report.clear()
    assert panel_budget.snapshot(core, umo=UMO)["data"]["jev_threshold"]
    panel_budget.invalidate(core, UMO)
    assert not panel_budget.snapshot(core, umo=UMO)["available"]


@pytest.mark.asyncio
@pytest.mark.parametrize("base,expected", [(0, True), ("0", True), (.65, True), (1, False),
                                            (False, False), (float("nan"), False)])
async def test_global_zero_and_boundary(build, base, expected):
    ctx = _ModelContext(join=.65)
    core = build(ctx, jev_join_floor=base, reply_probability_threshold=10)
    event = _Event("今天有什么新鲜事")
    intent, model = await core._model_intent(event, UMO, time.time(), NS(target="bot"), None, False)
    assert model and (not intent.silent) is expected and len(ctx.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["at", "quote", "rules"])
async def test_hard_paths_do_not_start_a_model_call(build, kind):
    ctx = _ModelContext()
    core = build(ctx, mode="takeover", dry_run=False, jev_backend="rules" if kind == "rules" else "model",
                 jev_group_floors=[UMO + "|ambient|0|apply", UMO + "|quote|1|apply"])
    _crowd(core)
    _full_energy(core)
    reply = type("Reply", (), {"id": "q", "sender_id": "bot_42"})()
    event = _Event("这件事怎么办才好", [_at_me()] if kind == "at" else [reply] if kind == "quote" else [])
    await _run(core, event)
    assert not ctx.calls
    assert panel_budget.snapshot(core, umo=UMO)["data"]["jev_threshold"] is None
