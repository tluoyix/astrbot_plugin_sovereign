"""Parameter categories expose editable schema fields and preserve unsaved edits."""
import json

import pytest

from .test_ui_theme_browser import ROOT, browser as browser, page_server as page_server, setup


@pytest.mark.parametrize("width,theme", [(1366, "day"), (1366, "night"), (375, "day"), (375, "night")])
def test_config_categories_navigation_and_save(browser, page_server, width, theme):
    schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    with browser.new_context(viewport={"width": width, "height": 900}) as context:
        setup(context, {"ui": theme})
        # An installed decision provider is required before saving any category.
        context.add_init_script("""
          document.addEventListener("readystatechange", () => {
            if (document.readyState !== "interactive") return;
            const api = window.AstrBotPluginPage;
            const get = api.apiGet;
            api.apiGet = async (endpoint, params) => {
              if (endpoint === "providers") return {ok:true, data:{
                decision:[{id:"local-test", name:"Local test"}], systemone_router_ready:true}};
              const result = await get(endpoint, params);
              if (endpoint === "config") result.data.stored = {decision_provider:"local-test"};
              return result;
            };
          });
        """)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{page_server}/config/index.html?ui={theme}")
        page.wait_for_load_state("networkidle")
        page.wait_for_selector("[data-config-key]")
        keys = page.locator("[data-config-key]").evaluate_all("nodes => nodes.map(n => n.dataset.configKey)")
        editable_keys = {key for key, field in schema.items() if field.get("invisible") is not True}
        hidden_keys = set(schema) - editable_keys
        assert len(keys) == len(set(keys)) == len(editable_keys)
        assert set(keys) == editable_keys
        assert hidden_keys.isdisjoint(keys)
        assert page.locator('[data-group-id="other"]').count() == 0
        for key, category in {
            "peer_bot_pair": "peer_weights", "peer_precheck_mode": "peer_weights",
            "resource_profile": "basics", "diversity_group_overrides": "diversity",
            "sovereign_mode": "sovereign_runtime", "sovereign_tick_prior": "sovereign_tick",
            "sovereign_self_name": "sovereign_persona", "sovereign_energy_floor": "sovereign_participation",
            "sovereign_inject_plugin_allow": "sovereign_injection", "sovereign_veto_timeout": "sovereign_judgement",
        }.items():
            assert page.locator(f'[data-group-id="{category}"] [data-config-key="{key}"]').count() == 1
        page.locator("#btnAdvancedConfig").click()
        page.locator("#btnCollapseGroups").click()
        page.locator("#configCategory").select_option("routing")
        group = page.locator('[data-group-id="routing"]')
        assert group.get_attribute("open") is not None
        assert group.locator("summary").evaluate("n => n === document.activeElement")
        control = page.locator('[data-config-key="topic_window_seconds"]')
        control.fill("240")
        page.locator("#configSearch").fill("记忆与联动")
        assert set(page.locator('.config-field:visible [data-config-key]').evaluate_all(
            "nodes => nodes.map(n => n.dataset.configKey)")) == {
                "group_memory_enabled", "mood_memory_enabled", "slang_trial_enabled"}
        page.locator("#configCategory").select_option("routing")
        assert control.input_value() == "240"
        assert not page.locator("#btnConfigSave").is_disabled()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        page.evaluate("""() => {
          window.AstrBotPluginPage.apiPost = async (endpoint, body) => {
            window.__savedConfig = body.config;
            return {ok:true,data:{schema:window.__schema,stored:body.config,effective:body.config}};
          };
        }""")
        page.locator("#btnConfigSave").click()
        page.wait_for_function("window.__savedConfig?.topic_window_seconds === 240")
        assert set(page.evaluate("Object.keys(window.__savedConfig)")) == {"topic_window_seconds"}
        assert not errors


def test_config_directory_dirty_revert_and_empty_search(browser, page_server):
    with browser.new_context(viewport={"width": 1440, "height": 1000}) as context:
        setup(context, {"ui": "day"})
        page = context.new_page()
        page.goto(f"{page_server}/config/index.html")
        page.wait_for_selector("[data-config-key]")
        assert page.locator('[data-category="routing"]').is_hidden()
        page.locator('#btnAdvancedConfig').click()
        page.locator('[data-category="routing"]').click()
        assert page.locator('[data-category="routing"]').get_attribute("aria-current") == "true"
        control = page.locator('[data-config-key="topic_window_seconds"]')
        initial = control.input_value()
        control.fill("241")
        assert "1 项未保存" in page.locator("#actionTitle").inner_text()
        assert control.locator("..").get_attribute("data-dirty") == "true"
        control.fill(initial)
        assert page.locator("#btnConfigSave").is_disabled()
        page.locator("#configSearch").fill("no-such-config-xyz")
        assert page.locator("#configEmpty").is_visible()
        page.locator("#btnClearSearch").click()
        assert page.locator("#configEmpty").is_hidden()
        assert page.locator("#configSearch").input_value() == ""
        assert page.locator("#configSearch").evaluate("node => node === document.activeElement")
