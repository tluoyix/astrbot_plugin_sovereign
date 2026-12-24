"""Real-browser contracts for the ancillary workspaces using the host bridge seam."""
from pathlib import Path
import os

import pytest
from .test_config_simple_browser import setup_config
from .test_ui_theme_browser import browser as browser, page_server as page_server
from playwright.sync_api import expect


# Keep historical node IDs so the release ledger can compare each case directly.
# The host now serves one app. Today is the console policy tab, manners is
# searchable configuration, and the per-session mute lives in the notebook.
def setup_workspace(context):
    context.add_init_script(r"""
      window.writes = [];
      window.stored = {presence_knob:'sensible'};
      window.book = {anniversaries:[{id:'a1',title:'群庆',month:6,day:12}],reminders:[],slang_trials:[]};
      const ok = data => ({ok:true,data});
      const sessions = ['group-a','group-b'].map(session_key => ({session_key,group_id:session_key}));
      const air = {sessions, occasion:{kind:'neutral',reason_zh:'大家正在轻松聊天'},
        quiet_count:8, intervene_count:2, why_silent:[{reason_zh:'正在认真倾听',session_id:'group-a'}]};
      window.AstrBotPluginPage = {
        ready: async () => {}, t: (_key, fallback) => fallback,
        apiGet: async (endpoint, params = {}) => {
          if(endpoint === 'ui_preferences') return ok({});
          if(endpoint === 'page_nav') return ok({content_path:'/'+params.page+'/index.html?asset_token=test'});
          if(endpoint === 'overview') return ok({enabled:true,sessions,...window.stored,read_air:air});
          if(endpoint === 'session') return ok({session_key:params.session_key,group_id:params.session_key,
            model_decision:{reason_code:'current-'+params.session_key},nodes:[]});
          if(endpoint === 'group_profiles') return ok({session_key:params.session_key,selected:{overrides:{}}});
          if(endpoint === 'read_air') return ok(air);
          if(endpoint === 'notebook') return ok(window.book);
          return ok({});
        },
        apiPost: async (endpoint, body) => {
          window.writes.push({endpoint,body});
          if(endpoint === 'config') {
            if (window.saveError) return {ok:false,status:'error',message:window.saveError};
            if (window.receipt) return ok(window.receipt);
            Object.assign(window.stored,body.config);
            return ok({saved:true,persisted:true,stored:window.stored,effective:window.stored,
                       applied_keys:Object.keys(body.config)});
          }
          if(endpoint === 'notebook') {
            if(body.action === 'add_anniversary') window.book.anniversaries.push({...body,id:'a2'});
            if(body.action === 'remove_anniversary') window.book.anniversaries = window.book.anniversaries.filter(x => x.id !== body.id);
            if(body.action === 'mute_tonight') window.book.mute_until = Date.now()/1000 + body.hours*3600;
          }
          return ok({});
        }
      };
    """)


def open_console(page, page_server):
    response = page.goto(f'{page_server}/console/index.html?umo=group-a')
    assert response.ok
    expect(page.locator('#linkLabel')).to_have_text('插件已连接')
    expect(page.locator('#roomId')).to_have_text('group-a')


@pytest.mark.parametrize('name', ['today', 'memory'])
def test_missing_session_selection_matches_mutation_target(browser, page_server, name):
    with browser.new_context() as context:
        setup_workspace(context)
        page = context.new_page()
        # Both mutations now belong to the notebook. A stale local choice must
        # never override the explicit session supplied by the host.
        page.add_init_script("localStorage.setItem('cd_wire_umo', 'group-b');")
        page.goto(f'{page_server}/memory/index.html?umo=missing-group')
        expect(page.locator('#linkLabel')).to_have_text('已连接')
        expect(page.locator('#sessionSelect')).to_have_value('missing-group')
        expect(page.locator('#sessionSelect option:checked')).to_contain_text('当前未活跃')
        if name == 'today':
            page.locator('#btnMuteTonight').click()
            expect(page.locator('#btnUnmute')).to_be_visible()
            assert page.evaluate('window.writes') == [
                {'endpoint':'notebook','body':{'umo':'missing-group','action':'mute_tonight','hours':10}}
            ]
        else:
            page.locator('[name="title"]').fill('缺失会话记录')
            page.locator('[name="month"]').fill('9')
            page.locator('[name="day"]').fill('12')
            page.locator('#btnAdd').click()
        page.wait_for_function('window.writes.length > 0')
        assert page.evaluate('window.writes[0].body.umo') == 'missing-group'


