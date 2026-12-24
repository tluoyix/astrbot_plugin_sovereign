"""Regression cases migrated from the five Sovereign standalone checks."""

import asyncio
import json
from pathlib import Path

import pytest


def test_jev_standalone_contract():
    from astrbot_plugin_sovereign.core.sovereign.jev import (
        ACT_DEEP,
        ACT_LIGHT,
        ACT_REPLY,
        ACT_SILENT,
        DEFAULT_TARGET,
        LONG_TEXT_LEN,
        judge,
    )

    from collections import namedtuple

    Line = namedtuple("Line", "text sender_name is_self")

    def mk(*rows):
        return [Line(t, n, s) for t, n, s in rows]

    # 1) 被点名：必须接，权重拉满
    it = judge([], text="随便", addressed=True)
    assert it.act == ACT_REPLY and it.reason == "addressed" and it.weight == 1.0
    assert it.wants_floor is True

    # 2) 空消息
    assert judge([], text="   ").act == ACT_SILENT
    assert judge([], text="").reason == "empty"

    # 3) 纯媒体
    assert judge([], text="[图片]").reason == "media_only"
    assert judge([], text="[ComponentType.Poke]").act == ACT_SILENT

    # 4) 自说自话：连着两句自己说的，第三句不接
    hist = mk(("嗯", "阿岚", False), ("这样啊", "我", True), ("那行", "我", True))
    it = judge(hist, text="还是我")
    assert it.reason == "talking_to_myself", it.one_line()

    # 5) 但自说自话时被问到还是要答
    it = judge(hist, text="你在说什么？")
    assert it.act == ACT_REPLY and it.reason == "question"

    # 6) 附和词
    assert judge([], text="哈哈").reason == "filler"
    assert judge([], text="嗯").act == ACT_SILENT

    # 7) 太短的陈述
    assert judge([], text="啊").act == ACT_SILENT
    assert judge([], text="走").reason == "too_short"

    # 8) 问句
    it = judge([], text="这个怎么弄")
    assert it.act == ACT_REPLY and it.reason == "question"
    assert judge([], text="有人吗").act == ACT_REPLY

    # 9) 长段
    long_text = "今天把那个调度器重写了一遍，顺手把超时也改了。" * 4
    it = judge([], text=long_text)
    assert len(long_text) >= LONG_TEXT_LEN, len(long_text)
    assert it.act == ACT_DEEP and it.reason == "long_turn"
    assert it.weight == 0.7

    # 10) 普通闲聊：轻插
    it = judge([], text="刚吃完饭")
    assert it.act == ACT_LIGHT and it.reason == "ambient"
    assert 0 < it.weight < 1

    # 11) target 指向最近说话的人
    hist2 = mk(("阿岚说了一句", "阿岚", False), ("我说一句", "我", True))
    it = judge(hist2, text="阿岚你怎么看")
    assert it.target == "阿岚", it.target
    it2 = judge(hist2, text="这个怎么看")
    assert it2.target == DEFAULT_TARGET

    # 11b) 两人转：闲聊权重被压低
    from collections import namedtuple as _nt
    Thread = _nt("Thread", "foreign pair")
    t_foreign = Thread(True, ("阿岚", "小夏"))
    it = judge([], text="刚吃完饭", thread=t_foreign)
    assert it.act == ACT_LIGHT and it.reason.startswith("foreign_thread"), it.one_line()
    assert it.weight == 0.2

    # 11c) 两人转里的问句也要克制，但不能当成没问
    it = judge([], text="这个怎么弄", thread=t_foreign)
    assert it.act == ACT_REPLY and it.reason == "question_but_foreign", it.one_line()
    assert abs(it.weight - 0.9 * 0.4) < 1e-9

    # 11d) 不是两人转时不受影响
    it = judge([], text="刚吃完饭", thread=Thread(False, ()))
    assert it.reason == "ambient" and it.weight == 0.5

    # 12) silent 不该走能量门槛
    assert judge([], text="[图片]").wants_floor is False
    assert judge([], text="[图片]").silent is True


