import { watchDraft } from '../shared/draft-guard.js';
import { apiGet, apiPost, readyBridge, friendlyError, escapeHtml, formatTs } from './api.js';
import { renderNav } from './shell.js';
import { msg, setText, getLanguage } from '../shared/series-ui.js';

const el = (id) => document.getElementById(id);
const KIND_LABEL = { feed: '订阅', bilibili: 'B站', ebook: '电子书', manual: '手动剪报' };
const BOOK_STATUS = { reading: '在读', finished: '读完', dropped: '弃书' };
const REVIEW_MODE_LABEL = { llm: 'LLM 独立审查', llm_then_human: 'LLM 初审+人工把关', human: '人工审查' };
const REVIEW_OK = { approve: '已批准。', reject: '已拒绝。', retry_review: '已加入重试审查队列。', revoke_proposal: '已撤回生效内容。' };

let identity = '';
let personas = [];
let logPage = 1, logTotal = 0, reviewPage = 1, reviewTotal = 0;
let reviewState = 'pending';
let refreshing = false, stopped = false;

function kindLabel(kind) { return KIND_LABEL[kind] || kind || '—'; }
function shortId(value) {
  const text = String(value || '');
  return text.length > 24 ? `${text.slice(0, 10)}…${text.slice(-6)}` : text;
}
function valuePreview(value, max = 160) {
  if (value === null || value === undefined || value === '') return '—';
  const text = typeof value === 'object' ? JSON.stringify(value) : String(value);
  return text.length > max ? `${text.slice(0, max)}…` : text;
}

function fillIdentitySelect() {
  const select = el('identitySelect');
  if (!select) return;
  const options = personas.map((p) => {
    const id = String(p.identity || '');
    const label = p.label || p.persona_id || id;
    const sel = id === identity ? ' selected' : '';
    return `<option value="${escapeHtml(id)}"${sel}>${escapeHtml(label)}</option>`;
  });
  select.innerHTML = options.join('') || '<option value="">—</option>';
}

function renderOverview(data) {
  personas = Array.isArray(data.personas) ? data.personas : [];
  if (!identity || !personas.some((p) => p.identity === identity)) {
    identity = String(data.active_identity || (personas[0] && personas[0].identity) || '');
  }
  fillIdentitySelect();
  const stats = data.stats || {};
  setText(el('mSources'), `${stats.sources_enabled ?? 0} / ${stats.sources_total ?? 0}`);
  setText(el('mCandidates'), String(stats.candidates_unread ?? 0));
  setText(el('mLogs'), String(stats.logs_total ?? 0));
  setText(el('mBooks'), String(stats.books_reading ?? 0));
  setText(el('mInterests'), `${stats.active_interests ?? 0} / ${stats.pending_questions ?? 0}`);
  setText(el('mReviews'), `${stats.pending_reviews ?? 0} · ${stats.daily_used ?? 0}/${stats.daily_quota ?? 0}`);
  const blockers = (data.health && data.health.blockers) || [];
  const note = el('healthNote');
  if (!data.enabled) setText(note, msg('见闻总开关已关闭，仅可查看。'));
  else if (blockers.length) setText(note, msg('就绪受阻：{0}', blockers.join('、')));
  else setText(note, data.ready ? msg('引擎就绪') : msg('引擎尚未就绪'));
  renderQuestions(Array.isArray(data.discussion_questions) ? data.discussion_questions : []);
  renderInterests(Array.isArray(data.staged_interests) ? data.staged_interests : []);
  renderWorldLink(data.world_link);
  renderRuntime(data);
  renderPresets(Array.isArray(data.presets) ? data.presets : []);
  renderOutreach(data.outreach_diagnostics || {});
  setText(el('reviewHeldNote'), msg('任务保留 {0} 条', Number(stats.held_reviews) || 0));
}

function renderWorldLink(link) {
  const note = el('worldLinkSummary');
  if (!link) { setText(note, msg('世界联动状态未知。')); return; }
  const state = link.paused ? msg('生活已暂停') : link.asleep ? msg('熟睡休息中') : link.connected ? msg('已联动角色世界') : msg('未接入角色世界');
  setText(note, `${state} · ${link.summary || ''} · ${msg('可用性 {0}', link.availability || '—')}`);
  note.dataset.state = link.paused ? 'paused' : link.asleep ? 'asleep' : link.connected ? 'connected' : 'offline';
}

