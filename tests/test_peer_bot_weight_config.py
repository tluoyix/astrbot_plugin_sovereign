"""Bot reply multipliers must agree across panel, schema and runtime."""

import json
from pathlib import Path

import pytest

from astrbot_plugin_sovereign.core.config import parse_runtime_config

from .test_config_concurrency import Config, panel_for

ROOT = Path(__file__).resolve().parents[1]
SWITCH = "peer_bot_weight_enabled"
WEIGHTS = {
    "peer_bot_human_asks": 0.75,
    "peer_bot_answers_human": 0.70,
    "peer_bot_asks_human": 0.80,
    "peer_bot_broadcast": 0.80,
    "peer_bot_pair": 0.50,
    "peer_bot_direct": 0.90,
}


def test_bot_weight_schema_and_runtime_defaults():
    schema = json.loads((ROOT / "_conf_schema.json").read_text("utf-8"))
    cfg, _ = parse_runtime_config({})
    assert not cfg.peer_bot_ids
    assert cfg.peer_bot_max_rounds == 3
    assert cfg.peer_bot_reset_seconds == 1800
    for key, value in {SWITCH: False, **WEIGHTS}.items():
        assert schema[key]["default"] == getattr(cfg, key) == value
        if key != SWITCH:
            assert schema[key]["slider"] == {"min": 0, "max": 1, "step": 0.01}


@pytest.mark.parametrize("bad", [True, -0.001, 1.001, "nan", "inf", "oops", None])
@pytest.mark.asyncio
async def test_invalid_weights_cannot_partially_enable_policy(bad):
    config = Config()
    panel = panel_for(config)
    for key, default in WEIGHTS.items():
        with pytest.raises(ValueError):
            await panel.save_config_values({SWITCH: True, key: bad})
        assert getattr(parse_runtime_config({key: bad})[0], key) == default
    assert not config
    config.save_config.assert_not_awaited()


@pytest.mark.asyncio
async def test_custom_weights_roundtrip_and_old_panel_conflict():
    config = Config(peer_bot_max_rounds=5)
    panel = panel_for(config)
    weights = dict(zip(WEIGHTS, [0.0, 1.0, 0.42, 0.35, 0.8, 0.99], strict=True))
    values = {SWITCH: True, "peer_bot_ids": ["101", "202"], **weights}
    old = panel.get_config_panel()["stored"]
    result = await panel.save_config_values(values, baseline=old)
    for key, value in values.items():
        assert result["effective"][key] == result["stored"][key] == value
        assert key not in result["mismatches"]
    with pytest.raises(ValueError, match="配置冲突"):
        await panel.save_config_values({SWITCH: False}, baseline=old)
    assert config[SWITCH] is True
    assert config["peer_bot_max_rounds"] == 5
    config.save_config.assert_awaited_once()