def test_route_standalone_contract():
    from astrbot_plugin_sovereign.core.sovereign.route import (
        THREAD_ADJACENT,
        THREAD_FOREIGN,
        THREAD_MINE,
        THREAD_OPEN,
        classify,
    )

    from collections import namedtuple

    Line = namedtuple("Line", "text sender_name is_self")

    def mk(*rows):
        return [Line(t, n, s) for t, n, s in rows]

    NAMES = ("助手", "小助")

    # 1) 点名
    t = classify([], text="助手 你怎么看", self_names=NAMES)
    assert t.kind == THREAD_MINE and t.reason == "named"
    # 别名也算
    assert classify([], text="小助在吗", self_names=NAMES).kind == THREAD_MINE

    # 2) 我最近在线上
    hist = mk(("我说一句", "我", True), ("你说什么", "阿岚", False))
    t = classify(hist, text="随便说说")
    assert t.kind == THREAD_ADJACENT and t.reason == "i_was_there"
    assert t.self_recent == 1

    # 3) 窗口外的自己不算
    far = mk(*([("很久以前", "我", True)] + [("之后", "阿岚", False)] * 6))
    # 我自己被挤出 5 条窗口，且下面两人转不成立（阿岚单人）
    t = classify(far, text="插一句", mine_window=5)
    assert t.kind == THREAD_OPEN, t.one_line()

    # 4) 两人转：两个人交替说了三轮，我是外人
    duel = mk(
        ("你昨天那个", "阿岚", False),
        ("嗯我改完了", "小夏", False),
        ("改的哪块", "阿岚", False),
        ("调度那块", "小夏", False),
        ("为什么改", "阿岚", False),
    )
    t = classify(duel, text="我也想知道")
    assert t.kind == THREAD_FOREIGN and t.reason == "two_party", t.one_line()
    assert t.pair == ("小夏", "阿岚")

    # 5) 三人以上混着说，不算两人转
    crowd = mk(
        ("甲说", "阿岚", False),
        ("乙说", "小夏", False),
        ("丙说", "钟汐", False),
    )
    assert classify(crowd, text="热闹").kind == THREAD_OPEN

    # 6) 两人转里我自己接过话，就变 adjacent
    broke = duel + mk(("我插一句", "我", True), ("嗯", "阿岚", False))
    assert classify(broke, text="再说点").kind == THREAD_ADJACENT

    # 7) 空历史
    assert classify([], text="有人吗").kind == THREAD_OPEN

    # 8) 只说了两轮不够，得三轮
    short = duel[:3]
    assert classify(short, text="x").kind == THREAD_FOREIGN is not None
    two_only = mk(("a", "甲", False), ("b", "乙", False))
    assert classify(two_only, text="x").kind != THREAD_FOREIGN

    # 9) 名字为空的发言不参与配对
    blank = mk(("a", "", False), ("b", "", False), ("c", "", False))
    assert classify(blank, text="x").kind == THREAD_OPEN


