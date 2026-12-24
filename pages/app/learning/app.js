import { apiGet, apiPost, readyBridge, friendlyError, escapeHtml, formatTs } from './api.js';
import { renderNav } from './shell.js';
import { msg, setText, getLanguage } from '../shared/series-ui.js';

const el = (id) => document.getElementById(id);
const CATEGORY_LABEL = {
  jargon: '黑话', affection: '好感', preference: '喜恶', typing_habit: '表达习惯',
  expression_example: '表达示例', style: '风格', relationship: '关系', state: '状态',
  decision_guidance: '决策指引', participation: '参与',
  scene_pattern: '场景模式', scene_adjustment: '场景调整',
  expression_style: '表达风格', expression_adjustment: '表达调整',
};
const MODE_LABEL = { human: '人工', llm: 'LLM 自动', llm_then_human: 'LLM+人工', auto: '自动' };
const PHASE_LABEL = { analysis: '分析', review: '审查', maintenance: '维护' };
const JOB_STATUS_LABEL = {
  queued: '排队中', running: '运行中', pausing: '暂停中', paused: '已暂停',
  cancelling: '取消中', cancelled: '已取消', interrupted: '已中断',
  completed: '已完成', completed_with_issues: '完成（有异常）',
};
const JOB_ACTIVE = ['queued', 'running', 'pausing', 'paused', 'cancelling'];
const JOB_DONE = ['reviewed', 'applied', 'rejected', 'deferred', 'cancelled', 'skipped'];

const incomingScope = new URLSearchParams(window.location.search);
let scope = String(window.DynamicsUI?.getSharedScope?.() ?? incomingScope.get('umo') ?? '').trim();
let view = 'ready', query = '', queuePage = 1, queueTotal = 0;
let libTab = 'jargon';
let libraryRequest = 0, expressionPage = 1, expressionEnabled = false;
let expressionSessions = null, expressionPersonas = {};
const expressionGroups = new Map();
let memberQuery = '', memberPage = 1, memberTotal = 0;
let sessions = [];
let allGroupsSelected = false;
const FIRST_JARGON = '群内正常对话后，用 /纠正黑话 词语 释义 提交新词。在「全部待决」查看进度，批准后用 /群黑话 词语 查询。';
let refreshing = false, stopped = false;
const batchSel = new Map();
let reviewGroups = [], groupIdx = -1, groupPage = 1, groupTotal = 0;
const groupSel = new Map();
let usagePage = 1, usageTotal = 0;
let overviewBatches = [], personaLabels = {};
let jargonEntries = [], jargonEntry = null, jargonPage = 1, jargonTotal = 0;
let historyPage = 1, historyTotal = 0;
let wbPage = 1, wbTotal = 0;
let lastPurgeScope = null;
const WB_STATE_LABEL = {
  pending: '待审查', reviewed: '已初审', applied: '已生效',
  rejected: '已拒绝', rolled_back: '已回滚', archived: '已归档',
};

window.DynamicsGetActiveScope = () => scope;

