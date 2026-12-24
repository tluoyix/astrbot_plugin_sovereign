"""First-use flows on the real pages with an isolated Dashboard bridge and synthetic records."""

import pytest

from .test_ui_theme_browser import browser as browser, page_server as page_server
from playwright.sync_api import expect

GROUP = "mock:GroupMessage:g1"
OTHER = "mock:GroupMessage:g2"


@pytest.fixture
def open_panel(browser, page_server):
    errors = []
    with browser.new_context() as context:
        def open_page(name, handlers, *, width=1280, query=""):
            def request(method, route, params):
                handler = handlers.get((method, route))
                try:
                    return {"ok": True, "data": handler(params) if handler else {}}
                except ValueError as error:
                    return {"ok": False, "error": str(error)}

            context.expose_function("panelRequest", request)
            context.add_init_script("""window.AstrBotPluginPage = {
                ready: async () => {}, t: (_key, fallback) => fallback,
                apiGet: (route, params={}) => panelRequest('GET', route, params),
                apiPost: (route, params={}) => panelRequest('POST', route, params)
            };""")
            page = context.new_page()
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.set_default_timeout(4000)
            page.set_viewport_size({"width": width, "height": 900})
            page.goto(f"{page_server}/{name}/index.html{query}")
            expect(page.locator("#btnRefresh" if name == "memory" else "#refresh")).to_be_enabled()
            return page

        yield open_page
        assert not errors


def test_empty_notebook_then_first_anniversary(open_panel, tmp_path):
    from astrbot_plugin_sovereign.core.group_memory import GroupMemoryNotebook

    book = GroupMemoryNotebook(tmp_path)
    sessions, saved = [], []

    def add(body):
        saved.append(body)
        data = {k: v for k, v in body.items() if k != "action"}
        add_record = book.add_anniversary if body["action"] == "add_anniversary" else book.add_reminder
        return {"item": add_record(**data)}

    page = open_panel("memory", {
        ("GET", "read_air"): lambda _: {"sessions": sessions},
        ("GET", "notebook"): lambda q: book.list_all(q["umo"]),
        ("GET", "narrative"): lambda _: {"enabled": False},
        ("POST", "notebook"): add,
    })
    expect(page.locator("#listEmpty")).to_contain_text("刷新")
    expect(page.locator("#btnAdd")).to_be_disabled()
    expect(page.locator("#addFields [name=title]")).to_be_disabled()
    sessions.append({"session_key": GROUP, "group_id": "g1"})
    page.click("#btnRefresh")
    expect(page.locator("#sessionSelect option")).to_have_count(2)
    expect(page.locator("#sessionSelect")).to_have_value("")
    page.select_option("#sessionSelect", GROUP)
    expect(page.locator("#listEmpty")).to_contain_text("还没有纪念日")
    for field, value in (("title", "群庆"), ("month", "8"), ("day", "1")):
        page.fill(f"#addFields [name={field}]", value)
    page.click("#btnAdd")
    expect(page.locator("#listHost")).to_contain_text("8/1")
    assert saved == [dict(umo=GROUP, action="add_anniversary", title="群庆", month=8,
                          day=1, note="", public=False)]
    page.click("#tab-reminders")
    page.fill("[name=text]", "带三脚架")
    page.fill("[name=due_local]", "2099-06-02T10:00")
    page.click("#btnAdd")
    expect(page.locator("#listHost")).to_contain_text("仅定时提醒")
    reminder = GroupMemoryNotebook(tmp_path).list_all(GROUP)["reminders"][0]
    assert reminder["text"] == "带三脚架" and not reminder["public"]
    expect(page.locator("#narrativeStatus")).to_contain_text("纪念日和约定可单独记录")


def test_learning_empty_scope_and_first_term(open_panel):
    sessions, entries, queue = [], [], []

    def approve(body):
        if body["action"] == "approve" and body["id"] == "proposal":
            entries.append(dict(id="entry", key="老地方", value="旧馆天台", revision=1))
            queue.clear()
        return {"state": "applied"}

    page = open_panel("learning", {
        ("GET", "learning/overview"): lambda _: {"enabled": True, "sessions": sessions},
        ("POST", "learning/review_queue"): lambda _: {"proposals": queue, "total": len(queue)},
        ("POST", "learning/entries"): lambda _: {"entries": entries, "total": len(entries)},
        ("POST", "learning/action"): approve,
    })
    expect(page.locator("#queueList")).to_contain_text("接管")
    sessions.append(GROUP)
    page.click("#refresh")
    expect(page.locator("#libraryList")).to_contain_text("/纠正黑话")
    expect(page.locator("#queueList")).to_contain_text("全部待决")
    page.click("#btnLoadJargon")
    expect(page.locator("#jargonStatus")).to_contain_text("/群黑话")
    expect(page.locator("#btnJargonPropose")).to_be_disabled()
    queue.append(dict(id="proposal", scope=GROUP, category="jargon", key="老地方",
                      value="旧馆天台", updated=42, can_approve=True))
    page.click("#refresh")
    page.click("[data-approve]")
    expect(page.locator("#libraryList")).to_contain_text("旧馆天台")
    page.click("#btnLoadJargon")
    expect(page.locator("#jargonMeaning")).to_have_value("旧馆天台")
    expect(page.locator("#btnJargonPropose")).to_be_enabled()


