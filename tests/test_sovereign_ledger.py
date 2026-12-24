"""统御核心的第一批 pytest 覆盖。

在此之前 tests/ 里没有任何文件提到 sovereign：这一层只有模块内的 __main__ 自测，
从未进过回归网。本文件先把「对谁说」的采集与台账语义钉住——它是判对象的地基，
也是 K3（彩排污染自我感知）的修复点。
"""

from __future__ import annotations

import pytest

from astrbot_plugin_sovereign.core.sovereign.ledger import Ledger
from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore

UMO = "助手:GroupMessage:200000002"


def _Comp(kind, **attrs):
    """按类名造组件替身。runtime 用 type(msg).__name__ 判类型，类名必须对。"""
    obj = type(kind, (), {})()
    for key, value in attrs.items():
        setattr(obj, key, value)
    return obj


class _Event:
    def __init__(self, components):
        self._components = list(components)

    def get_messages(self):
        return list(self._components)


def _addressees(components):
    return SovereignCore._addressees(None, _Event(components))


def test_reply_author_becomes_addressee():
    reply = _Comp("Reply", sender_nickname="小夏", sender_id="2")
    assert _addressees([reply]) == ("小夏", ())


def test_reply_without_nickname_falls_back_to_id():
    reply = _Comp("Reply", sender_nickname="", sender_id="2")
    assert _addressees([reply]) == ("2", ())


def test_at_names_are_collected_and_deduped():
    comps = [
        _Comp("At", name="阿岚", qq="1"),
        _Comp("At", name="阿岚", qq="1"),
        _Comp("At", name="", qq="3"),
    ]
    assert _addressees(comps) == ("", ("阿岚", "3"))


def test_reply_wins_over_at_when_both_present():
    comps = [_Comp("At", name="阿岚", qq="1"), _Comp("Reply", sender_nickname="小夏", sender_id="2")]
    reply_to, at_names = _addressees(comps)
    assert reply_to == "小夏" and at_names == ("阿岚",)


def test_plain_message_has_no_addressee():
    assert _addressees([_Comp("Plain", text="随便聊聊")]) == ("", ())


def test_broken_components_do_not_raise():
    class _Broken:
        def get_messages(self):
            raise TypeError("adapter drift")

    assert SovereignCore._addressees(None, _Broken()) == ("", ())


def test_ledger_renders_addressee_for_planner():
    led = Ledger()
    led.add(UMO, text="你怎么看", sender_id="1", sender_name="阿岚", reply_to="小夏", ts=1.0)
    led.add(UMO, text="都来", sender_id="2", sender_name="小夏", at_names=("阿岚",), ts=2.0)
    assert led.recent(UMO, 5) == ["阿岚→小夏: 你怎么看", "小夏→阿岚: 都来"]


def test_ledger_without_addressee_renders_unchanged():
    led = Ledger()
    led.add(UMO, text="两点半了", sender_id="1", sender_name="阿岚", ts=1.0)
    assert led.recent(UMO, 5) == ["阿岚: 两点半了"]


def test_dry_run_self_line_is_marked_unsent():
    """K3：彩排的话要入账供下一轮判断，但不能伪装成真说过。"""
    led = Ledger()
    led.add_self(UMO, "本王在", ts=1.0, unsent=True)
    line = led.lines(UMO)[0]
    assert line.is_self and line.unsent
    assert "彩排" in led.recent(UMO, 1)[0]


def test_real_self_line_is_not_marked_unsent():
    led = Ledger()
    led.add_self(UMO, "真发了", ts=1.0)
    assert led.lines(UMO)[0].unsent is False
    assert "彩排" not in led.recent(UMO, 1)[0]


@pytest.mark.parametrize("bad", [None, (), ("",), (None,)])
def test_empty_at_names_are_dropped(bad):
    led = Ledger()
    led.add(UMO, text="x", sender_name="人", at_names=bad, ts=1.0)
    assert led.lines(UMO)[0].at_names == ()