def test_gate_standalone_contract():
    from astrbot_plugin_sovereign.core.sovereign.gate import (
        DEFAULTS,
        ENERGY_MAX,
        MODE_OFF,
        MODE_TAKEOVER,
        SovereignRuntime,
        TH_INTERJECT,
        TIMING_DIRECT,
    )

    t0 = 1_800_000_000.0
    UMO = "test:GroupMessage:1"

    # 1) off 模式一律不说
    rt = SovereignRuntime(cfg={"mode": MODE_OFF}, rng=lambda: 0.0)
    rt.on_message(UMO, t0, addressed=True)
    v = rt.judge(UMO, t0, addressed=True)
    assert v.speak is False and v.reason == "mode_off", v.one_line()

    # 2) 点名直通
    rt = SovereignRuntime(cfg={"mode": MODE_TAKEOVER}, rng=lambda: 0.99)
    rt.state(UMO, t0).energy.value = 10.0
    v = rt.judge(UMO, t0, addressed=True)
    assert v.speak is True and v.reason == "addressed", v.one_line()
    assert v.priority == 100.0 and v.timing == TIMING_DIRECT

    # 3) 没点名、能量低于地板 → 拒
    rt = SovereignRuntime(cfg={"mode": MODE_TAKEOVER}, rng=lambda: 0.0)
    rt.state(UMO, t0).energy.value = 15.0
    v = rt.judge(UMO, t0)
    assert v.speak is False and v.reason == "energy_floor", v.one_line()

    # 4) 能量不够插话线：取 energy_floor 与 TH_INTERJECT 之间，别写死数值
    rt.state(UMO, t0).energy.value = (DEFAULTS["energy_floor"] + TH_INTERJECT) / 2
    v = rt.judge(UMO, t0)
    assert v.speak is False and v.reason == "energy_below_interject", v.one_line()

    # 5) 能量过线 + 骰子命中 → 说
    rt.state(UMO, t0).energy.value = 90.0
    rt2 = SovereignRuntime(cfg={"mode": MODE_TAKEOVER}, rng=lambda: 0.0)
    rt2.state(UMO, t0).energy.value = 90.0
    v = rt2.judge(UMO, t0)
    assert v.speak is True and v.reason == "interject", v.one_line()
    # 期望值按常量算，调 TH_INTERJECT / floor / cap 时不用回来改数字
    _lo = DEFAULTS["interject_probability_floor"]
    _hi = DEFAULTS["interject_probability_cap"]
    _expect = _lo + (_hi - _lo) * (90.0 - TH_INTERJECT) / (ENERGY_MAX - TH_INTERJECT)
    assert abs(v.probability - _expect) < 1e-9, (v.probability, _expect)

    # 6) 骰子未命中 → 不说，但理由要区分开
    rt3 = SovereignRuntime(cfg={"mode": MODE_TAKEOVER}, rng=lambda: 0.999)
    rt3.state(UMO, t0).energy.value = 90.0
    v = rt3.judge(UMO, t0)
    assert v.speak is False and v.reason == "interject_missed", v.one_line()

    # 7) 冷却压过一切，包括点名
    rt4 = SovereignRuntime(cfg={"mode": MODE_TAKEOVER}, rng=lambda: 0.0)
    st = rt4.state(UMO, t0)
    st.energy.value = 95.0
    st.last_spoke_ts = t0 - 3.0
    v = rt4.judge(UMO, t0, addressed=True)
    assert v.speak is False and v.cooled is True, v.one_line()
    # 3 秒后够 addressed_gap(6s)? 不够；再等 4 秒才放开
    assert rt4.judge(UMO, t0 - 3.0 + 7.0, addressed=True).speak is True

    # 8) 多会话隔离
    rt5 = SovereignRuntime(cfg={"mode": MODE_TAKEOVER}, rng=lambda: 0.0)
    rt5.state("a", t0).energy.value = 10.0
    rt5.state("b", t0).energy.value = 95.0
    assert rt5.judge("a", t0).speak is False
    assert rt5.judge("b", t0).speak is True
    assert rt5.state("a", t0).energy.value == 10.0

    # 9) 落盘 / 恢复，且停机期间结算衰减
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "state.json"
        rt6 = SovereignRuntime(
            cfg={"mode": MODE_TAKEOVER, "persist_every": 1}, store_path=path
        )
        rt6.state(UMO, t0).energy.value = 80.0
        rt6.state(UMO, t0).energy.last_ts = t0
        rt6.save(t0)
        assert path.exists()

        rt7 = SovereignRuntime(cfg={"mode": MODE_TAKEOVER}, store_path=path)
        # 恢复按「现在」结算，80 不会原样回来
        restored = rt7.state(UMO).energy.peek()
        assert restored <= 80.0, restored

    # 10) 坏文件不抛，回落到空状态
    with tempfile.TemporaryDirectory() as tmpdir:
        path = Path(tmpdir) / "bad.json"
        path.write_text("{not json", encoding="utf-8")
        rt8 = SovereignRuntime(cfg={"mode": MODE_TAKEOVER}, store_path=path)
        assert rt8.state(UMO).energy.value > 0

    # 11) 发言扣能回写
    rt9 = SovereignRuntime(cfg={"mode": MODE_TAKEOVER}, rng=lambda: 0.0)
    rt9.state(UMO, t0).energy.value = 95.0
    before = rt9.state(UMO, t0).energy.value
    spent = rt9.on_spoke(UMO, t0, 30)
    assert spent > 0 and rt9.state(UMO, t0).energy.value < before

    # 12) 非法 mode 归 off
    rt10 = SovereignRuntime(cfg={"mode": "乱写"})
    assert rt10.cfg["mode"] == MODE_OFF


