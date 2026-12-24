"""Simple configuration is a view over the complete, preserved configuration."""
import pytest

from .test_ui_theme_browser import ROOT, browser as browser, page_server as page_server, setup


BASIC_KEYS = {
    "private_chat_enabled", "peer_bot_ids", "peer_bot_max_rounds", "peer_bot_reset_seconds",
    "context_completion_enabled", "enable", "shadow_mode", "takeover_all", "takeover_groups",
    "exclude_groups", "reply_probability_threshold", "quote_reply_threshold", "name_reply_threshold",
    "reply_provider", "reply_timeout", "bot_names", "narrative_enabled", "narrative_all_groups",
    "narrative_sessions", "narrative_private_chat_enabled", "narrative_outreach_enabled",
    "narrative_outreach_sessions", "participation_backend", "jev_min_confidence",
    "decision_provider", "jev_timeout",
}


def visible_config_keys(page):
    return set(page.locator('.config-field:visible [data-config-key]').evaluate_all(
        "nodes => nodes.map(node => node.dataset.configKey)"))


def setup_config(context, theme="day"):
    setup(context, {"ui": theme})
    context.add_init_script("""(() => {
      const api = window.AstrBotPluginPage;
      const get = api.apiGet;
      const post = api.apiPost;
      window.__stored = Object.fromEntries(Object.entries(window.__schema).map(([k,v]) => [k,v.default]));
      window.__stored.decision_timeout = 11;
      window.__stored.decision_provider = 'local-jev';
      window.__stored.reply_provider = 'existing-model';
      window.__stored.jev_base_url = 'https://legacy-jev.example';
      window.__stored.jev_model = 'jev-pinned';
      window.__stored.laya_base_url = 'http://127.0.0.1:18080';
      window.__stored.laya_timeout = 3.5;
      window.__legacyStored = Object.fromEntries(['jev_base_url', 'jev_model', 'laya_base_url', 'laya_timeout']
        .map(key => [key, window.__stored[key]]));
      api.apiGet = async (endpoint, params) => {
        if (endpoint === 'config') return {ok:true,data:{schema:window.__schema,stored:window.__stored,effective:window.__stored}};
        if (endpoint === 'providers' && window.__failProviders) throw new Error('offline');
        if (endpoint === 'providers') return {ok:true,data:{decision:[{id:'local-jev',name:'Local Jev'}],
          chat:[{id:'existing-model',name:'Chat'}],systemone_router_ready:true}};
        return get(endpoint, params);
      };
      api.apiPost = async (endpoint, body) => {
        if (endpoint !== 'config') return post(endpoint, body);
        if (window.__failSave) throw new Error('save failed');
        window.__savedConfig = body.config;
        window.__stored = {...window.__stored, ...body.config};
        return {ok:true,data:{schema:window.__schema,stored:window.__stored,effective:window.__stored}};
      };
    })();""")


@pytest.mark.parametrize("width,theme", [(1366, "day"), (390, "night")])
def test_simple_config_preserves_advanced_edits_and_saves(browser, page_server, width, theme):
    with browser.new_context(viewport={"width": width, "height": 940}) as context:
        setup_config(context, theme)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{page_server}/config/index.html?ui={theme}")
        page.wait_for_load_state("networkidle")
        assert page.locator('html').get_attribute('data-ui-theme') == theme
        assert visible_config_keys(page) == BASIC_KEYS
        assert page.locator('#btnConfigApply').is_hidden()
        assert "尚未选择有效群聊" in page.locator('#configScopeStatus').inner_text()
        assert page.locator('[data-config-key="enable"]').is_checked()
        assert page.locator('[data-config-key="decision_mode"]').count() == 0
        assert page.locator('[data-config-key="participation_backend"]').input_value() == "jev"
        page.locator('[data-config-key="takeover_groups"]').fill("123，456\n123")
        page.locator('[data-config-key="exclude_groups"]').fill("456")
        threshold = page.locator('[data-config-key="reply_probability_threshold"]')
        assert threshold.get_attribute('min') == '0'
        assert threshold.get_attribute('max') == '100'
        threshold.fill('60')
        assert "基础范围含 1 个指定群" in page.locator('#configScopeStatus').inner_text()
        page.locator('#configSearch').fill('decision_timeout')
        field = page.locator('[data-config-key="decision_timeout"]')
        assert field.input_value() == "11"
        field.fill("12")
        page.locator('#btnAdvancedConfig').click()
        page.locator('#btnBasicConfig').click()
        assert field.input_value() == "12"
        assert visible_config_keys(page) == BASIC_KEYS
        page.evaluate("window.__failSave = true")
        page.locator('#btnConfigSave').click()
        page.wait_for_function("document.querySelector('#configNote').textContent === 'save failed'")
        assert not page.locator('#btnConfigSave').is_disabled()
        assert field.input_value() == "12"
        page.evaluate("window.__failSave = false")
        page.locator('#btnConfigSave').click()
        page.wait_for_function("window.__savedConfig?.decision_timeout === 12")
        assert page.evaluate("window.__stored.reply_provider") == "existing-model"
        assert page.evaluate("window.__savedConfig.reply_probability_threshold") == 60
        assert page.evaluate("!('reply_provider' in window.__savedConfig)")
        assert page.evaluate("Object.entries(window.__legacyStored).every(([key, value]) => "
                             "window.__stored[key] === value && !(key in window.__savedConfig))")
        for key in ("jev_base_url", "jev_model", "laya_base_url", "laya_timeout"):
            assert page.locator(f'[data-config-key="{key}"]').count() == 0
        assert page.evaluate("window.__savedConfig.takeover_groups") == ["123", "456", "123"]
        assert "基础范围含 1 个指定群" in page.locator('#configScopeStatus').inner_text()
        assert set(page.evaluate("Object.keys(window.__savedConfig)")) == {"takeover_groups", "exclude_groups", "decision_timeout", "reply_probability_threshold"}
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        assert not errors


