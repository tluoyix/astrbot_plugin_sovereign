from types import SimpleNamespace as NS

import pytest

from astrbot_plugin_sovereign.core.sovereign.route import classify
from astrbot_plugin_sovereign.core.social_manners import SocialMannersGate


@pytest.mark.parametrize("ids,names,current,foreign", [
    ("abab", "同同同同", "a", True), ("aaaa", "甲乙甲乙", "a", False),
    ("abab", "甲乙丙丁", "a", True), ("abab", "甲乙甲乙", "c", False),
    ("aaab", "甲甲甲乙", "a", False), ("caba", "丙甲乙甲", "b", True),
])
def test_pair_by_member_and_alternation(ids, names, current, foreign):
    history = [NS(sender_id=i, sender_name=n) for i, n in zip(ids, names)]
    history.append(NS(is_self=True, unsent=True))
    assert classify(history, text="那好吧", sender_id=current).foreign == foreign
    assert not classify(history, text="各位怎么看", sender_id=current).foreign
    assert classify(history, text="助手你怎么看", self_names=("助手",)).mine


def test_private_manners_follow_actual_participants():
    rows = [NS(user_id=u, msg_id=str(i), reply_to_id=str(i-1), mentioned_users=[], metadata={})
            for i, u in enumerate("abab")]

    def private(user):
        return SocialMannersGate()._private_field_active(rows, bot_id="bot", user_id=user,
                                                        text="确实", occasion_kind="neutral")

    assert private("a") and not private("c")
    rows[-2].metadata["recalled"] = True
    assert not private("a")