function renderRuntime(data) {
  const cfg = data.runtime_config || {};
  const stats = data.stats || {};
  const mode = cfg.review_mode || data.review_mode || '';
  const lines = [
    msg('审查方式：{0}', REVIEW_MODE_LABEL[mode] || mode || '—'),
    msg('每日精读配额 {0} · 今日已用 {1}', cfg.daily_digest_quota ?? 0, stats.daily_used ?? 0),
    msg('每日模型调用上限 {0}', cfg.daily_model_call_quota ?? 0),
    msg('拉取间隔 {0} 秒 · 精读间隔 {1} 秒', cfg.poll_interval_seconds ?? 0, cfg.digest_interval_seconds ?? 0),
    msg('兴趣半衰期 {0} 天 · 问题存活 {1} 小时', cfg.interest_half_life_days ?? 0, cfg.question_ttl_hours ?? 0),
    msg('安利限额：每成员每日 {0} · 每群每日 {1}', cfg.anli_daily_per_member ?? 0, cfg.anli_daily_per_group ?? 0),
    msg('待纠正 {0} 条 · 任务保留 {1} 条', stats.pending_corrections ?? 0, stats.held_reviews ?? 0),
  ];
  setText(el('runtimeConfigDetail'), lines.join('\n'));
}

function renderPresets(items) {
  const box = el('hzPresetList');
  if (!items.length) { box.innerHTML = `<li>${escapeHtml(msg('暂无运营预设。'))}</li>`; return; }
  box.innerHTML = items.map((p) => `<li>
    <span class="hz-title">${escapeHtml(p.label || p.id)}</span>
    <span class="hz-meta">${escapeHtml(p.summary || '')}</span>
    <button type="button" data-apply-preset="${escapeHtml(p.id)}">${escapeHtml(msg('应用'))}</button>
  </li>`).join('');
}

function renderOutreach(diag) {
  const intents = Array.isArray(diag.horizon_intents) ? diag.horizon_intents : [];
  el('intentList').innerHTML = intents.length ? intents.slice(0, 15).map((it) => {
    const meta = [it.recipient_name || it.recipient_user_id, it.umo, it.reason, formatTs(it.created_at)].filter(Boolean).join(' · ');
    const cancellable = it.status === 'pending' || it.status === 'claimed';
    return `<li>
      <span class="hz-title">${escapeHtml(it.topic || '')}</span>
      <span class="hz-tag">${escapeHtml(it.status || '')}</span>
      <span class="hz-meta">${escapeHtml(meta)}</span>
      ${cancellable ? `<button type="button" data-cancel-intent="${escapeHtml(it.intent_id)}">${escapeHtml(msg('取消'))}</button>` : ''}
    </li>`;
  }).join('') : `<li>${escapeHtml(msg('暂无分享意图。'))}</li>`;
  const coTopics = Array.isArray(diag.co_discussed_topics) ? diag.co_discussed_topics : [];
  el('coTopicList').innerHTML = coTopics.length ? coTopics.slice(0, 15).map((t) => `<li>
    <span class="hz-title">${escapeHtml(t.topic || '')}</span>
    ${t.opted_out ? `<span class="hz-tag">${escapeHtml(msg('已免打扰'))}</span>` : ''}
    <span class="hz-meta">${escapeHtml([t.member_id, t.umo, msg('共议 {0} 轮 · 角色回应 {1} 次', t.turn_count ?? 0, t.bot_reply_count ?? 0), formatTs(t.last_occurred_at)].filter(Boolean).join(' · '))}</span>
  </li>`).join('') : `<li>${escapeHtml(msg('暂无共议话题。'))}</li>`;
  const optOut = Array.isArray(diag.opted_out_members) ? diag.opted_out_members : [];
  el('optOutList').innerHTML = optOut.length ? optOut.slice(0, 15).map((m) => `<li>
    <span class="hz-title">${escapeHtml(m.member_id || '')}</span>
    <span class="hz-tag">${escapeHtml(m.kind === 'topic' ? msg('话题免打扰') : msg('全部免打扰'))}</span>
    <span class="hz-meta">${escapeHtml([m.umo, m.topic, formatTs(m.updated_at)].filter(Boolean).join(' · '))}</span>
    <button type="button" data-restore-outreach="${escapeHtml(m.member_id || '')}" data-umo="${escapeHtml(m.umo || '')}" data-identity="${escapeHtml(m.identity || '')}" data-topic="${escapeHtml(m.topic || '')}">${escapeHtml(msg('恢复分享'))}</button>
  </li>`).join('') : `<li>${escapeHtml(msg('暂无免打扰成员。'))}</li>`;
}

