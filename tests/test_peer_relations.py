"""Synthetic event replays, independent of AstrBot's service dependencies."""
from types import SimpleNamespace
import unittest

from astrbot_plugin_sovereign.core.peer_relations import infer


def msg(i, sender, text, mentions=(), reply=None, **metadata):
    return SimpleNamespace(msg_id=str(i), timestamp=float(i), user_id=sender, text=text,
                           mentioned_users=mentions, reply_to_id=reply, metadata=metadata)


def predict(history, current, **options):
    return infer(history, current, "bot", bot_names=("助手",), **options)


class TestPeerRelations(unittest.TestCase):
    def test_parallel_dialogues(self):
        for explicit in (False, True):
            history = [msg(1, "A", "你显卡买了多少钱？", ["D"] if explicit else []),
                       msg(2, "B", "今晚打游戏吗？", ["C"] if explicit else []),
                       msg(3, "C", "我刚到家。")]
            price = msg(4, "D", "两千六，二手的。")
            self.assertEqual(predict(history, price)["ids"], ["A"])
            result = predict(history + [price], msg(5, "C", "九点以后可以。"))
            self.assertEqual(result["ids"], ["B"])
            self.assertEqual(result["support_ids"], ["2"])

    def test_more_recent_bot_does_not_take_another_reply(self):
        history = [msg(1, "A", "显卡多少钱？", ["D"]), msg(2, "bot", "今晚几点玩？", ["D"])]
        self.assertEqual(predict(history, msg(3, "D", "2600"))["ids"], ["A"])
        self.assertEqual(predict(history, msg(3, "D", "21:00"))["ids"], ["bot"])
        self.assertEqual(predict(history, msg(3, "D", "群里有人懂修手机吗？"))["kind"], "group")

    def test_abstain_when_evidence_conflicts(self):
        history = [msg(1, "A", "多少钱？", ["D"]), msg(2, "bot", "花了多少？", ["D"])]
        value = predict(history, msg(3, "D", "两百元"))
        self.assertTrue(value["bot_plausible"] and value["ambiguous"])
        self.assertEqual(value["ids"], [])
        for text in ("哈哈哈", "确实", "6", "草", "🤣", "[动画表情]", "哈" * 500 + "呀"):
            self.assertEqual(predict(history, msg(3, "D", text))["kind"], "unknown")

    def test_closed_and_expired_questions(self):
        ask = msg(1, "A", "几点走？", ["D"])
        answer = msg(2, "D", "九点。")
        self.assertEqual(predict([ask, answer], msg(3, "D", "十点。"))["question_ids"], [])
        self.assertEqual(predict([ask], msg(150, "D", "九点。"))["ids"], ["A"])
        self.assertEqual(predict([ask], msg(182, "D", "九点。"))["ids"], [])
        self.assertEqual(predict([ask], msg(2, "D", "对了，九点再聊"))["ids"], [])
        self.assertEqual(predict([ask], msg(2, "C", "九点"))["ids"], [])

    def test_semantic_breaks_ties_without_creating_new_identities(self):
        history = [msg(1, "A", "显示器多少钱？", ["D"]), msg(2, "bot", "鼠标多少钱？", ["D"])]
        answer = msg(3, "D", "显示器花了两千六")
        self.assertEqual(predict(history, answer)["kind"], "unknown")
        scores = {"1": .97, "2": .02, "unseen": 1}
        result = predict(history, answer, semantic_scores=scores)
        self.assertEqual(result["ids"], ["A"])
        self.assertEqual(result["support_ids"], ["1"])

    def test_self_and_multi(self):
        h = [msg(1, "D", "明天我去。")]
        self.assertEqual(predict(h, msg(2, "D", "补充一下，我还会带行李。"))["kind"], "self")
        self.assertEqual(predict(h, msg(2, "D", "在吗", ["A", "A", "B"]))["ids"], ["A", "B"])
        self.assertEqual(predict(h, msg(2, "D", "在吗", ["A", "B"]))["kind"], "multi")
        self.assertEqual(predict(h, msg(2, "D", "在吗", ["all"]))["kind"], "group")

    def test_quote_subject_and_direct_recipient_are_independent(self):
        h = [msg(1, "A", "我看过了。")]
        result = predict(h, msg(2, "D", "助手，怎么看？", reply="1"))
        self.assertEqual((result["kind"], result["ids"], result["quoted_author_id"]),
                         ("quote", ["bot"], "A"))
        self.assertEqual(predict(h, msg(2, "D", "这个呢？", ["C"], reply="1"))["ids"], ["C"])
        self.assertEqual(predict(h, msg(2, "D", "助手说得对", reply="1"))["ids"], ["A"])
        self.assertEqual(predict(h, msg(2, "D", "是的", reply="old", quoted_author_id="E"))["ids"], ["E"])
        self.assertEqual(predict(h, msg(2, "D", "这个呢？", reply="missing"))["kind"], "unknown")

    def test_name_must_be_unique(self):
        h = [msg(1, "A", "我在", sender_name="小明")]
        current = msg(3, "D", "小明，晚上有空吗？")
        self.assertEqual(predict(h, current)["ids"], ["A"])
        h.append(msg(2, "B", "我也在", sender_name="小明"))
        self.assertEqual(predict(h, current)["ids"], [])

    def test_distinct_candidates_plus_bot(self):
        h = [msg(i, sender, "消息") for i, sender in enumerate("ABBCDE")]
        h.append(msg(6, "bot", "刚才没看清"))
        current = msg(7, "F", "那你再看看")
        result = predict(h, current, semantic_scores={"0": 1, "1": float("nan"), "4": float("inf")})
        candidates = [r["user_id"] for r in result["candidates"]]
        self.assertEqual(candidates[0], "A")
        self.assertEqual(len(set(candidates)), 4)
        self.assertIn("bot", candidates)
        self.assertEqual(result["kind"], "unknown")

    def test_recall_and_causality(self):
        h = [msg(1, "A", "显卡多少钱？", ["D"])] + [msg(i, "C", "哈哈") for i in range(2, 20)]
        current = msg(20, "D", "2600元")
        self.assertEqual(predict(h, current)["ids"], ["A"])
        self.assertEqual(predict(h, current, cache=12)["ids"], [])
        self.assertEqual(predict([msg(21, "A", "多少钱？", ["D"])], current)["ids"], [])
        self.assertEqual(predict([current, h[0]], current)["ids"], [])
        h = [msg(1, "A", "无关", routing={"addressee_ids": ["D"], "addressee_confidence": .99})]
        self.assertEqual(predict(h, current)["kind"], "unknown")

    def test_call_waiting_and_repeated_nudges(self):
        h = [msg(1, "A", "", ["bot"])]
        for text in ("睡着了？", "你在吗？", "你睡着了吗？", "在吗？", "怎么不回我？",
                     "你看到了吗", "你还在线吗", "为什么不理我", "然后呢？", "那你觉得呢？"):
            r = predict(h, msg(21.42, "A", text))
            self.assertEqual((r["ids"], r["reason"], r["support_ids"]),
                             (["bot"], "pending_followup", ["1"]), text)
        h.append(msg(22, "A", "睡着了？"))
        self.assertEqual(predict(h, msg(27, "A", "还在吗？"))["ids"], ["bot"])
        self.assertEqual(predict(h, msg(32, "A", "还在吗？"))["ids"], [])
        self.assertEqual(predict(h, msg(27, "A", "还在吗？"), active_seconds=15)["ids"], [])

    def test_delivered_turn_supports_ellipsis_and_vocabulary(self):
        h = [msg(1, "A", "帮我看看", ["bot"]),
             msg(5, "bot", "显卡在保修期内。", reply="1", dialogue_delivered=True, trigger_user_id="A")]
        for text in ("然后呢？", "那为什么呢？", "显卡保修多久？", "能再讲详细一点吗？", "这是什么意思？", "你怎么知道？"):
            r = predict(h, msg(11, "A", text))
            self.assertEqual((r["ids"], r["reason"], r["support_ids"]),
                             (["bot"], "reply_followup", ["5"]), text)
        self.assertEqual(predict(h, msg(11, "B", "然后呢？"))["ids"], [])
        h[-1].reply_to_id = None
        self.assertEqual(predict(h, msg(11, "A", "那你觉得呢？"))["ids"], ["bot"])
        h[-1].metadata["dialogue_delivered"] = False
        self.assertEqual(predict(h, msg(11, "A", "那你觉得呢？"))["ids"], [])

    def test_unthreaded_bot_text_needs_an_unbroken_exchange(self):
        call = msg(1, "A", "帮忙看看", ["bot"])
        answer = msg(9, "bot", "可以。")
        for text in ("唔？", "我不知道你有什么嘛", "可以再解释下吗？"):
            ask = msg(34, "A", text)
            self.assertEqual(predict([call, answer], ask)["ids"], ["bot"])
            self.assertEqual(predict([call, answer, msg(10, "bot", "再补一句")], ask)["ids"], ["bot"])
            for prior in ([answer], [call, msg(5, "Z", "等等"), answer],
                          [call, msg(9, "bot", "好的", trigger_user_id="Z", dialogue_delivered=True)]):
                self.assertEqual(predict(prior, ask)["ids"], [])
        self.assertEqual(predict([call, answer], msg(35, "A", "哈哈哈"))["ids"], [])

    def test_followup_exclusions_and_competing_speakers(self):
        h = [msg(1, "A", "助手，在吗？")]
        for text in ("哈哈哈", "那你们怎么看？", "大家怎么看？", "有人在吗？", "谁知道？", "他睡着了？",
                     "另外问一下，你在吗？", "对了，你觉得呢？", "这个游戏多少钱？", "我睡着了？", "明天几点？"):
            self.assertNotIn("bot", predict(h, msg(3, "A", text))["ids"], text)
        self.assertEqual(predict(h, msg(4, "A", "在吗？", ["C"]))["ids"], ["C"])
        self.assertEqual(predict(h+[msg(2, "C", "哈哈哈")], msg(4, "A", "你在吗？"))["ids"], ["bot"])
        for other in (msg(2, "B", "等下几点走？"), msg(2, "C", "在不在", ["bot"]),
                      msg(2, "A", "大家怎么看？"), msg(2, "bot", "没事", ["C"])):
            self.assertNotIn("bot", predict(h+[other], msg(4, "A", "在吗？"))["ids"])
        self.assertEqual(predict(h+[msg(2, "C", "等你", ["A"])], msg(4, "A", "你呢？"))["ids"], ["C"])
        self.assertEqual(predict(h+[msg(2, "A", "在吗", ["B"])], msg(4, "A", "怎么没回？"))["ids"], ["B"])

    def test_only_explicit_followup_survives(self):
        h = [msg(1, "A", "我吃过晚饭了", ["B"])]
        self.assertEqual(predict(h, msg(2, "A", "你呢"))["ids"], ["B"])
        self.assertEqual(predict(h, msg(2, "A", "然后呢", actual_mentions=["C"]))["ids"], ["C"])
        self.assertEqual(predict(h, msg(2, "A", "有人打球吗"))["kind"], "group")


if __name__ == "__main__":
    unittest.main()
