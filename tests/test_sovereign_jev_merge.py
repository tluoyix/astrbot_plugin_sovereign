"""合并回归：门控 + 统御核心 jev 模型 = 一条链。

原来两套判定并联：统御核心用 LLM 闭卷问卷判「该不该接」，统御用手写规则判同一件事。
现在问卷接进统御的链，规则退成免费预否决 + 兜底，概率墙只收到一个先验。

这里钉住四件事：
1. 确定性墙（模式/冷却/能量）与 judge 的判决完全一致——拆出 precheck 没改语义。
2. 问卷只在墙放行之后才买；冷却挡掉、被点名、rules 档都不该花这次调用。
3. 模型意见真的进了概率墙（prior = 模型 weight），而且只判一次。
4. 问卷失败一律退回规则，这轮照样能说话，但账上必须看得出降级。
"""

from __future__ import annotations

import json
import time
import types

import pytest

from astrbot_plugin_sovereign.core.sovereign import gate as gate_mod
from astrbot_plugin_sovereign.core.sovereign import jev, jev_bridge, route
from astrbot_plugin_sovereign.core.sovereign import runtime as rt

UMO = "助手:GroupMessage:200000002"


# ---------------------------------------------------------------- 问卷合成
def _questions_from(system_prompt: str, prompt: str) -> dict:
    """从真实 payload 里还原问卷，而不是在测试里另抄一份题目。

    题目变了这里就取不到，parse_answers 会整份作废 → 测试红，而不是悄悄假绿。
    """
    questions = dict(json.loads(prompt).get("questions") or {})
    marker = '{"static_context"'
    index = system_prompt.find(marker)
    if index >= 0:
        static = json.loads(system_prompt[index:])
        questions.update(static.get("questions") or {})
    return questions


def _answers(questions: dict, *, action="reply", join=0.9, confidence=0.9,
             length="brief", state="casual", reason="open_group_topic") -> str:
    picks = {"action": action, "length": length, "state": state,
             "reason": reason, "completion": "complete"}
    out = {}
    for qid, spec in questions.items():
        if spec["type"] == "noul":
            out[qid] = {"type": "noul", "noul": join}
            continue
        keys = list(spec["criteria"])
        chosen = picks.get(qid, keys[0])
        if chosen not in keys:
            chosen = keys[0]
        others = [k for k in keys if k != chosen]
        probabilities = {chosen: 0.9}
        for key in others:
            probabilities[key] = round(0.1 / max(1, len(others)), 6)
        out[qid] = {"type": spec["type"], "choice": chosen,
                    "confidence": confidence, "probabilities": probabilities}
    return json.dumps({"answers": out}, ensure_ascii=False)


class _ModelContext:
    """只实现统御真正会碰的两个接缝。get_using_provider 返回 None，
    逼着问卷走 llm_generate 那条路——和群里配了 jev_provider_id 时一样。"""

    def __init__(self, *, fail=False, **answer_kwargs):
        self.calls: list = []
        self.fail = fail
        self.answer_kwargs = answer_kwargs

    def get_using_provider(self, *_args, **_kwargs):
        return None

    async def llm_generate(self, *, chat_provider_id=None, prompt=None,
                           system_prompt=None, max_tokens=None):
        self.calls.append({"provider": chat_provider_id, "max_tokens": max_tokens})
        if self.fail:
            raise RuntimeError("provider_down")
        questions = _questions_from(system_prompt, prompt)
        return types.SimpleNamespace(
            completion_text=_answers(questions, **self.answer_kwargs)
        )


class _Event:
    def __init__(self, text, components=()):
        self._text = text
        self._components = list(components)
        self.unified_msg_origin = UMO
        self._extras: dict = {}
        self._stopped = False
        self.call_llm = False

    def should_call_llm(self, value):
        self.call_llm = bool(value)

    def get_message_str(self):
        return self._text

    def get_messages(self):
        return list(self._components)

    def get_sender_id(self):
        return "user_1"

    def get_sender_name(self):
        return "阿岚"

    def get_self_id(self):
        return "bot_42"

    def set_extra(self, key, value):
        self._extras[key] = value

    def get_extra(self, key, default=None):
        return self._extras.get(key, default)

    def stop_event(self):
        self._stopped = True

    def is_stopped(self):
        return self._stopped


