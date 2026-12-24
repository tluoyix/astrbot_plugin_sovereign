"""Playwright browser tests for the group control matrix, four-plugin navigation and local notebook."""

from __future__ import annotations

import pytest

from .test_ui_theme_browser import browser as browser, page_server as page_server, setup


@pytest.mark.parametrize("width,theme", [(1440, "day"), (390, "night")])
def test_console_group_matrix_tab_renders_and_toggles_cleanly(browser, page_server, width, theme):
    with browser.new_context(viewport={"width": width, "height": 900}) as context:
        setup(context, {"ui": theme})
        context.add_init_script("""(() => {
          const api = window.AstrBotPluginPage;
          const origGet = api.apiGet;
          const origPost = api.apiPost;
          window.__toggleCalls = [];
          let cdEnabled = true;
          let cdVersion = "v1";
          api.apiGet = async (endpoint, params = {}) => {
            if (endpoint === "series_matrix") {
              return {
                ok: true,
                data: {
                  version: "m-" + cdVersion,
                  plugins: [
                    { id: "astrbot_plugin_sovereign", label: "对话主控", mark: "SC", page: "app", state: "ready", can_open: true, supports_toggle: true },
                    { id: "astrbot_plugin_visual_media", label: "视觉工坊", mark: "VM", page: "workshop", state: "ready", can_open: true, supports_toggle: false },
                    { id: "astrbot_plugin_fish_heart", label: "鱼的心", mark: "FH", page: "", state: "ready", can_open: false, supports_toggle: false },
                    { id: "astrbot_plugin_livingmemory", label: "LivingMemory", mark: "LM", page: "", state: "missing", can_open: false, supports_toggle: false }
                  ],
                  groups: [
                    {
                      umo: "qq:GroupMessage:10001",
                      group_id: "10001",
                      label: "星海茶话会",
                      persona_id: "夏目安安",
                      version: "row-" + cdVersion,
                      cells: {
                        astrbot_plugin_sovereign: { enabled: cdEnabled, supported: true, state: "ready", summary: cdEnabled ? "开启" : "暂停", version: cdVersion, can_open: true, page: "app" },
                        astrbot_plugin_visual_media: { enabled: true, supported: false, state: "ready", summary: "运行中", version: "", can_open: true, page: "workshop" },
                        astrbot_plugin_fish_heart: { enabled: true, supported: false, state: "ready", summary: "已启用", version: "", can_open: false, page: "" },
                        astrbot_plugin_livingmemory: { enabled: null, supported: false, state: "missing", summary: "未安装", version: "", can_open: false, page: "" }
                      }
                    }
                  ]
                }
              };
            }
            return origGet(endpoint, params);
          };
          api.apiPost = async (endpoint, body = {}) => {
            if (endpoint === "series_matrix_toggle") {
              window.__toggleCalls.push(body);
              cdEnabled = Boolean(body.enabled);
              cdVersion = "v2";
              return {
                ok: true,
                data: {
                  ok: true,
                  umo: body.umo,
                  plugin_id: body.plugin_id,
                  enabled: cdEnabled,
                  version: cdVersion,
                  summary: cdEnabled ? "开启" : "暂停",
                  matrix_version: "m-" + cdVersion
                }
              };
            }
            return origPost(endpoint, body);
          };
        })();""")

        page = context.new_page()
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(f"{page_server}/console/index.html?ui={theme}")
        assert page.locator("#clock").count() == 0
        page.locator("#tab-matrix").click()
        page.locator("#matrixTableBody tr").first.wait_for(state="visible")
        assert "星海茶话会" in page.locator("#matrixTableBody").inner_text()

        toggle = page.locator('[data-matrix-toggle="1"]').first
        assert "开启" in toggle.inner_text()
        toggle.click()
        page.wait_for_function("window.__toggleCalls.length === 1")
        assert page.evaluate("window.__toggleCalls[0]") == {
            "umo": "qq:GroupMessage:10001",
            "plugin_id": "astrbot_plugin_sovereign",
            "enabled": False,
            "expected_version": "v1",
        }
        assert "暂停" in page.locator('[data-matrix-toggle="1"]').first.inner_text()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        assert errors == []


def test_memory_panel_uses_local_notebook_and_only_advertises_real_pages(browser, page_server):
    with browser.new_context(viewport={"width": 1280, "height": 900}) as context:
        setup(context, {"ui": "day"})
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.goto(f"{page_server}/memory/index.html")
        page.locator("#pageTitle").wait_for()
        assert page.locator("#btnOpenDynamicsMemory").count() == 0
        page.evaluate("""async () => {
            const api = window.AstrBotPluginPage;
            const original = api.apiGet;
            api.apiGet = async (key, params) => key !== "series_presence"
              ? original(key, params)
              : {ok:true,data:{plugins:[
                {id:"astrbot_plugin_sovereign",current:true,page:"app",state:"ready"},
                {id:"astrbot_plugin_fish_heart",state:"enabled"},
                {id:"astrbot_plugin_livingmemory",state:"enabled"},
                {id:"astrbot_plugin_visual_media",page:"workshop",state:"ready",can_open:true},
                {id:"astrbot_plugin_self_learning",page:"review",state:"ready",can_open:true}
              ]}};
            await window.DynamicsSeriesNavigation.refresh();
        }""")
        # Provider discovery remains available to explicit operations, never to a header switcher.
        assert page.evaluate("window.DynamicsSeriesNavigation.getPresence().plugins.length") == 5
        assert page.locator(".series-brand,.sp-matrix-trigger,#sp-matrix-popover,[data-sp-plugin]").count() == 0
        assert page.locator("#pluginSideNav [aria-current=page]").count() == 1
        assert page.locator("#dynamics-series-panel .sp-cmdk-trigger").is_visible()
        page.keyboard.press("Control+k")
        page.locator("#dynamics-cmdk-modal").wait_for(state="visible")
        assert "视觉工坊" not in page.locator(".sp-cmdk-list").inner_text()
        page.keyboard.press("Escape")
        page.locator("#dynamics-cmdk-modal").wait_for(state="hidden")
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
        assert errors == []