function renderCorrections(items) {
  const box = el('correctionList');
  const list = Array.isArray(items) ? items : [];
  setText(el('correctionCount'), msg('待纠正 {0} 条', list.length));
  if (!list.length) { box.innerHTML = `<li>${escapeHtml(msg('暂无待纠正。'))}</li>`; return; }
  box.innerHTML = list.map((c) => `<li>
    <span class="hz-title">${escapeHtml(c.log_title || valuePreview(c.log_digest, 60))}</span>
    <span class="hz-meta">${escapeHtml([c.member_id, c.umo, formatTs(c.created_at)].filter(Boolean).join(' · '))}</span>
    <div class="hz-body">${escapeHtml(valuePreview(c.statement, 300))}</div>
    <button type="button" data-dismiss-correction="${escapeHtml(c.correction_id)}">${escapeHtml(msg('驳回纠错'))}</button>
    <button type="button" data-revoke-correction="${escapeHtml(c.correction_id)}">${escapeHtml(msg('撤销原手记'))}</button>
  </li>`).join('');
}

function renderInterests(items) {
  const box = el('interestList');
  if (!items.length) { box.innerHTML = `<li>${escapeHtml(msg('兴趣池为空。'))}</li>`; return; }
  box.innerHTML = items.slice(0, 20).map((it) => `<li>
    <span class="hz-title">${escapeHtml(it.topic || '')}</span>
    <span class="hz-tag">${escapeHtml(it.status === 'active' ? msg('活跃') : msg('已冷却'))}</span>
    <span class="hz-meta">${escapeHtml(msg('热度 {0} · {1}', Number(it.heat_score || 0).toFixed(2), valuePreview(it.summary, 100)))}</span>
  </li>`).join('');
}

function renderQuestions(items) {
  const box = el('questionList');
  if (!items.length) { box.innerHTML = `<li>${escapeHtml(msg('暂无待讨论问题。'))}</li>`; return; }
  box.innerHTML = items.map((q) => `<li>
    <span class="hz-title">${escapeHtml(q.question || '')}</span>
    <span class="hz-meta">${escapeHtml(q.topic || '')} · ${escapeHtml(formatTs(q.created_at))}</span>
    <button type="button" data-archive-question="${escapeHtml(q.question_id)}">${escapeHtml(msg('归档'))}</button>
  </li>`).join('');
}

function renderSources(data) {
  const box = el('sourceList');
  const sources = Array.isArray(data.sources) ? data.sources : [];
  if (!sources.length) { box.innerHTML = `<li>${escapeHtml(msg('还没有信息源。可选择「手动剪报」粘贴正文，或添加订阅。'))}</li>`; }
  else {
    box.innerHTML = sources.map((s) => {
      const state = s.enabled ? msg('已启用') : msg('已停用');
      const err = s.last_error ? ` · ${msg('最近错误')}：${valuePreview(s.error_advice || s.last_error, 100)}` : '';
      return `<li>
        <span class="hz-title">${escapeHtml(s.name || shortId(s.source_id))}</span>
        <span class="hz-tag">${escapeHtml(kindLabel(s.source_kind))}</span><span class="hz-tag">${escapeHtml(state)}</span>
        <span class="hz-meta">${escapeHtml(msg('状态 {0} · 上次拉取 {1}{2}', s.status || '—', formatTs(s.last_poll_at) || msg('从未'), err))}</span>
        <button type="button" data-toggle-source="${escapeHtml(s.source_id)}" data-enabled="${s.enabled ? '1' : '0'}">${escapeHtml(s.enabled ? msg('停用') : msg('启用'))}</button>
        <button type="button" data-poll-source="${escapeHtml(s.source_id)}">${escapeHtml(msg('立即拉取'))}</button>
        <button type="button" data-delete-source="${escapeHtml(s.source_id)}">${escapeHtml(msg('删除'))}</button>
      </li>`;
    }).join('');
  }
  const books = Array.isArray(data.books) ? data.books : [];
  const bookBox = el('bookList');
  if (!books.length) { bookBox.innerHTML = `<li>${escapeHtml(msg('书架为空。'))}</li>`; }
  else {
    bookBox.innerHTML = books.map((b) => `<li>
      <span class="hz-title">${escapeHtml(b.title || '')}</span>
      <span class="hz-tag">${escapeHtml(BOOK_STATUS[b.status] || b.status || '')}</span>
      <span class="hz-meta">${escapeHtml(b.creator || msg('佚名'))} · ${escapeHtml(kindLabel(b.source_kind))} · ${escapeHtml(msg('进度 {0}/{1}', b.chapter_cursor ?? 0, b.total_chapters ?? 0))}</span>
    </li>`).join('');
  }
}