@pytest.fixture
def build(tmp_path, monkeypatch):
    monkeypatch.setattr(rt, "STATE_PATH", tmp_path / "sovereign_state.json")
    monkeypatch.setattr(rt, "ADJ_LOG", tmp_path / "adj.log")

    def _build(context=None, **cfg):
        conf = {f"sovereign_{k}": v for k, v in cfg.items()}
        conf.setdefault("sovereign_jev_provider_id", "test-model")
        conf.setdefault("sovereign_persona_text", "你是助手，说话简短。")
        return rt.SovereignCore(context if context is not None else _ModelContext(), conf)

    return _build


def _crowd(core):
    """三个不同的人各说一句：开放话题，规则层不会预否决。"""
    now = time.time()
    for index, name in enumerate(("阿岚", "小夏", "长舌")):
        core._ledger.add(UMO, text=f"第{index}句", sender_id=str(index),
                         sender_name=name, ts=now - 30 + index * 5)


def _full_energy(core):
    now = time.time()
    state = core.rt.state(UMO, now)
    state.energy.value = 100.0
    state.energy.last_ts = now
    state.last_spoke_ts = 0.0


def _at_me():
    obj = type("At", (), {})()
    obj.qq = "bot_42"
    obj.name = "助手"
    return obj


async def _run(core, event):
    async for _ in core.adjudicate(event):
        pass


def _spy_exit(core, monkeypatch):
    """B0：判决权威在本地门控；单测里统御 verdict 是输入。记录放行轮的 intent。"""
    seen: list = []
    orig = core.adjudicate

    async def _wrap(event):
        async for item in orig(event):
            yield item
        verdict = event.get_extra("sovereign_verdict") or {}
        if verdict.get("speak"):
            seen.append(event.get_extra("sovereign_intent"))

    monkeypatch.setattr(core, "adjudicate", _wrap)
    return seen


def _spy_judge(core, monkeypatch):
    """记下 judge 收到的 prior，并数它被调了几次。一条链 = 只判一次。"""
    seen: list = []
    original = core.rt.judge

    def _wrapped(umo, now, **kwargs):
        seen.append(kwargs)
        return original(umo, now, **kwargs)

    monkeypatch.setattr(core.rt, "judge", _wrapped)
    return seen


def _log(tmp_path):
    path = tmp_path / "adj.log"
    return path.read_text(encoding="utf-8") if path.exists() else ""


# ---------------------------------------------------------------- 1. precheck 语义
@pytest.mark.parametrize("mode", ["off", "shadow", "takeover"])
@pytest.mark.parametrize("energy", [0.0, 15.0, 40.0, 60.0, 100.0])
@pytest.mark.parametrize("idle", [0.0, 3.0, 10.0, 40.0])
@pytest.mark.parametrize("addressed", [False, True])
def test_precheck_agrees_with_judge(mode, energy, idle, addressed):
    """precheck 拒绝时，judge 必须给出同一个判决；放行时 judge 才走到概率墙。"""
    now = 1_800_000_000.0
    runtime = gate_mod.SovereignRuntime(cfg={"mode": mode}, rng=lambda: 0.0)
    state = runtime.state(UMO, now)
    state.energy.value = energy
    state.energy.last_ts = now
    state.last_spoke_ts = now - idle if idle else 0.0

    refused = runtime.precheck(UMO, now, addressed=addressed)
    verdict = runtime.judge(UMO, now, addressed=addressed)
    if refused is not None:
        assert verdict.as_dict() == refused.as_dict(), (mode, energy, idle, addressed)
    else:
        assert verdict.reason not in {
            "mode_off", "cooldown", "energy_floor",
            "energy_below_interject", "energy_too_low_for_open_topic",
        }


def test_precheck_never_rolls_dice():
    """precheck 不掷骰子：同一状态下连问十次，结果必须一模一样。"""
    now = 1_800_000_000.0
    rolls = iter([0.0, 0.99] * 50)
    runtime = gate_mod.SovereignRuntime(cfg={"mode": "takeover"}, rng=lambda: next(rolls))
    state = runtime.state(UMO, now)
    state.energy.value = 90.0
    state.energy.last_ts = now
    first = runtime.precheck(UMO, now)
    for _ in range(9):
        assert runtime.precheck(UMO, now) == first


