"""Parameter categories expose editable schema fields and preserve unsaved edits."""

import pytest

from .test_ui_theme_browser import browser as browser, page_server as page_server, setup


@pytest.mark.parametrize("width,theme", [(390, "night"), (1280, "day")])
def test_read_only_legacy_switch_survives_saving_another_field(browser, page_server, width, theme):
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
              if (endpoint === "config") {
                result.data.stored = {decision_provider:"local-test",stream_safe_strip_tools:true};
                result.data.schema.stream_safe_strip_tools.read_only = true;
                result.data.effective = {stream_safe_strip_tools:false};
              }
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
        page.locator("#btnAdvancedConfig").click()
        page.locator("#configCategory").select_option("providers")
        toggle = page.locator('[data-config-key="stream_safe_strip_tools"]')
        assert toggle.is_checked() and toggle.is_disabled()
        assert "保留已存值" in toggle.locator("xpath=..").locator("xpath=..").inner_text()
        page.locator("#configCategory").select_option("routing")
        page.locator('[data-config-key="topic_window_seconds"]').fill("240")
        page.evaluate("""() => {
          window.AstrBotPluginPage.apiPost = async (endpoint, body) => {
            window.savedDelta = body.config;
            return {ok:true,data:{schema:window.__schema,stored:body.config,effective:body.config}};
          };
        }""")
        page.locator("#btnConfigSave").click()
        page.wait_for_function("window.savedDelta?.topic_window_seconds === 240")
        assert page.evaluate("window.savedDelta") == {"topic_window_seconds": 240}
        assert not errors
