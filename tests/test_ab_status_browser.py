from .test_ui_theme_browser import browser as browser, page_server as page_server, setup
from .test_config_simple_browser import setup_config
import pytest

@pytest.mark.parametrize("width,code,label", [
    (390, "confirmed_media", "媒体已确认"), (1366, "confirmed_text", "文字已确认"),
    (390, "partial", "部分已确认"), (1366, "confirmed_mixed", "文字及媒体已确认"),
    (390, "unconfirmed", "送达待确认"), (1366, "failed", "发送失败"),
])
def test_budget_phases_are_distinct(browser, page_server, width, code, label):
    with browser.new_context(viewport={"width": width, "height": 900}) as context:
        setup(context, {"ui": "day"})
        context.add_init_script("""
          document.addEventListener('readystatechange', () => {
            if (document.readyState !== 'interactive') return;
            const api = window.AstrBotPluginPage, get = api.apiGet;
            const umo = 'abc:GroupMessage:42';
            api.apiGet = async (key,params) => {
              if (key === 'sovereign/status') return {ok:true,data:{sessions:[{umo,energy:0.8}]}};
              if (key === 'sovereign/trace') return {ok:true,data:{items:[{umo,trace:'1234'}]}};
              if (key === 'sovereign/evidence') return {ok:true,data:{
                 umo,mode:'current',trace:null,parts:{budget:{available:true,data:{
                    used:1,limit:4,tools:0,permit:{reason:"jev_decline"},strategy:"integrated",
                    stages:{question:'valid',advice:'allow',gate:'withhold',exit:'discarded',delivery:'TEST_DELIVERY'},
                    events:[{kind:'model',stage:'jev',status:'ok',ms:134,queue_ms:11,provider_ms:123}]
                 }}}}};
              return get(key,params);
            }
          })
        """.replace("TEST_DELIVERY",code))
        page = context.new_page()
        page.goto(f"{page_server}/sovereign/index.html?umo=abc:GroupMessage:42")
        page.locator('[data-observe=current]').click()
        panel=page.locator('#p2-body')
        page.get_by_text('合并许可',exact=True).wait_for()
        body=panel.inner_text()
        assert all(s in body for s in [label,'问卷建议静默','逻辑区同时处理','统御建议','合并许可','放行','拦截','已丢弃','11 / 123 ms'])
        assert page.evaluate('document.body.scrollWidth<=innerWidth+1')


def test_memory_only_warning(browser,page_server):
    with browser.new_context() as context:
        setup_config(context)
        page=context.new_page()
        page.goto(f"{page_server}/config/index.html")
        page.wait_for_load_state('networkidle')
        page.evaluate("""() => {
             const api=window.AstrBotPluginPage,post=api.apiPost;
             api.apiPost=async(k,b)=>{const v=await post(k,b);
             if(k==='config'){v.data.persisted=false;v.data.saved=false}
             return v};
        }""")
        page.locator('[data-config-key=bot_names]').fill("new test name")
        page.locator('#btnConfigSave').click()
        page.get_by_text('宿主未提供持久化保存',exact=False).first.wait_for()