# ---------------------------------------------------------------- 2. 映射
def _decision(action="reply", length="brief", state="casual", reason="jev_open_group_topic"):
    return types.SimpleNamespace(
        action=action, state=state, length=length, reason_code=reason,
        response_goal="简短接住公开讨论。", target_message_ids=("cur",),
    )


def _answers_dict(confidence=0.9, join=0.9):
    answers = {"action": {"type": "choice", "choice": "reply", "confidence": confidence}}
    if join is not None:
        answers["join"] = {"type": "noul", "noul": join}
    return answers


def test_model_weight_is_confidence_times_join():
    mapped = jev_bridge.map_intent(_decision(), _answers_dict(), text_len=12)
    assert mapped.intent.act == jev.ACT_REPLY
    assert abs(mapped.intent.weight - 0.81) < 1e-9
    assert mapped.intent.source == "model"
    assert mapped.intent.goal == "简短接住公开讨论。"


def test_model_ignore_is_silent_and_carries_no_weight():
    mapped = jev_bridge.map_intent(
        _decision(action="ignore", reason="jev_other_recipient"),
        _answers_dict(), text_len=12,
    )
    assert mapped.intent.silent
    assert mapped.intent.weight == 0.0
    assert mapped.intent.reason == "jev_other_recipient"


def test_detailed_reply_becomes_deep():
    mapped = jev_bridge.map_intent(_decision(length="detailed"), _answers_dict(), text_len=200)
    assert mapped.intent.act == jev.ACT_DEEP
    assert mapped.intent.reply_length == "detailed"


def test_foreign_thread_still_suppresses_model_weight():
    thread = route.Thread(kind=route.THREAD_FOREIGN, pair=("阿岚", "小夏"))
    mapped = jev_bridge.map_intent(_decision(), _answers_dict(), thread=thread, text_len=12)
    assert abs(mapped.intent.weight - 0.81 * jev_bridge.FOREIGN_SCALE) < 1e-9


def test_missing_join_uses_confidence_alone():
    mapped = jev_bridge.map_intent(_decision(), _answers_dict(join=None), text_len=12)
    assert abs(mapped.intent.weight - 0.9) < 1e-9


def test_out_of_range_numbers_are_not_trusted():
    answers = _answers_dict()
    answers["join"]["noul"] = 7.5
    mapped = jev_bridge.map_intent(_decision(), answers, text_len=12)
    assert abs(mapped.intent.weight - 0.9) < 1e-9


# ---------------------------------------------------------------- 3. 一条链
@pytest.mark.asyncio
async def test_model_prior_reaches_the_probability_wall(build, monkeypatch, tmp_path):
    context = _ModelContext()
    core = build(context, mode="takeover", dry_run=False)
    _crowd(core)
    _full_energy(core)
    monkeypatch.setattr(core.rt, "_rng", lambda: 0.0)
    delivered = _spy_exit(core, monkeypatch)
    seen = _spy_judge(core, monkeypatch)

    await _run(core, _Event("那这件事到底该怎么办才好"))

    assert len(context.calls) == 1, "问卷该被问一次，且只一次"
    assert len(seen) == 1, "概率墙只该判一次——两条链并成一条了"
    assert abs(seen[0]["prior"] - 0.81) < 1e-9, seen[0]
    assert len(delivered) == 1
    assert delivered[0].source == "model"
    assert core.jev_model == 1 and core.jev_fallback == 0
    assert "src=model" in _log(tmp_path)


@pytest.mark.asyncio
async def test_model_ignore_stops_the_turn_without_a_roll(build, monkeypatch, tmp_path):
    context = _ModelContext(action="ignore", reason="other_recipient")
    core = build(context, mode="takeover", dry_run=False)
    _crowd(core)
    _full_energy(core)
    monkeypatch.setattr(core.rt, "_rng", lambda: 0.0)
    delivered = _spy_exit(core, monkeypatch)
    seen = _spy_judge(core, monkeypatch)

    await _run(core, _Event("那这件事到底该怎么办才好"))

    assert len(context.calls) == 1
    assert seen == [], "模型判不该接就不该再掷骰子"
    assert delivered == []
    assert "speak=False reason=jev_other_recipient" in _log(tmp_path)


