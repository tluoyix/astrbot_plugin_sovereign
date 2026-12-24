"""Read only anonymous, labelled questionnaire rows. Print aggregate threshold replay."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re

from ..core.admission import persona_floor
from ..core.jev_decision import decision_from_answers
from ..core.sovereign.jev_bridge import map_intent
from ..core.turn_decision import MessageSnapshot, TurnContext


def number(value, maximum=1):
    if type(value) not in (float, int) or not 0 <= value <= maximum:
        raise ValueError("invalid score or threshold")
    return value


def choice(value, confidence=.95):
    return {"type": "choice", "choice": value, "confidence": number(confidence)}


def answers(row):
    if (not isinstance(row, dict) or set(row) != {"action", "confidence", "join", "recipient", "recipient_score"}
            or row["action"] not in ("ignore", "reply", "acknowledge", "clarify", "close")
            or row["recipient"] not in ("other", "bot", "unclear")):
        raise ValueError("invalid anonymous answer")
    return dict(action=choice(row["action"], row["confidence"]), join={"type": "noul", "noul": number(row["join"])},
                recipient=choice(row["recipient"], row["recipient_score"]), state=choice("casual"),
                completion=choice("complete"), reason=choice("open_group_topic"), length=choice("brief"))


def metrics(counts):
    def rate(num, total):
        return round(num / total, 5) if total else None
    return {**{k: counts[k] for k in ("tp", "fp", "tn", "fn")},
            "false_positive_rate": rate(counts["fp"], counts["tn"] + counts["fp"]),
            "false_negative_rate": rate(counts["fn"], counts["tp"] + counts["fn"])}


def compare(rows, *, thresholds=(50, 70, 90), sovereign_floor=.7, quote=.35, name=.7):
    """Compare fixed decisions, with no provider, runtime, plugin config or state writes."""
    tables = {}
    if not isinstance(rows, list) or not rows:
        raise ValueError("a nonempty array of anonymized labels is required")
    levels = tuple(dict.fromkeys(number(t, 100) for t in thresholds))
    if not levels:
        raise ValueError("supply at least one threshold")
    for sample in rows:
        if (not isinstance(sample, dict) or set(sample) != {"group", "wake", "expected", "learned", "old", "jev"}
                or not isinstance(sample["group"], str) or not re.fullmatch(r"G[0-9]{1,4}", sample["group"])
                or type(sample["expected"]) is not bool or sample["wake"] not in ("ambient", "name", "quote")):
            raise ValueError("invalid anonymous sample")
        wake = sample["wake"]
        learned = sample["learned"]
        if learned is not None:
            number(learned, 100)
        label = sample["expected"]
        group = tables.setdefault(sample["group"], {})
        table = group.setdefault(wake, {})
        old, jev = answers(sample["old"]), answers(sample["jev"])

        def predict(resp, floor, sovereign=False):
            kind = "legacy" if sovereign or wake == "ambient" else wake
            turn = TurnContext("offline", "speaker", "讨论事项", (MessageSnapshot("m", "speaker", ""),),
                               (), 0, 0, 0.0, False, wake_kind=kind, bot_id="bot")
            result = decision_from_answers(turn, resp, min_confidence=.6 if sovereign else .55,
                                           join_floor=floor, quote_recipient_floor=number(quote),
                                           name_recipient_floor=number(name))
            if sovereign:
                return not map_intent(result, resp).intent.silent
            return result.action != "ignore"

        def count(key, predicted):
            table.setdefault(key, Counter())[("t" if predicted == label else "f") + ("p" if predicted else "n")] += 1

        count("sovereign", predict(jev, number(sovereign_floor), True))
        for value in levels:
            floor, _ = persona_floor({"reply_probability_threshold": value}, learned)
            count(f"persona_{value:g}", predict(old, floor))
    return {group: {wake: {model: metrics(counts) for model, counts in table.items()}
                    for wake, table in by_wake.items()} for group, by_wake in tables.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sample", type=Path)
    parser.add_argument("--thresholds", type=int, nargs="+", default=[50, 70, 90])
    args = parser.parse_args()
    print(json.dumps(compare(json.loads(args.sample.read_text("utf-8-sig")), thresholds=args.thresholds),
                     ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
