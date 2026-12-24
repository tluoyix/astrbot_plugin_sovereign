"""Actual page behavior for delayed config writes and validation recovery."""
import pytest
from playwright.sync_api import expect

from .test_config_simple_browser import setup_config
from .test_ui_theme_browser import browser as browser, page_server as page_server


def test_slow_save_locks_edits_and_sends_only_changed_fields(browser, page_server):
    with browser.new_context() as context:
        setup_config(context)
        page = context.new_page()
        page.goto(f"{page_server}/config/index.html")
        page.wait_for_load_state("networkidle")
        page.evaluate("""() => {
          const api = window.AstrBotPluginPage;
          const post = api.apiPost;
          api.apiPost = async (endpoint, body) => {
            window.__request = body;
            await new Promise(resolve => window.__finishSave = resolve);
            return post(endpoint, body);
          };
        }""")
        field = page.locator('[data-config-key="bot_names"]')
        field.fill("new name")
        page.locator('#btnConfigSave').click()
        page.wait_for_function("Boolean(window.__finishSave)")
        assert field.is_disabled()
        assert page.locator('#btnConfigSave').is_disabled()
        assert page.locator('#btnConfigReload').is_disabled()
        assert page.locator('#btnConfigApply').is_disabled()
        assert page.evaluate("Object.keys(window.__request.config)") == ["bot_names"]
        assert page.evaluate("window.__request.baseline.bot_names") == page.evaluate("window.__schema.bot_names.default")
        page.evaluate("window.__finishSave()")
        page.wait_for_function("document.querySelector('#configNote').textContent === '已保存并应用到运行时'")
        assert not field.is_disabled()
        assert field.input_value() == "new name"


def test_apply_cancel_preserves_dirty_and_invalid_hidden_field_is_revealed(browser, page_server):
    with browser.new_context() as context:
        setup_config(context)
        context.add_init_script("""(() => {
          const get = window.AstrBotPluginPage.apiGet;
          window.AstrBotPluginPage.apiGet = async (...args) => {
            const response = await get(...args);
            if (args[0] === 'config') {
              response.data.effective = {...response.data.stored, replay_message_limit: 1};
              response.data.mismatches = ['replay_message_limit'];
            }
            return response;
          };
        })();""")
        page = context.new_page()
        page.goto(f"{page_server}/config/index.html")
        page.wait_for_load_state("networkidle")
        page.locator('#configSearch').fill('replay_message_limit')
        field = page.locator('[data-config-key="replay_message_limit"]')
        field.fill("1.5")
        page.locator('#btnBasicConfig').click()
        assert not field.is_visible()
        page.locator('#btnConfigSave').click()
        assert field.is_visible()
        assert field.get_attribute('aria-invalid') == 'true'
        assert field.evaluate('node => node === document.activeElement')
        page.on('dialog', lambda dialog: dialog.dismiss())
        assert page.locator('#btnConfigApply').is_visible()
        page.locator('#btnConfigApply').click()
        assert field.input_value() == '1.5'
        assert not page.locator('#btnConfigSave').is_disabled()


