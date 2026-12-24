"""Parameter categories expose editable schema fields and preserve unsaved edits."""

import pytest

from .test_ui_theme_browser import browser as browser, page_server as page_server, setup


@pytest.mark.parametrize("width,theme", [(390, "night"), (1280, "day")])
def test_configure_shadow_and_manual_groups_without_legacy_changes(browser, page_server, width, theme):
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
        page.locator("#btnAdvancedConfig").click()
        page.locator("#configCategory").select_option("sovereign_judgement")
        entry = page.locator('[data-config-key="sovereign_jev_group_floors"]')
        values = ["abc:GroupMessage:42|ambient|0.65|shadow", "abc:GroupMessage:42|name|0.85|apply"]
        entry.fill("\n".join(values))
        page.locator('[data-config-key="sovereign_jev_join_floor"]').fill("0")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        page.evaluate("""() => {
          window.AstrBotPluginPage.apiPost = async (endpoint, body) => {
            window.__savedConfig = body.config;
            return {ok:true,data:{schema:window.__schema,stored:body.config,effective:body.config}};
          };
        }""")
        page.locator("#btnConfigSave").click()
        page.wait_for_function("window.__savedConfig?.sovereign_jev_join_floor === 0")
        assert page.evaluate("window.__savedConfig") == {
            "sovereign_jev_join_floor": 0, "sovereign_jev_group_floors": values}
        assert not errors


def test_budget_dialog_explains_shadow_results(browser, page_server):
    with browser.new_context(viewport={"width": 1280, "height": 900}) as context:
        setup(context, {"ui": "day"})
        context.add_init_script("""
          document.addEventListener("readystatechange", () => {
            if (document.readyState !== "interactive") return;
            const api = window.AstrBotPluginPage, get = api.apiGet;
            const umo = "abc:GroupMessage:42";
            api.apiGet = async (key, params) => {
              if (key === "sovereign/status") return {ok:true, data:{sessions:[{umo, energy:0.9}]}};
              if (key === "sovereign/trace") return {ok:true,data:{items:[{umo,trace:"1234"}]}};
              if (key === "sovereign/evidence") return {ok:true,data:{
                umo, mode:"current", trace:null, parts:{budget:{available:true,data:{
                  used:1, limit:4, tools:0, jev_threshold:{wake:"ambient",mode:"shadow",baseline:.7,
                    effective:.7,candidate:.65,baseline_join:false,candidate_join:true}
                }}}}};
              return get(key, params);
            };
          });
        """)
        page = context.new_page()
        page.goto(f"{page_server}/sovereign/index.html?umo=abc:GroupMessage:42")
        page.locator("[data-observe=current]").click()
        page.get_by_text("普通发言 · 仅对照 · 生效值 0.7").wait_for()
        body = page.locator("#p2-body").inner_text()
        assert "0.7 / 0.65" in body and "否 / 是" in body
