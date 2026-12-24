from copy import deepcopy
import json

import pytest

from astrbot_plugin_sovereign.scripts.calibrate15 import evaluate, _unique
from .test_calibration14 import row


def samples():
    return [dict(row(probability=score, expected=i % 2 == 0, recipient=.99),
                 sample=f"S{i}", split="fit" if i < 2 else "holdout")
            for i, score in enumerate([.65, .55, .66, .54])]


def read(rows):
    return evaluate(rows, minimum=1)["groups"]["G1"]["ambient"]


def test_fit_is_blind_to_holdout_and_report_keeps_only_counts():
    rows = samples()
    original = deepcopy(rows)
    result = read(rows)
    assert rows == original and read(rows[::-1]) == result
    assert result["status"] == "review_only" and result["candidate_pct"] == 60
    assert result["holdout"]["baseline"]["fn"] == result["holdout"]["legacy"]["fn"] == 1
    assert result["holdout"]["candidate"]["fn"] == 0
    rows[-1]["jev"]["join"] = .65
    after = read(rows)
    assert after["candidate_pct"] == result["candidate_pct"] and after["status"] == "keep_baseline"
    assert after["holdout"]["candidate"]["fp"] == 1
    assert not any(k in json.dumps(after) for k in ("S1", "recipient", "join", "action"))


def test_tie_prefers_baseline_and_small_cells_cannot_borrow_labels():
    rows = samples()
    rows[0]["jev"]["join"] = .8
    assert read(rows)["candidate_pct"] == 70
    assert evaluate(rows)["groups"]["G1"]["ambient"]["candidate_pct"] is None
    rows[2]["group"] = "G2"
    rows[3]["wake"] = "quote"
    result = evaluate(rows, minimum=1)["groups"]
    assert result["G1"]["ambient"]["status"] == "insufficient_holdout"
    assert "holdout" not in result["G1"]["ambient"]
    assert result["G2"]["ambient"]["status"] == result["G1"]["quote"]["status"] == "insufficient_fit"


@pytest.mark.parametrize("change", [dict(sample="S0"), dict(sample="user"), dict(text="original"),
                                    dict(expected=0), dict(split="train"), dict(group="p:GroupMessage:1")])
def test_reject_private_or_overlapping_examples(change):
    rows = samples()
    rows[-1].update(change)
    with pytest.raises(ValueError):
        evaluate(rows)


@pytest.mark.parametrize("opts", [dict(minimum=0), dict(baseline=True), dict(old_threshold=101),
                                   dict(candidates=[.8]), dict(candidates=[-1])])
def test_reject_ambiguous_units(opts):
    with pytest.raises(ValueError):
        evaluate(samples(), **opts)


def test_duplicate_json_fields():
    with pytest.raises(ValueError):
        _unique([("split", "fit"), ("split", "holdout")])