def test_navigation_guard_runs_after_signing_and_cancel_can_retry(browser, page_server):
    with browser.new_context() as context:
        setup_workspace(context)
        page = context.new_page()
        open_console(page, page_server)
        page.locator('#pluginNavMore > summary').click()
        page.evaluate("""() => {
          window.guardCalls = 0;
          window.navTargets = [];
          window.DynamicsBeforeNavigate = () => {window.guardCalls++; return false;};
          const original = window.AstrBotPluginPage.apiGet;
          window.AstrBotPluginPage.apiGet = (endpoint, params) => endpoint === 'page_nav'
            ? new Promise(resolve => {
              window.navTargets.push(params.page);
              window.releaseNav = () => resolve({ok:true,data:{content_path:'/memory/index.html?asset_token=test'}});
            })
            : original(endpoint, params);
        }""")
        button = page.locator('[data-nav-page="memory"]')
        button.click()
        page.wait_for_function("typeof window.releaseNav === 'function'")
        expect(button).to_be_disabled()
        assert page.evaluate('window.guardCalls') == 0
        page.evaluate('window.releaseNav()')
        expect(button).to_be_enabled()
        assert page.evaluate('window.guardCalls') == 1
        expect(page.locator('#pluginNavNote')).to_contain_text('已取消跳转')
        button.click()
        page.evaluate('window.releaseNav()')
        expect(button).to_be_enabled()
        assert page.evaluate('window.guardCalls') == 2
        assert page.evaluate('window.navTargets') == ['memory', 'memory']
        expect(button).not_to_have_attribute('aria-busy', 'true')
        assert '/console/' in page.url


def test_browser_beforeunload_cancel_restores_navigation_button(browser, page_server):
    with browser.new_context() as context:
        setup_workspace(context)
        page = context.new_page()
        open_console(page, page_server)
        page.locator('#pluginNavMore > summary').click()
        page.evaluate("""() => {
          const original = window.AstrBotPluginPage.apiGet;
          window.AstrBotPluginPage.apiGet = async (endpoint, params) => endpoint === 'page_nav'
            ? {ok:true,data:{content_path:'/memory/index.html?asset_token=test'}} : original(endpoint, params);
          window.addEventListener('beforeunload', event => {event.preventDefault(); event.returnValue='';});
        }""")
        dialogs = []
        def dismiss(dialog):
            dialogs.append(dialog.type)
            dialog.dismiss()
        page.on('dialog', dismiss)
        button = page.locator('[data-nav-page="memory"]')
        button.click()
        expect(button).to_be_enabled()
        assert dialogs == ['beforeunload']
        assert '/console/' in page.url


