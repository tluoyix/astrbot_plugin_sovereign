"""见闻 B站配置：共享 cookie 掩码读、保存热应用到引擎、校验、_horizons_config 接线。

吸收后 bilibili_shared_cookie 一度没接出来；这里钉它重新暴露且能热应用，
cookie 是凭证——GET 只回掩码不回明文。
"""

from __future__ import annotations

import sys
import types
from types import SimpleNamespace

import pytest

from astrbot_plugin_sovereign.core import horizons_bilibili_api as bili_api
from astrbot_plugin_sovereign.core import web_api
from astrbot_plugin_sovereign.core.sovereign.runtime import SovereignCore


def _install_dashboard_auth(monkeypatch, handler):
    dash = sys.modules.get("astrbot.dashboard") or types.ModuleType("astrbot.dashboard")
    dash_api = sys.modules.get("astrbot.dashboard.api") or types.ModuleType("astrbot.dashboard.api")
    dash_auth = types.ModuleType("astrbot.dashboard.api.auth")
    dash_auth.require_dashboard_user = handler
    monkeypatch.setitem(sys.modules, "astrbot.dashboard", dash)
    monkeypatch.setitem(sys.modules, "astrbot.dashboard.api", dash_api)
    monkeypatch.setitem(sys.modules, "astrbot.dashboard.api.auth", dash_auth)


def _request(*, method="GET"):
    headers = {"Host": "dashboard.local"}
    if method != "GET":
        headers = {**headers, "Origin": "https://dashboard.local", "Sec-Fetch-Site": "same-origin"}
    raw = SimpleNamespace(method=method, headers=headers, cookies={})
    return SimpleNamespace(method=method, username="admin", headers=headers, cookies={}, query={}, args={}, _request=raw)


def _async_body(body):
    async def _load():
        return body
    return _load


class _PluginDouble:
    def __init__(self):
        self.context = SimpleNamespace(
            register_web_api=lambda *row: None,
            registered_web_apis=[],
            get_config=lambda: {"dashboard": {"username": "admin"}},
        )
        self.config = {}
        self.saved = []
        self._shutting_down = False
        self.sovereign = SimpleNamespace(
            cfg={},
            internal_horizons=SimpleNamespace(engine=SimpleNamespace(config={})),
        )

    async def save_config_values(self, updates):
        self.saved.append(dict(updates))
        self.config.update(updates)


def _api(plugin):
    return bili_api.HorizonsBilibiliWebAPI(plugin)


async def _auth(_raw):
    return "admin"


def test_mask_never_returns_full_cookie():
    assert bili_api._mask("") == ""
    assert bili_api._mask("abc") == "***"
    masked = bili_api._mask("SESSDATA=supersecretvalue1234567890")
    assert "supersecret" not in masked
    assert masked.endswith("）") or "字符" in masked


@pytest.mark.asyncio
async def test_get_config_masks_and_reports_set(monkeypatch, offline_web_responses):
    plugin = _PluginDouble()
    plugin.config["sovereign_horizons_bilibili_shared_cookie"] = "SESSDATA=abcdef1234567890"
    plugin.config["sovereign_horizons_bilibili_poll_jitter_max"] = 2.0
    _install_dashboard_auth(monkeypatch, _auth)
    monkeypatch.setattr(web_api, "request", _request())
    result = await _api(plugin).get_config()
    assert result["status_code"] == 200
    data = result["data"]
    assert data["shared_cookie_set"] is True
    assert "abcdef1234567890" not in data["shared_cookie_masked"]
    assert data["jitter"] == 2.0


@pytest.mark.asyncio
async def test_save_writes_and_hot_applies_to_engine(monkeypatch, offline_web_responses):
    plugin = _PluginDouble()
    _install_dashboard_auth(monkeypatch, _auth)
    monkeypatch.setattr(web_api, "request", _request(method="POST"))
    monkeypatch.setattr(web_api, "_json_body", _async_body({"shared_cookie": "SESSDATA=xyz789", "jitter": 3.0}))
    result = await _api(plugin).save_config()
    assert result["status_code"] == 200
    assert plugin.config["sovereign_horizons_bilibili_shared_cookie"] == "SESSDATA=xyz789"
    assert plugin.sovereign.cfg["horizons_bilibili_shared_cookie"] == "SESSDATA=xyz789"
    engine_cfg = plugin.sovereign.internal_horizons.engine.config
    assert engine_cfg["bilibili_shared_cookie"] == "SESSDATA=xyz789"
    assert engine_cfg["bilibili_poll_jitter_max"] == 3.0


@pytest.mark.asyncio
async def test_explicit_clear_cookie_clears_engine_key(monkeypatch, offline_web_responses):
    plugin = _PluginDouble()
    plugin.sovereign.internal_horizons.engine.config["bilibili_shared_cookie"] = "old"
    _install_dashboard_auth(monkeypatch, _auth)
    monkeypatch.setattr(web_api, "request", _request(method="POST"))
    monkeypatch.setattr(web_api, "_json_body", _async_body({"clear_cookie": True, "jitter": 1.5}))
    result = await _api(plugin).save_config()
    assert result["status_code"] == 200
    assert "bilibili_shared_cookie" not in plugin.sovereign.internal_horizons.engine.config


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [
    {"shared_cookie": 123, "jitter": 1.0},
    {"shared_cookie": "x" * 4097, "jitter": 1.0},
    {"shared_cookie": "ok", "jitter": "notnum"},
    {"shared_cookie": "ok", "jitter": True},
])
async def test_save_rejects_invalid(monkeypatch, offline_web_responses, body):
    plugin = _PluginDouble()
    _install_dashboard_auth(monkeypatch, _auth)
    monkeypatch.setattr(web_api, "request", _request(method="POST"))
    monkeypatch.setattr(web_api, "_json_body", _async_body(body))
    result = await _api(plugin).save_config()
    assert result["status_code"] == 400


@pytest.mark.asyncio
async def test_jitter_out_of_range_rejected(monkeypatch, offline_web_responses):
    plugin = _PluginDouble()
    _install_dashboard_auth(monkeypatch, _auth)
    monkeypatch.setattr(web_api, "request", _request(method="POST"))
    monkeypatch.setattr(web_api, "_json_body", _async_body({"shared_cookie": "", "jitter": 99}))
    result = await _api(plugin).save_config()
    assert result["status_code"] == 400
    assert plugin.config == {}


def test_horizons_config_reads_bilibili_fields():
    obj = SimpleNamespace(
        cfg={"self_name": "助手", "horizons_bilibili_shared_cookie": "SESSDATA=abc", "horizons_bilibili_poll_jitter_max": 2.5},
        _takeover_groups=["123"],
    )
    cfg = SovereignCore._horizons_config(obj)
    assert cfg["bilibili_shared_cookie"] == "SESSDATA=abc"
    assert cfg["bilibili_poll_jitter_max"] == 2.5
    assert cfg["sessions"] == [] and cfg["sessions_allowlist_empty"]
    assert cfg["review_mode"] == "human"


def test_horizons_config_omits_empty_cookie():
    obj = SimpleNamespace(cfg={"self_name": "助手"}, _takeover_groups=[])
    cfg = SovereignCore._horizons_config(obj)
    assert "bilibili_shared_cookie" not in cfg