@pytest.mark.asyncio
async def test_cooldown_does_not_buy_a_model_opinion(build, monkeypatch):
    context = _ModelContext()
    core = build(context, mode="takeover", dry_run=False)
    _crowd(core)
    _full_energy(core)
    core.rt.state(UMO, time.time()).last_spoke_ts = time.time() - 2.0
    seen = _spy_judge(core, monkeypatch)

    await _run(core, _Event("那这件事到底该怎么办才好"))

    assert context.calls == [], "冷却挡掉的轮次不该花一次 LLM 调用"
    assert seen == []
    assert core.jev_model == 0


@pytest.mark.asyncio
async def test_low_energy_does_not_buy_a_model_opinion(build, monkeypatch):
    context = _ModelContext()
    core = build(context, mode="takeover", dry_run=False)
    _crowd(core)
    now = time.time()
    state = core.rt.state(UMO, now)
    state.energy.value = 10.0
    state.energy.last_ts = now
    state.last_spoke_ts = 0.0

    await _run(core, _Event("那这件事到底该怎么办才好"))

    assert context.calls == []
    assert core.jev_model == 0


@pytest.mark.asyncio
async def test_addressed_skips_the_questionnaire(build, monkeypatch):
    context = _ModelContext()
    core = build(context, mode="takeover", dry_run=False)
    _crowd(core)
    _full_energy(core)
    delivered = _spy_exit(core, monkeypatch)
    await _run(core, _Event("助手你觉得该怎么办", components=[_at_me()]))

    assert context.calls == [], "被点名没得选，不必花钱问一个必然的答案"
    assert len(delivered) == 1
    assert delivered[0].source == "rules"
    assert delivered[0].weight == 1.0


@pytest.mark.asyncio
async def test_rules_backend_never_calls_the_model(build, monkeypatch):
    context = _ModelContext()
    core = build(context, mode="takeover", dry_run=False, jev_backend="rules")
    _crowd(core)
    _full_energy(core)
    monkeypatch.setattr(core.rt, "_rng", lambda: 0.0)
    delivered = _spy_exit(core, monkeypatch)
    await _run(core, _Event("那这件事到底该怎么办才好"))

    assert context.calls == []
    assert len(delivered) == 1
    assert delivered[0].source == "rules"


# ---------------------------------------------------------------- 4. 兜底
@pytest.mark.asyncio
async def test_provider_failure_falls_back_to_rules(build, monkeypatch, tmp_path):
    context = _ModelContext(fail=True)
    core = build(context, mode="takeover", dry_run=False)
    _crowd(core)
    _full_energy(core)
    monkeypatch.setattr(core.rt, "_rng", lambda: 0.0)
    delivered = _spy_exit(core, monkeypatch)
    await _run(core, _Event("那这件事到底该怎么办才好"))

    assert len(context.calls) == 1
    assert core.jev_fallback == 1 and core.jev_model == 0
    assert len(delivered) == 1, "问卷挂了不该把这轮一起哑掉"
    assert delivered[0].source == "rules"
    assert "jev=fallback" in _log(tmp_path)


@pytest.mark.asyncio
async def test_malformed_answers_fall_back_to_rules(build, monkeypatch, tmp_path):
    class _Garbage(_ModelContext):
        async def llm_generate(self, **kwargs):
            self.calls.append(kwargs)
            return types.SimpleNamespace(completion_text="我觉得该回一句")

    core = build(_Garbage(), mode="takeover", dry_run=False)
    _crowd(core)
    _full_energy(core)
    monkeypatch.setattr(core.rt, "_rng", lambda: 0.0)
    delivered = _spy_exit(core, monkeypatch)
    await _run(core, _Event("那这件事到底该怎么办才好"))

    assert core.jev_fallback == 1
    assert len(delivered) == 1
    assert delivered[0].source == "rules"


@pytest.mark.asyncio
async def test_foreign_hard_veto_runs_before_the_questionnaire(build, monkeypatch, tmp_path):
    """两人转硬否决在问卷之前：不该为一条注定被否决的消息花钱。"""
    context = _ModelContext()
    core = build(context, mode="takeover", dry_run=False)
    now = time.time()
    for index, name in enumerate(("阿岚", "小夏", "阿岚", "小夏")):
        core._ledger.add(UMO, text=f"第{index}句", sender_id=("user_1", "user_2")[index % 2],
                         sender_name=name, ts=now - 40 + index)
    _full_energy(core)

    await _run(core, _Event("那这件事到底该怎么办才好"))

    assert context.calls == []
    assert "verdict=foreign_veto" in _log(tmp_path)