function renderLogs(data) {
  const box = el('logList');
  const items = Array.isArray(data.items) ? data.items : [];
  logPage = Number(data.page) || 1; logTotal = Number(data.total) || 0;
  const pageSize = Number(data.page_size) || 20;
  if (!items.length) { box.innerHTML = `<li>${escapeHtml(msg('还没有阅读手记。'))}</li>`; }
  else {
    box.innerHTML = items.map((it) => {
      const cite = it.citation || {};
      const head = cite.title || valuePreview(it.digest, 60);
      const meta = [kindLabel(it.source_kind), cite.creator, cite.chapter_label, formatTs(it.created_at)].filter(Boolean).join(' · ');
      const body = [it.digest, it.reflection].filter(Boolean).join('\n');
      return `<li>
        <span class="hz-title">${escapeHtml(head)}</span>
        <span class="hz-meta">${escapeHtml(meta)}</span>
        <div class="hz-body">${escapeHtml(valuePreview(body, 400))}</div>
      </li>`;
    }).join('');
  }
  setText(el('logPageInfo'), msg('第 {0} 页 · 共 {1} 条', logPage, logTotal));
  el('logPrev').disabled = logPage <= 1;
  el('logNext').disabled = logPage * pageSize >= logTotal;
}

function renderReviews(data) {
  const box = el('reviewList');
  const items = Array.isArray(data.items) ? data.items : [];
  reviewPage = Number(data.page) || 1; reviewTotal = Number(data.total) || 0;
  const pageSize = Number(data.page_size) || 20;
  if (!items.length) { box.innerHTML = `<li>${escapeHtml(msg('审查队列为空。'))}</li>`; }
  else {
    box.innerHTML = items.map((p) => {
      const interest = p.staged_interest && p.staged_interest.topic ? `${msg('兴趣')}：${p.staged_interest.topic}` : '';
      const questions = Array.isArray(p.questions) ? p.questions.map((q) => (typeof q === 'string' ? q : q && q.question)).filter(Boolean) : [];
      const risks = Array.isArray(p.review_risks) && p.review_risks.length ? `${msg('风险')}：${p.review_risks.join('；')}` : '';
      const meta = [kindLabel(p.source_kind), p.creator, formatTs(p.created_at), interest, p.review_reason || ''].filter(Boolean).join(' · ');
      const body = [p.digest, p.reflection, ...questions, risks].filter(Boolean).join('\n');
      const actionable = p.state === 'pending_review' || p.state === 'held';
      const rev = Number(p.revision) || 0;
      return `<li>
        <span class="hz-title">${escapeHtml(p.title || valuePreview(p.digest, 60))}</span>
        <span class="hz-tag">${escapeHtml(p.state || '')}</span>
        <span class="hz-meta">${escapeHtml(meta)}</span>
        <div class="hz-body">${escapeHtml(valuePreview(body, 400))}</div>
        ${actionable ? `<button type="button" data-approve="${escapeHtml(p.proposal_id)}" data-revision="${rev}">${escapeHtml(msg('批准'))}</button>
        <button type="button" data-reject="${escapeHtml(p.proposal_id)}" data-revision="${rev}">${escapeHtml(msg('拒绝'))}</button>
        <button type="button" data-retry="${escapeHtml(p.proposal_id)}" data-revision="${rev}">${escapeHtml(msg('重试审查'))}</button>` : ''}
        ${p.state === 'approved' ? `<button type="button" data-revoke="${escapeHtml(p.proposal_id)}" data-revision="${rev}">${escapeHtml(msg('撤回'))}</button>` : ''}
      </li>`;
    }).join('');
  }
  setText(el('reviewPageInfo'), msg('第 {0} 页 · 共 {1} 条', reviewPage, reviewTotal));
  el('reviewPrev').disabled = reviewPage <= 1;
  el('reviewNext').disabled = reviewPage * pageSize >= reviewTotal;
}