@pytest.mark.asyncio
async def test_planner_standalone_contract():
    from astrbot_plugin_sovereign.core.sovereign.planner import (
        MAX_LINE_CHARS,
        MAX_PERSONA_CHARS,
        MAX_RECENT_LINES,
        PERSONA_HEADER,
        build_user_prompt,
        extract_json,
        plan,
    )

    # 1) 正常产出
    async def ok_call(system, user, max_tokens):
        assert "只输出一个 JSON 对象" in system
        assert "只判断这一轮的开口时机、对象、态度和边界" in user
        return json.dumps(
            {
                "timing": "light",
                "target": "阿岚",
                "stance": "不站队，只说看到的事实",
                "entry": "从他说的一半开始接",
                "forbidden": ["别提上周那次"],
            },
            ensure_ascii=False,
        )

    hint = await plan(ok_call, state_lines=["这会儿兴致一般"], recent_lines=["阿岚: 好累"], trigger="好累")
    assert hint.timing == "light"
    assert hint.target == "阿岚"
    assert hint.forbidden == ["别提上周那次"]
    assert hint.degraded == []

    # 2) 带 markdown 围栏
    async def fenced(system, user, max_tokens):
        return '```json\n{"timing":"direct","stance":"先接住这句话","entry":"直接答"}\n```'

    hint = await plan(fenced)
    assert hint.timing == "direct"
    assert hint.is_empty() is False

    # 3) 前后有废话
    async def noisy(system, user, max_tokens):
        return '好的，这是结果：\n{"timing":"continue","stance":"顺着往下说"}\n希望有帮助'

    hint = await plan(noisy)
    assert hint.timing == "continue"

    # 4) 超时降级
    async def slow(system, user, max_tokens):
        await asyncio.sleep(1.0)
        return "{}"

    hint = await plan(slow, timeout=0.05)
    assert any("planner_timeout" in x for x in hint.forbidden), hint.forbidden

    # 5) 抛异常降级
    async def boom(system, user, max_tokens):
        raise RuntimeError("provider down")

    hint = await plan(boom)
    assert any("planner_error:RuntimeError" in x for x in hint.forbidden), hint.forbidden

    # 6) 返回非 JSON
    async def garbage(system, user, max_tokens):
        return "我觉得应该直接回他一句"

    hint = await plan(garbage)
    assert any("planner_bad_json" in x for x in hint.forbidden), hint.forbidden

    # 7) 合法 JSON 但没有意图
    async def hollow(system, user, max_tokens):
        return '{"timing":"light"}'

    hint = await plan(hollow)
    assert any("planner_empty_intent" in x for x in hint.forbidden), hint.forbidden

    # 8) call 为空
    hint = await plan(None)
    assert any("planner_unavailable" in x for x in hint.forbidden), hint.forbidden

    # 8b) 在场名单要出现在触发消息之前
    p_with = build_user_prompt(
        state_lines=["兴致一般"],
        recent_lines=["阿岚: 在聊什么"],
        members=["阿岚（3 句，12 秒前）", "小夏（1 句，1 分钟前）"],
        trigger="那你怎么看",
    )
    assert "在场的人：" in p_with
    assert "阿岚（3 句，12 秒前）" in p_with
    assert p_with.index("在场的人：") < p_with.index("触发这一轮的消息"), p_with

    # 8c) 不传 members 时不该出现空段
    assert "在场的人：" not in build_user_prompt(state_lines=[], recent_lines=[], trigger="x")

    # 8d) 人设块：在 recent 之后、「只输出 JSON」之前，独立一段，硬上限 150 字
    p_persona = build_user_prompt(
        state_lines=[],
        recent_lines=["阿岚: 在聊什么"],
        trigger="那你怎么看",
        persona_block="社交边界：别越界。" + "啊" * 400,
    )
    assert PERSONA_HEADER in p_persona
    assert p_persona.index("最近的群聊：") < p_persona.index(PERSONA_HEADER) < p_persona.index("只输出 JSON。")
    assert len(p_persona.split(PERSONA_HEADER)[1].split("\n\n")[0].strip()) <= MAX_PERSONA_CHARS
    assert PERSONA_HEADER not in build_user_prompt(state_lines=[], recent_lines=[], trigger="x")

    # 9) 上下文超量要截断
    many = [f"某人: {'啊' * 300}" for _ in range(30)]
    prompt = build_user_prompt(state_lines=[], recent_lines=many, trigger="x")
    assert prompt.count("- 某人:") == MAX_RECENT_LINES, prompt.count("- 某人:")
    assert len(prompt) < 12 * (MAX_LINE_CHARS + 8) + 400

    # 10) 渲染块能被表达层直接吃
    async def full(system, user, max_tokens):
        return json.dumps(
            {
                "timing": "direct",
                "target": "群里所有人",
                "stance": "s" * 200,
                "entry": "e" * 200,
                "forbidden": [f"禁{i}" for i in range(12)],
            },
            ensure_ascii=False,
        )

    hint = await plan(full)
    block = hint.render()
    assert "stance" in hint.degraded and "forbidden_overflow" in hint.degraded
    assert len(block) < 400

    # 11) extract_json 边界
    assert extract_json("") is None
    assert extract_json("[]") is None
    assert extract_json('{"a":1}') == {"a": 1}
    assert extract_json('noise {"a":1} noise') == {"a": 1}