def test_learning_all_groups_survives_refresh(open_panel):
    scopes = []

    def queue(body):
        scopes.append(body["scope"])
        rows = [] if body["scope"] == GROUP else [
            dict(id="p2", scope=OTHER, category="jargon", key="第二群提案", updated=22)
        ]
        return {"proposals": rows, "total": len(rows)}

    page = open_panel("learning", {
        ("GET", "learning/overview"): lambda _: {"enabled": True, "sessions": [GROUP, OTHER]},
        ("POST", "learning/review_queue"): queue,
    })
    expect(page.locator("#scopeSelect")).to_have_value(GROUP)
    page.select_option("#scopeSelect", "")
    expect(page.locator("#queueList")).to_contain_text("第二群提案")
    page.click("#refresh")
    expect(page.locator("#refresh")).to_be_enabled()
    expect(page.locator("#scopeSelect")).to_have_value("")
    assert scopes == [GROUP, "", ""]
    expect(page.locator("#purgeConfirm")).to_be_disabled()


def test_learning_late_queue_and_term_cannot_repopulate_all_groups(open_panel):
    page = open_panel("learning", {
        ("GET", "learning/overview"): lambda _: {"enabled": True, "sessions": [GROUP, OTHER]},
        ("POST", "learning/review_queue"): lambda _: {"proposals": []},
    })
    expect(page.locator("#libraryList")).to_contain_text("/纠正黑话")
    page.evaluate("""() => {
        const api = window.AstrBotPluginPage, post = api.apiPost;
        api.apiPost = (name, body) => {
            if (!body.scope) return post(name, body);
            if (name === 'learning/entries') return new Promise(resolve => {
                window.releaseTerm = () => resolve({ok:true, data:{total:1,
                    entries:[{key:'旧群词条', id:'old', revision:1, value:'旧义'}]}});
            });
            if (name === 'learning/review_queue') return new Promise(resolve => {
                window.releaseQueue = () => resolve({ok:true, data:{total:1,
                    proposals:[{id:'old', key:'旧群提案', can_approve:true}]}});
            });
            return post(name, body);
        };
    }""")
    page.click("#btnLoadJargon")
    page.click("#btnQueueSearch")
    page.select_option("#scopeSelect", "")
    expect(page.locator("#purgeConfirm")).to_be_disabled()
    page.evaluate("() => { window.releaseTerm(); window.releaseQueue(); }")
    expect(page.locator("#jargonEntrySelect option")).to_have_count(0)
    expect(page.locator("#btnJargonPropose")).to_be_disabled()
    expect(page.locator("#queueList")).not_to_contain_text("旧群提案")


def test_learning_inactive_link_does_not_query_a_different_group(open_panel):
    calls = []

    def invalid(body):
        calls.append(body["scope"])
        raise ValueError("scope not enabled")

    page = open_panel("learning", {
        ("GET", "learning/overview"): lambda _: {"enabled": True, "sessions": []},
        ("POST", "learning/entries"): invalid,
        ("POST", "learning/review_queue"): invalid,
    }, query=f"?umo={GROUP}")
    expect(page.locator("#scopeSelect")).to_have_value(GROUP)
    expect(page.locator("#status")).to_contain_text("已连接")
    expect(page.locator("#queueList")).to_contain_text("接管")
    expect(page.locator("#btnAnalyze")).to_be_disabled()
    assert not calls


def test_world_first_card_and_book_entry_survive_reload(open_panel):
    from contextlib import closing

    from astrbot_plugin_sovereign.core.sovereign.world_derive.services.worldbook import WorldBookService
    from astrbot_plugin_sovereign.core.sovereign.world_derive.store.world_store import WorldSQLiteStore

    with closing(WorldSQLiteStore(":memory:")) as store:
        service = WorldBookService(store)
        page = open_panel("world", {
            ("GET", "world/overview"): lambda _: {"persona_id": "unit", "personas": ["unit"]},
            ("GET", "world/cards"): lambda _: {"items": [c.to_dict() for c in store.list_cards()]},
            ("POST", "world/cards"): lambda b: service.save_card(b["card"]),
            ("GET", "world/worldbooks"): lambda _: {"items": [b.to_dict() for b in store.list_worldbooks()]},
            ("POST", "world/worldbooks"): lambda b: service.save_worldbook(b["book"]),
            ("POST", "world/worldbooks/entry"): lambda b: service.mutate_worldbook_entry(
                b["book_id"], action=b["action"], entry_data=b["entry"]),
        })
        expect(page.locator("#cardList")).to_contain_text("还没有角色卡")
        page.fill("#cardName", "小满")
        page.click("#btnCreateCard")
        expect(page.locator("#cardList")).to_contain_text("小满")
        assert store.get_card_by_persona("unit").name == "小满"
        page.fill("#bookName", "旧馆指南")
        page.click("#btnSaveBook")
        expect(page.locator("#entryList")).to_contain_text("还没有条目")
        page.fill("#entryKeys", "天台")
        page.fill("#entryContent", "天台从东门上楼")
        page.click("#btnSaveEntry")
        expect(page.locator("#entryList")).to_contain_text("天台从东门上楼")
        page.reload()
        expect(page.locator("#entryList")).to_contain_text("天台从东门上楼")
        assert len(service.match("天台").matched) == 1