async function loadSources() {
  const data = await apiGet('horizons/sources', identity ? { identity } : {});
  if (stopped) return;
  renderSources(data);
}
async function loadLogs() {
  const params = { page: logPage };
  if (identity) params.identity = identity;
  const data = await apiGet('horizons/logs', params);
  if (stopped) return;
  renderLogs(data);
}
async function loadReviews() {
  const params = { state: reviewState, page: reviewPage };
  if (identity) params.identity = identity;
  const data = await apiGet('horizons/reviews', params);
  if (stopped) return;
  renderReviews(data);
  renderCorrections(data.corrections);
}
async function loadCandidates() {
  const box = el('candidateList');
  try {
    const params = { candidates: '1', archived: '0', page: 1 };
    if (identity) params.identity = identity;
    const data = await apiGet('horizons/sources', params);
    if (stopped) return;
    const items = Array.isArray(data.items) ? data.items : [];
    setText(el('candidateStatus'), msg('未归档候选 {0} 条。', Number(data.total) || 0));
    if (!items.length) { box.innerHTML = `<li>${escapeHtml(msg('暂无待读候选。'))}</li>`; return; }
    box.innerHTML = items.slice(0, 20).map((c) => `<li>
      <span class="hz-title">${escapeHtml(c.title || valuePreview(c.summary, 60))}</span>
      ${c.pinned ? `<span class="hz-tag">${escapeHtml(msg('已置顶'))}</span>` : ''}
      <span class="hz-tag">${escapeHtml(kindLabel(c.source_kind))}</span>
      <span class="hz-meta">${escapeHtml([c.creator, c.status, formatTs(c.created_at)].filter(Boolean).join(' · '))}</span>
      <button type="button" data-pin-candidate="${escapeHtml(c.candidate_id)}" data-pinned="${c.pinned ? '1' : '0'}">${escapeHtml(c.pinned ? msg('取消置顶') : msg('置顶'))}</button>
      <button type="button" data-archive-candidate="${escapeHtml(c.candidate_id)}">${escapeHtml(msg('归档'))}</button>
    </li>`).join('');
  } catch (error) {
    box.innerHTML = '';
    setText(el('candidateStatus'), friendlyError(error, msg('读取候选失败。')));
  }
}
async function candidateOp(body, okText) {
  setText(el('candidateStatus'), msg('正在提交…'));
  try {
    await apiPost('horizons/reviews', { identity, ...body }, { timeoutMs: 20000 });
    setText(el('candidateStatus'), msg(okText));
    await loadCandidates();
  } catch (error) { setText(el('candidateStatus'), friendlyError(error, msg('操作失败，请重试。'))); }
}

async function refresh() {
  if (refreshing || stopped) return;
  refreshing = true;
  el('refresh').disabled = true;
  try {
    const params = identity ? { identity } : {};
    const data = await apiGet('horizons/overview', params);
    if (stopped) return;
    renderOverview(data);
    const results = await Promise.allSettled([loadSources(), loadLogs(), loadReviews(), loadCandidates(), loadBiliConfig()]);
    const failed = results.find((r) => r.status === 'rejected');
    if (failed) throw failed.reason;
    setText(el('status'), msg('已连接 · {0} 更新', new Date().toLocaleTimeString(getLanguage())));
    el('status').dataset.error = 'false';
  } catch (error) {
    setText(el('status'), friendlyError(error, msg('读取失败，请重试。')));
    el('status').dataset.error = 'true';
  } finally { refreshing = false; el('refresh').disabled = false; }
}

async function sourceOp(body, noteEl, okText) {
  setText(noteEl, msg('正在提交…'));
  try {
    const result = await apiPost('horizons/sources', { identity, ...body }, { timeoutMs: 30000 });
    if (body.op === 'manual_feed' && (result?.accepted !== true || !(result.added > 0))) {
      setText(noteEl, msg('未新增剪报，请检查候选列表中是否已有相同内容。'));
      return false;
    }
    setText(noteEl, msg(okText));
    await refresh();
    return true;
  } catch (error) {
    setText(noteEl, friendlyError(error, msg('操作失败，请重试。')));
    return false;
  }
}

function syncSourceFields() {
  const kind = el('sourceKind').value;
  for (const [type, id] of Object.entries({feed: 'feedFields', bilibili: 'biliFields', ebook: 'ebookFields', manual: 'manualFields'})) {
    const group = el(id);
    group.hidden = kind !== type;
    // Hidden URL and number inputs still participate in native form validation.
    for (const field of group.querySelectorAll('input, select, textarea')) field.disabled = group.hidden;
  }
  el('sourceName').hidden = kind === 'manual';
  setText(el('btnAddSource'), kind === 'manual' ? msg('添加剪报') : msg('添加信息源'));
  const mode = el('biliMode').value;
  el('biliUid').hidden = mode !== 'up';
  el('biliPopularKind').hidden = mode !== 'popular';
}
el('sourceKind').addEventListener('change', () => {
  setText(el('feedStatus'), '');
  syncSourceFields();
});
el('biliMode').addEventListener('change', syncSourceFields);
syncSourceFields();