def test_pending_origin_and_escaped_warnings_are_visible(browser, page_server):
    with browser.new_context() as context:
        setup_config(context)
        context.add_init_script("""(() => {
          const get = window.AstrBotPluginPage.apiGet;
          window.AstrBotPluginPage.apiGet = async (...args) => {
            const response = await get(...args);
            if (args[0] === 'config') {
              response.data.mismatches = ['decision_timeout'];
              response.data.pending_reload = [];
              response.data.pending_reasons = {decision_timeout: '请检查关联参数'};
              response.data.warnings = ['参数已回退到默认值 <script>'];
            }
            return response;
          };
          const post = window.AstrBotPluginPage.apiPost;
          window.AstrBotPluginPage.apiPost = async (...args) => {
            const response = await post(...args);
            if (args[0] === 'config') response.data.warnings = ['参数已回退到默认值 <script>'];
            return response;
          };
        })();""")
        page = context.new_page()
        page.goto(f"{page_server}/config/index.html")
        page.wait_for_load_state("networkidle")
        page.locator('#configSearch').fill('decision_timeout')
        assert '请检查关联参数' in page.locator('[data-config-key="decision_timeout"]').locator('..').inner_text()
        assert page.locator('#configWarnings').is_visible()
        assert '参数已回退到默认值 <script>' in page.locator('#configWarnings').inner_text()
        assert page.locator('#configWarnings script').count() == 0
        page.locator('[data-config-key="decision_timeout"]').fill('12')
        page.locator('#btnConfigSave').click()
        page.wait_for_function("document.querySelector('#configNote').textContent === '已保存并应用到运行时'")
        assert page.locator('#configWarnings').is_visible()
        assert '参数已回退到默认值' in page.locator('#configWarnings').inner_text()


@pytest.mark.parametrize("receipt,notice", [
    ({"ok":False, "message":"Dashboard administrator required"}, "Dashboard administrator required"),
    ({"ok":False, "message":"配置冲突：这些字段已被其他页面修改"}, "配置冲突"),
    ({"ok":True, "data":{"saved":False}}, "配置未保存"),
    ({"ok":True, "data":{"persistence_uncertain":True,"saved":True}}, "保存结果待核对"),
    ({"ok":True, "data":{}}, "未收到完整保存回执"),
])
def test_config_unsuccessful_receipt_preserves_edit_and_unlocks(browser, page_server, receipt, notice):
    with browser.new_context() as context:
        setup_config(context)
        page = context.new_page()
        page.goto(f"{page_server}/config/index.html")
        expect(page.locator('#configNote')).to_contain_text('已读取')
        page.evaluate("""receipt => {
          const api = window.AstrBotPluginPage;
          window.requests = [];
          api.apiPost = async (endpoint, body) => {
            window.requests.push({endpoint,body});
            return receipt;
          };
        }""", receipt)
        field = page.locator('[data-config-key=bot_names]')
        field.fill('编辑中')
        page.locator('#btnConfigSave').click()
        expect(page.locator('#configNote.error')).to_contain_text(notice)
        expect(field).to_have_value('编辑中')
        expect(page.locator('#btnConfigSave')).to_be_enabled()
        expect(page.locator('#btnConfigReload')).to_be_enabled()
        expect(page.locator('#actionTitle')).to_have_text('有未保存修改')
        assert page.evaluate("window.requests") == [
            {"endpoint":"config","body":{"config":{"bot_names":["编辑中"]},
             "baseline":{"bot_names":page.evaluate("window.__schema.bot_names.default")}}}
        ]
        assert page.evaluate("window.__savedConfig === undefined")


def test_runtime_only_change_does_not_claim_persistence(browser, page_server):
    with browser.new_context() as context:
        setup_config(context)
        page = context.new_page()
        page.goto(f"{page_server}/config/index.html")
        expect(page.locator('#configNote')).to_contain_text('已读取')
        page.evaluate("""() => {
          const api = window.AstrBotPluginPage, post = api.apiPost;
          api.apiPost = async (endpoint, body) => {
            const result = await post(endpoint, body);
            Object.assign(result.data, {saved:false, persisted:false, applied_keys:['bot_names']});
            return result;
          };
        }""")
        page.locator('[data-config-key=bot_names]').fill('本次运行')
        page.locator('#btnConfigSave').click()
        expect(page.locator('#configNote')).to_contain_text('仅本次运行有效')
        expect(page.locator('#actionTitle')).to_have_text('仅本次运行有效')
        expect(page.locator('#configOverviewState')).to_have_text('仅本次运行')
        expect(page.locator('#btnConfigSave')).to_be_disabled()
        page.reload()
        expect(page.locator('#configNote')).to_contain_text('已读取')
        expect(page.locator('[data-config-key=bot_names]')).not_to_have_value('本次运行')