def test_world_schedule_retry_and_command_catalog(open_panel):
    from astrbot_plugin_sovereign.core.sovereign.world_derive.services.commands_tools import WorldCommandService

    items = []
    attempts = []

    def save(body):
        attempts.append(body)
        if len(attempts) == 1:
            raise ValueError("暂时无法保存")
        items.append(body["item"])
        return {"daily_plan": items}

    page = open_panel("world", {
        ("GET", "world/overview"): lambda _: {"persona_id": "unit", "personas": ["unit"]},
        ("GET", "world/schedule"): lambda _: {"daily_plan": items},
        ("GET", "world/commands"): lambda _: WorldCommandService.catalog(None),
        ("POST", "world/schedule"): save,
    })
    expect(page.locator("#commandList")).to_contain_text("/世界手账")
    expect(page.locator("#commandList")).to_contain_text("/角色世界")
    page.fill("#schedActivity", "整理书架")
    page.click("#btnAddSchedule")
    expect(page.locator("#scheduleStatus")).to_contain_text("暂时无法保存")
    expect(page.locator("#schedActivity")).to_have_value("整理书架")
    page.click("#btnAddSchedule")
    expect(page.locator("#scheduleList")).to_contain_text("整理书架")
    expect(page.locator("#schedActivity")).to_have_value("")
    assert attempts[0] == attempts[1] and attempts[1]["persona_id"] == "unit"


@pytest.mark.parametrize("width", [390, 1280])
def test_manual_clipping_adds_candidate_and_keeps_duplicate(open_panel, width):
    calls, items = [], []

    def submit(body):
        calls.append(body)
        if len(calls) > 1:
            return {"accepted": False, "added": 0, "candidate": None}
        items.append(dict(candidate_id="clip", title=body["title"], source_kind="manual"))
        return {"accepted": True, "added": 1, "candidate": items[0]}

    page = open_panel("horizons", {
        ("GET", "horizons/overview"): lambda _: {"enabled": True, "ready": True, "active_identity": "unit",
                                                 "personas": [{"identity": "unit"}]},
        ("GET", "horizons/sources"): lambda q: ({"items": items, "total": len(items)}
                                               if q.get("candidates") else {"sources": []}),
        ("GET", "horizons_bilibili/config"): lambda _: {"jitter": 1.5},
        ("POST", "horizons/sources"): submit,
    }, width=width)
    page.select_option("#sourceKind", "manual")
    expect(page.locator("#manualText")).to_be_visible()
    page.fill("#manualText", "  ")
    page.click("#btnAddSource")
    assert not calls
    for attempt in range(2):
        page.fill("#manualTitle", "观星")
        page.fill("#manualText", "今夜在旧馆天台集合。")
        page.click("#btnAddSource")
        expect(page.locator("#candidateList")).to_contain_text("观星")
        expect(page.locator("#btnAddSource")).to_be_enabled()
        if attempt == 0:
            expect(page.locator("#manualText")).to_have_value("")
    expect(page.locator("#feedStatus")).to_contain_text("未新增")
    expect(page.locator("#manualText")).to_have_value("今夜在旧馆天台集合。")
    assert calls == [dict(identity="unit", op="manual_feed", title="观星", text="今夜在旧馆天台集合。")] * 2
    assert "/安利" in page.locator("main").inner_text()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


def test_inactive_url_does_not_block_ebook_and_errors_keep_draft(open_panel):
    calls = []

    def reject(body):
        calls.append(body)
        raise ValueError("暂时无法保存")

    page = open_panel("horizons", {
        ("GET", "horizons/overview"): lambda _: {"enabled": True, "ready": True},
        ("GET", "horizons_bilibili/config"): lambda _: {"jitter": 1.5},
        ("POST", "horizons/sources"): reject,
    })
    page.fill("#feedUrl", "bad")
    page.select_option("#sourceKind", "ebook")
    page.fill("#ebookTitle", "钟楼")
    page.click("#btnAddSource")
    expect(page.locator("#feedStatus")).to_contain_text("暂时无法保存")
    expect(page.locator("#ebookTitle")).to_have_value("钟楼")
    assert len(calls) == 1 and calls[0]["config"] == {"provider": "gutenberg", "title": "钟楼"}
    page.select_option("#sourceKind", "feed")
    expect(page.locator("#feedUrl")).to_have_value("bad")
    page.fill("#feedUrl", "https://news.invalid/rss")
    page.click("#btnAddSource")
    expect(page.locator("#feedStatus")).to_contain_text("暂时无法保存")
    expect(page.locator("#feedUrl")).to_have_value("https://news.invalid/rss")
    assert calls[1]["source_kind"] == "feed"