@pytest.mark.parametrize('name', ['today', 'manners', 'memory'])
@pytest.mark.parametrize('theme', ['day', 'night'])
@pytest.mark.parametrize('width', [1366, 375])
def test_secondary_workspace_layout(browser, page_server, name, theme, width):
    with browser.new_context(viewport={'width':width,'height':940}) as context:
        if name == 'manners':
            setup_config(context, theme)
        else:
            setup_workspace(context)
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        target = {'today':'console', 'manners':'config', 'memory':'memory'}[name]
        response = page.goto(f'{page_server}/{target}/index.html?ui={theme}&umo=group-a')
        assert response.ok
        if name == 'today':
            expect(page.locator('#linkLabel')).to_have_text('插件已连接')
            page.locator('#tab-policy').click()
            expect(page.locator('#statOccasionHint')).to_have_text('大家正在轻松聊天')
            expect(page.locator('#presenceSelect')).to_be_enabled()
            card = page.locator('#readAirPanel .stat').first
        elif name == 'manners':
            expect(page.locator('#configNote')).to_contain_text('已读取')
            page.locator('#configSearch').fill('relay_baton_enabled')
            expect(page.locator('[data-config-key=relay_baton_enabled]')).to_be_checked()
            card = page.locator('.config-field:visible').first
        else:
            expect(page.locator('#linkLabel')).to_have_text('已连接')
            card = page.locator('.wire-card').first
        expect(card).to_be_visible()
        expect(page.locator('html')).to_have_attribute('data-ui-theme', theme)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        if theme == 'night':
            assert card.evaluate('(node) => getComputedStyle(node).backgroundColor') != 'rgb(255, 255, 255)'
            assert page.evaluate("getComputedStyle(document.documentElement).colorScheme") == "dark"
        screenshot_dir = os.environ.get('SECONDARY_SCREENSHOT_DIR')
        if screenshot_dir:
            path = Path(screenshot_dir)
            path.mkdir(parents=True,exist_ok=True)
            page.screenshot(path=str(path/f'{name}-{theme}-{width}.png'),full_page=True)
        assert errors == []


def test_today_presence_scope_and_stale_read(browser, page_server):
    with browser.new_context() as context:
        setup_workspace(context)
        page = context.new_page()
        open_console(page, page_server)
        page.locator('#tab-policy').click()
        expect(page.locator('#presenceForm')).to_contain_text('全局默认参与程度')
        page.locator('#presenceSelect').select_option('lively')
        assert page.evaluate('window.writes') == []
        page.locator('#btnPresence').click()
        expect(page.locator('#statPresence')).to_have_text('活跃')
        expect(page.locator('#presenceSelect')).to_have_value('lively')
        expect(page.locator('#presenceNote')).to_contain_text('分群覆盖优先')
        assert page.evaluate('window.writes') == [
            {'endpoint':'config','body':{'config':{'presence_knob':'lively'},'baseline':{'presence_knob':'sensible'}}}
        ]
        page.locator('#tab-sessions').click()
        page.evaluate("""() => {
          const original = window.AstrBotPluginPage.apiGet;
          window.AstrBotPluginPage.apiGet = (endpoint, params) => endpoint === 'session' && params.session_key === 'group-b'
            ? new Promise(resolve => window.releaseRead = () => resolve({ok:true,data:{
                session_key:'group-b',group_id:'过期结果',model_decision:{reason_code:'stale'},nodes:[]}}))
            : original(endpoint, params);
        }""")
        page.locator('.channel[data-session-key="group-b"]').click()
        page.wait_for_function("typeof window.releaseRead === 'function'")
        page.locator('.channel[data-session-key="group-a"]').click()
        expect(page.locator('#roomId')).to_have_text('group-a')
        expect(page.locator('#roomDecisionStrip')).to_contain_text('current-group-a')
        page.evaluate('async () => { window.releaseRead(); await new Promise(requestAnimationFrame); }')
        expect(page.locator('#roomId')).to_have_text('group-a')
        expect(page.locator('#roomDecisionStrip')).to_contain_text('current-group-a')
        expect(page.locator('.channel[aria-pressed=true]')).to_have_attribute('data-session-key', 'group-a')
        page.locator('#tab-policy').click()
        expect(page.locator('#statOccasionHint')).to_have_text('大家正在轻松聊天')