el('sourceForm').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (el('btnAddSource').disabled) return;
  const kind = el('sourceKind').value;
  const name = el('sourceName').value.trim();
  let config = {};
  if (kind === 'feed') {
    const url = el('feedUrl').value.trim();
    if (!url) { setText(el('feedStatus'), msg('请填写订阅源 URL。')); return; }
    config = { url, limit: Math.max(1, Math.min(50, Number(el('feedLimit').value) || 15)), fetch_full_article: true };
  } else if (kind === 'bilibili') {
    const mode = el('biliMode').value;
    config = { mode, limit: Math.max(1, Math.min(30, Number(el('biliLimit').value) || 10)) };
    if (mode === 'up') {
      const uid = el('biliUid').value.trim();
      if (!/^\d+$/.test(uid) || Number(uid) <= 0) { setText(el('feedStatus'), msg('UP 主模式需填正整数 UID。')); return; }
      config.uid = uid;
    } else if (mode === 'popular') {
      config.popular_kind = el('biliPopularKind').value;
    }
    const cookie = el('biliCookie').value.trim();
    const sessdata = el('biliSessdata').value.trim();
    if (cookie) config.cookie = cookie;
    if (sessdata) config.sessdata = sessdata;
  } else if (kind === 'ebook') {
    const url = el('ebookUrl').value.trim();
    const title = el('ebookTitle').value.trim();
    if (!url && !title) { setText(el('feedStatus'), msg('电子书需填 URL 或书名。')); return; }
    config = { provider: 'gutenberg', ...(url ? { url, page: url } : {}), ...(title ? { title } : {}) };
  }
  const manual = kind === 'manual';
  const text = el('manualText').value.trim();
  if (manual && !text) { setText(el('feedStatus'), msg('请填写剪报正文。')); return; }
  const body = manual
    ? { op: 'manual_feed', title: el('manualTitle').value.trim(), text }
    : { op: 'create', source_kind: kind, enabled: true, ...(name ? { name } : {}), config };
  const fields = [...event.currentTarget.elements].filter((field) => !field.disabled && !field.hidden);
  for (const field of fields) field.disabled = true;
  try {
    const ok = await sourceOp(body, el('feedStatus'), manual ? '已添加到候选剪报。' : '已添加信息源。');
    if (ok) {
      for (const field of fields) {
        if (field.matches('textarea, input:not([type=number])')) field.value = '';
      }
    }
  } finally {
    for (const field of fields) field.disabled = false;
    syncSourceFields();
  }
});

const biliForm = el('biliConfigForm');
const biliCookie = el('biliSharedCookie');
const biliClear = el('biliClearCookie');
const biliJitter = el('biliJitter');
let biliBaseline = null;
let biliBusy = false;
function biliDirty() {
  return !!(biliCookie.value || biliClear.checked || (biliBaseline && biliJitter.value !== biliBaseline.jitter));
}
function markBiliDraft() {
  const dirty = biliDirty();
  biliForm.toggleAttribute('data-edited', dirty);
  el('biliDraftNote').hidden = !dirty;
}
watchDraft(() => biliDirty() || !!(el('biliCookie').value || el('biliSessdata').value),
  () => biliBusy && biliDirty());
biliForm.addEventListener('input', markBiliDraft);
biliForm.addEventListener('change', markBiliDraft);


function syncBiliInputs() {
  markBiliDraft();
  for (const input of biliForm.elements) input.disabled = biliBusy || !biliBaseline;
  if (biliBusy || !biliBaseline) return;
  biliCookie.disabled = biliClear.checked;
  biliClear.disabled = Boolean(biliCookie.value.trim());
}

function showBiliConfig(data) {
  if (typeof data.shared_cookie_set === 'boolean') {
    setText(el('biliSharedStatus'), msg(data.shared_cookie_set
      ? (data.engine_cookie_set === false ? '已设共享 Cookie，引擎尚未应用。' : '已设共享 Cookie。')
      : '未设共享 Cookie，B站源用各自的 Cookie。'));
  }
  biliJitter.value = String(data.jitter);
  biliBaseline = { jitter: biliJitter.value, revision: data.revision };
}

async function loadBiliConfig() {
  // Other source operations refresh this page too. Keep the draft and its original revision together.
  if (biliBusy || biliCookie.value || biliClear.checked || (biliBaseline && biliJitter.value !== biliBaseline.jitter)) return;
  biliBusy = true;
  syncBiliInputs();
  try {
    const data = await apiGet('horizons_bilibili/config');
    if (stopped) return;
    if (!Number.isFinite(data?.jitter)) throw new Error();
    showBiliConfig(data);
    setText(el('biliConfigStatus'), '');
  } catch {
    setText(el('biliConfigStatus'), msg('读取 B站设置失败，请刷新重试。'));
  } finally {
    biliBusy = false;
    syncBiliInputs();
  }
}