def test_config_loads_without_provider_list_and_storage(browser, page_server):
    with browser.new_context() as context:
        setup_config(context)
        context.add_init_script("window.__failProviders = true; Object.defineProperty(window, 'localStorage', {get() {throw new DOMException('blocked', 'SecurityError')}})")
        page = context.new_page()
        page.goto(f"{page_server}/config/index.html")
        page.wait_for_load_state("networkidle")
        assert visible_config_keys(page) == BASIC_KEYS
        assert "模型列表暂时不可用" in page.locator('#configNote').inner_text()
        page.locator('#btnAdvancedConfig').click()
        page.locator('#configSearch').fill('shadow_mode')
        page.locator('[data-config-key="shadow_mode"]').check()
        page.locator('#btnBasicConfig').click()
        assert "插件总观察已开启，不会发送插件回复" in page.locator('#configScopeStatus').inner_text()
        page.locator('#btnConfigSave').click()
        page.wait_for_function("window.__savedConfig?.shadow_mode === true")
        assert page.evaluate("window.__stored.reply_provider") == "existing-model"
        assert page.evaluate("!('reply_provider' in window.__savedConfig)")


def test_config_view_choice_survives_reload(browser, page_server):
    with browser.new_context() as context:
        setup_config(context)
        page = context.new_page()
        page.goto(f"{page_server}/config/index.html")
        page.wait_for_load_state("networkidle")
        page.locator('#btnAdvancedConfig').click()
        page.reload()
        page.wait_for_load_state("networkidle")
        assert page.locator('#btnAdvancedConfig').get_attribute('aria-pressed') == 'true'
        page.locator('#btnBasicConfig').click()
        page.reload()
        page.wait_for_load_state("networkidle")
        assert visible_config_keys(page) == BASIC_KEYS


@pytest.mark.parametrize("width,theme", [(1366, "day"), (390, "night")])
def test_stage_preview_does_not_require_retired_kev(browser, page_server, width, theme):
    with browser.new_context(viewport={"width": width, "height": 940}) as context:
        setup_config(context, theme)
        context.add_init_script("""document.addEventListener("readystatechange", () => {
          if (document.readyState !== 'interactive') return;
          const api = window.AstrBotPluginPage;
          const get = api.apiGet;
          api.apiGet = async (...args) => {
            const response = await get(...args);
            if (args[0] === 'config') {
              response.data.stored.decision_provider = '';
              response.data.control = {legacy_models:false,stages:['logic'],mode:'takeover',dry_run:false};
            }
            return response;
          };
        })""")
        page = context.new_page()
        page.goto(f"{page_server}/config/index.html?ui={theme}")
        page.wait_for_load_state("networkidle")
        assert "统御阶段模型" in page.locator("#configDecisionHeadline").inner_text()
        assert "sovereign_logic_provider_id" in visible_config_keys(page)
        for key in ("decision_mode", "decision_backend", "kev_checkpoint_id", "kev_base_url"):
            assert page.locator(f'[data-config-key="{key}"]').count() == 0
        page.locator('[data-config-key="bot_names"]').fill("new alias")
        page.locator("#btnConfigSave").click()
        page.wait_for_function("window.__savedConfig?.bot_names?.length === 1")
        assert page.evaluate("window.__savedConfig") == {"bot_names": ["new alias"]}
