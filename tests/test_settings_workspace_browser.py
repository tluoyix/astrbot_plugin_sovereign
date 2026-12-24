"""Real local page with synthetic settings. Never use an AstrBot account here."""
import pytest

from .test_config_simple_browser import setup_config, visible_config_keys
from .test_ui_theme_browser import browser as browser, page_server as page_server


@pytest.fixture(params=[(1366, "day"), (375, "night")])
def editor(request, browser, page_server):
    width, theme = request.param
    with browser.new_context(viewport={"width": width, "height": 900}) as context:
        setup_config(context, theme)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"{page_server}/config/index.html?ui={theme}")
        page.wait_for_selector('[data-config-key="enable"]')
        yield page
        assert not errors
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


def test_domain_partition_and_original_labels(editor):
    page = editor
    keys = page.locator("[data-config-key]").evaluate_all("ns=>ns.map(n=>n.dataset.configKey)")
    assert len(set(keys)) == len(keys) == 218
    seen = set()
    for name in ("basic", "persona", "mind", "expression", "tools", "memory", "advanced"):
        page.locator(f'[data-config-domain="{name}"]').click()
        found = visible_config_keys(page)
        assert found and not found.intersection(seen)
        seen.update(found)
        page.locator("#btnCollapseGroups").click()
        assert not visible_config_keys(page)
        page.locator("#btnExpandGroups").click()
        assert visible_config_keys(page) == found
    assert seen == set(keys)
    page.locator("#configSearch").fill("启用统御核心")
    assert "enable" in visible_config_keys(page)
    page.locator("#configSearch").fill("sovereign_horizons_bilibili_shared_cookie")
    assert not visible_config_keys(page)
    assert page.locator('[data-special-page="horizons"]').is_visible()
    page.locator("#configSearch").press("Escape")
    assert visible_config_keys(page) == found


def test_undo_one_edit_and_save_other_domain(editor):
    page = editor
    page.locator('[data-config-domain="basic"]').click()
    group = page.locator('[data-config-key="takeover_groups"]')
    before = group.input_value()
    group.fill("81,82")
    page.locator('[data-config-domain="persona"]').click()
    page.locator('[data-config-key="bot_names"]').fill("星")
    page.locator("#showChanged").click()
    assert visible_config_keys(page) == {"takeover_groups", "bot_names"}
    page.locator('[data-undo="takeover_groups"]').click()
    assert visible_config_keys(page) == {"bot_names"}
    assert group.input_value() == before
    page.locator("#btnDiffSave").click()
    page.wait_for_function("!!window.__savedConfig")
    assert page.evaluate("window.__savedConfig") == {"bot_names": ["星"]}
    page.locator("#showCustom").click()
    assert "bot_names" in visible_config_keys(page)
    assert "decision_timeout" in visible_config_keys(page)
    assert not page.locator('[data-undo]').count()


def test_filter_pending_and_inspect_effective(editor):
    page = editor
    page.evaluate("""() => {
        const bridge = window.AstrBotPluginPage, get = bridge.apiGet;
        bridge.apiGet = async (endpoint,...args) => {
            const result = await get(endpoint,...args);
            if (endpoint === "config") Object.assign(result.data, {
              mismatches:["decision_timeout"],pending_reload:["decision_timeout"],
              pending_reasons:{decision_timeout:"requires reload"}
            });
            return result;
        };
    }""")
    page.locator("#btnConfigReload").click()
    page.wait_for_selector(".config-field.mismatched", state="attached")
    page.locator("#showPending").click()
    assert visible_config_keys(page) == {"decision_timeout"}
    assert "requires reload" in page.locator(".config-pending").inner_text()
    page.locator("#showTechnical").click()
    assert page.locator(".config-key:visible").inner_text() == "decision_timeout"
    page.locator("#exitFilter").click()
    assert page.locator("#btnBasicConfig").get_attribute("aria-pressed") == "true"
    assert page.evaluate("window.__savedConfig === undefined")