function catLabel(category) { return CATEGORY_LABEL[category] || category || '—'; }
function shortScope(value) {
  const text = String(value || '');
  const parts = text.split(':');
  return parts.length >= 3 ? parts.slice(2).join(':') : text;
}
function valuePreview(value, max = 160) {
  if (value === null || value === undefined || value === '') return '—';
  const text = typeof value === 'object' ? JSON.stringify(value) : String(value);
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

function inactiveScope() {
  return Boolean(scope) && !sessions.includes(scope);
}

function scopeHint() {
  if (!sessions.length) return msg('暂无生效群聊。请在「对话主控」确认目标群已接管，在群内正常对话一次，再点「立即刷新」。');
  if (inactiveScope()) return msg('当前群聊未生效。请检查接管范围后刷新，或选择已生效的群聊。');
  return msg('请先选择群聊。');
}

function fillScopeSelect() {
  const select = el('scopeSelect');
  const options = ['<option value="">全部群聊</option>'];
  if (scope && !sessions.includes(scope)) options.push(`<option value="${escapeHtml(scope)}" selected>${escapeHtml(shortScope(scope))}（未生效）</option>`);
  for (const s of sessions) {
    const sel = s === scope ? ' selected' : '';
    options.push(`<option value="${escapeHtml(s)}"${sel}>${escapeHtml(shortScope(s))}</option>`);
  }
  select.innerHTML = options.join('');
}

function renderOverview(data) {
  expressionEnabled = data.enabled !== false && data.expression_style?.enabled === true;
  expressionSessions = Array.isArray(data.expression_style?.sessions) ? data.expression_style.sessions : null;
  expressionPersonas = data.expression_style?.personas || {};
  sessions = Array.isArray(data.sessions) ? data.sessions.map(String) : [];
  if (!scope && sessions.length && !allGroupsSelected) scope = sessions[0];
  fillScopeSelect();
  const q = data.queue_summary || {};
  const counts = data.proposal_counts || {};
  setText(el('mReady'), String(q.ready_count ?? 0));
  setText(el('mWaiting'), String((q.waiting_count ?? 0) + (q.held_count ?? 0)));
  setText(el('mStale'), String(q.stale_count ?? 0));
  setText(el('mApplied'), String(counts.applied ?? 0));
  setText(el('mScopes'), String(sessions.length));
  setText(el('mJobs'), String(Array.isArray(data.jobs) ? data.jobs.length : 0));
  if (data.enabled === false) setText(el('queueStatus'), msg('学习总开关已关闭：提案不再自动生效，仍可人工审查。'));
  reviewGroups = Array.isArray(data.review_groups) ? data.review_groups : [];
  if (groupIdx < 0 || groupIdx >= reviewGroups.length) groupIdx = reviewGroups.length ? 0 : -1;
  fillGroupSelect();
  overviewBatches = Array.isArray(data.batches) ? data.batches : [];
  personaLabels = data.persona_labels && typeof data.persona_labels === 'object' ? data.persona_labels : {};
  fillAnalyzePersonas();
  fillWbScope();
  updatePurgeScope();
  renderGovernance(data);
  renderUsageSummary(data.llm_usage);
}

function renderQueue(data) {
  const box = el('queueList');
  const items = Array.isArray(data.proposals) ? data.proposals : [];
  queuePage = Number(data.page) || 1; queueTotal = Number(data.total) || 0;
  const pageSize = Number(data.page_size) || 50;
  if (!items.length) {
    const empty = !sessions.length || inactiveScope() ? scopeHint()
      : view === 'ready' ? msg('没有可审提案。等待初审的提案可在「全部待决」查看。') : msg('该视图下没有提案。');
    box.innerHTML = `<li>${escapeHtml(empty)}</li>`;
  } else {
    box.innerHTML = items.map((p) => {
      const head = `${catLabel(p.category)}${p.key ? ` · ${p.key}` : ''}`;
      const meta = [p.display_name || p.member || msg('全群'), shortScope(p.scope), p.state, p.mode, formatTs(p.created)].filter(Boolean).join(' · ');
      const blocked = p.reason_code && p.reason_code !== 'ready' && p.blocked_reason ? p.blocked_reason : '';
      const risks = Array.isArray(p.risks) && p.risks.length ? `${msg('风险')}：${p.risks.join('；')}` : '';
      const body = [valuePreview(p.value, 200), p.reason ? `${msg('理由')}：${p.reason}` : '', risks].filter(Boolean).join('\n');
      const pick = scope ? `<label class="batch-pick"><input type="checkbox" data-pick="${escapeHtml(p.id)}" data-updated="${escapeHtml(p.updated)}"${batchSel.has(p.id) ? ' checked' : ''}> ${escapeHtml(msg('选择'))}</label>` : '';
      return `<li>
        ${pick}
        <span class="request-meta">${escapeHtml(meta)}${p.evidence_count ? ` · ${escapeHtml(msg('证据 {0} 条', p.evidence_count))}` : ''}</span>
        <strong>${escapeHtml(head)}</strong>
        ${blocked ? `<span class="gap-note">${escapeHtml(blocked)}</span>` : ''}
        <div class="request-detail">${escapeHtml(body)}</div>
        <div class="actions">
          ${p.can_approve ? `<button type="button" data-approve="${escapeHtml(p.id)}" data-updated="${escapeHtml(p.updated)}">${escapeHtml(msg('批准'))}</button>` : ''}
          ${p.can_llm_review ? `<button type="button" data-llm="${escapeHtml(p.id)}">${escapeHtml(msg('送 LLM 审查'))}</button>` : ''}
          ${p.can_reject ? `<button type="button" data-reject="${escapeHtml(p.id)}" data-updated="${escapeHtml(p.updated)}">${escapeHtml(msg('拒绝'))}</button>` : ''}
          <button type="button" data-detail="${escapeHtml(p.id)}">${escapeHtml(msg('详情'))}</button>
        </div>
        <pre class="queue-detail" hidden></pre>
        <div class="amend-box" hidden>
          <label class="amend-label">${escapeHtml(msg('修订内容（对象为 JSON，其余为文本 / 数字）'))}<textarea data-amend-value rows="4"></textarea></label>
          <label class="amend-label">${escapeHtml(msg('修订理由（必填）'))}<input type="text" data-amend-reason maxlength="1500"></label>
          <div class="actions"><button type="button" data-amend-save>${escapeHtml(msg('保存修订'))}</button></div>
        </div>
      </li>`;
    }).join('');
  }
  updateBatchBar();
  setText(el('queuePageInfo'), msg('第 {0} 页 · 共 {1} 条', queuePage, queueTotal));
  el('queuePrev').disabled = queuePage <= 1;
  el('queueNext').disabled = queuePage * pageSize >= queueTotal;
  el('btnArchiveStale').disabled = !scope || inactiveScope();
}

async function loadQueue() {
  if (inactiveScope()) { renderQueue({}); return; }
  const selectedScope = scope;
  const data = await apiPost('learning/review_queue', { scope, view, query, page: queuePage });
  if (stopped || selectedScope !== scope) return;
  renderQueue(data);
}

function renderExpressions(entries, hasMore) {
  for (const entry of entries) {
    if (entry?.scope !== scope || entry.category !== 'expression_style' || !entry.active) continue;
    const rows = entry.value?.expressions;
    if (!Array.isArray(rows)) continue;
    for (const row of rows) {
      const situation = typeof row?.situation === 'string' ? row.situation.trim() : '';
      const phrase = typeof row?.phrase === 'string' ? row.phrase.trim() : '';
      if (!situation || !phrase) continue;
      if (!expressionGroups.has(situation)) expressionGroups.set(situation, new Set());
      expressionGroups.get(situation).add(phrase);
    }
  }
  const box = el('libraryList');
  if (expressionGroups.size) {
    box.innerHTML = [...expressionGroups].map(([situation, phrases]) =>
      `<li class="expression-row"><strong>${escapeHtml(situation)}</strong>
        <div class="expression-phrases">${[...phrases].map(phrase => `<span>${escapeHtml(phrase)}</span>`).join('')}</div>
      </li>`).join('');
  } else {
    const empty = !expressionEnabled ? msg('本群暂无历史说法。') :
      expressionSessions && !expressionSessions.includes(scope) ? msg('本群当前不在语言表达学习范围内。') :
      hasMore ? msg('本页暂无按情境整理的说法。') :
      msg('本群暂无已批准的说法。近 30 天内至少需要 3 名群友各 10 条有效消息，样本覆盖至少 2 天。同群同角色每天最多分析一次，再次分析需新增至少 20 条消息。审核通过后生效。');
    box.innerHTML = `<li>${escapeHtml(empty)}</li>`;
  }
  el('btnMoreExpressions').hidden = !hasMore;
  const count = [...expressionGroups.values()].reduce((sum, phrases) => sum + phrases.size, 0);
  setText(el('libraryStatus'), msg('已显示 {0} 种情境、{1} 种说法。', expressionGroups.size, count));
}

async function loadLibrary(page = 1) {
  const request = ++libraryRequest;
  const selectedScope = scope;
  const expressions = libTab === 'expression_style';
  const box = el('libraryList');
  const more = el('btnMoreExpressions');
  el('expressionHelp').hidden = !expressions;
  el('expressionDisabled').hidden = !expressions || expressionEnabled;
  if (page === 1) {
    more.hidden = true;
    expressionGroups.clear();
    box.innerHTML = '';
  }
  if (!scope || inactiveScope()) {
    setText(el('libraryStatus'), scopeHint());
    return;
  }
  more.disabled = true;
  setText(el('libraryStatus'), msg('正在读取…'));
  try {
    const data = await apiPost('learning/entries', { scope, category: libTab, state: 'active', page });
    if (stopped || request !== libraryRequest || selectedScope !== scope) return;
    const entries = Array.isArray(data.entries) ? data.entries : [];
    if (expressions) {
      expressionPage = Number(data.page) || page;
      const hasMore = entries.length > 0 && expressionPage * (Number(data.page_size) || 25) < Number(data.total);
      renderExpressions(entries, hasMore);
      return;
    }
    if (!entries.length) {
      box.innerHTML = `<li>${escapeHtml(libTab === 'jargon' ? msg('本群还没有已批准的黑话。') + msg(FIRST_JARGON) : msg('本群还没有好感记录。'))}</li>`;
    } else {
      box.innerHTML = entries.map((e) => {
        const who = e.member ? ` · ${e.member}` : '';
        const level = libTab === 'affection' && e.value && typeof e.value === 'object' && e.value.affection_level !== undefined
          ? `${msg('好感等级')} ${e.value.affection_level}` : '';
        return `<li><strong>${escapeHtml(e.key || valuePreview(e.value, 60))}</strong>
          <span class="request-meta">${escapeHtml(catLabel(e.category) + who)}${level ? ` · ${escapeHtml(level)}` : ''}</span>
          <div class="request-detail">${escapeHtml(valuePreview(e.value, 200))}</div></li>`;
      }).join('');
    }
    setText(el('libraryStatus'), msg('共 {0} 条生效资料。', Number(data.total) || 0));
  } catch (error) {
    if (stopped || request !== libraryRequest || selectedScope !== scope) return;
    setText(el('libraryStatus'), friendlyError(error, msg('读取失败，请重试。')));
  } finally {
    if (request === libraryRequest) more.disabled = false;
  }
}

function renderMembers(data) {
  const box = el('memberList');
  const members = Array.isArray(data.members) ? data.members : [];
  memberPage = Number(data.page) || 1; memberTotal = Number(data.total) || 0;
  const pageSize = Number(data.page_size) || 20;
  if (!members.length) { box.innerHTML = `<li>${escapeHtml(msg('没有匹配的群友。'))}</li>`; }
  else {
    box.innerHTML = members.map((m) => `<li>
      <button type="button" data-member="${escapeHtml(m.id)}">${escapeHtml(m.name || m.id)}</button>
      <span class="request-meta">${escapeHtml(msg('消息 {0} 条{1}', m.messages ?? 0, m.observed ? '' : ` · ${msg('仅资料记录')}`))}</span>
    </li>`).join('');
  }
  setText(el('memberPageInfo'), msg('第 {0} 页 · 共 {1} 人', memberPage, memberTotal));
  el('memberPrev').disabled = memberPage <= 1;
  el('memberNext').disabled = memberPage * pageSize >= memberTotal;
}

async function loadMembers() {
  const selectedScope = scope;
  const box = el('memberList');
  if (!scope || inactiveScope()) {
    box.innerHTML = '';
    setText(el('memberStatus'), scopeHint());
    return;
  }
  setText(el('memberStatus'), msg('正在读取…'));
  try {
    const data = await apiPost('learning/members', { scope, query: memberQuery, page: memberPage });
    if (stopped || selectedScope !== scope) return;
    renderMembers(data);
    setText(el('memberStatus'), '');
  } catch (error) {
    if (stopped || selectedScope !== scope) return;
    box.innerHTML = '';
    setText(el('memberStatus'), friendlyError(error, msg('读取失败，请重试。')));
  }
}

async function showMember(member) {
  const detail = el('memberDetail');
  detail.hidden = false;
  setText(detail, msg('正在读取群友资料…'));
  try {
    const [info, profile] = await Promise.all([
      apiPost('learning/member_detail', { scope, member }),
      apiPost('learning/profile', { scope, member }).catch(() => null),
    ]);
    if (stopped) return;
    const lines = [`${info.name || member} · ${msg('消息 {0} 条', info.messages ?? 0)}`];
    const relations = Array.isArray(info.relations) ? info.relations : [];
    if (relations.length) {
      lines.push(msg('互动关系（群聊证据，非现实关系）：'));
      for (const r of relations.slice(0, 8)) {
        const other = r.a === member ? (r.b_name || r.b) : (r.a_name || r.a);
        lines.push(`  ${other} · ${msg('互动 {0} 次', r.score ?? 0)}${r.affinity !== undefined && r.affinity !== null ? ` · ${msg('亲和 {0}', r.affinity)}` : ''}`);
      }
    }
    if (profile && profile.available) {
      const approved = profile.approved;
      lines.push(approved ? msg('已批准印象：') : msg('尚无已批准印象。'));
      if (approved) lines.push(`  ${valuePreview(approved, 300)}`);
      const examples = Array.isArray(profile.candidate_examples) ? profile.candidate_examples : [];
      if (examples.length) {
        lines.push(msg('候选印象（未批准，不注入回复）：'));
        for (const ex of examples.slice(0, 6)) lines.push(`  ${valuePreview(ex.value, 120)} ×${ex.count ?? 0}`);
      }
    } else if (profile && profile.reason) {
      lines.push(profile.reason);
    }
    setText(detail, lines.join('\n'));
    setText(el('memberStatus'), '');
  } catch (error) {
    setText(detail, friendlyError(error, msg('读取失败，请重试。')));
  }
}

async function refresh() {
  if (refreshing || stopped) return;
  refreshing = true;
  el('refresh').disabled = true;
  el('scopeSelect').disabled = true;
  batchSel.clear();
  try {
    const data = await apiGet('learning/overview');
    if (stopped) return;
    renderOverview(data);
    void loadLibrary();
    await loadQueue();
    setText(el('status'), msg('已连接 · {0} 更新', new Date().toLocaleTimeString(getLanguage())));
    el('status').dataset.error = 'false';
    void loadMembers();
    void loadJobs();
  } catch (error) {
    setText(el('status'), friendlyError(error, msg('读取失败，请重试。')));
    el('status').dataset.error = 'true';
  } finally {
    refreshing = false;
    el('refresh').disabled = false;
    el('scopeSelect').disabled = false;
  }
}

async function proposalOp(btn, action) {
  const note = el('queueStatus');
  setText(note, msg('正在提交…'));
  btn.disabled = true;
  try {
    await apiPost('learning/action', {
      id: btn.dataset[action === 'approve' ? 'approve' : 'reject'],
      action,
      updated: Number(btn.dataset.updated),
      reason: action === 'reject' ? '人工拒绝' : '',
    }, { timeoutMs: 20000 });
    setText(note, msg(action === 'approve' ? '已批准并生效。' : '已拒绝。'));
    queuePage = 1;
    await refresh();
  } catch (error) {
    setText(note, friendlyError(error, msg('操作失败，请刷新后重试。')));
    btn.disabled = false;
  }
}

el('queueList').addEventListener('click', (event) => {
  const btn = event.target.closest('button');
  if (!btn) return;
  if (btn.dataset.approve) void proposalOp(btn, 'approve');
  else if (btn.dataset.reject) void proposalOp(btn, 'reject');
  else if (btn.dataset.detail) void toggleDetail(btn);
  else if (btn.dataset.llm) {
    void (async () => {
      setText(el('queueStatus'), msg('正在送 LLM 审查…'));
      try {
        await apiPost('learning/review', { id: btn.dataset.llm });
        setText(el('queueStatus'), msg('已加入审查任务，稍后刷新查看结果。'));
      } catch (error) { setText(el('queueStatus'), friendlyError(error, msg('提交失败，请重试。'))); }
    })();
  }
});

el('queueList').addEventListener('change', (event) => {
  const box = event.target.closest('input[data-pick]');
  if (!box) return;
  if (box.checked) batchSel.set(box.dataset.pick, { id: box.dataset.pick, updated: Number(box.dataset.updated) });
  else batchSel.delete(box.dataset.pick);
  updateBatchBar();
});

document.querySelectorAll('[data-view]').forEach((btn) => {
  btn.addEventListener('click', () => {
    view = btn.dataset.view;
    queuePage = 1;
    document.querySelectorAll('[data-view]').forEach((b) => b.setAttribute('aria-pressed', String(b === btn)));
    void loadQueue().catch((e) => setText(el('queueStatus'), friendlyError(e, msg('读取失败。'))));
  });
});
el('btnQueueSearch').addEventListener('click', () => {
  query = el('queueQuery').value.trim();
  queuePage = 1;
  void loadQueue().catch((e) => setText(el('queueStatus'), friendlyError(e, msg('读取失败。'))));
});
el('queueQuery').addEventListener('keydown', (event) => {
  if (event.key === 'Enter') { event.preventDefault(); el('btnQueueSearch').click(); }
});
el('scopeSelect').addEventListener('change', () => {
  scope = el('scopeSelect').value;
  allGroupsSelected = !scope;
  el('libraryList').innerHTML = '';
  el('btnMoreExpressions').hidden = true;
  setText(el('libraryStatus'), '');
  el('queueList').replaceChildren();
  setText(el('queueStatus'), '');
  window.DynamicsUI?.setSharedScope?.(scope, { emit: false, syncUrl: false });
  queuePage = 1; memberPage = 1; usagePage = 1;
  historyPage = 1; wbPage = 1; jargonPage = 1;
  jargonEntries = []; jargonEntry = null;
  el('jargonEntrySelect').innerHTML = '';
  selectJargonEntry(-1);
  setText(el('jargonStatus'), '');
  el('historyList').innerHTML = '';
  setText(el('historyPageInfo'), '');
  el('analyzePersona').value = '';
  batchSel.clear();
  void refresh();
});
el('queuePrev').addEventListener('click', () => { queuePage = Math.max(1, queuePage - 1); void loadQueue().catch((e) => setText(el('queueStatus'), friendlyError(e, msg('读取失败。')))); });
el('queueNext').addEventListener('click', () => { queuePage += 1; void loadQueue().catch((e) => setText(el('queueStatus'), friendlyError(e, msg('读取失败。')))); });
el('btnArchiveStale').addEventListener('click', () => {
  if (!scope) return;
  void (async () => {
    setText(el('queueStatus'), msg('正在归档失效提案…'));
    try {
      const res = await apiPost('learning/archive_stale', { scope }, { timeoutMs: 20000 });
      setText(el('queueStatus'), msg('已归档 {0} 条失效提案。', Number(res && res.count) || 0));
      await refresh();
    } catch (error) { setText(el('queueStatus'), friendlyError(error, msg('归档失败，请重试。'))); }
  })();
});

const libraryTabs = { btnLibJargon: 'jargon', btnLibAffection: 'affection', btnLibExpressions: 'expression_style' };
for (const [id, category] of Object.entries(libraryTabs)) {
  el(id).addEventListener('click', () => {
    libTab = category;
    for (const button of Object.keys(libraryTabs)) el(button).setAttribute('aria-pressed', String(id === button));
    void loadLibrary();
  });
}
el('btnMoreExpressions').addEventListener('click', () => void loadLibrary(expressionPage + 1));

el('btnMembers').addEventListener('click', () => {
  memberQuery = el('memberQuery').value.trim();
  memberPage = 1;
  void loadMembers();
});
el('memberQuery').addEventListener('keydown', (event) => {
  if (event.key === 'Enter') { event.preventDefault(); el('btnMembers').click(); }
});
el('memberList').addEventListener('click', (event) => {
  const btn = event.target.closest('button[data-member]');
  if (btn) void showMember(btn.dataset.member);
});
el('memberPrev').addEventListener('click', () => { memberPage = Math.max(1, memberPage - 1); void loadMembers(); });
el('memberNext').addEventListener('click', () => { memberPage += 1; void loadMembers(); });
el('refresh').addEventListener('click', () => void refresh());

// ---- 批量审查：队列勾选 + LLM 批量任务 ----
function shortId(value) {
  const text = String(value || '');
  return text.length > 24 ? `${text.slice(0, 10)}…${text.slice(-6)}` : text;
}

function updateBatchBar() {
  setText(el('batchSelInfo'), scope ? msg('已选 {0} 条', batchSel.size) : msg('选择群聊后可勾选批量操作'));
  const disabled = !scope || !batchSel.size;
  for (const id of ['btnBatchApprove', 'btnBatchReject', 'btnBatchReview', 'btnGovArchive', 'btnGovRelease', 'btnBatchClear']) {
    el(id).disabled = disabled;
  }
}

function batchItems() {
  return [...batchSel.values()].map((it) => ({ id: it.id, updated: Number(it.updated) }));
}

async function batchOp(endpoint, body, okText) {
  const note = el('batchStatus');
  if (!scope) { setText(note, msg('请先选择群聊。')); return; }
  const items = batchItems();
  if (!items.length) { setText(note, msg('请先在队列勾选提案。')); return; }
  setText(note, msg('正在提交…'));
  try {
    const res = await apiPost(endpoint, { scope, items, ...body }, { timeoutMs: 20000 });
    const skipped = Number(res && res.skipped_count) || 0;
    setText(note, msg(okText, Number(res && res.count) || 0) + (skipped ? msg('，跳过 {0} 条', skipped) : ''));
    batchSel.clear();
    await refresh();
    void loadJobs();
  } catch (error) { setText(note, friendlyError(error, msg('操作失败，请刷新后重试。'))); }
}

el('btnBatchApprove').addEventListener('click', () => void batchOp('learning/group_batch_action', { partial: true }, '已批准 {0} 条。'));
el('btnBatchReject').addEventListener('click', () => void batchOp('learning/group_batch_reject', { reason: '人工批量拒绝' }, '已拒绝 {0} 条。'));
el('btnBatchReview').addEventListener('click', () => void batchOp('learning/group_batch_review', {}, '已加入批量审查任务（{0} 条）。'));
el('btnGovArchive').addEventListener('click', () => void batchOp('learning/governance_action', { action: 'archive' }, '已归档 {0} 条失效提案。'));
el('btnGovRelease').addEventListener('click', () => void batchOp('learning/governance_action', { action: 'release' }, '已释放 {0} 条保留提案。'));
el('btnBatchClear').addEventListener('click', () => {
  batchSel.clear();
  el('queueList').querySelectorAll('input[data-pick]').forEach((box) => { box.checked = false; });
  updateBatchBar();
});
el('btnRefreshJobs').addEventListener('click', () => void loadJobs());

function jobButton(id, action, label) {
  return `<button type="button" data-job="${escapeHtml(id)}" data-job-action="${escapeHtml(action)}">${escapeHtml(label)}</button>`;
}

async function loadJobs() {
  const box = el('batchJobList');
  if (inactiveScope()) { setText(box, scopeHint()); return; }
  try {
    const data = await apiPost('learning/review_batch_jobs', scope ? { scope } : {});
    if (stopped) return;
    const jobs = Array.isArray(data.jobs) ? data.jobs : [];
    if (!jobs.length) { box.innerHTML = `<li>${escapeHtml(msg('暂无批量审查任务。'))}</li>`; return; }
    box.innerHTML = jobs.map((j) => {
      const items = Array.isArray(j.items) ? j.items : [];
      const status = String(j.status || '');
      const done = items.filter((i) => JOB_DONE.includes(i.status)).length;
      const failed = items.filter((i) => i.status === 'failed' || i.auto_apply_pending).length;
      const btns = [];
      if (['queued', 'running', 'pausing', 'paused'].includes(status)) btns.push(jobButton(j.id, 'pause', msg('暂停')));
      if (['paused', 'interrupted'].includes(status)) btns.push(jobButton(j.id, 'resume', msg('恢复')));
      if (['queued', 'running', 'pausing', 'paused', 'cancelling', 'interrupted'].includes(status)) btns.push(jobButton(j.id, 'cancel', msg('取消')));
      if (!JOB_ACTIVE.includes(status) && !(Array.isArray(j.retries) && j.retries.length) && failed) btns.push(jobButton(j.id, 'retry', msg('重试失败项')));
      const meta = [JOB_STATUS_LABEL[status] || status, shortScope(j.scope), msg('进度 {0}/{1}', done, items.length), formatTs(j.created)].filter(Boolean).join(' · ');
      const pauseNote = j.pause_reason ? `${msg('暂停原因')}：${j.pause_reason}${j.retry_after ? ` · ${msg('建议 {0} 秒后重试', Math.ceil(Number(j.retry_after)))}` : ''}` : '';
      const detail = items.slice(0, 10).map((i) => `${i.key || i.member || i.id} · ${i.status}${i.error ? ` · ${i.error}` : ''}`).join('\n');
      return `<li>
        <strong>${escapeHtml(shortId(j.id))}</strong>
        <span class="request-meta">${escapeHtml(meta)}</span>
        ${pauseNote ? `<span class="gap-note">${escapeHtml(pauseNote)}</span>` : ''}
        <div class="actions">${btns.join('')}</div>
        ${detail ? `<pre class="job-items">${escapeHtml(detail)}</pre>` : ''}
      </li>`;
    }).join('');
  } catch (error) {
    box.innerHTML = '';
    setText(el('batchStatus'), friendlyError(error, msg('读取任务失败，请重试。')));
  }
}

el('batchJobList').addEventListener('click', (event) => {
  const btn = event.target.closest('button[data-job]');
  if (!btn) return;
  void (async () => {
    setText(el('batchStatus'), msg('正在提交…'));
    btn.disabled = true;
    try {
      const res = await apiPost('learning/review_batch_control', { id: btn.dataset.job, action: btn.dataset.jobAction }, { timeoutMs: 20000 });
      setText(el('batchStatus'), msg('任务已更新：{0}（{1} 条）', JOB_STATUS_LABEL[res.status] || res.status, Number(res.count) || 0));
      await loadJobs();
      await loadQueue().catch(() => {});
    } catch (error) {
      setText(el('batchStatus'), friendlyError(error, msg('操作失败，请重试。')));
      btn.disabled = false;
    }
  })();
});

// ---- 提案 / 材料详情（队列项展开） ----
function detailLines(p, material) {
  const lines = [`${catLabel(p.category)} · ${p.key || '—'} · ${p.state || ''} · ${p.mode || ''}`];
  lines.push(`${msg('内容')}：${valuePreview(p.value, 600)}`);
  if (p.reason) lines.push(`${msg('理由')}：${p.reason}`);
  if (p.evaluation) lines.push(`${msg('评估')}：${valuePreview(p.evaluation, 300)}`);
  if (Array.isArray(p.risks) && p.risks.length) lines.push(`${msg('风险')}：${p.risks.join('；')}`);
  if (p.before) lines.push(`${msg('变更前')}：${valuePreview(p.before.value, 200)}（rev ${p.before.revision ?? '—'}）`);
  for (const r of (Array.isArray(p.reviews) ? p.reviews.slice(-3) : [])) {
    lines.push(`${msg('审查')}：${r.actor || ''} · ${r.verdict || ''}${r.reason ? ` · ${r.reason}` : ''}`);
  }
  const evidence = Array.isArray(p.evidence) ? p.evidence.length : (p.evidence_count ?? 0);
  lines.push(msg('证据 {0} 条 · 有效 {1} 天 · 创建 {2} · 更新 {3}', evidence, p.days ?? 0, formatTs(p.created), formatTs(p.updated)));
  if (p.observations) {
    for (const side of ['before', 'after']) {
      const o = p.observations[side];
      if (!o) continue;
      const sideLabel = side === 'before' ? msg('生效前观察') : msg('生效后观察');
      lines.push(msg('{0}：回合 {1} · 接纳 {2} · 送达 {3} · 未送达失败 {4}', sideLabel, o.turns ?? 0, o.admitted ?? 0, o.delivered ?? 0, o.failed_without_delivery ?? 0));
    }
  }
  if (material) {
    if (material.entry) {
      lines.push(`${msg('当前材料')}：rev ${material.entry.revision ?? '—'} · ${material.entry.active ? msg('生效') : msg('未生效')}${material.entry.expires ? ` · ${msg('到期')} ${formatTs(material.entry.expires)}` : ''}`);
    }
    const versions = Array.isArray(material.versions) ? material.versions : [];
    if (versions.length) {
      lines.push(msg('版本历史（{0}）：', versions.length));
      for (const v of versions.slice(0, 8)) lines.push(`  ${v.state || ''} · ${valuePreview(v.value, 80)}${v.is_current ? ` · ${msg('当前')}` : ''}`);
    }
    const timeline = Array.isArray(material.timeline) ? material.timeline.slice(0, 6) : [];
    if (timeline.length) {
      lines.push(msg('操作时间线：'));
      for (const t of timeline) lines.push(`  ${t.action || ''} · ${t.actor || ''} · ${formatTs(t.created)}`);
    }
    const usage = Array.isArray(material.usage) ? material.usage : [];
    if (usage.length) lines.push(msg('被回复引用 {0} 次，最近 {1}', usage.length, formatTs(usage[0].created)));
    if (material.claim) lines.push(msg('批量任务保留：{0}', material.claim));
    const flags = [material.can_rollback ? msg('可回滚') : '', material.can_restore ? msg('可恢复') : '', material.legacy_readonly ? msg('历史只读材料') : ''].filter(Boolean);
    if (flags.length) lines.push(flags.join(' · '));
  }
  return lines;
}

async function toggleDetail(btn, explicitId) {
  const li = btn.closest('li');
  const pre = li && li.querySelector('pre.queue-detail');
  if (!pre) return;
  const amendBox = li && li.querySelector('.amend-box');
  if (!pre.hidden) { pre.hidden = true; if (amendBox) amendBox.hidden = true; return; }
  pre.hidden = false;
  if (amendBox) amendBox.hidden = true;
  setText(pre, msg('正在读取提案详情…'));
  const pid = explicitId || btn.dataset.detail || btn.dataset.wbDetail;
  try {
    const [proposal, material] = await Promise.all([
      apiPost('learning/proposal_detail', { id: pid }),
      apiPost('learning/material_detail', { proposal_id: pid }).catch(() => null),
    ]);
    if (stopped) return;
    setText(pre, detailLines(proposal, material).join('\n'));
    if (amendBox) fillAmendBox(amendBox, proposal);
  } catch (error) { setText(pre, friendlyError(error, msg('读取失败，请重试。'))); }
}

// 修订提案：仅 pending / reviewed 可改；对象值走 JSON，数字走 number，其余走文本。
function fillAmendBox(box, proposal) {
  const state = String(proposal.state || '');
  if (!['pending', 'reviewed'].includes(state)) { box.hidden = true; return; }
  const value = proposal.value;
  const kind = value !== null && typeof value === 'object' ? 'json' : typeof value === 'number' ? 'number' : 'text';
  box.hidden = false;
  box.dataset.id = String(proposal.id || '');
  box.dataset.updated = String(proposal.updated ?? '');
  box.dataset.kind = kind;
  const ta = box.querySelector('[data-amend-value]');
  ta.value = kind === 'json' ? JSON.stringify(value, null, 2) : String(value ?? '');
  box.querySelector('[data-amend-reason]').value = '';
}

function readAmendValue(box) {
  const raw = box.querySelector('[data-amend-value]').value;
  const kind = box.dataset.kind;
  if (kind === 'json') {
    try { return { ok: true, value: JSON.parse(raw) }; }
    catch { return { ok: false, error: msg('修订内容不是合法 JSON，请检查格式。') }; }
  }
  if (kind === 'number') {
    const n = Number(raw);
    if (!raw.trim() || !Number.isFinite(n)) return { ok: false, error: msg('请填写有效数字。') };
    return { ok: true, value: n };
  }
  const text = raw.trim();
  if (!text) return { ok: false, error: msg('请填写修订内容。') };
  return { ok: true, value: text };
}

el('queueList').addEventListener('click', (event) => {
  const btn = event.target.closest('button[data-amend-save]');
  if (!btn) return;
  const box = btn.closest('.amend-box');
  const note = el('queueStatus');
  if (!box || !box.dataset.id) return;
  const reason = box.querySelector('[data-amend-reason]').value.trim();
  if (!reason) { setText(note, msg('请填写修订理由。')); return; }
  const parsed = readAmendValue(box);
  if (!parsed.ok) { setText(note, parsed.error); return; }
  void (async () => {
    setText(note, msg('正在保存修订…'));
    btn.disabled = true;
    try {
      const res = await apiPost('learning/amend', {
        id: box.dataset.id, value: parsed.value, reason, updated: Number(box.dataset.updated),
      }, { timeoutMs: 20000 });
      setText(note, msg('已修订：新提案 {0}（{1}），原提案已被替代。', shortId(res && res.id), (res && res.state) || ''));
      queuePage = 1;
      await refresh();
    } catch (error) {
      setText(note, friendlyError(error, msg('修订失败，请刷新后重试。')));
      btn.disabled = false;
    }
  })();
});

// ---- 按群友分组审查 ----
function fillGroupSelect() {
  const select = el('groupSelect');
  if (!reviewGroups.length) {
    select.innerHTML = `<option value="">${escapeHtml(msg('暂无待决分组'))}</option>`;
    return;
  }
  select.innerHTML = reviewGroups.map((g, i) => {
    const label = `${g.display_name || g.member || msg('本群整体')} · ${shortScope(g.scope)} · ${msg('{0} 条', g.count ?? 0)}`;
    return `<option value="${i}"${i === groupIdx ? ' selected' : ''}>${escapeHtml(label)}</option>`;
  }).join('');
}

async function loadGroup() {
  const g = reviewGroups[groupIdx];
  const box = el('groupProposalList');
  if (!g) { box.innerHTML = ''; setText(el('groupStatus'), msg('请先选择提案分组。')); return; }
  setText(el('groupStatus'), msg('正在读取…'));
  try {
    const data = await apiPost('learning/review_group', { scope: g.scope, persona: g.persona, member: g.member || '', page: groupPage });
    if (stopped) return;
    const items = Array.isArray(data.proposals) ? data.proposals : [];
    groupPage = Number(data.page) || 1; groupTotal = Number(data.total) || 0;
    const pageSize = Number(data.page_size) || 30;
    box.innerHTML = items.length ? items.map((p) => `<li>
      <label class="batch-pick"><input type="checkbox" data-gpick="${escapeHtml(p.id)}" data-updated="${escapeHtml(p.updated)}"${groupSel.has(p.id) ? ' checked' : ''}> ${escapeHtml(msg('选择'))}</label>
      <strong>${escapeHtml(catLabel(p.category) + (p.key ? ` · ${p.key}` : ''))}</strong>
      <span class="request-meta">${escapeHtml([p.state, p.mode, formatTs(p.created)].filter(Boolean).join(' · '))}</span>
      <div class="request-detail">${escapeHtml(valuePreview(p.value, 160))}</div>
    </li>`).join('') : `<li>${escapeHtml(msg('该分组没有待决提案。'))}</li>`;
    setText(el('groupPageInfo'), msg('第 {0} 页 · 共 {1} 条', groupPage, groupTotal));
    el('groupPrev').disabled = groupPage <= 1;
    el('groupNext').disabled = groupPage * pageSize >= groupTotal;
    el('btnGroupApprove').disabled = !groupSel.size;
    setText(el('groupStatus'), msg('已选 {0} 条（一次最多批准 20 条）。', groupSel.size));
  } catch (error) {
    box.innerHTML = '';
    setText(el('groupStatus'), friendlyError(error, msg('读取失败，请重试。')));
  }
}

el('groupSelect').addEventListener('change', () => {
  groupIdx = Number(el('groupSelect').value);
  if (!Number.isInteger(groupIdx) || groupIdx < 0) groupIdx = -1;
});
el('btnLoadGroup').addEventListener('click', () => {
  if (groupIdx < 0 || !reviewGroups[groupIdx]) { setText(el('groupStatus'), msg('请先选择提案分组。')); return; }
  groupPage = 1;
  groupSel.clear();
  void loadGroup();
});
el('groupProposalList').addEventListener('change', (event) => {
  const box = event.target.closest('input[data-gpick]');
  if (!box) return;
  if (box.checked) groupSel.set(box.dataset.gpick, { id: box.dataset.gpick, updated: Number(box.dataset.updated) });
  else groupSel.delete(box.dataset.gpick);
  el('btnGroupApprove').disabled = !groupSel.size;
  setText(el('groupStatus'), msg('已选 {0} 条（一次最多批准 20 条）。', groupSel.size));
});
el('btnGroupApprove').addEventListener('click', () => {
  const g = reviewGroups[groupIdx];
  const note = el('groupStatus');
  if (!g) { setText(note, msg('请先选择提案分组。')); return; }
  const items = [...groupSel.values()].map((it) => ({ id: it.id, updated: Number(it.updated) }));
  if (!items.length) { setText(note, msg('请先勾选该组提案。')); return; }
  if (items.length > 20) { setText(note, msg('一次最多批准 20 条，请减少勾选。')); return; }
  void (async () => {
    setText(note, msg('正在提交…'));
    try {
      const res = await apiPost('learning/batch_action', { scope: g.scope, persona: g.persona, member: g.member || '', items }, { timeoutMs: 20000 });
      setText(note, msg('已批准 {0} 条。', Number(res && res.count) || 0));
      groupSel.clear();
      await refresh();
      await loadGroup();
    } catch (error) { setText(note, friendlyError(error, msg('操作失败，请刷新后重试。'))); }
  })();
});
el('groupPrev').addEventListener('click', () => { groupPage = Math.max(1, groupPage - 1); void loadGroup(); });
el('groupNext').addEventListener('click', () => { groupPage += 1; void loadGroup(); });

// ---- 回复预览 ----
el('btnPreview').addEventListener('click', () => {
  if (!scope) { setText(el('previewStatus'), msg('请先选择群聊。')); return; }
  const member = el('previewMember').value.trim();
  if (!member) { setText(el('previewStatus'), msg('请填写群友 ID。')); return; }
  void (async () => {
    const pre = el('previewDetail');
    pre.hidden = false;
    setText(pre, msg('正在预览…'));
    setText(el('previewStatus'), msg('正在读取快照…'));
    try {
      const data = await apiPost('learning/reply_preview', { scope, member, query: el('previewQuery').value.trim() }, { timeoutMs: 20000 });
      if (stopped) return;
      const lines = [data.available ? msg('可注入当前回复。') : msg('暂不可注入。')];
      if (data.reason) lines.push(`${msg('原因')}：${data.reason}`);
      lines.push(msg('角色已核验：{0} · 成员边界：{1}', data.character_verified ? msg('是') : msg('否'), data.boundary || '—'));
      lines.push(msg('未调用模型 · 未发送消息'));
      const items = Array.isArray(data.items) ? data.items : [];
      lines.push(msg('将注入 {0} 条资料（候选 {1} · 提供 {2}）：', items.length, (data.candidates || []).length, (data.offered || []).length));
      for (const it of items.slice(0, 12)) lines.push(`  ${catLabel(it.category)} · ${it.key || ''} → ${valuePreview(it.value, 140)}`);
      const excluded = Array.isArray(data.excluded) ? data.excluded : [];
      if (excluded.length) {
        lines.push(msg('被过滤 {0} 条：', excluded.length));
        for (const ex of excluded.slice(0, 8)) lines.push(`  ${ex.source_id || ''} · ${ex.reason || ''}`);
      }
      if (data.note) lines.push(data.note);
      setText(pre, lines.join('\n'));
      setText(el('previewStatus'), '');
    } catch (error) {
      setText(pre, friendlyError(error, msg('预览失败，请重试。')));
      setText(el('previewStatus'), '');
    }
  })();
});

// ---- 运营治理：预设 + 审查方式 ----
function renderGovernance(data) {
  const presets = Array.isArray(data.presets) ? data.presets : [];
  const active = String(data.active_preset || '');
  el('presetList').innerHTML = presets.length ? presets.map((p) => `<li>
    <strong>${escapeHtml(p.label || p.id)}</strong>${p.id === active ? ` <span class="gap-note">${escapeHtml(msg('当前预设'))}</span>` : ''}
    <div class="request-detail">${escapeHtml(p.summary || '')}</div>
    <div class="actions"><button type="button" data-preset="${escapeHtml(p.id)}">${escapeHtml(msg('应用预设'))}</button></div>
  </li>`).join('') : `<li>${escapeHtml(msg('暂无运营预设。'))}</li>`;
  const modes = data.review_modes || {};
  const allowed = data.allowed_modes || {};
  el('reviewModeList').innerHTML = Object.keys(modes).sort().map((cat) => {
    const options = Array.isArray(allowed[cat]) && allowed[cat].length ? allowed[cat] : ['human', 'llm', 'llm_then_human'];
    return `<label class="mode-row">${escapeHtml(catLabel(cat))}<select data-mode-cat="${escapeHtml(cat)}">${options.map((m) => `<option value="${escapeHtml(m)}"${m === modes[cat] ? ' selected' : ''}>${escapeHtml(MODE_LABEL[m] || m)}</option>`).join('')}</select></label>`;
  }).join('');
}

async function govOp(body, okText) {
  setText(el('governStatus'), msg('正在提交…'));
  try {
    await apiPost('learning/governance_action', body, { timeoutMs: 20000 });
    setText(el('governStatus'), msg(okText));
    await refresh();
  } catch (error) { setText(el('governStatus'), friendlyError(error, msg('操作失败，请重试。'))); }
}

el('presetList').addEventListener('click', (event) => {
  const btn = event.target.closest('button[data-preset]');
  if (btn) void govOp({ action: 'apply_preset', preset: btn.dataset.preset }, '已应用预设。');
});
el('btnSaveModes').addEventListener('click', () => {
  const review_modes = {};
  el('reviewModeList').querySelectorAll('select[data-mode-cat]').forEach((s) => { review_modes[s.dataset.modeCat] = s.value; });
  if (!Object.keys(review_modes).length) { setText(el('governStatus'), msg('暂无可保存的审查方式。')); return; }
  void govOp({ action: 'update_review_modes', review_modes }, '审查方式已保存。');
});

// ---- LLM 用量 ----
function renderUsageSummary(usage) {
  const pre = el('llmUsageSummary');
  if (!usage) { setText(pre, msg('暂无用量统计。')); return; }
  const lines = [msg('近 {0} 小时：调用 {1} 次 · 成功 {2} · 失败 {3} · 估算 tokens {4}', usage.window_hours ?? 24, usage.total_calls ?? 0, usage.ok_calls ?? 0, usage.failed_calls ?? 0, usage.estimated_total_tokens ?? 0)];
  const phases = usage.by_phase || {};
  for (const name of ['analysis', 'review', 'maintenance']) {
    const ph = phases[name];
    if (!ph) continue;
    lines.push(`  ${PHASE_LABEL[name] || name}：${msg('调用 {0} · 成功 {1} · 失败 {2} · tokens {3} · 平均 {4}ms', ph.calls ?? 0, ph.ok ?? 0, ph.failed ?? 0, ph.total_tokens ?? 0, ph.avg_ms ?? 0)}`);
  }
  setText(pre, lines.join('\n'));
}

async function loadUsage() {
  const box = el('usageList');
  if (!scope) { box.innerHTML = ''; setText(el('usageStatus'), msg('请先选择群聊。')); return; }
  setText(el('usageStatus'), msg('正在读取…'));
  try {
    const data = await apiPost('learning/usage', { scope, page: usagePage });
    if (stopped) return;
    const records = Array.isArray(data.records) ? data.records : [];
    usagePage = Number(data.page) || 1; usageTotal = Number(data.total) || 0;
    const pageSize = Number(data.page_size) || 20;
    box.innerHTML = records.length ? records.map((r) => {
      const mats = [...(Array.isArray(r.profiles) ? r.profiles : []), ...(Array.isArray(r.learning) ? r.learning : [])]
        .slice(0, 6).map((m) => `${m.label || m.source_id || ''}（${catLabel(m.category)} rev${m.revision ?? '—'}）`).join('；');
      const omitted = Array.isArray(r.omitted) ? r.omitted.length : 0;
      const rhythm = r.rhythm || {};
      return `<li>
        <span class="request-meta">${escapeHtml(formatTs(r.created))} · ${escapeHtml(r.member || '')} · ${escapeHtml(shortId(r.turn_id))}</span>
        <div class="request-detail">${escapeHtml(mats || msg('无学习材料'))}</div>
        <span class="request-meta">${escapeHtml(msg('过滤 {0} 条 · 节奏 {1}/{2}', omitted, rhythm.action || '—', rhythm.mode || '—'))}</span>
      </li>`;
    }).join('') : `<li>${escapeHtml(msg('本群还没有注入明细。'))}</li>`;
    setText(el('usagePageInfo'), msg('第 {0} 页 · 共 {1} 条', usagePage, usageTotal));
    el('usagePrev').disabled = usagePage <= 1;
    el('usageNext').disabled = usagePage * pageSize >= usageTotal;
    setText(el('usageStatus'), '');
  } catch (error) {
    box.innerHTML = '';
    setText(el('usageStatus'), friendlyError(error, msg('读取失败，请重试。')));
  }
}

el('btnLoadUsage').addEventListener('click', () => { usagePage = 1; void loadUsage(); });
el('usagePrev').addEventListener('click', () => { usagePage = Math.max(1, usagePage - 1); void loadUsage(); });
el('usageNext').addEventListener('click', () => { usagePage += 1; void loadUsage(); });

// ---- 群社交概览 ----
async function loadSocial() {
  const pre = el('socialDetail');
  if (!scope) { pre.hidden = true; setText(el('socialStatus'), msg('请先选择群聊。')); return; }
  pre.hidden = false;
  setText(pre, msg('正在读取…'));
  try {
    const data = await apiPost('learning/social', { scope, limit: 40, query: el('socialQuery').value.trim() });
    if (stopped) return;
    const g = data.graph || {};
    const lines = [];
    if (!data.available) lines.push(msg('本群暂无完整社交统计。'));
    if (data.refreshing) lines.push(msg('统计刷新中…'));
    if (data.last_error) lines.push(`${msg('最近错误')}：${data.last_error}`);
    lines.push(msg('成员 {0} · 活跃 {1} · 关系 {2} · 圈子 {3}', g.total_members ?? 0, g.active_member_count ?? 0, g.relation_count ?? 0, data.circle_count ?? 0));
    lines.push(msg('广度 {0} · 均衡 {1} · 互惠 {2}', Number(g.breadth || 0).toFixed(1), Number(g.balance || 0).toFixed(1), Number(g.reciprocity || 0).toFixed(1)));
    for (const t of (data.explanations && Array.isArray(data.explanations.overview) ? data.explanations.overview : [])) lines.push(t);
    const tops = Object.entries(g.users || {}).slice(0, 12);
    if (tops.length) {
      lines.push(msg('活跃群友：'));
      for (const [uid, u] of tops) lines.push(`  ${u.name || uid} · ${msg('消息 {0} 条', u.count ?? 0)} · ${msg('活跃 {0} 天', u.active_days ?? 0)}`);
    }
    const rels = Array.isArray(g.all_relations) ? g.all_relations.slice(0, 12) : [];
    if (rels.length) {
      lines.push(msg('代表关系（群聊证据，非现实关系）：'));
      for (const e of rels) lines.push(`  ${e.a_name || e.a} ↔ ${e.b_name || e.b} · ${msg('互动 {0}', e.score ?? 0)}${e.affinity != null ? ` · ${msg('亲和 {0}', e.affinity)}` : ''}${e.tone_state ? ` · ${e.tone_state}` : ''}`);
    }
    setText(pre, lines.join('\n'));
    setText(el('socialStatus'), data.updated_at ? msg('统计更新于 {0}', formatTs(data.updated_at)) : '');
  } catch (error) { setText(pre, friendlyError(error, msg('读取失败，请重试。'))); }
}

el('btnLoadSocial').addEventListener('click', () => void loadSocial());

// ---- 立刻分析（analyze：scope + persona 排队执行） ----
function knownPersonas() {
  const set = new Set();
  if (scope && expressionPersonas[scope]) set.add(String(expressionPersonas[scope]));
  for (const b of overviewBatches) if (!scope || b.scope === scope) set.add(String(b.persona || ''));
  for (const g of reviewGroups) if (!scope || g.scope === scope) set.add(String(g.persona || ''));
  set.delete('');
  return [...set];
}

function fillAnalyzePersonas() {
  const list = knownPersonas();
  el('analyzePersonaOptions').innerHTML = list.map((p) => `<option value="${escapeHtml(p)}">${escapeHtml(personaLabels[p] || shortId(p))}</option>`).join('');
  const input = el('analyzePersona');
  if (!input.value.trim() && list.length) input.value = list[0];
  el('btnAnalyze').disabled = !scope || inactiveScope();
}

el('btnAnalyze').addEventListener('click', () => {
  const note = el('analyzeStatus');
  if (!scope) { setText(note, msg('请先选择群聊。')); return; }
  const persona = el('analyzePersona').value.trim();
  if (!persona) { setText(note, msg('请填写或选择角色 persona。')); return; }
  void (async () => {
    setText(note, msg('正在提交分析任务…'));
    el('btnAnalyze').disabled = true;
    try {
      const res = await apiPost('learning/analyze', { scope, persona }, { timeoutMs: 20000 });
      setText(note, res && res.queued ? msg('分析任务已排队，完成后刷新可见新提案。') : msg('已提交。'));
      await refresh();
    } catch (error) {
      setText(note, friendlyError(error, msg('提交失败，请重试。')));
      el('btnAnalyze').disabled = !scope;
    }
  })();
});

// ---- 手动教黑话（jargon_propose：纠正已生效词条，需 id + revision） ----
async function loadJargonEntries() {
  const select = el('jargonEntrySelect');
  const note = el('jargonStatus');
  const selectedScope = scope;
  el('btnJargonPropose').disabled = true;
  if (!scope || inactiveScope()) {
    select.innerHTML = ''; jargonEntries = [];
    selectJargonEntry(-1);
    setText(note, scopeHint());
    return;
  }
  setText(note, msg('正在读取本群黑话…'));
  try {
    const data = await apiPost('learning/entries', { scope, category: 'jargon', state: 'active', page: jargonPage });
    if (stopped || selectedScope !== scope) return;
    jargonEntries = Array.isArray(data.entries) ? data.entries : [];
    jargonPage = Number(data.page) || 1; jargonTotal = Number(data.total) || 0;
    const pageSize = Number(data.page_size) || 25;
    select.innerHTML = jargonEntries.length
      ? jargonEntries.map((e, i) => `<option value="${i}">${escapeHtml(e.key || e.id)}（rev ${escapeHtml(e.revision ?? '—')}）</option>`).join('')
      : `<option value="">${escapeHtml(msg('本群暂无生效黑话'))}</option>`;
    el('jargonEntryPrev').disabled = jargonPage <= 1;
    el('jargonEntryNext').disabled = jargonPage * pageSize >= jargonTotal;
    selectJargonEntry(jargonEntries.length ? 0 : -1);
    setText(note, jargonTotal ? msg('共 {0} 条生效黑话。', jargonTotal) : msg(FIRST_JARGON));
  } catch (error) {
    if (stopped || selectedScope !== scope) return;
    select.innerHTML = ''; jargonEntries = [];
    selectJargonEntry(-1);
    setText(note, friendlyError(error, msg('读取失败，请重试。')));
  }
}

function selectJargonEntry(idx) {
  jargonEntry = idx >= 0 && jargonEntries[idx] ? jargonEntries[idx] : null;
  el('btnJargonPropose').disabled = !jargonEntry;
  const pre = el('jargonCurrent');
  if (!jargonEntry) { pre.hidden = true; el('jargonMeaning').value = ''; return; }
  pre.hidden = false;
  setText(pre, [
    `${msg('词条')}：${jargonEntry.key || '—'}`,
    `${msg('当前释义')}：${valuePreview(jargonEntry.value, 400)}`,
    `rev ${jargonEntry.revision ?? '—'} · ${msg('到期')} ${formatTs(jargonEntry.expires) || '—'}`,
  ].join('\n'));
  el('jargonMeaning').value = typeof jargonEntry.value === 'string' ? jargonEntry.value : valuePreview(jargonEntry.value, 1000);
}

el('btnLoadJargon').addEventListener('click', () => { jargonPage = 1; void loadJargonEntries(); });
el('jargonEntryPrev').addEventListener('click', () => { jargonPage = Math.max(1, jargonPage - 1); void loadJargonEntries(); });
el('jargonEntryNext').addEventListener('click', () => { jargonPage += 1; void loadJargonEntries(); });
el('jargonEntrySelect').addEventListener('change', () => selectJargonEntry(Number(el('jargonEntrySelect').value)));
el('jargonForm').addEventListener('submit', (event) => {
  event.preventDefault();
  const note = el('jargonStatus');
  if (!scope) { setText(note, msg('请先选择群聊。')); return; }
  if (!jargonEntry) { setText(note, msg('请先加载并选择要纠正的黑话词条。')); return; }
  const value = el('jargonMeaning').value.trim();
  const reason = el('jargonReason').value.trim();
  if (!value) { setText(note, msg('请填写新释义。')); return; }
  if (!reason) { setText(note, msg('请填写纠正理由。')); return; }
  void (async () => {
    setText(note, msg('正在提交纠正提案…'));
    el('btnJargonPropose').disabled = true;
    try {
      const res = await apiPost('learning/jargon_propose', {
        id: jargonEntry.id, revision: jargonEntry.revision, value, reason,
      }, { timeoutMs: 20000 });
      setText(note, msg('已生成纠正提案 {0}（{1}）。', shortId(res && res.id), (res && res.state) || '')
        + (res && res.queued ? msg('已自动加入 LLM 审查任务。') : msg('等待审查。')));
      el('jargonReason').value = '';
      await refresh();
      await loadJargonEntries();
    } catch (error) {
      setText(note, friendlyError(error, msg('提交失败，请刷新后重试。')));
    } finally { el('btnJargonPropose').disabled = !jargonEntry; }
  })();
});

// ---- 词库工作台（library：跨群提案聚合，状态 / 类别 / 关键词筛选） ----
function fillWbScope() {
  const select = el('wbScope');
  const current = select.value;
  const options = [`<option value="">${escapeHtml(msg('全部群聊'))}</option>`];
  for (const s of sessions) options.push(`<option value="${escapeHtml(s)}"${s === current ? ' selected' : ''}>${escapeHtml(shortScope(s))}</option>`);
  select.innerHTML = options.join('');
}

async function loadWorkbench() {
  const box = el('workbenchList');
  const note = el('wbStatus');
  setText(note, msg('正在读取…'));
  try {
    const data = await apiPost('learning/library', {
      scope: el('wbScope').value,
      state: el('wbState').value,
      category: el('wbCategory').value,
      query: el('wbQuery').value.trim(),
      page: wbPage,
    });
    if (stopped) return;
    const records = Array.isArray(data.records) ? data.records : [];
    wbPage = Number(data.page) || 1; wbTotal = Number(data.total) || 0;
    const pageSize = Number(data.page_size) || 25;
    box.innerHTML = records.length ? records.map((p) => {
      const meta = [WB_STATE_LABEL[p.state] || p.state, MODE_LABEL[p.mode] || p.mode, shortScope(p.scope), p.member || msg('全群'), formatTs(p.created)].filter(Boolean).join(' · ');
      const extra = [p.evidence_count ? msg('证据 {0} 条', p.evidence_count) : '', p.archive_reason ? `${msg('归档原因')}：${p.archive_reason}` : ''].filter(Boolean).join(' · ');
      return `<li>
        <strong>${escapeHtml(catLabel(p.category) + (p.key ? ` · ${p.key}` : ''))}</strong>
        <span class="request-meta">${escapeHtml(meta)}</span>
        <div class="request-detail">${escapeHtml(valuePreview(p.value, 200))}</div>
        ${p.reason ? `<span class="request-meta">${escapeHtml(`${msg('理由')}：${p.reason}`)}</span>` : ''}
        ${extra ? `<span class="gap-note">${escapeHtml(extra)}</span>` : ''}
        <div class="actions"><button type="button" data-wb-detail="${escapeHtml(p.id)}">${escapeHtml(msg('详情'))}</button></div>
        <pre class="queue-detail" hidden></pre>
      </li>`;
    }).join('') : `<li>${escapeHtml(msg('没有匹配的提案记录。'))}</li>`;
    setText(el('wbPageInfo'), msg('第 {0} 页 · 共 {1} 条', wbPage, wbTotal));
    el('wbPrev').disabled = wbPage <= 1;
    el('wbNext').disabled = wbPage * pageSize >= wbTotal;
    setText(note, '');
  } catch (error) {
    box.innerHTML = '';
    setText(note, friendlyError(error, msg('读取失败，请重试。')));
  }
}

el('btnLoadWorkbench').addEventListener('click', () => { wbPage = 1; void loadWorkbench(); });
el('wbQuery').addEventListener('keydown', (event) => {
  if (event.key === 'Enter') { event.preventDefault(); el('btnLoadWorkbench').click(); }
});
el('wbPrev').addEventListener('click', () => { wbPage = Math.max(1, wbPage - 1); void loadWorkbench(); });
el('wbNext').addEventListener('click', () => { wbPage += 1; void loadWorkbench(); });
el('workbenchList').addEventListener('click', (event) => {
  const btn = event.target.closest('button[data-wb-detail]');
  if (btn) void toggleDetail(btn, btn.dataset.wbDetail);
});

// ---- 历史归档（history：本群 legacy archive 分页记录） ----
async function loadHistory() {
  const box = el('historyList');
  const note = el('historyStatus');
  if (!scope) { box.innerHTML = ''; setText(note, msg('请先选择群聊。')); return; }
  setText(note, msg('正在读取…'));
  try {
    const data = await apiPost('learning/history', { scope, category: el('historyCategory').value, page: historyPage });
    if (stopped) return;
    const records = Array.isArray(data.records) ? data.records : [];
    historyPage = Number(data.page) || 1; historyTotal = Number(data.total) || 0;
    const pageSize = Number(data.page_size) || 20;
    box.innerHTML = records.length ? records.map((r) => {
      const rec = r.record && typeof r.record === 'object' ? r.record : {};
      const meta = [catLabel(r.category), r.source_table || '', shortId(r.source_id || r.id), formatTs(rec.created || rec.updated)].filter(Boolean).join(' · ');
      const head = rec.key || rec.member || shortId(r.id);
      return `<li>
        <strong>${escapeHtml(head)}</strong>
        <span class="request-meta">${escapeHtml(meta)}</span>
        <div class="request-detail">${escapeHtml(valuePreview(rec.value !== undefined ? rec.value : rec, 200))}</div>
      </li>`;
    }).join('') : `<li>${escapeHtml(msg('本群暂无历史归档记录。'))}</li>`;
    setText(el('historyPageInfo'), msg('第 {0} 页 · 共 {1} 条', historyPage, historyTotal));
    el('historyPrev').disabled = historyPage <= 1;
    el('historyNext').disabled = historyPage * pageSize >= historyTotal;
    setText(note, '');
  } catch (error) {
    box.innerHTML = '';
    setText(note, friendlyError(error, msg('读取失败，请重试。')));
  }
}

el('btnLoadHistory').addEventListener('click', () => { historyPage = 1; void loadHistory(); });
el('historyPrev').addEventListener('click', () => { historyPage = Math.max(1, historyPage - 1); void loadHistory(); });
el('historyNext').addEventListener('click', () => { historyPage += 1; void loadHistory(); });

// ---- 危险区：清空本群（purge 必须 confirm_scope === scope 强确认） ----
function syncPurgeButton() {
  const input = el('purgeConfirm');
  el('btnPurge').disabled = !scope || inactiveScope() || input.value.trim() !== scope;
}

function updatePurgeScope() {
  setText(el('purgeScopeLabel'), scope || '—');
  if (lastPurgeScope !== scope) {
    lastPurgeScope = scope;
    el('purgeConfirm').value = '';
    setText(el('purgeStatus'), scope ? msg('逐字输入完整会话标识后才能清空；操作不可逆。') : msg('请先选择群聊。'));
  }
  el('purgeConfirm').disabled = !scope || inactiveScope();
  syncPurgeButton();
}

el('purgeConfirm').addEventListener('input', syncPurgeButton);
el('btnPurge').addEventListener('click', () => {
  const note = el('purgeStatus');
  const confirmScope = el('purgeConfirm').value.trim();
  if (!scope) { setText(note, msg('请先选择群聊。')); return; }
  if (confirmScope !== scope) { setText(note, msg('确认标识与会话不一致，已阻止清空。')); return; }
  if (!window.confirm(msg('即将永久清空本群全部学习数据（提案 / 词条 / 好感 / 画像 / 事件 / 用量 / 归档），不可恢复。确定继续？'))) return;
  void (async () => {
    setText(note, msg('正在清空…'));
    el('btnPurge').disabled = true;
    try {
      const res = await apiPost('learning/purge', { scope, confirm_scope: confirmScope }, { timeoutMs: 30000 });
      setText(note, res && res.deleted ? msg('已清空本群学习数据。') : msg('已提交。'));
      el('purgeConfirm').value = '';
      queuePage = 1; memberPage = 1; usagePage = 1; historyPage = 1; wbPage = 1; jargonPage = 1;
      jargonEntries = []; jargonEntry = null;
      el('jargonEntrySelect').innerHTML = '';
      selectJargonEntry(-1);
      el('historyList').innerHTML = '';
      await refresh();
    } catch (error) {
      setText(note, friendlyError(error, msg('清空失败，请重试。')));
      syncPurgeButton();
    }
  })();
});

// ---- 新增筛选器初始化 ----
function fillCategorySelect(select, allLabel) {
  select.innerHTML = `<option value="">${escapeHtml(allLabel)}</option>`
    + Object.keys(CATEGORY_LABEL).map((c) => `<option value="${escapeHtml(c)}">${escapeHtml(CATEGORY_LABEL[c])}</option>`).join('');
}
fillCategorySelect(el('historyCategory'), msg('全部类别'));
fillCategorySelect(el('wbCategory'), msg('全部类别'));
el('btnAnalyze').disabled = true;

window.addEventListener('pagehide', () => { stopped = true; });
await readyBridge().catch(() => {});
renderNav('learning');
await refresh();