def test_today_read_failure_is_not_reported_as_an_empty_state(browser, page_server):
    with browser.new_context() as context:
        setup_workspace(context)
        page = context.new_page()
        open_console(page, page_server)
        page.evaluate("""() => {
          const original = window.AstrBotPluginPage.apiGet;
          window.AstrBotPluginPage.apiGet = async (endpoint, params) => {
            if (endpoint === 'overview') throw new Error('read air unavailable');
            return original(endpoint, params);
          };
        }""")
        page.locator('#btnRefresh').click()
        expect(page.locator('#linkLabel')).to_contain_text('读空气暂时不可用')
        expect(page.locator('#channelList')).to_contain_text('连接中断')
        expect(page.locator('#btnCool')).to_be_disabled()
        page.locator('#tab-policy').click()
        for selector in ['#statOccasionHint', '#whySilentState']:
            expect(page.locator(selector)).to_be_visible()
            expect(page.locator(selector)).to_contain_text('读空气暂时不可用')
            expect(page.locator(selector)).not_to_contain_text('暂无记录')
        expect(page.locator('#statQuiet')).to_have_text('—')
        expect(page.locator('#btnPresence')).to_be_disabled()
        assert page.evaluate('window.writes') == []


def test_manners_load_failure_says_so_instead_of_showing_blank_cards(browser, page_server):
    with browser.new_context() as context:
        setup_config(context)
        page = context.new_page()
        page.add_init_script("""
          const original = window.AstrBotPluginPage.apiGet;
          window.AstrBotPluginPage.apiGet = async (endpoint, params) => {
            if (endpoint === 'config') throw new Error('config unavailable');
            return original(endpoint, params);
          };
        """)
        page.goto(f'{page_server}/config/index.html')
        expect(page.locator('#configNote.error')).to_be_visible()
        expect(page.locator('#configNote')).to_contain_text('暂时读不到')
        expect(page.locator('#configForm')).to_be_empty()
        expect(page.locator('#btnConfigSave')).to_be_disabled()


def test_manners_toggle_and_keyboard_focus(browser, page_server):
    with browser.new_context() as context:
        setup_config(context)
        page = context.new_page()
        page.goto(f'{page_server}/config/index.html')
        expect(page.locator('#configNote')).to_contain_text('已读取')
        page.evaluate("""() => {
          const api = window.AstrBotPluginPage, post = api.apiPost;
          window.writes = [];
          api.apiPost = (endpoint,body) => {
            if (endpoint === 'config') window.writes.push(body);
            return post(endpoint,body);
          };
        }""")
        page.locator('#configSearch').fill('relay_baton_enabled')
        switch = page.locator('[data-config-key=relay_baton_enabled]')
        expect(switch).to_be_checked()
        switch.focus()
        switch.press('Space')
        expect(switch).not_to_be_checked()
        expect(switch).to_be_focused()
        assert page.evaluate('window.writes') == []
        page.locator('#btnConfigSave').click()
        expect(page.locator('#configNote')).to_have_text('已保存并应用到运行时')
        assert page.evaluate('window.writes') == [
            {'config':{'relay_baton_enabled':False}, 'baseline':{'relay_baton_enabled':True}}
        ]
        expect(switch).not_to_be_checked()
        page.locator('#configSearch').fill('presence_knob')
        page.locator('[data-config-key=presence_knob]').select_option('lively')
        page.evaluate("window.__failSave = true")
        page.locator('#btnConfigSave').click()
        expect(page.locator('#configNote.error')).to_have_text('save failed')
        expect(page.locator('[data-config-key=presence_knob]')).to_have_value('lively')
        assert page.evaluate('window.__stored.presence_knob') == 'sensible'
        expect(page.locator('#btnConfigSave')).to_be_enabled()
        page.evaluate("window.__failSave = false")
        page.locator('#btnConfigSave').click()
        expect(page.locator('#configNote')).to_have_text('已保存并应用到运行时')
        request = {'config':{'presence_knob':'lively'}, 'baseline':{'presence_knob':'sensible'}}
        assert page.evaluate('window.writes.slice(1)') == [request, request]
        assert page.evaluate('window.__stored.presence_knob') == 'lively'


