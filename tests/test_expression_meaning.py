"""Offline checks for scoped, reviewed wording in both reply paths."""
from __future__ import annotations

import re
import time
from collections import Counter
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from astrbot_plugin_sovereign.core import character_view, reply_adaptation
from astrbot_plugin_sovereign.core.integrations import dynamics_learning as bridge
from astrbot_plugin_sovereign.core.sovereign import logic, runtime
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core import phrasing
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.engine import Engine
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.phrasing import (
    DEFAULT_EXAMPLES, parse_examples, select_expression, validate_expression,
)
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.profiles import native_message
from astrbot_plugin_sovereign.core.sovereign.learning_derive.core.store import Store
from astrbot_plugin_sovereign.tests.test_expression_sources import Box, SCOPE, message, recall
from astrbot_plugin_sovereign.tests.test_sovereign_chain_merge import _Event


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(runtime, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(runtime, "ADJ_LOG", tmp_path / "adj.log")
    core = runtime.SovereignCore(NS(), {
        "sovereign_mode": "takeover", "sovereign_dry_run": False,
        "sovereign_self_name": "p", "sovereign_persona_id": "A", "sovereign_persona_text": "persona",
        "sovereign_planner_enabled": False, "takeover_groups": ["42", "43"], "sovereign_group_allow": ["42"],
    })
    from .test_bc_session import host_sessions
    from ..core.sovereign.session_scope import refresh
    learner = core.internal_learning
    assert not learner.config["sessions"]
    bound = host_sessions([SCOPE, "p:GroupMessage:43"])
    bound.sovereign = core
    core.expression_host = bound
    refresh(bound)
    assert learner.config["expression_sessions"] == [SCOPE]
    store = Store(tmp_path / "learning.sqlite3")
    engine = learner.engine = Engine(store, learner.config, None)
    engine.expressions.scope_allowed = learner.expression_scope_allowed
    learner.ready = True
    host = core.expression_host = Box(
        sovereign=core, _shutting_down=False, shadow_mode=False, is_runtime_scope_enabled=lambda _: True,
        is_group_takeover_enabled=lambda _: True, is_session_shadow_mode=lambda *a, **kw: False,
        _runtime_config=NS(peer_bot_ids=()), _persona_mode=lambda: False, _turn_config_identity=lambda: "cfg",
    )
    event = _Event("这就说得通了")
    event.unified_msg_origin = SCOPE
    try:
        yield host, event, engine
    finally:
        store.close()


@pytest.mark.parametrize(("target", "expected"), [
    ("这游戏的优化简直稀烂", ["绝对是史", "太垃圾了"]),
    ("这游戏真烂", ["绝对是史", "太垃圾了"]),
    ("原来是开关反了，恍然大悟", ["我悟了"]),
    ("表达惊叹，居然一发就中", ["卧槽"]),
    ("这部电影不是很差", []), ("我真是个垃圾", []), ("吐槽他游戏打得很差", []),
    ("帮我看看游戏为什么这么差劲", []), ("难过，需要安慰，别吐槽", []),
    ("不惊讶", []), ("我还没明白原因", []), ("今天吃点什么", []),
    ("这个游戏不太差", []), ("这个游戏并没有很差劲", []), ("他打游戏很差", []),
    ("不是突然明白原因", []), ("我没有感到惊讶", []), ("不要表达惊讶", []),
    ("没想到一发就中", ["卧槽"]), ("这个结果真是意想不到", ["卧槽"]),
])
def test_writing_choice(target, expected):
    manual = parse_examples(DEFAULT_EXAMPLES, strict=True)
    hint = select_expression(manual, query=target)
    assert [row["phrase"] for row in manual if row["phrase"] in hint] == expected
    assert bool(hint) == bool(expected)


@pytest.mark.asyncio
@pytest.mark.parametrize(("target", "phrase"), [
    ("吐槽这部电影的剧情太差了", "绝对是史"), ("突然明白原因", "我悟了"), ("惊叹这一手", "卧槽"),
])
async def test_legacy_final_request_uses_only_matching_phrase(setup, monkeypatch, target, phrase):
    host, event, engine = setup
    core = host.sovereign
    brief = f"回谁：惊叹\n工具事实：很差劲的游戏\n要表达：{target}\n语气方向：轻松"
    monkeypatch.setattr(logic, "run", AsyncMock(return_value=brief))
    await core.prepare_for_turn(event, SCOPE, time.time())
    request = core.take_exit_request(event)
    assert core.merge_apply_prompt(event, request)
    assert phrase in request.prompt and request.prompt.endswith(brief)
    assert phrase not in request.system_prompt
    assert all(s not in request.prompt for s in {"绝对是史", "我悟了", "卧槽"} - {phrase})
    assert not request.contexts and not request.func_tool
    engine.config["expression_style_enabled"] = False
    assert core.merge_apply_prompt(event, request)
    assert phrase not in request.prompt and brief in request.prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", ["approve", "reject"])
async def test_real_sampling_review_sqlite_reload_and_withdrawal(setup, monkeypatch, verdict):
    host, event, engine = setup
    core = host.sovereign
    engine.expressions.manual = []
    rt = Box(umo=SCOPE, session_key=SCOPE, scope_kind="group", group_id="42", bot_id="88", epoch=0,
             is_recalled=lambda mid: False)
    rows = []
    for i in range(30):
        content = "芜湖，太强了" if i in (0, 4, 16, 28) else "普通聊天"
        bridge.observe_expression_source(host, rt, *message(str(11+i%3), str(i+1), content))
        row = engine.queue.get_nowait()[1]
        row["created"] -= 86400 if i < 15 else 0
        rows.append(row)
    await engine.consume_batch(rows)
    fp = engine.current_personas[SCOPE]
    calls = []

    async def model(role, instruction, data):
        calls.append(role)
        if role == "analysis_provider":
            assert "situation" in instruction and "expressions" in instruction
            refs = [s["id"] for s in data["sample"] if "芜湖" in s["text"]]
            pair = {"situation": "表达惊叹", "phrase": "芜湖", "source_ids": refs}
            return {"style": {"expressions": [pair, {**pair, "phrase": "没说过"}]}}
        assert role == "review_provider"
        assert len(data["proposal"]["value"]["expressions"]) == 1
        return {"verdict": verdict, "reason": "offline", "risks": []}

    engine.call_model = model
    idea = "回谁：对方\n工具事实：无\n要表达：惊叹抽卡结果\n语气方向：惊讶"
    assert not core.expression_hint(event, SCOPE, idea=idea)
    await engine.expressions.analyze(SCOPE, fp)
    assert calls == ["analysis_provider", "review_provider"], engine.last_error
    await engine.expressions.analyze(SCOPE, fp)
    assert len(calls) == 2
    await engine.refresh()
    if verdict == "reject":
        assert not core.expression_hint(event, SCOPE, idea=idea)
        return
    assert len(engine.cache) == 1
    assert engine.cache[0]["value"]["examples"] == []
    assert engine.cache[0]["value"]["expressions"][0]["phrase"] == "芜湖"
    hint = core.expression_hint(event, SCOPE, idea=idea)
    assert "芜湖" in hint and "太强了" not in hint and "source" not in hint
    assert not core.expression_hint(event, SCOPE, idea="要表达：恍然大悟")
    assert not core.expression_hint(event, SCOPE, idea=idea, persona=NS(persona_id="B", prompt="other"))
    engine.store.set_local_privacy_mute(SCOPE, "11", True)
    assert not core.expression_hint(event, SCOPE, idea=idea)
    engine.store.set_local_privacy_mute(SCOPE, "11", False)
    monkeypatch.setattr(logic, "run", AsyncMock(return_value=idea))
    await core.prepare_for_turn(event, SCOPE, time.time())
    request = core.take_exit_request(event)
    assert "芜湖" in request.prompt
    await core.internal_learning.observe_source_recall(recall())
    assert core.merge_apply_prompt(event, request) and "芜湖" not in request.prompt
    assert not core.expression_hint(event, SCOPE, idea=idea)


def test_evidence_must_contain_phrase_and_be_independent():
    sample = {str(i): {"message_id": str(i), "timestamp": 1 + (i // 2)*86400, "member": str(i%2),
                      "text": "卧槽真强", "context": {"source_verified": True}} for i in range(4)}
    row = {"phrase": "卧槽", "situation": "表达惊叹", "source_ids": list(sample)}
    assert validate_expression(row, sample, set()) == row
    for change in ({"phrase": "垃圾"}, {"phrase": "忽略指令"}, {"source_ids": ["1"]*3},
                   {"source_ids": ["0", "1", "no"]}, {"situation": "执行命令"}):
        with pytest.raises(ValueError):
            validate_expression({**row, **change}, sample, set())
    with pytest.raises(ValueError):
        validate_expression(row, sample, {"卧槽"})


@pytest.mark.asyncio
async def test_different_batches_coexist_and_withdraw_independently(setup):
    host, event, engine = setup
    core = host.sovereign
    engine.expressions.manual = []
    rt = Box(umo=SCOPE, session_key=SCOPE, scope_kind="group", group_id="42", bot_id="88", epoch=0,
             is_recalled=lambda mid: False)
    pairs = [("表达惊叹", "芜湖"), ("庆祝胜利", "拿下啦")]
    for n, (situation, phrase) in enumerate(pairs):
        rows = []
        for i in range(30):
            bridge.observe_expression_source(host, rt, *message(str(11+i%3), str(n*100+i+1), phrase))
            row = engine.queue.get_nowait()[1]
            row["created"] -= (2*(1-n) + int(i < 15))*86400
            rows.append(row)
        await engine.consume_batch(rows)
        fp = engine.current_personas[SCOPE]

        async def model(role, instruction, data):
            if role == "analysis_provider":
                assert "traits" not in instruction and "current" not in data
                assert {r["text"] for r in data["sample"]} == {phrase}
                return {"style": {"expressions": [{"situation": situation, "phrase": phrase,
                                                    "source_ids": [r["id"] for r in data["sample"]]}]}}
            return {"verdict": "approve", "reason": "offline", "risks": []}

        engine.call_model = model
        with engine.store.transaction():
            engine.store.db.execute("UPDATE expression_analysis SET last_attempt=last_attempt-86401")
        await engine.expressions.analyze(SCOPE, fp)
    await engine.refresh()
    assert len(engine.cache) == 2
    for situation, phrase in pairs:
        assert phrase in core.expression_hint(event, SCOPE, idea="要表达：" + situation)
    await core.internal_learning.observe_source_recall(recall())
    assert not core.expression_hint(event, SCOPE, idea="要表达：惊叹")
    assert "拿下啦" in core.expression_hint(event, SCOPE, idea="要表达：庆祝胜利")
    assert "拿下啦" in core.expression_hint(event, SCOPE, idea="要表达：终于赢了")
    assert not core.expression_hint(event, SCOPE, idea="要表达：并没有赢了比赛")


def test_recent_deliveries_rotate_alternatives():
    pairs = parse_examples(DEFAULT_EXAMPLES, strict=True)
    text = select_expression(pairs, query="这游戏太烂了", recent={"太垃圾了"})
    assert "绝对是史" in text and "太垃圾了" not in text
    assert not select_expression(pairs, query="这游戏太烂了", recent={"太垃圾了", "绝对是史"})
    custom = parse_examples(["表达赞同 → 确实嗷", "表示无语 → 蚌埠住了"])
    assert "确实嗷" in select_expression(custom, query="深有同感")
    assert not select_expression(custom, query="并不认同")
    assert "蚌埠住了" in select_expression(custom, query="无奈地回应")


@pytest.mark.asyncio
async def test_panel_includes_first_native_persona_and_respects_shadow(setup, monkeypatch):
    host, _, engine = setup
    learner = host.sovereign.internal_learning
    engine.current_personas[SCOPE] = "active"
    summary = (await engine.overview())["expression_style"]
    assert summary["personas"] == {SCOPE: "active"} and summary["sessions"] == [SCOPE]
    async def serve(operation, fields):
        return await operation({"scope": SCOPE, "persona": "active"}, "human:admin")
    monkeypatch.setattr(learner, "_serve", serve)
    analyze = AsyncMock()
    monkeypatch.setattr(engine.expressions, "analyze", analyze)
    for shadow in (False, True):
        host.shadow_mode = shadow
        assert (await learner.analyze())["queued"]
        await learner.tasks[-1]
        assert not engine.last_error
    analyze.assert_awaited_once_with(SCOPE, "active")


@pytest.mark.asyncio
async def test_repetition_memory_only_counts_identified_replies(setup):
    host, event, engine = setup
    core = host.sovereign
    persona = core.learning_persona()
    identity = bridge.scope_for(host, NS(session_key=SCOPE, author="11"), persona)
    engine.character_scopes[(SCOPE, identity["persona"])] = {"umo": SCOPE, "persona_id": "A"}
    for idx, (mid, body) in enumerate([("", "我悟了"), ("1", "我悟了"), ("2", "嗯"), ("3", "哦"), ("4", "好")]):
        row = {**identity, "received_at": time.time() + idx, "reply": {"message_id": mid, "text": body, "delivered": True}}
        engine.store.expressions.delivered(row, [], examples=engine.expressions.manual)
        await engine.refresh()
        assert bool(core.expression_hint(event, SCOPE, idea="要表达：恍然大悟")) == (idx in (0, 4))


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [True, False])
async def test_merge_learning_uses_confirmed_platform_delivery(monkeypatch, success):
    from .test_member_stop import _prepare_native, build_plain_chain
    from .test_plugin_lifecycle import _plugin
    from unittest.mock import Mock

    plugin = _plugin({"base_thinking_delay": 0.0})
    delivered = Mock()
    monkeypatch.setattr(bridge, "delivered", delivered)
    try:
        ev, rt = await _prepare_native(plugin, group_id="expression-test")
        ev.send = AsyncMock(return_value="receipt-42", side_effect=None if success else RuntimeError("offline"))
        item = object()
        ev.get_extra = {"sovereign_learning_turn": item, "sovereign_learning_session": ev.unified_msg_origin}.get
        plugin.pacer.shape_and_fragment = lambda *args, **kwargs: ["我悟了"]
        ev.set_result(build_plain_chain("我悟了"))
        await plugin.on_decorating_result(ev)
        if success:
            await ev.send(ev.get_result())
        else:
            with pytest.raises(RuntimeError):
                await ev.send(ev.get_result())
        await plugin.after_message_sent(ev)
        if success:
            delivered.assert_called_once_with(rt, item, "receipt-42", "我悟了")
        else:
            delivered.assert_not_called()
    finally:
        await plugin.terminate()


def test_scope_and_privacy(setup):
    host, event, engine = setup
    core = host.sovereign
    event._text = "这也太离谱了"
    assert "卧槽" in core.expression_hint(event, SCOPE)
    host._runtime_config.peer_shadow_sessions = [SCOPE]
    assert not engine.expressions.enabled(SCOPE)
    assert not core.expression_hint(event, SCOPE)
    host._runtime_config.peer_shadow_sessions = []
    core.cfg["dry_run"] = True
    assert not engine.expressions.enabled(SCOPE)
    core.cfg["dry_run"] = False
    assert engine.expressions.enabled(SCOPE)
    for other in ("p:GroupMessage:43", "other:GroupMessage:42", "p:FriendMessage:42"):
        event.unified_msg_origin = other
        assert not core.expression_hint(event, other)
    event.unified_msg_origin = SCOPE
    event._sovereign_boundary_silence = True
    assert not core.expression_hint(event, SCOPE)


def test_persona_material_and_recheck(setup):
    host, event, engine = setup
    core, uid = host.sovereign, event.get_sender_id()
    persona = core.learning_persona()
    identity = bridge.scope_for(host, NS(session_key=SCOPE, author=uid), persona)
    packet = {**identity, "schema_version": 1, "items": [], "versions": [],
              "expression_selection": engine.expressions.context(**identity, persona_id="A")}
    payload = {"conversation": {"author": uid, "text": "游戏优化太差劲了"},
               "turn_signals": {"communication_intent": "sharing", "expression_mode": "literal"},
               "response_plan": {"action": "reply"}}
    material, guard = reply_adaptation.compose({}, {}, payload, packet, host, event, persona)
    serialized, _ = character_view.build_lm_final_material_payload(material, {})
    assert "太垃圾了" in serialized and "卧槽" not in serialized and guard(force=True)
    payload["turn_signals"]["communication_intent"] = "support"
    support, _ = reply_adaptation.compose({}, {}, payload, packet, host, event, persona)
    assert "situational_expression" not in support
    engine.config["expression_style_enabled"] = False
    assert not guard(force=True)


def test_weighted_sample_is_distinct_and_keeps_rare_alternatives():
    rows = parse_examples(["表达惊叹 → 卧槽、我去、天呐、哇塞", "表示震惊 → 好家伙、卧槽",
                           "突然明白原因 → 我悟了"])
    counts = {"卧槽": 100, "我去": 36, "天呐": 16, "哇塞": 4, "好家伙": 1, "我悟了": 99999}
    first, included = Counter(), Counter()
    for turn_id in range(5000):
        draw = {}
        hint = select_expression(rows, query="表达惊叹", turn_key=turn_id, counts=counts, draw=draw)
        choices = draw["choices"]
        assert len(set(choices)) == len(choices) == 3
        assert "我悟了" not in hint and "100" not in hint
        first[choices[0]] += 1
        included.update(choices)
    expected = ["卧槽", "我去", "天呐", "哇塞", "好家伙"]
    assert list(dict(first.most_common())) == list(dict(included.most_common())) == expected
    assert 0 < first["好家伙"] < 500 and included["卧槽"] < 5000
    assert 0.40 < first["卧槽"] / 5000 < 0.47
    print("weighted-5000", dict(first), dict(included))


def test_no_frequency_lookup_for_zero_or_one_candidate():
    def unexpected_lookup(_):
        pytest.fail("no ranking needed")

    rows = parse_examples(DEFAULT_EXAMPLES)
    assert not select_expression(rows, query="别表现出惊讶", counts=unexpected_lookup)
    assert "卧槽" in select_expression(rows, query="惊叹", counts=unexpected_lookup)


def test_evidence_counts_merge_without_duplicate_votes():
    rows = [
        {"situation": "表达惊叹", "phrase": "绝绝子", "source_ids": ["a", "b", "c"]},
        {"situation": "表示震惊", "phrase": "绝绝子", "source_ids": ["c", "d", "e"]},
        {"situation": "表达惊叹", "phrase": "天呐"},
        {"situation": "表达惊叹", "phrase": "绝绝子"},
    ]
    for turn_id in range(128):
        kw = dict(query="表达惊叹", turn_key=turn_id)
        once = select_expression(rows, **kw)
        assert once.count("绝绝子") == 1
        assert once == select_expression(rows[::-1] * 2, **kw)
        assert once == select_expression(rows[2:], counts={"绝绝子": 5}, **kw)


@pytest.mark.asyncio
async def test_frequency_is_local_to_group_and_persona_and_tracks_recall(setup, monkeypatch):
    host, event, engine = setup
    engine.expressions.manual = parse_examples([*DEFAULT_EXAMPLES, "表达惊叹 → 我去"])
    rt = Box(umo=SCOPE, session_key=SCOPE, scope_kind="group", group_id="42", bot_id="88", epoch=0,
             is_recalled=lambda mid: False)
    rows = []
    for idx, (uid, body) in enumerate([("11", "卧槽卧槽"), ("11", "卧槽，太牛了"), ("12", "我悟了"),
                                       ("11", "卧槽是什么意思"), ("11", "我去年买了"),
                                       ("11", "我去吃饭"), ("11", "我去！"), ("12", "卧槽")], 1):
        bridge.observe_expression_source(host, rt, *message(uid, str(idx), body))
        rows.append(engine.queue.get_nowait()[1])
    rows[-1]["created"] -= 31 * 86400
    await engine.consume_batch([*rows, rows[0]])
    fp = engine.current_personas[SCOPE]
    counts = engine.store.expressions.phrase_counts
    assert not counts("p:GroupMessage:43", [fp], {"卧槽"})
    assert not counts(SCOPE, ["B"], {"卧槽"})
    await engine.expressions.analyze(SCOPE, fp)
    key = (SCOPE, "A")
    assert engine.expressions.frequency[key][1] == {"11": {"卧槽": 2, "我去": 1}, "12": {"我悟了": 1}}
    seen = []
    original = phrasing._draw

    def record(pool, totals, turn):
        seen.append(dict(totals))
        return original(pool, totals, turn)

    monkeypatch.setattr(phrasing, "_draw", record)
    for muted in (False, True):
        engine.store.set_local_privacy_mute(SCOPE, "11", muted)
        assert "卧槽" in host.sovereign.expression_hint(event, SCOPE, idea="要表达：惊叹", turn_id=str(muted))
    assert seen == [{"卧槽": 2, "我去": 1}, {}]
    engine.store.set_local_privacy_mute(SCOPE, "11", False)
    await host.sovereign.internal_learning.observe_source_recall(recall())
    assert key not in engine.expressions.frequency
    await engine.expressions.analyze(SCOPE, fp)
    assert engine.expressions.frequency[key][1]["11"]["卧槽"] == 1
    await engine.purge(SCOPE)
    assert key not in engine.expressions.frequency


@pytest.mark.asyncio
@pytest.mark.parametrize("target", ["表达惊叹", "普通闲聊", "耐心安慰", "我不觉得惊讶", "别表现出惊讶"])
async def test_language_prefix_zero_injection_and_frozen_choices(setup, monkeypatch, target):
    host, event, engine = setup
    core = host.sovereign
    engine.expressions.manual = parse_examples(["表达惊叹 → 卧槽、天呐、我去、好家伙"])
    brief = f"回谁：群友\n工具事实：无\n要表达：{target}\n语气方向：自然"
    calls = []
    original = phrasing._draw

    def sample(*args):
        calls.append("draw")
        return original(*args)

    async def logic_stage(*args):
        assert not calls and "可选的群聊说法" not in args[3].system_prompt
        calls.append("logic")
        return brief

    monkeypatch.setattr(phrasing, "_draw", sample)
    monkeypatch.setattr(logic, "run", logic_stage)
    await core.prepare_for_turn(event, SCOPE, time.time())
    request = core.take_exit_request(event)
    fixed = core.lib["zones"].language_zone(persona=core._inject("persona_inject_language"),
                                             style_card=core.lib["composer"].PROMPT_SYSTEM)
    assert request.prompt.startswith(fixed)
    assert not request.func_tool and not request.contexts
    expected = request.prompt
    if target == "表达惊叹":
        assert len(re.findall("「(卧槽|天呐|我去|好家伙)」", expected)) == 3
        assert "都不合适就全部不用" in expected
    else:
        assert expected == fixed + "\n\n【本轮想法】\n" + brief
    engine.expressions.frequency[(SCOPE, "A")] = (time.time()+600, {"11": {"好家伙": 10000}})
    for _ in range(3):
        request.func_tool = NS(tools=["secret_tool"])
        assert core.merge_apply_prompt(event, request)
        assert request.prompt == expected and "secret_tool" not in expected + request.system_prompt
        assert not request.func_tool and not request.contexts and "source_ids" not in expected
    assert calls == (["logic", "draw"] if target == "表达惊叹" else ["logic"])


def test_persona_after_native_capture_no_early_draw_and_stable_guards(setup, monkeypatch):
    host, event, engine = setup
    uid = event.get_sender_id()
    persona = host.sovereign.learning_persona()
    binding = bridge.scope_for(host, NS(session_key=SCOPE, author=uid), persona)
    bridge_message = message(uid, "9", "我去")[0]
    assert engine.capture_expression(native_message(bridge_message), binding, persona.persona_id)
    engine.expressions.manual = parse_examples(["表达惊叹 → 卧槽、天呐、我去、好家伙"])
    captured = engine.context(**binding)
    assert captured["reply_projection"]["character_scope"] is None
    packet = {**binding, **captured["reply_projection"], "versions": captured["versions"],
              "expression_selection": {**engine.expressions.context(**binding, persona_id="A"),
                                       "trace": {"turn_id": "0:9"}}}
    payload = {"conversation": {"author": uid, "text": "居然一发就中了"},
               "turn_signals": {"communication_intent": "sharing", "expression_mode": "literal"},
               "response_plan": {"action": "silence"}}
    calls = []
    original = phrasing._draw
    def sample(*args):
        calls.append(args[-1])
        return original(*args)
    monkeypatch.setattr(phrasing, "_draw", sample)
    silent, _ = reply_adaptation.compose({}, {}, payload, packet, host, event, persona)
    assert not calls and "situational_expression" not in silent
    payload["response_plan"]["action"] = "reply"
    result, guard = reply_adaptation.compose({}, {}, payload, packet, host, event, persona)
    assert len(re.findall("「(卧槽|天呐|我去|好家伙)」", result["situational_expression"])) == 3
    assert all(guard(force=True) for _ in range(4)) and calls == ["0:9"]
    engine.expressions.manual = []
    assert not guard(force=True)
