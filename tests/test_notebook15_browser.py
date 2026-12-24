import pytest

from .test_phase4_pages11 import install, browser as browser, page_server as page_server


@pytest.mark.parametrize("width", [390, 1280])
def test_verified_word_needs_a_second_click(browser, page_server, width):
    with browser.new_context(viewport={"width": width, "height": 900}) as context:
        page = install(context)
        page.set_default_timeout(4500)
        page.goto(f"{page_server}/memory/index.html?umo=qq:GroupMessage:42")
        page.wait_for_load_state("networkidle")
        page.evaluate("""() => {
          const bridge = window.AstrBotPluginPage, old = bridge.apiGet.bind(bridge);
          window.actions = [];
          window.done = false;
          bridge.apiGet = async (key, ...args) => key !== "notebook" ? old(key, ...args) :
            {ok:true, data:{slang_trials:[
              {id:"w", phrase:"咕咕", legacy_review: window.done ? "recorded" : "pending"},
              {id:"other", phrase:"普通词"}]}};
          bridge.apiPost = async (key, data) => {
            window.actions.push(data);
            if (data.action === "preview_legacy_slang")
              return {ok:true, data:{phrase:"咕咕", meaning:"<b>推迟</b>", entry_id:"e", revision:2}};
            window.done = true;
            return {ok:true,data:{recorded:true}};
          };
        }""")
        page.click("#btnRefresh")
        page.click("#tab-slang")
        button = page.locator("[data-act=preview-word]")
        button.click()
        form = page.locator(".word-review form")
        assert "<b>推迟</b>" in form.inner_text() and not form.locator("b").count()
        assert not form.locator("input").is_checked()
        form.locator("button[type=submit]").click()
        assert len(page.evaluate("actions")) == 1
        form.locator("[data-act=cancel-word]").click()
        assert not form.count()
        button.click()
        form.locator("input").check()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        form.locator("button[type=submit]").click()
        page.get_by_text("已记录核对 · 未授权试说").wait_for()
        assert not button.count()
        assert page.evaluate("actions[2]") == dict(action="confirm_legacy_slang", umo="qq:GroupMessage:42",
            id="w", phrase="咕咕", meaning="<b>推迟</b>", entry_id="e", revision=2, confirmed=True)