def test_memory_add_forget_draft_refresh_and_tabs(browser, page_server):
    with browser.new_context() as context:
        setup_workspace(context)
        page = context.new_page()
        page.goto(f'{page_server}/memory/index.html?umo=group-a')
        expect(page.locator('#memoryCount')).to_have_text('1 条')
        page.locator('[name="title"]').fill('新的纪念日')
        page.locator('#btnLoad').click()
        expect(page.locator('[name="title"]')).to_have_value('新的纪念日')
        page.locator('[name="month"]').fill('9')
        page.locator('[name="day"]').fill('12')
        page.locator('#btnAdd').click()
        expect(page.locator('#memoryCount')).to_have_text('2 条')
        assert page.evaluate('window.writes[0].body.umo') == 'group-a'
        # Forgetting is irreversible, so it asks for a second, explicit click.
        card = page.locator('.memory-card').filter(has_text='新的纪念日')
        card.get_by_role('button',name='忘掉').click()
        expect(page.locator('#memoryCount')).to_have_text('2 条')
        expect(card.get_by_role('button',name='确认忘掉')).to_be_visible()
        card.get_by_role('button',name='确认忘掉').click()
        expect(page.locator('#memoryCount')).to_have_text('1 条')
        page.locator('#tab-anniversaries').focus()
        page.keyboard.press('ArrowRight')
        expect(page.locator('#tab-reminders')).to_be_focused()
        expect(page.locator('#tab-reminders')).to_have_attribute('aria-selected','true')
        expect(page.locator('[name="due_local"]')).to_be_visible()


def test_memory_late_response_cannot_restore_other_session(browser, page_server):
    with browser.new_context() as context:
        setup_workspace(context)
        page = context.new_page()
        page.goto(f'{page_server}/memory/index.html?umo=group-a')
        expect(page.locator('#memoryCount')).to_have_text('1 条')
        page.evaluate("""() => {
          const original = window.AstrBotPluginPage.apiGet;
          window.AstrBotPluginPage.apiGet = (endpoint, params) => endpoint === 'notebook' && params.umo === 'group-b'
            ? new Promise(resolve => window.releaseBook = () => resolve({ok:true,data:{anniversaries:[{id:'b',title:'过期会话记录'}]}}))
            : original(endpoint, params);
        }""")
        page.locator('#sessionSelect').select_option('group-b')
        page.wait_for_function("typeof window.releaseBook === 'function'")
        page.locator('#sessionSelect').select_option('group-a')
        expect(page.locator('#listHost')).to_contain_text('群庆')
        page.evaluate('window.releaseBook()')
        expect(page.locator('#listHost')).not_to_contain_text('过期会话记录')


@pytest.mark.parametrize('response,notice', [
    ({'saveError': 'Dashboard administrator required'}, 'Dashboard administrator required'),
    ({'saveError': '配置冲突：这些字段已被其他页面修改'}, '配置冲突'),
    ({'receipt': {'saved': False}}, '配置未保存'),
    ({'receipt': {'persistence_uncertain': True, 'persisted': False}}, '保存结果待核对'),
    ({'receipt': {}}, '未收到完整保存回执'),
])
def test_console_rejected_global_edit_keeps_draft_and_baseline(browser, page_server, response, notice):
    with browser.new_context() as context:
        setup_workspace(context)
        page = context.new_page()
        open_console(page, page_server)
        page.locator('#tab-policy').click()
        page.evaluate('response => Object.assign(window, response)', response)
        select = page.locator('#presenceSelect')
        save = page.locator('#btnPresence')
        select.select_option('ghost')
        save.click()
        expect(page.locator('#presenceNote')).to_contain_text(notice)
        expect(select).to_have_value('ghost')
        expect(save).to_be_enabled()
        expect(page.locator('#statPresence')).to_have_text('懂事')
        assert page.evaluate('window.stored.presence_knob') == 'sensible'
        request = {'endpoint':'config','body':{'config':{'presence_knob':'ghost'},
                                                'baseline':{'presence_knob':'sensible'}}}
        assert page.evaluate('window.writes') == [request]
        page.evaluate('() => { window.saveError = null; window.receipt = null; }')
        save.click()
        expect(page.locator('#statPresence')).to_have_text('隐身')
        expect(page.locator('#presenceNote')).to_contain_text('已应用 1 项')
        assert page.evaluate('window.writes') == [request, request]


