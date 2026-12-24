"""The inventory and decision diagnostics only expose status metadata."""
import pytest

from .test_ui_theme_browser import browser as browser, page_server as page_server, setup


@pytest.mark.parametrize("state,label", [
    ("ready", "已就绪"), ("partial", "接口不完整"), ("missing", "未发现"),
    ("disabled", "已停用"), ("loading", "初始化中"), ("error", "读取失败"),
    ("conflict", "实例冲突"), ("PRIVATE", "状态未知"),
])
def test_inventory_uses_only_known_ids_and_states(browser, page_server, state, label):
    with browser.new_context(viewport={"width": 390, "height": 844}) as context:
        setup(context, {"ui": "day"})
        page = context.new_page()
        page.goto(f"{page_server}/console/index.html")
        page.locator("#tab-integrations").click()
        page.evaluate("""async state => {
          const {renderIntegrations} = await import('./integrations.js');
          const row = {id:'livingmemory',state,name:'<img src=x>',detail:'PRIVATE',errors:['PRIVATE'],
                       version:'PRIVATE',role:'PRIVATE',settings:'PRIVATE',body:'PRIVATE'};
          row.circular = row;
          renderIntegrations({schema_version:1,companions:[row,null,{id:'PRIVATE',state:'ready'},
            {id:'fish_heart',state:'ready'},{id:'fish_heart',state:'ready'}],
            internal:[{id:'world',state:'loading'},{id:'learning',state:'ready'},
                      {id:'horizons',state:'disabled'}]}, false);
        }""", state)
        panel = page.locator("#integrationPanel")
        assert panel.locator("#integrationProviders article").count() == 4
        assert panel.locator("#integrationInternal article").count() == 3
        for key, expected in {"livingmemory": label, "fish_heart": "实例冲突", "visual_media": "状态未知",
                              "learning": "已就绪", "horizons": "已停用", "world": "初始化中",
                              "sovereign": "已停用"}.items():
            assert expected in panel.locator(f'[data-integration="{key}"]').inner_text()
        assert "PRIVATE" not in panel.inner_html() and panel.locator("img").count() == 0
        assert panel.locator("#integrationCount").inner_text() == "1 / 3"
        assert panel.locator("#decisionLayer").count() == 1


def test_notebook_explains_memory_ownership_without_dead_link(browser, page_server):
    with browser.new_context() as context:
        setup(context, {"ui": "day"})
        page = context.new_page()
        page.goto(f"{page_server}/memory/index.html")
        assert "LivingMemory" in page.locator(".notebook-scope").inner_text()
        assert page.locator(".notebook-scope button").count() == 1
        assert page.locator("#btnBackConsoleFromMemory").is_visible()
        assert page.locator("#sessionSelect").is_visible()


def test_decision_layer_card_reports_the_backend_without_markup(browser, page_server):
    with browser.new_context(viewport={"width": 390, "height": 844}) as context:
        setup(context, {"ui": "day"})
        page = context.new_page()
        page.goto(f"{page_server}/console/index.html")
        page.wait_for_selector("#integrationPanel", state="attached")
        page.evaluate("""async () => {
          const {renderDecisionLayer} = await import('./integrations.js');
          renderDecisionLayer({backend:'jev', enabled:true, status:'available', detail:'ready',
            error_code:'', model:'jev-latest', served_model:'jev-1.13.0',
            endpoint_host:'api.typesafe.ai', calls:3, failures:1,
            request_id:'req_42', min_confidence:0.6});
        }""")
        card = page.locator("#decisionLayer")
        text = card.text_content()
        assert "Jev 决策模型" in text and "api.typesafe.ai" in text
        assert "实答 jev-1.13.0" in text and "req_42" in text
        assert "3 次 · 失败 1 次" in text and "0.6" in text
        page.evaluate("""async () => {
          const {renderDecisionLayer} = await import('./integrations.js');
          renderDecisionLayer({backend:'jev', status:'degraded',
            error_code:'<img src=x onerror=alert(1)>', model:'<b>model</b>'});
        }""")
        assert card.locator("img").count() == 0 and card.locator("b").count() == 0
        assert "<img" not in card.text_content()