@pytest.mark.asyncio
async def test_veto_standalone_contract():
    from astrbot_plugin_sovereign.core.sovereign.veto import (
        build_user_prompt,
        judge,
    )

    async def want_silent(system, user, max_tokens):
        assert "参与判断器" in system
        assert "你此刻的心情" in user
        return json.dumps({"speak": False, "reason": "没什么可补的"}, ensure_ascii=False)

    veto, reason = await judge(want_silent, state_lines=["兴致一般"], trigger="嗯")
    assert veto is True and reason == "没什么可补的", (veto, reason)

    async def want_speak(system, user, max_tokens):
        return '{"speak": true, "reason": "想接这句"}'

    veto, reason = await judge(want_speak, trigger="你怎么看")
    assert veto is False and reason == "想接这句", (veto, reason)

    async def slow(system, user, max_tokens):
        await asyncio.sleep(1.0)
        return "{}"

    veto, reason = await judge(slow, timeout=0.05)
    assert veto is False and reason == "veto_timeout", (veto, reason)

    async def boom(system, user, max_tokens):
        raise RuntimeError("provider down")

    veto, reason = await judge(boom)
    assert veto is False and reason == "veto_error:RuntimeError", (veto, reason)

    async def garbage(system, user, max_tokens):
        return "我觉得不想说"

    veto, reason = await judge(garbage)
    assert veto is False and reason == "veto_bad_json", (veto, reason)

    veto, reason = await judge(None)
    assert veto is False and reason == "veto_unavailable", (veto, reason)

    async def fenced(system, user, max_tokens):
        return '```json\n{"speak": false}\n```'

    veto, reason = await judge(fenced)
    assert veto is True and reason == "veto_silent", (veto, reason)

    p = build_user_prompt(state_lines=["有点兴致"], recent_lines=["阿岚: 在聊什么"], trigger="那你怎么看", memory_hint="昨天承诺改方案")
    assert "你记得的相关的事" in p and "昨天承诺改方案" in p
