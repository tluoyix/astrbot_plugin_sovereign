"""Local browser contracts for historical evidence and explicit notebook consent."""
import pytest
from .test_ui_theme_browser import browser as browser, page_server as page_server, setup


def install(context):
    setup(context, {"ui":"day"})
    context.add_init_script("""
    addEventListener("DOMContentLoaded", () => {});
    sessionStorage.setItem('dynamics_shared_umo', 'qq:GroupMessage:42');
    """)
    page = context.new_page()
    return page


@pytest.mark.parametrize("size", [390, 1280])
def test_replay_and_synthetic_results_are_distinct(browser, page_server, size):
    with browser.new_context(viewport={"width":size,"height":900}) as context:
        page = install(context)
        page.goto(f"{page_server}/replay/index.html?umo=qq:GroupMessage:42")
        page.wait_for_load_state("networkidle")
        page.evaluate("""() => {
            window.calls = [];
            window.AstrBotPluginPage.apiPost = async (key, data) => {
              window.calls.push([key, data]);
              return {ok:true, data: {historical:{admitted:false,branch:'cooldown',outcome:'withheld'},
                local_admission:{allowed:false,reason:'cooling'},
                control:{summary:'本群观察'},baseline:{recipient_rule:{rule:'bot_reply',targeted:true}},
                draft:{}, reproducible:false}};
            };
        }""")
        page.fill("#dryRunText", "private example")
        page.fill("#dryRunMessageId", "m1")
        page.click("#btnRunDryRun")
        page.wait_for_function("document.getElementById('dryRunResult').textContent.includes('cooldown')")
        assert "withheld" in page.locator("#dryRunResult").inner_text()
        assert "否决 · 深度冷却" in page.locator("#dryRunResult").inner_text()
        assert "无法重算" in page.locator("#dryRunStatus").inner_text()
        sent = page.evaluate("window.calls[0]")
        assert sent[0] == "dry_run" and sent[1]["msg_id"] == "m1" and sent[1]["text"] == ""
        assert sent[1]["session_key"] == "qq:GroupMessage:42"
        page.fill("#dryRunMessageId", "")
        page.click("#btnRunDryRun")
        page.wait_for_function("document.getElementById('dryRunResult').textContent.includes('旧问卷')")
        assert "cooldown" not in page.locator("#dryRunResult").inner_text()


def test_notebook_public_is_opt_in_and_clears_after_save(browser, page_server):
    with browser.new_context() as context:
        page = install(context)
        page.goto(f"{page_server}/memory/index.html?umo=qq:GroupMessage:42")
        page.wait_for_load_state("networkidle")
        page.evaluate("""() => {
            window.changes = [];
            window.AstrBotPluginPage.apiPost = async (key, data) => {
              window.changes.push([key, data]);
              return {ok:true, data:{ok:true}};
            };
        }""")
        toggle = page.locator('#addForm [name="public"]')
        assert not toggle.is_checked()
        page.fill('#addForm [name="title"]', "群庆")
        page.fill('#addForm [name="month"]', "3")
        page.fill('#addForm [name="day"]', "15")
        toggle.check()
        page.click("#btnAdd")
        page.wait_for_function("window.changes.length > 0")
        first = page.evaluate("window.changes[0]")
        assert first[0] == "notebook" and first[1]["public"] is True
        assert first[1]["umo"] == "qq:GroupMessage:42"
        assert not toggle.is_checked()
        page.click("#tab-reminders")
        assert not toggle.is_checked()