syncBiliInputs();
biliClear.addEventListener('change', syncBiliInputs);
biliCookie.addEventListener('input', syncBiliInputs);
biliForm.addEventListener('submit', async (event) => {
  event.preventDefault();
  if (biliBusy || !biliBaseline || !biliForm.reportValidity()) return;
  const cookie = biliCookie.value.trim();
  const jitter = biliJitter.valueAsNumber;
  const status = el('biliConfigStatus');
  if (!Number.isFinite(jitter) || jitter < 0 || jitter > 5 || (cookie && biliClear.checked)) return;
  const patch = { jitter };
  if (typeof biliBaseline.revision === 'string') patch.revision = biliBaseline.revision;
  if (biliClear.checked) patch.clear_cookie = true;
  else if (cookie) patch.shared_cookie = cookie;
  else if (jitter === Number(biliBaseline.jitter)) {
    setText(status, msg('没有需要保存的修改。'));
    return;
  }
  biliBusy = true;
  syncBiliInputs();
  setText(status, msg('正在保存…'));
  try {
    const data = await apiPost('horizons_bilibili/config', patch, { timeoutMs: 15000 });
    if (data?.saved === false && data?.persisted !== false) throw new Error();
    biliCookie.value = '';
    biliClear.checked = false;
    const changed = patch.clear_cookie ? false : cookie ? true : undefined;
    showBiliConfig({ jitter, revision: biliBaseline.revision, shared_cookie_set: changed, ...data });
    setText(status, msg(data?.persisted === false ? '仅本次运行有效，未持久保存。' : patch.clear_cookie ? '已清除共享 Cookie。' : cookie
      ? '已保存新的共享 Cookie。' : '已保存抖动设置，共享 Cookie 保持原值。'));
  } catch (error) {
    // A bridge or server error can include the submitted secret.
    if (/409|冲突|conflict/i.test(String(error?.message))) {
      setText(status, msg('配置冲突，已保留草稿。请重新载入页面核对原值后再保存。'));
      return;
    }
    setText(status, msg('保存失败，已保留草稿。若配置已被修改，请重新载入页面核对后再提交。'));
  } finally {
    biliBusy = false;
    syncBiliInputs();
  }
});

el('btnPollAll').addEventListener('click', () => {
  void sourceOp({ op: 'poll_now' }, el('sourceStatus'), '已触发拉取。');
});

el('sourceList').addEventListener('click', (event) => {
  const btn = event.target.closest('button');
  if (!btn) return;
  if (btn.dataset.toggleSource) {
    void sourceOp({ op: 'toggle', source_id: btn.dataset.toggleSource, enabled: btn.dataset.enabled !== '1' }, el('sourceStatus'), '已切换启用状态。');
  } else if (btn.dataset.pollSource) {
    void sourceOp({ op: 'poll_now', source_id: btn.dataset.pollSource }, el('sourceStatus'), '已触发拉取。');
  } else if (btn.dataset.deleteSource) {
    void sourceOp({ op: 'delete', source_id: btn.dataset.deleteSource }, el('sourceStatus'), '已删除信息源。');
  }
});

el('questionList').addEventListener('click', (event) => {
  const btn = event.target.closest('button[data-archive-question]');
  if (!btn) return;
  void (async () => {
    try {
      await apiPost('horizons/reviews', { op: 'archive_question', question_id: btn.dataset.archiveQuestion, identity });
      await refresh();
    } catch (error) { setText(el('status'), friendlyError(error, msg('归档失败，请重试。'))); }
  })();
});

async function reviewOp(btn, op) {
  const note = el('reviewStatus');
  setText(note, msg('正在提交…'));
  btn.disabled = true;
  try {
    await apiPost('horizons/reviews', {
      op, proposal_id: btn.dataset.approve || btn.dataset.reject || btn.dataset.retry || btn.dataset.revoke,
      revision: Number(btn.dataset.revision) || 0, identity,
    }, { timeoutMs: 30000 });
    setText(note, msg(REVIEW_OK[op] || '已提交。'));
    await refresh();
  } catch (error) {
    setText(note, friendlyError(error, msg('操作失败，请刷新后重试。')));
    btn.disabled = false;
  }
}
el('reviewList').addEventListener('click', (event) => {
  const btn = event.target.closest('button');
  if (!btn) return;
  if (btn.dataset.approve) void reviewOp(btn, 'approve');
  else if (btn.dataset.reject) void reviewOp(btn, 'reject');
  else if (btn.dataset.retry) void reviewOp(btn, 'retry_review');
  else if (btn.dataset.revoke) void reviewOp(btn, 'revoke_proposal');
});

el('reviewStateFilter').addEventListener('change', () => {
  reviewState = el('reviewStateFilter').value;
  reviewPage = 1;
  void loadReviews().catch((e) => setText(el('reviewStatus'), friendlyError(e, msg('读取失败。'))));
});

