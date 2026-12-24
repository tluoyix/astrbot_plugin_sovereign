"""Execute shared UI state transitions with Node, without a live host."""

import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]


def run_js(script):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node unavailable")
    subprocess.run([node, "--input-type=module", "-e", script], cwd=ROOT, check=True)


def test_missing_selected_session_remains_visible():
    run_js(r'''
import fs from 'node:fs';
import assert from 'node:assert/strict';
const source = fs.readFileSync('pages/app/shared/shell.js', 'utf8');
const fill = new Function('escapeHtml', source.slice(source.indexOf('export function fillSessionSelect')).replace('export ', '') + '; return fillSessionSelect;')(String);
const select = {};
fill(select, [{session_key:'new'}], 'old');
assert.match(select.innerHTML, /value="old" selected/);
assert.match(select.innerHTML, /当前未活跃/);
fill(select, [{session_key:'old'}], 'old');
assert.equal((select.innerHTML.match(/value="old"/g) || []).length, 1);
''')


def test_cancelled_navigation_restores_button_and_honors_guard():
    run_js(r'''
import fs from 'node:fs';
import assert from 'node:assert/strict';
let requested = 0, assigned = 0;
globalThis.document = {getElementById: () => null};
globalThis.window = {location: {search:'', href:'https://example.test/current', assign: () => assigned++},
  SovereignBeforeNavigate: () => false,
  AstrBotPluginPage: {apiGet: async () => {requested++; return {content_path:'/next?asset_token=fresh'};}}};
const source = fs.readFileSync('pages/app/shared/plugin_nav.js','utf8');
const module = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
const button = {textContent:'Next', disabled:false, setAttribute(k,v){this[k]=v}, removeAttribute(k){delete this[k]}};
await module.navigateToPluginPage('console', button);
assert.equal(requested, 1);
assert.equal(button.disabled, false);
assert.equal(button['aria-busy'], undefined);
window.SovereignBeforeNavigate = () => true;
await module.navigateToPluginPage('console', button);
assert.equal(assigned, 1);
assert.equal(button.disabled, false);
assert.equal(button['aria-busy'], undefined);
''')


def test_console_presence_save_refreshes_with_operation_token():
    run_js(r'''
import fs from 'node:fs';
import assert from 'node:assert/strict';
const source = fs.readFileSync('pages/app/console/app.js', 'utf8');
const body = source.slice(source.indexOf('async function applyPresenceKnob()'), source.indexOf('async function loadNotebookLite()'));
const shared = fs.readFileSync('pages/app/shared/config-state.js','utf8');
const {applicationSummary, requireConfigReceipt} = await import('data:text/javascript;base64,' + Buffer.from(shared).toString('base64'));
const build = new Function('els','overviewOnline','operationInFlight','beginOperation','apiPost','refresh',
  'endOperation','friendlyError','applicationSummary','requireConfigReceipt',
  "let presenceBaseline='sensible', presenceEdited=true;" + body +
  ";return {apply:applyPresenceKnob, state:()=>[presenceBaseline,presenceEdited]};");
for (const denied of [false, true]) {
  const els = {presenceSelect:{value:'lively'},presenceNote:{}};
  const requests = [], refreshed = [], ended = [];
  const op = build(els, true, false,
    kind => {assert.equal(kind,'presence');return 7;},
    async (endpoint,payload) => {
      requests.push({endpoint,payload});
      if (denied) throw new Error('Dashboard administrator required');
      return {saved:true,persisted:true,stored:{presence_knob:'lively'},applied_keys:['presence_knob']};
    },
    async options => {refreshed.push({options,postCount:requests.length});},
    (token,kind) => ended.push({token,kind}), err=>err.message, applicationSummary, requireConfigReceipt);
  await op.apply();
  assert.deepEqual(requests,[{endpoint:'config',payload:{config:{presence_knob:'lively'},baseline:{presence_knob:'sensible'}}}]);
  assert.deepEqual(ended,[{token:7,kind:'presence'}]);
  if (denied) {
    assert.deepEqual(refreshed,[]);
    assert.deepEqual(op.state(),['sensible',true]);
    assert.match(els.presenceNote.textContent,/administrator required/);
  } else {
    assert.deepEqual(refreshed,[{options:{quiet:false,operationToken:7},postCount:1}]);
    assert.deepEqual(op.state(),['lively',false]);
    assert.match(els.presenceNote.textContent,/已应用 1 项/);
  }
}
''')
