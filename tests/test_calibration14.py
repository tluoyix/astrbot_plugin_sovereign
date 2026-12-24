from copy import deepcopy
import json

import pytest

from astrbot_plugin_sovereign.scripts.calibrate14 import compare


def row(*, group="G1", expected=True, probability=.6, recipient=.6, wake="ambient", learned=None):
    answer = {"action": "reply", "confidence": .92, "recipient": "bot",
              "recipient_score": recipient, "join": probability}
    return dict(group=group, expected=expected, learned=learned, wake=wake, old=answer, jev=dict(answer))


def test_known_counts_and_independent_group_denominators():
    source = [row(), row(expected=False), row(group="G2", probability=.9),
              row(wake="name"), row(wake="quote"), row(group="G3", learned=0)]
    saved = deepcopy(source)
    result = compare(source)
    assert source == saved
    ambient = result["G1"]["ambient"]
    assert ambient["persona_50"]["false_positive_rate"] == 1
    assert ambient["persona_70"]["false_positive_rate"] == 0
    assert ambient["persona_70"]["false_negative_rate"] == 1
    assert ambient["sovereign"] == compare(source, thresholds=[1])["G1"]["ambient"]["sovereign"]
    assert result["G2"]["ambient"]["sovereign"]["false_positive_rate"] is None
    assert result["G1"]["quote"]["persona_70"]["tp"] == 1
    assert result["G1"]["name"]["persona_70"]["fn"] == 1
    assert result["G3"]["ambient"]["persona_90"]["tp"] == 1
    assert "recipient" not in json.dumps(result)


@pytest.mark.parametrize("bad", [{"group": "qq:GroupMessage:42"}, {"text": "private"},
                                 {"expected": 1}, {"learned": float("nan")}, {"wake": "at"}])
def test_do_not_accept_private_fields_or_unlabelled_decisions(bad):
    with pytest.raises(ValueError):
        compare([{**row(), **bad}])
