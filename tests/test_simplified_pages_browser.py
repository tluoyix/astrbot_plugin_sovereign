"""Native status, read-only exports and the single participation control entry."""
import json

import pytest
from .test_ui_theme_browser import browser as browser, page_server as page_server, setup


@pytest.mark.parametrize("action_confidence", [0.93, None])
def test_console_reports_action_confidence_instead_of_old_style_summary(browser, page_server, action_confidence):
    with browser.new_context() as context:
        setup(context, {})
        context.add_init_script("window.__actionConfidence = " + json.dumps(action_confidence))
        context.add_init_script("""(() => {
          const api=window.AstrBotPluginPage, get=api.apiGet;
          const session={session_key:'mock:GroupMessage:g1',session_id:'g1',group_id:'g1',
            takeover:true,dag_nodes:1,pending:0,mode:'neutral',mpm:0};
          api.apiGet=async (name,params) => {
            const result=await get(name,params);
            if(name==='overview') result.data.sessions=[session];
            if(name==='session') result.data={...session,decision_mode:'persona_model',
              interaction_state:'focused',model_decision:{backend:'jev',action:'reply',state:'focused',
                reason_code:'jev_action_accepted',target_message_ids:['m1'],
                jev:{confidence:0.15,action:{type:'choice',choice:'reply',confidence:window.__actionConfidence},
                  length:{type:'choice',choice:'detailed',confidence:0.15}}}};
            return result;
          };
        })();""")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{page_server}/console/index.html")
        page.locator('#tab-sessions').click()
        page.locator('#traceMeta').filter(has_text='jev_action_accepted').wait_for()
        trace = page.locator('#traceMeta').inner_text()
        assert 'Jev 决策' in trace
        assert ('动作置信 0.93' in trace) is (action_confidence is not None)
        assert '置信 0.15' not in trace and '置信 0.00' not in trace
        assert not errors


@pytest.mark.parametrize("width,theme", [(1366, "day"), (390, "night")])
def test_learning_review_center_lists_and_approves_proposals(browser, page_server, width, theme):
    with browser.new_context(viewport={"width": width, "height": 900}) as context:
        setup(context, {"ui": theme})
        context.add_init_script("""(() => {
          const api=window.AstrBotPluginPage, get=api.apiGet, post=api.apiPost;
          window.__actionCalls=[];
          const scope='qq:GroupMessage:10001';
          const proposal={id:'p1',scope,category:'jargon',key:'xswl',value:'笑死我了',
            state:'pending',mode:'human',created:1700000000,updated:1700000000.5,
            reason:'群友常用',display_name:'全群',evidence_count:2,risks:[],
            can_approve:true,can_llm_review:false,can_reject:true,can_archive:false,
            can_release:false,reason_code:'ready',blocked_reason:''};
          api.apiGet=async (name,params) => {
            if (name !== 'learning/overview') return get(name,params);
            return {ok:true,data:{enabled:true,sessions:[scope],jobs:[],
              queue_summary:{pending_total:3,ready_count:2,waiting_count:1,stale_count:0,held_count:0},
              proposal_counts:{applied:5}}};
          };
          api.apiPost=async (name,body) => {
            if (name === 'learning/review_queue') return {ok:true,data:{total:1,page:1,page_size:50,proposals:[proposal]}};
            if (name === 'learning/entries') return {ok:true,data:{total:1,page:1,page_size:25,
              entries:[{id:'e1',scope,category:'jargon',key:'xswl',value:'笑死我了',member:''}]}};
            if (name === 'learning/members') return {ok:true,data:{total:1,page:1,page_size:20,
              members:[{id:'u1',name:'小明',messages:12,observed:true}]}};
            if (name === 'learning/action') { window.__actionCalls.push(body); return {ok:true,data:{id:body.id,state:'applied'}}; }
            return post(name,body);
          };
        })();""")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(f"{page_server}/learning/index.html?ui={theme}")
        page.wait_for_function("document.querySelector('#mReady').textContent==='2'")
        assert page.locator('#mApplied').inner_text() == '5'
        assert 'xswl' in page.locator('#queueList').inner_text()
        assert '笑死我了' in page.locator('#libraryList').inner_text()
        nav = page.locator('#pluginSideNav [data-nav-page]').evaluate_all('nodes => nodes.map(node => node.dataset.navPage)')
        assert sorted(nav) == sorted(['console','sovereign','memory','horizons','world','persona','setup','config','replay'])
        assert page.locator('#pluginSideNav [aria-current="page"]').count() == 1
        assert page.evaluate('window.__actionCalls.length') == 0
        page.locator('#queueList [data-approve]').click()
        page.wait_for_function("window.__actionCalls.length === 1")
        call = page.evaluate("window.__actionCalls[0]")
        assert call['id'] == 'p1' and call['action'] == 'approve'
        assert call['updated'] == 1700000000.5
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth + 1')
        assert not errors


def test_replay_participation_link_opens_console_controls(browser, page_server):
    with browser.new_context() as context:
        setup(context, {})
        page = context.new_page()
        page.goto(f"{page_server}/replay/index.html")
        page.wait_for_load_state('networkidle')
        assert page.locator('#btnGhostTonight,#btnSensibleTonight,#btnLivelyTonight').count() == 0
        # Inspect the dialog without changing any runtime settings.
        page.locator('#btnOpenParticipation').evaluate('node => node.closest("dialog").showModal()')
        page.locator('#btnOpenParticipation').click()
        page.wait_for_url('**/console/index.html?**')
        assert page.locator('#tab-policy').get_attribute('aria-selected') == 'true'
        assert page.locator('#presenceSelect').is_visible()