el('correctionList').addEventListener('click', (event) => {
  const btn = event.target.closest('button');
  if (!btn) return;
  const resolution = btn.dataset.dismissCorrection ? 'dismiss' : btn.dataset.revokeCorrection ? 'revoke' : '';
  if (!resolution) return;
  const cid = btn.dataset.dismissCorrection || btn.dataset.revokeCorrection;
  void (async () => {
    setText(el('correctionStatus'), msg('正在提交…'));
    btn.disabled = true;
    try {
      await apiPost('horizons/reviews', { op: 'resolve_correction', correction_id: cid, resolution, identity }, { timeoutMs: 30000 });
      setText(el('correctionStatus'), msg(resolution === 'dismiss' ? '已驳回纠错。' : '已撤销原手记。'));
      await refresh();
    } catch (error) {
      setText(el('correctionStatus'), friendlyError(error, msg('操作失败，请刷新后重试。')));
      btn.disabled = false;
    }
  })();
});

el('candidateList').addEventListener('click', (event) => {
  const btn = event.target.closest('button');
  if (!btn) return;
  if (btn.dataset.pinCandidate) void candidateOp({ op: 'candidate_update', candidate_id: btn.dataset.pinCandidate, pinned: btn.dataset.pinned !== '1' }, '已更新置顶状态。');
  else if (btn.dataset.archiveCandidate) void candidateOp({ op: 'candidate_update', candidate_id: btn.dataset.archiveCandidate, archived: true }, '已归档候选。');
});

el('hzPresetList').addEventListener('click', (event) => {
  const btn = event.target.closest('button[data-apply-preset]');
  if (!btn) return;
  void (async () => {
    setText(el('runtimeStatus'), msg('正在提交…'));
    try {
      await apiPost('horizons/reviews', { op: 'apply_preset', preset_id: btn.dataset.applyPreset, identity }, { timeoutMs: 20000 });
      setText(el('runtimeStatus'), msg('已应用预设。'));
      await refresh();
    } catch (error) { setText(el('runtimeStatus'), friendlyError(error, msg('操作失败，请重试。'))); }
  })();
});

el('intentList').addEventListener('click', (event) => {
  const btn = event.target.closest('button[data-cancel-intent]');
  if (!btn) return;
  void (async () => {
    setText(el('outreachStatus'), msg('正在提交…'));
    try {
      await apiPost('horizons/reviews', { op: 'cancel_intent', intent_id: btn.dataset.cancelIntent, identity }, { timeoutMs: 20000 });
      setText(el('outreachStatus'), msg('已取消分享意图。'));
      await refresh();
    } catch (error) { setText(el('outreachStatus'), friendlyError(error, msg('操作失败，请重试。'))); }
  })();
});

el('optOutList').addEventListener('click', (event) => {
  const btn = event.target.closest('button[data-restore-outreach]');
  if (!btn) return;
  void (async () => {
    setText(el('outreachStatus'), msg('正在提交…'));
    try {
      await apiPost('horizons/reviews', {
        op: 'restore_member_outreach', identity: btn.dataset.identity,
        umo: btn.dataset.umo, member_id: btn.dataset.restoreOutreach, topic: btn.dataset.topic || '',
      }, { timeoutMs: 20000 });
      setText(el('outreachStatus'), msg('已恢复分享。'));
      await refresh();
    } catch (error) { setText(el('outreachStatus'), friendlyError(error, msg('操作失败，请重试。'))); }
  })();
});

el('identitySelect').addEventListener('change', () => {
  identity = el('identitySelect').value;
  logPage = 1; reviewPage = 1;
  void refresh();
});
el('logPrev').addEventListener('click', () => { logPage = Math.max(1, logPage - 1); void loadLogs().catch((e) => setText(el('logStatus'), friendlyError(e, msg('读取失败。')))); });
el('logNext').addEventListener('click', () => { logPage += 1; void loadLogs().catch((e) => setText(el('logStatus'), friendlyError(e, msg('读取失败。')))); });
el('reviewPrev').addEventListener('click', () => { reviewPage = Math.max(1, reviewPage - 1); void loadReviews().catch((e) => setText(el('reviewStatus'), friendlyError(e, msg('读取失败。')))); });
el('reviewNext').addEventListener('click', () => { reviewPage += 1; void loadReviews().catch((e) => setText(el('reviewStatus'), friendlyError(e, msg('读取失败。')))); });
el('refresh').addEventListener('click', () => void refresh());

window.addEventListener('pagehide', () => { stopped = true; });
await readyBridge().catch(() => {});
renderNav('horizons');
await refresh();