# ---------------------------------------------------------------- 5. 身份证据
def _at_other():
    obj = type("At", (), {})()
    obj.qq = "user_9"
    obj.name = "小夏"
    return obj


def test_ledger_names_never_reach_platform_id_fields():
    """台账的 reply_to/at_names 是昵称，统御核心那两个字段是平台 id，不能混。"""
    from astrbot_plugin_sovereign.core.sovereign.ledger import Ledger

    ledger = Ledger()
    now = time.time()
    ledger.add(UMO, text="你看这个", sender_id="1", sender_name="阿岚",
               ts=now - 30, reply_to="小夏", at_names=("长舌",))
    turn = jev_bridge.build_turn(
        ledger.lines(UMO), text="我也看看", author="2", author_name="小夏",
        session_key=UMO, bot_id="bot_42", now=now, mentions=("user_9",),
    )
    for message in turn.background:
        assert message.reply_to == ""
        assert message.mentioned_users == ()
    assert turn.messages[0].mentioned_users == ("user_9",)


def test_only_real_at_ids_count_as_aimed_elsewhere():
    """@ 别人 vs @ 自己，问卷必须分得清——靠的是 id，不是昵称。"""
    from astrbot_plugin_sovereign.core import jev_decision as jd

    now = time.time()
    kwargs = dict(text="你看这个", author="1", author_name="阿岚",
                  session_key=UMO, bot_id="bot_42", now=now)
    other = jev_bridge.build_turn([], mentions=("user_9",), **kwargs)
    me = jev_bridge.build_turn([], mentions=("bot_42",), **kwargs)
    none = jev_bridge.build_turn([], **kwargs)
    assert jd._aimed_only_at_others(other) is True
    assert jd._aimed_only_at_others(me) is False
    assert jd._aimed_only_at_others(none) is False


def test_at_ids_reads_qq_not_nickname(build):
    core = build()
    assert core._at_ids(_Event("你看这个", components=[_at_other(), _at_me()])) == ("user_9", "bot_42")
    assert core._at_ids(_Event("随便说说")) == ()


class _WobblyContext(_ModelContext):
    """action 置信度低于门槛，但概率分布仍然偏向回应——正好落在低置信度救济那条路上。"""

    async def llm_generate(self, *, chat_provider_id=None, prompt=None,
                           system_prompt=None, max_tokens=None):
        self.calls.append({"provider": chat_provider_id})
        questions = _questions_from(system_prompt, prompt)
        payload = json.loads(_answers(questions, action="reply"))
        payload["answers"]["action"]["confidence"] = 0.45
        return types.SimpleNamespace(completion_text=json.dumps(payload, ensure_ascii=False))


@pytest.mark.asyncio
async def test_real_at_to_another_member_vetoes_the_turn(build, monkeypatch, tmp_path):
    """真 @ 了别人：平台证据直接否决，模型的正面意见和低置信度救济都绕不过去。"""
    context = _WobblyContext()
    core = build(context, mode="takeover", dry_run=False)
    _crowd(core)
    _full_energy(core)
    monkeypatch.setattr(core.rt, "_rng", lambda: 0.0)
    delivered = _spy_exit(core, monkeypatch)
    seen = _spy_judge(core, monkeypatch)

    await _run(core, _Event("小夏你看这个到底怎么办", components=[_at_other()]))

    assert len(context.calls) == 1
    assert seen == [] and delivered == []
    assert "speak=False reason=jev_platform_other_recipient" in _log(tmp_path)


@pytest.mark.asyncio
async def test_same_answers_without_an_at_still_get_the_rescue(build, monkeypatch):
    """同一份答案，没有 @ 别人时救济照旧生效——证明差别来自 id，不是别的东西。"""
    context = _WobblyContext()
    core = build(context, mode="takeover", dry_run=False)
    _crowd(core)
    _full_energy(core)
    monkeypatch.setattr(core.rt, "_rng", lambda: 0.0)
    delivered = _spy_exit(core, monkeypatch)
    seen = _spy_judge(core, monkeypatch)

    await _run(core, _Event("那这件事到底该怎么办才好"))

    assert len(seen) == 1
    assert abs(seen[0]["prior"] - 0.45 * 0.9) < 1e-9, seen[0]
    assert len(delivered) == 1
    assert delivered[0].reason == "jev_low_confidence_acknowledged"