def test_console_denied_read_disables_mutations_until_recovery(browser, page_server):
    with browser.new_context() as context:
        setup_workspace(context)
        page = context.new_page()
        open_console(page, page_server)
        page.evaluate("""() => {
          const api = window.AstrBotPluginPage;
          window.read = api.apiGet;
          api.apiGet = async (key, params) => key === 'overview'
            ? {ok:false, status:'error', message:'Dashboard administrator required'}
            : window.read(key, params);
        }""")
        page.locator('#btnRefresh').click()
        expect(page.locator('#linkLabel')).to_contain_text('Dashboard administrator required')
        for button in ['#btnCool', '#btnPresence', '#btnPreset', '#btnSaveGroupProfile']:
            expect(page.locator(button)).to_be_disabled()
        expect(page.locator('#roomView')).to_be_hidden()
        assert page.evaluate('window.writes') == []
        page.evaluate('() => { window.AstrBotPluginPage.apiGet = window.read; }')
        page.locator('#btnRefresh').click()
        expect(page.locator('#roomId')).to_have_text('group-a')
        expect(page.locator('#btnCool')).to_be_enabled()
        assert page.evaluate('window.writes') == []


def test_console_group_profile_stale_read_cancel_and_retry(browser, page_server):
    with browser.new_context() as context:
        setup_workspace(context)
        page = context.new_page()
        open_console(page, page_server)
        field = page.locator('#gpPresence')
        save = page.locator('#btnSaveGroupProfile')
        expect(field).to_be_enabled()
        field.select_option('lively')
        page.evaluate("""() => {
          const api = window.AstrBotPluginPage, get = api.apiGet;
          api.apiGet = async (key, params) => {
            if (key !== 'group_profiles' || params.session_key !== 'group-b') return get(key, params);
            return new Promise(resolve => window.releaseProfile = () => resolve({ok:true,
              data:{session_key:'group-b',selected:{overrides:{presence_knob:'ghost'}}}}));
          };
        }""")
        page.locator('.channel[data-session-key="group-b"]').click()
        page.wait_for_function("typeof window.releaseProfile === 'function'")
        expect(field).to_be_disabled()
        expect(field).to_have_value('')
        expect(save).to_be_disabled()
        expect(page.locator('#roomDecisionStrip')).not_to_contain_text('正在认真倾听')
        page.locator('.channel[data-session-key="group-a"]').click()
        expect(save).to_be_enabled()
        page.evaluate('async () => { window.releaseProfile(); await new Promise(requestAnimationFrame); }')
        expect(field).to_have_value('')
        field.select_option('lively')
        page.locator('#gpShadow').select_option('false')
        save.click()
        page.get_by_role('button', name='取消', exact=True).click()
        expect(page.locator('#groupProfileNote')).to_contain_text('已取消')
        expect(save).to_be_enabled()
        assert page.evaluate('window.writes') == []
        page.locator('#gpShadow').select_option('')
        page.evaluate("""() => {
          const api = window.AstrBotPluginPage, post = api.apiPost;
          api.apiPost = async (key, body) => {
            await post(key, body);
            if (window.writes.length === 1) return {ok:false,message:'Dashboard administrator required'};
            const get = api.apiGet;
            api.apiGet = (key, params) => key === 'group_profiles' ?
              {ok:true,data:{session_key:body.session_key,selected:{overrides:body.overrides,has_overrides:true}}}
              : get(key, params);
            return {ok:true,data:{session_key:body.session_key,saved:body.overrides}};
          };
        }""")
        save.click()
        expect(page.locator('#groupProfileNote')).to_contain_text('Dashboard administrator required')
        expect(field).to_have_value('lively')
        expect(save).to_be_enabled()
        save.click()
        expect(page.locator('#groupProfileNote')).to_contain_text('已保存')
        expect(field).to_have_value('lively')
        request = {'endpoint':'group_profile', 'body':{'session_key':'group-a',
                   'overrides':{'presence_knob':'lively'}, 'reset':False}}
        assert page.evaluate('window.writes') == [request, request]
