"""Contract tests for plugin page side-nav (signed content_path, no tokenless fallback)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

import astrbot_plugin_sovereign.core.web_api as web_api
from astrbot_plugin_sovereign.core.web_api import PLUGIN_NAME
from astrbot_plugin_sovereign.core.page_layout import PAGE_ENTRY, SECTIONS
from .test_web_api_auth_csrf import admin_request
from astrbot_plugin_sovereign.tests.test_plugin_lifecycle import _plugin

ROOT = Path(__file__).resolve().parents[1]
PAGES = ROOT / "pages" / PAGE_ENTRY
PAGE_DIRS = SECTIONS


def test_daytime_rules_do_not_hardcode_night_fills():
    base = (PAGES / "shared" / "base.css").read_text(encoding="utf-8")
    assert "background: rgba(7, 16, 23, 0.72)" not in base
    assert "background: rgba(7, 16, 23, 0.35)" not in base
    assert "background: rgba(7, 16, 23, 0.28)" not in base
    assert "rgba(7, 16, 23, 0.36)" not in base
    theme = (PAGES / "shared" / "theme.css").read_text(encoding="utf-8")
    assert "background:var(--input-bg)" in theme
    shell = (PAGES / "shared" / "shell.css").read_text(encoding="utf-8")
    assert "rgba(18, 36, 45, 0.98)" not in shell
    assert "var(--panel-grad" in shell


def test_daytime_ui_is_default_and_night_tokens_remain():
    theme = (PAGES / "shared" / "theme.css").read_text(encoding="utf-8")
    assert "--bg:#f5f6f4" in theme
    assert 'html[data-ui-theme="night"]' in theme
    assert "--bg:#0b1419" in theme
    nav_js = (PAGES / "shared" / "plugin_nav.js").read_text(encoding="utf-8")
    assert "window.SovereignTheme?.current()" in nav_js
    assert "window.SovereignTheme?.apply(ui)" in nav_js
    assert "chat_dynamics_ui" in (PAGES / "shared" / "theme.js").read_text(encoding="utf-8")
    assert "export function applyUi" in nav_js
    assert "export function resolvedUi" in nav_js
    for name in PAGE_DIRS:
        html = (PAGES / name / "index.html").read_text(encoding="utf-8")
        assert "chat_dynamics_ui" in html
        assert 'content="light dark"' in html
        assert 'id="pluginSideNav"' in html


def test_plugin_nav_copies_match_shared():
    for asset in ("plugin_nav.js", "plugin_nav.css", "theme.js", "theme.css"):
        canonical = (PAGES / "shared" / asset).read_bytes()
        assert canonical, f"shared/{asset} is empty"
        for name in PAGE_DIRS:
            copy = (PAGES / name / asset).read_bytes()
            assert copy == canonical, f"{name}/{asset} drifted from shared"


def test_plugin_nav_rejects_opaque_origin_and_tokenless_fallback():
    source = (PAGES / "shared" / "plugin_nav.js").read_text(encoding="utf-8")
    assert "window.location.href" in source
    assert "asset_token" in source
    assert "signedContentHref" in source
    assert "new URL(contentPath, window.location.origin)" not in source
    assert "window.location.assign(siblingContentUrl" not in source
    assert "stay on current page" in source
    for name in PAGE_DIRS:
        html = (PAGES / name / "index.html").read_text(encoding="utf-8")
        assert 'id="pluginSideNav"' in html
        assert "../../" not in html
        assert "../shared/series-workspace.js" in html
        if name == "sovereign":
            assert 'href="./monitor.css"' in html
        else:
            assert "../shared/series-ui.css" in html


def test_signed_content_href_js_contract():
    source = (PAGES / "shared" / "plugin_nav.js").read_text(encoding="utf-8")
    start = source.index("export function signedContentHref")
    end = source.index("export function siblingContentUrl")
    body = source[start:end]
    assert 'base !== "null"' in body
    assert "/[?&]asset_token=[^&#]+/.test(href)" in body
    assert "const pathToken" in body and "(!queryToken && !pathToken)" in body


@pytest.mark.asyncio
async def test_page_nav_returns_signed_path(monkeypatch, offline_web_responses):
    plugin = _plugin()

    class Pages:
        async def get_plugin_page_entry_config(self, **kwargs):
            assert kwargs["page_name"] == PAGE_ENTRY
            assert kwargs["username"] == "admin"
            return {
                "content_path": (
                    f"/api/plugin/page/content/{PLUGIN_NAME}/app/?asset_token=fresh"
                )
            }

    req = admin_request(monkeypatch, plugin)
    req._request.app = SimpleNamespace(state=SimpleNamespace(services=SimpleNamespace(plugin_pages=Pages())))
    req._get_current = lambda: req
    monkeypatch.setattr(web_api, "query_value", lambda name: "console" if name == "page" else "")
    result = await plugin._web.page_nav()
    assert result["ok"] is True
    assert result["data"]["page"] == "console"
    assert "asset_token=fresh" in result["data"]["content_path"]
    assert f"/{PLUGIN_NAME}/app/console/index.html" in result["data"]["content_path"].replace("%2F", "/")


@pytest.mark.asyncio
async def test_page_nav_unauthorized_without_username(monkeypatch, offline_web_responses):
    plugin = _plugin()
    req = SimpleNamespace(username=None, plugin_name=PLUGIN_NAME, headers={}, _request=object())
    monkeypatch.setattr(web_api, "query_value", lambda name: "console" if name == "page" else "")
    monkeypatch.setattr(web_api, "request", SimpleNamespace(_get_current=lambda: req))
    result = await plugin._web.page_nav()
    assert result["ok"] is False
    assert result["status_code"] == 403
    assert "content_path" not in (result.get("data") or {})

    # A host-authenticated request that lacks the page username is also refused.
    req = admin_request(monkeypatch, plugin)
    req._get_current = lambda: SimpleNamespace(username=None)
    result = await plugin._web.page_nav()
    assert result["status_code"] == 401 and result["error"] == "unauthorized"
