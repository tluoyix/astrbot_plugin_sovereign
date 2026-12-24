import { apiGet, apiPost, readyBridge, friendlyError, escapeHtml, formatTs, redactId } from './api.js';
import { renderNav } from './shell.js';
import { msg, setText, getLanguage, confirmAction } from '../shared/series-ui.js';

const el = (id) => document.getElementById(id);
const PAGE_SIZE = 20;
const CLOCK_STATE = { awake: '清醒', busy: '忙碌', idle: '空闲', sleep: '睡眠' };
const OUTREACH_STATE = { pending: '待审', claimed: '已认领', sent: '已发送', cancelled: '已取消', expired: '已过期' };
const SCHED_STATUS = { current: '进行中', upcoming: '待开始', past: '已结束' };
const ACTIVITY_CAT = { all: '全部', projects: '创作', room: '小屋', residents: '居民', movement: '出行', admin: '管理' };

let personaId = '';
let personas = [];
let clockCache = null, schedCache = null;
let eventsOffset = 0, eventsTotal = 0, activityOffset = 0, activityTotal = 0;
let refreshing = false, stopped = false;

// Management console state (config / cards / books / projects / outreach / map / weather / stream).
let configPayload = null;
let cardsCache = [], booksCache = [], projectsCache = [];
let activeBookId = '', activeProjectId = '', detailProjectId = '';
let streamSeq = 0, outreachFilter = '';
let cardExportJson = '', cardExportName = '';

function valuePreview(value, max = 200) {
  if (value === null || value === undefined || value === '') return '—';
  const text = typeof value === 'object' ? JSON.stringify(value) : String(value);
  return text.length > max ? `${text.slice(0, max)}…` : text;
}
function meter(value) {
  const n = Number(value);
  return Number.isFinite(n) ? n.toFixed(1) : '—';
}

function fillPersonaSelect() {
  const select = el('personaSelect');
  if (!select) return;
  const options = personas.map((p) => {
    const id = String(p || '');
    const sel = id === personaId ? ' selected' : '';
    return `<option value="${escapeHtml(id)}"${sel}>${escapeHtml(id)}</option>`;
  });
  select.innerHTML = options.join('') || '<option value="">—</option>';
}

function renderOverview(data) {
  personas = Array.isArray(data.personas) ? data.personas.map(String) : [];
  const effective = String(data.persona_id || '');
  if (!personaId || !personas.includes(personaId)) personaId = effective || personas[0] || '';
  fillPersonaSelect();
  const name = (data.character && data.character.name) || personaId || '—';
  setText(el('healthNote'), msg('当前角色：{0}', name));
  setText(el('mActivity'), String(data.activity_count ?? 0));
}

function paintClockPanel() {
  const box = el('clockState');
  if (!box) return;
  const clock = clockCache || {};
  const sched = schedCache || {};
  const body = sched.body || clock.body || {};
  const cells = [
    [msg('状态'), CLOCK_STATE[clock.state] || clock.state || '—'],
    [msg('活动'), clock.activity_label || clock.activity_code || '—'],
    [msg('心情'), clock.mood || '—'],
    [msg('地点'), clock.location || '—'],
    [msg('着装'), clock.outfit || '—'],
    [msg('安静时段'), clock.quiet_hours || '—'],
    [msg('时区'), clock.timezone || '—'],
    [msg('计划日期'), sched.plan_date || clock.plan_date || '—'],
    [msg('主观状态'), sched.subjective_state || clock.subjective_state || '—'],
    [msg('精力'), meter(body.energy)],
    [msg('饱腹'), meter(body.satiety)],
    [msg('水分'), meter(body.hydration)],
    [msg('更新时间'), formatTs(clock.updated_at) || '—'],
  ];
  const summary = clock.summary ? `<div class="wd-clock-summary">${escapeHtml(valuePreview(clock.summary, 300))}</div>` : '';
  box.innerHTML = cells.map(([label, value]) => `<div><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`).join('') + summary;
}

function renderOutreach(items) {
  const box = el('outreachList');
  const rows = Array.isArray(items) ? items : [];
  const pending = rows.filter((r) => r.status === 'pending').length;
  setText(el('mOutreach'), String(pending));
  if (!rows.length) { box.innerHTML = `<li>${escapeHtml(msg('暂无外联意图。'))}</li>`; return; }
  box.innerHTML = rows.slice(0, 20).map((r) => {
    const expires = Number(r.expires_at) > 0 ? ` · ${msg('过期')} ${formatTs(r.expires_at)}` : '';
    return `<li>
      <span class="wd-title">${escapeHtml(r.topic || msg('主动联络'))}</span>
      <span class="wd-tag">${escapeHtml(OUTREACH_STATE[r.status] || r.status || '')}</span>
      <span class="wd-meta">${escapeHtml(msg('目标 {0} · 创建 {1}{2}', redactId(r.target_umo), formatTs(r.created_at) || '—', expires))}</span>
      <div class="wd-body">${escapeHtml(valuePreview(r.draft_text, 200))}</div>
    </li>`;
  }).join('');
}

function renderSchedule(data) {
  schedCache = data || {};
  paintClockPanel();
  const box = el('scheduleList');
  const items = Array.isArray(data.daily_plan) ? data.daily_plan : [];
  setText(el('mSchedule'), String(data.schedule_count ?? items.length));
  if (!items.length) { box.innerHTML = `<li>${escapeHtml(msg('今日还没有日程，可在下方新增。'))}</li>`; return; }
  box.innerHTML = items.map((it) => `<li>
    <span class="wd-title">${escapeHtml(`${it.start_label || ''}–${it.end_label || ''} · ${it.activity || ''}`)}</span>
    <span class="wd-tag">${escapeHtml(SCHED_STATUS[it.status] || it.status || '')}</span>
    <span class="wd-meta">${escapeHtml(`${it.date || ''} · ${it.fact_kind || 'plan'}`)}</span>
    <button type="button" data-del-schedule="${escapeHtml(it.id)}">${escapeHtml(msg('删除'))}</button>
  </li>`).join('');
}

function renderCards(data) {
  const box = el('cardList');
  const items = Array.isArray(data.items) ? data.items : [];
  cardsCache = items;
  setText(el('mCards'), String(items.length));
  if (!items.length) { box.innerHTML = `<li>${escapeHtml(msg('还没有角色卡。'))}</li>`; return; }
  box.innerHTML = items.map((c) => {
    const tags = Array.isArray(c.tags) && c.tags.length ? c.tags.join('、') : '—';
    return `<li>
      <span class="wd-title">${escapeHtml(c.name || '')}</span>
      <span class="wd-tag">${escapeHtml(c.source || 'plugin')}</span>
      <span class="wd-meta">${escapeHtml(msg('角色 {0} · 标签 {1} · 更新 {2}', c.persona_id || '—', tags, formatTs(c.updated_at) || '—'))}</span>
      <div class="wd-body">${escapeHtml(valuePreview(c.description, 200))}</div>
      <div class="actions">
        <button type="button" data-export-card="${escapeHtml(c.id)}">${escapeHtml(msg('导出 V2 JSON'))}</button>
        <button type="button" data-del-card="${escapeHtml(c.id)}">${escapeHtml(msg('删除'))}</button>
      </div>
    </li>`;
  }).join('');
}

function renderWorldbooks(data) {
  const box = el('bookList');
  const items = Array.isArray(data.items) ? data.items : [];
  booksCache = items;
  setText(el('mBooks'), String(items.length));
  if (!items.length) { box.innerHTML = `<li>${escapeHtml(msg('还没有世界书。'))}</li>`; }
  else {
    box.innerHTML = items.map((b) => {
      const entries = Array.isArray(b.entries) ? b.entries : [];
      const constant = entries.filter((e) => e.constant).length;
      const enabled = entries.filter((e) => e.enabled).length;
      return `<li>
        <span class="wd-title">${escapeHtml(b.name || '')}</span>
        <span class="wd-tag">${escapeHtml(b.enabled ? msg('已启用') : msg('已停用'))}</span>
        <span class="wd-meta">${escapeHtml(msg('条目 {0}（常驻 {1} · 启用 {2}）· 更新 {3}', entries.length, constant, enabled, formatTs(b.updated_at) || '—'))}</span>
        <div class="wd-body">${escapeHtml(valuePreview(b.description, 160))}</div>
        <div class="actions">
          <button type="button" data-manage-book="${escapeHtml(b.id)}">${escapeHtml(msg('管理条目'))}</button>
          <button type="button" data-toggle-book="${escapeHtml(b.id)}">${escapeHtml(b.enabled ? msg('停用全书') : msg('启用全书'))}</button>
          <button type="button" data-del-book="${escapeHtml(b.id)}">${escapeHtml(msg('删除'))}</button>
        </div>
      </li>`;
    }).join('');
  }
  if (!activeBookId || !items.some((b) => String(b.id) === String(activeBookId))) {
    activeBookId = items.length ? String(items[0].id) : '';
  }
  fillBookSelect();
  renderEntries();
}

function renderEvents(data) {
  const box = el('eventList');
  const items = Array.isArray(data.items) ? data.items : [];
  eventsTotal = Number(data.total) || 0;
  const limit = Number(data.limit) || PAGE_SIZE;
  eventsOffset = Number(data.offset) || 0;
  setText(el('mEvents'), String(eventsTotal));
  if (!items.length) { box.innerHTML = `<li>${escapeHtml(msg('还没有生活事件。'))}</li>`; }
  else {
    box.innerHTML = items.map((e) => `<li>
      <span class="wd-title">${escapeHtml(e.title || '')}</span>
      <span class="wd-tag">${escapeHtml(e.kind || '')}</span>
      <span class="wd-meta">${escapeHtml(`${formatTs(e.occurred_at) || '—'} · ${e.fact_kind || ''}`)}</span>
      <div class="wd-body">${escapeHtml(valuePreview(e.detail, 300))}</div>
    </li>`).join('');
  }
  setText(el('eventPageInfo'), msg('第 {0}–{1} 条 · 共 {2} 条', eventsOffset + 1, Math.min(eventsOffset + limit, eventsTotal), eventsTotal));
  el('eventPrev').disabled = eventsOffset <= 0;
  el('eventNext').disabled = eventsOffset + limit >= eventsTotal;
}

function renderActivity(data) {
  const box = el('activityList');
  const items = Array.isArray(data.items) ? data.items : [];
  activityTotal = Number(data.total) || 0;
  const limit = Number(data.limit) || PAGE_SIZE;
  activityOffset = Number(data.offset) || 0;
  if (!items.length) { box.innerHTML = `<li>${escapeHtml(msg('还没有世界动态。'))}</li>`; }
  else {
    box.innerHTML = items.map((a) => `<li>
      <span class="wd-title">${escapeHtml(a.summary || a.kind || '')}</span>
      <span class="wd-tag">${escapeHtml(ACTIVITY_CAT[a.category] || a.category || '')}</span>
      <span class="wd-meta">${escapeHtml(`${a.kind || ''} · ${a.source || ''} · ${formatTs(a.occurred_at) || '—'}`)}</span>
    </li>`).join('');
  }
  setText(el('activityPageInfo'), msg('第 {0}–{1} 条 · 共 {2} 条', activityOffset + 1, Math.min(activityOffset + limit, activityTotal), activityTotal));
  el('activityPrev').disabled = activityOffset <= 0;
  el('activityNext').disabled = activityOffset + limit >= activityTotal;
}

function pidParams(extra = {}) {
  return personaId ? { persona_id: personaId, ...extra } : { ...extra };
}

async function loadClock() {
  const data = await apiGet('world/clock', pidParams());
  if (stopped) return;
  clockCache = data.clock || null;
  paintClockPanel();
  renderOutreach(data.outreach);
}
async function loadSchedule() {
  const data = await apiGet('world/schedule', pidParams());
  if (stopped) return;
  renderSchedule(data);
}
async function loadCards() {
  const data = await apiGet('world/cards');
  if (stopped) return;
  renderCards(data);
}
async function loadWorldbooks() {
  const data = await apiGet('world/worldbooks');
  if (stopped) return;
  renderWorldbooks(data);
}
async function loadEvents() {
  const data = await apiGet('world/events', pidParams({ limit: PAGE_SIZE, offset: eventsOffset }));
  if (stopped) return;
  renderEvents(data);
}
async function loadActivity() {
  const data = await apiGet('world/activity', pidParams({ limit: PAGE_SIZE, offset: activityOffset }));
  if (stopped) return;
  renderActivity(data);
}

async function refresh() {
  if (refreshing || stopped) return;
  refreshing = true;
  el('refresh').disabled = true;
  try {
    const data = await apiGet('world/overview', pidParams());
    if (stopped) return;
    renderOverview(data);
    const results = await Promise.allSettled([loadClock(), loadSchedule(), loadCards(), loadWorldbooks(), loadEvents(), loadActivity()]);
    await refreshManage();
    const failed = results.find((r) => r.status === 'rejected');
    if (failed) throw failed.reason;
    setText(el('status'), msg('已连接 · {0} 更新', new Date().toLocaleTimeString(getLanguage())));
    el('status').dataset.error = 'false';
  } catch (error) {
    setText(el('status'), friendlyError(error, msg('读取失败，请重试。')));
    el('status').dataset.error = 'true';
  } finally { refreshing = false; el('refresh').disabled = false; }
}

async function clockOp(body, noteEl, okText) {
  setText(noteEl, msg('正在提交…'));
  try {
    await apiPost('world/clock', pidParams(body), { timeoutMs: 30000 });
    setText(noteEl, msg(okText));
    await refresh();
  } catch (error) { setText(noteEl, friendlyError(error, msg('操作失败，请重试。'))); }
}

async function scheduleOp(body, noteEl, okText) {
  setText(noteEl, msg('正在提交…'));
  try {
    await apiPost('world/schedule', pidParams(body), { timeoutMs: 30000 });
    setText(noteEl, msg(okText));
    await refresh();
    return true;
  } catch (error) {
    setText(noteEl, friendlyError(error, msg('操作失败，请重试。')));
    return false;
  }
}

el('btnTick').addEventListener('click', () => {
  void clockOp({ action: 'tick' }, el('clockStatus'), '已步进时钟。');
});

el('scheduleForm').addEventListener('submit', (event) => {
  event.preventDefault();
  const activity = el('schedActivity').value.trim();
  if (!activity) { setText(el('scheduleStatus'), msg('请填写日程活动内容。')); return; }
  const start_label = el('schedStart').value || '09:00';
  const end_label = el('schedEnd').value || '10:00';
  void scheduleOp({ action: 'upsert', item: { activity, start_label, end_label } }, el('scheduleStatus'), '已新增日程。')
    .then((ok) => { if (ok && el('schedActivity').value.trim() === activity) el('schedActivity').value = ''; });
});

el('scheduleList').addEventListener('click', (event) => {
  const btn = event.target.closest('button[data-del-schedule]');
  if (!btn) return;
  void scheduleOp({ action: 'delete', item: { id: btn.dataset.delSchedule } }, el('scheduleStatus'), '已删除日程。');
});

el('personaSelect').addEventListener('change', () => {
  personaId = el('personaSelect').value;
  eventsOffset = 0; activityOffset = 0;
  activeProjectId = ''; detailProjectId = ''; streamSeq = 0;
  el('projectDetail').hidden = true;
  void refresh();
});
el('eventPrev').addEventListener('click', () => { eventsOffset = Math.max(0, eventsOffset - PAGE_SIZE); void loadEvents().catch((e) => setText(el('eventStatus'), friendlyError(e, msg('读取失败。')))); });
el('eventNext').addEventListener('click', () => { eventsOffset += PAGE_SIZE; void loadEvents().catch((e) => setText(el('eventStatus'), friendlyError(e, msg('读取失败。')))); });
el('activityPrev').addEventListener('click', () => { activityOffset = Math.max(0, activityOffset - PAGE_SIZE); void loadActivity().catch((e) => setText(el('activityStatus'), friendlyError(e, msg('读取失败。')))); });
el('activityNext').addEventListener('click', () => { activityOffset += PAGE_SIZE; void loadActivity().catch((e) => setText(el('activityStatus'), friendlyError(e, msg('读取失败。')))); });
el('refresh').addEventListener('click', () => void refresh());

// ---------------------------------------------------------------------------
// Management console: config / cards / worldbooks / projects / works /
// outreach / map / weather / stream / commands. Every block owns its status
// note, so one failing endpoint never blanks the rest of the page.
// ---------------------------------------------------------------------------

const PROJECT_STATUS = { active: '进行中', paused: '已暂停', completed: '已定稿' };
const PROJECT_STAGE = { outline: '大纲', draft: '初稿', revision: '修订', ready: '待定稿', completed: '已完成', commitment: '约定' };
const WEATHER_MODE = { simulated: '模拟气候', open_meteo: 'Open-Meteo 实况' };
const CLIMATE_LABEL = { temperate: '温带', warm: '温暖', cold: '寒冷', dry: '干燥' };
const PLACE_KIND = { home: '居所', town: '城镇', landmark: '地标', wild: '野外' };

function note(id, text) { setText(el(id), text); }
function splitList(text) { return String(text || '').split(/[\n,，、|]/).map((s) => s.trim()).filter(Boolean); }
function gridCells(cells) {
  return cells.map(([label, value]) => `<div><span>${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></div>`).join('');
}
function emptyRow(text) { return `<li>${escapeHtml(msg(text))}</li>`; }
async function confirmDanger(message) {
  try { return await confirmAction(message, { danger: true }); }
  catch { return window.confirm(String(message)); }
}
async function postOp(endpoint, body, noteId, okText, after) {
  note(noteId, msg('正在提交…'));
  try {
    await apiPost(endpoint, body, { timeoutMs: 30000 });
    note(noteId, msg(okText));
  } catch (error) { note(noteId, friendlyError(error, msg('操作失败，请重试。'))); return false; }
  if (!after) return true;
  try { await after(); } catch (error) { note(noteId, friendlyError(error, msg('已提交，但刷新失败。'))); }
  return true;
}

// ---- config (GET/POST world/config) ---------------------------------------

function configFieldHtml(item, values, modified) {
  const key = String(item.key || '');
  const type = String(item.type || 'string');
  const value = values[key];
  const label = `${item.label || key}${modified.has(key) ? ' ·' : ''}`;
  const common = `id="cfg_${escapeHtml(key)}" data-cfg-key="${escapeHtml(key)}" data-cfg-type="${escapeHtml(type)}"${item.secret ? ' data-cfg-secret="true"' : ''}`;
  let control;
  if (type === 'bool') {
    control = `<input type="checkbox" ${common}${value ? ' checked' : ''}>`;
  } else if (type === 'int' || type === 'float' || type === 'number') {
    const bounds = ['min', 'max', 'step'].filter((k) => item[k] !== undefined && item[k] !== null)
      .map((k) => ` ${k}="${escapeHtml(item[k])}"`).join('');
    control = `<input type="number" ${common} value="${escapeHtml(value ?? '')}"${bounds}>`;
  } else if (type === 'list') {
    const text = Array.isArray(value) ? value.join('\n') : String(value ?? '');
    control = `<textarea ${common} rows="3">${escapeHtml(text)}</textarea>`;
  } else if (Array.isArray(item.options) && item.options.length) {
    const options = item.options.map((opt) => `<option value="${escapeHtml(opt)}"${String(opt) === String(value ?? '') ? ' selected' : ''}>${escapeHtml(opt)}</option>`).join('');
    control = `<select ${common}>${options}</select>`;
  } else if (item.secret) {
    const hint = values[`${key}_set`] ? '已设置，留空保持不变' : '未设置';
    control = `<input type="password" ${common} value="" placeholder="${escapeHtml(hint)}" autocomplete="new-password">`;
  } else {
    control = `<input type="text" ${common} value="${escapeHtml(value ?? '')}">`;
  }
  return `<label class="wd-field" for="cfg_${escapeHtml(key)}"><span>${escapeHtml(label)}</span>${control}<small>${escapeHtml(item.hint || '')}</small></label>`;
}

function renderConfig(data) {
  configPayload = data || {};
  const values = configPayload.config || {};
  const modified = new Set(Array.isArray(configPayload.modified_keys) ? configPayload.modified_keys : []);
  const groups = Array.isArray(configPayload.groups) ? configPayload.groups : [];
  const box = el('configGroups');
  if (!groups.length) { box.innerHTML = `<p class="wd-meta">${escapeHtml(msg('配置结构为空。'))}</p>`; }
  else {
    box.innerHTML = groups.map((g, idx) => {
      const items = Array.isArray(g.items) ? g.items : [];
      return `<details class="wd-config-group"${idx === 0 ? ' open' : ''}>
        <summary>${escapeHtml(g.title || g.id || '')}<span class="wd-meta">${escapeHtml(g.description || '')}</span></summary>
        <div class="wd-config-fields">${items.map((it) => configFieldHtml(it, values, modified)).join('')}</div>
        <div class="actions"><button type="button" data-reset-group="${escapeHtml(g.id || '')}">${escapeHtml(msg('重置本组'))}</button></div>
      </details>`;
    }).join('');
  }
  setText(el('configMeta'), msg('schema {0} · 共 {1} 项 · 已改 {2} 项', configPayload.version || '—', configPayload.total_keys ?? 0, modified.size));
}

function collectConfigPatch() {
  const values = (configPayload && configPayload.config) || {};
  const patch = {};
  el('configGroups').querySelectorAll('[data-cfg-key]').forEach((node) => {
    const key = node.dataset.cfgKey;
    const type = node.dataset.cfgType;
    const current = values[key];
    let next;
    let same;
    if (type === 'bool') { next = node.checked; same = Boolean(current) === next; }
    else if (type === 'int' || type === 'float' || type === 'number') {
      if (node.value === '') return;
      next = Number(node.value);
      if (!Number.isFinite(next)) return;
      same = Number(current) === next;
    } else if (type === 'list') {
      next = splitList(node.value);
      same = JSON.stringify(next) === JSON.stringify(Array.isArray(current) ? current : []);
    } else {
      next = node.value;
      same = String(current ?? '') === String(next);
    }
    if (same) return;
    if (node.dataset.cfgSecret === 'true' && !String(next).trim()) return;
    patch[key] = next;
  });
  return patch;
}

async function loadConfig() {
  const data = await apiGet('world/config', {}, { timeoutMs: 20000 });
  if (stopped) return;
  renderConfig(data);
}

el('configSave').addEventListener('click', () => {
  const patch = collectConfigPatch();
  if (!Object.keys(patch).length) { note('configStatus', msg('没有需要保存的改动。')); return; }
  void postOp('world/config', { config: patch }, 'configStatus', '已保存世界配置。', loadConfig);
});
el('configReload').addEventListener('click', () => {
  void loadConfig().catch((error) => note('configStatus', friendlyError(error, msg('读取失败，请重试。'))));
});
el('configReset').addEventListener('click', () => {
  void (async () => {
    if (!await confirmDanger(msg('重置全部世界配置为默认值？已保存的覆盖项会被清空，此操作不可撤销。'))) return;
    await postOp('world/config', { reset: true }, 'configStatus', '已重置全部配置。', loadConfig);
  })();
});
el('configGroups').addEventListener('click', (event) => {
  const btn = event.target.closest('button[data-reset-group]');
  if (!btn) return;
  const groupId = btn.dataset.resetGroup;
  void (async () => {
    if (!await confirmDanger(msg('重置配置分组「{0}」为默认值？', groupId))) return;
    await postOp('world/config', { reset: true, group_id: groupId }, 'configStatus', '已重置该分组。', loadConfig);
  })();
});

// ---- cards (POST world/cards, GET world/cards/export) ---------------------

async function exportCard(cardId) {
  note('cardStatus', msg('正在导出…'));
  try {
    const data = await apiGet('world/cards/export', { card_id: cardId }, { timeoutMs: 20000 });
    const card = cardsCache.find((c) => String(c.id) === String(cardId));
    cardExportJson = JSON.stringify(data, null, 2);
    cardExportName = `${((card && card.name) || cardId || 'character-card').replace(/[\\/:*?"<>|]/g, '_')}.json`;
    const box = el('cardExportBox');
    box.innerHTML = escapeHtml(cardExportJson);
    box.hidden = false;
    el('btnCardExportDownload').disabled = false;
    note('cardStatus', msg('已导出角色卡「{0}」的 SillyTavern V2 JSON。', (card && card.name) || cardId));
  } catch (error) { note('cardStatus', friendlyError(error, msg('导出失败，请重试。'))); }
}

el('btnCardExportDownload').addEventListener('click', () => {
  if (!cardExportJson) return;
  const url = URL.createObjectURL(new Blob([cardExportJson], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = cardExportName || 'character-card.json';
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
});
el('btnCardExportClose').addEventListener('click', () => {
  el('cardExportBox').hidden = true;
  el('btnCardExportDownload').disabled = true;
  cardExportJson = '';
});
el('cardList').addEventListener('click', (event) => {
  const exportBtn = event.target.closest('button[data-export-card]');
  if (exportBtn) { void exportCard(exportBtn.dataset.exportCard); return; }
  const delBtn = event.target.closest('button[data-del-card]');
  if (!delBtn) return;
  const cardId = delBtn.dataset.delCard;
  const card = cardsCache.find((c) => String(c.id) === String(cardId));
  void (async () => {
    if (!await confirmDanger(msg('删除角色卡「{0}」？此操作不可撤销。', (card && card.name) || cardId))) return;
    await postOp('world/cards', { action: 'delete', card_id: cardId }, 'cardStatus', '已删除角色卡。', loadCards);
  })();
});
el('cardForm').addEventListener('submit', (event) => {
  event.preventDefault();
  const name = el('cardName').value.trim();
  if (!name) { note('cardStatus', msg('请填写角色卡名称。')); return; }
  const card = {
    name,
    persona_id: el('cardPersona').value.trim() || personaId,
    description: el('cardDescription').value.trim(),
    personality: el('cardPersonality').value.trim(),
    scenario: el('cardScenario').value.trim(),
    first_mes: el('cardFirstMes').value.trim(),
    tags: splitList(el('cardTags').value),
    source: 'plugin',
  };
  void postOp('world/cards', { card }, 'cardStatus', '已创建角色卡。', loadCards)
    .then((ok) => { if (ok) el('cardForm').reset(); });
});
el('cardImportForm').addEventListener('submit', (event) => {
  event.preventDefault();
  const raw = el('cardImportJson').value.trim();
  if (!raw) { note('cardStatus', msg('请粘贴角色卡 JSON。')); return; }
  let payload;
  try { payload = JSON.parse(raw); } catch { note('cardStatus', msg('JSON 解析失败，请检查格式。')); return; }
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) { note('cardStatus', msg('角色卡 JSON 必须是对象。')); return; }
  void postOp('world/cards', { card: payload }, 'cardStatus', '已导入角色卡。', loadWorldbooksAfterCard)
    .then((ok) => { if (ok) el('cardImportJson').value = ''; });
});
async function loadWorldbooksAfterCard() { await loadCards(); await loadWorldbooks(); }

// ---- worldbooks (POST world/worldbooks, /entry, /batch_toggle) ------------

function activeBook() { return booksCache.find((b) => String(b.id) === String(activeBookId)) || null; }

function fillBookSelect() {
  const select = el('bookSelect');
  if (!select) return;
  select.innerHTML = booksCache.map((b) => `<option value="${escapeHtml(b.id)}"${String(b.id) === String(activeBookId) ? ' selected' : ''}>${escapeHtml(b.name || b.id)}</option>`).join('')
    || `<option value="">${escapeHtml(msg('（暂无世界书）'))}</option>`;
  const book = activeBook();
  el('bookName').value = book ? (book.name || '') : '';
  el('bookDescription').value = book ? (book.description || '') : '';
  el('bookEnabled').checked = book ? book.enabled !== false : true;
  el('bookAutoScenario').checked = book ? book.auto_scenario !== false : true;
}

function renderEntries() {
  const box = el('entryList');
  const book = activeBook();
  if (!book) { box.innerHTML = emptyRow('先在上方选择世界书，或点「新建空白书」。'); return; }
  const entries = Array.isArray(book.entries) ? book.entries : [];
  if (!entries.length) { box.innerHTML = emptyRow('这本世界书还没有条目。'); return; }
  box.innerHTML = entries.map((e) => {
    const keys = Array.isArray(e.keys) ? e.keys : [];
    return `<li>
      <label class="wd-check"><input type="checkbox" data-entry-pick="${escapeHtml(e.uid)}"><span>${escapeHtml(msg('批量选择'))}</span></label>
      <span class="wd-title">${escapeHtml(e.name || keys.join('、') || e.uid)}</span>
      <span class="wd-tag">${escapeHtml(e.enabled ? msg('启用') : msg('停用'))}</span>
      ${e.constant ? `<span class="wd-tag">${escapeHtml(msg('常驻'))}</span>` : ''}
      <span class="wd-meta">${escapeHtml(msg('uid {0} · 关键词 {1} · 优先级 {2}', e.uid, keys.join('、') || '—', e.priority ?? 100))}</span>
      <div class="wd-body">${escapeHtml(valuePreview(e.content, 200))}</div>
      <div class="actions">
        <button type="button" data-edit-entry="${escapeHtml(e.uid)}">${escapeHtml(msg('编辑'))}</button>
        <button type="button" data-toggle-entry="${escapeHtml(e.uid)}">${escapeHtml(e.enabled ? msg('停用') : msg('启用'))}</button>
        <button type="button" data-del-entry="${escapeHtml(e.uid)}">${escapeHtml(msg('删除'))}</button>
      </div>
    </li>`;
  }).join('');
}

function fillEntryForm(entry) {
  el('entryUid').value = entry ? String(entry.uid || '') : '';
  el('entryName').value = entry ? (entry.name || '') : '';
  el('entryKeys').value = entry && Array.isArray(entry.keys) ? entry.keys.join(', ') : '';
  el('entrySecondaryKeys').value = entry && Array.isArray(entry.secondary_keys) ? entry.secondary_keys.join(', ') : '';
  el('entryContent').value = entry ? (entry.content || '') : '';
  el('entryBehavior').value = entry ? (entry.behavior || '') : '';
  el('entryScenarios').value = entry && Array.isArray(entry.scenarios) ? entry.scenarios.join(', ') : '';
  el('entryPriority').value = String(entry ? (entry.priority ?? 100) : 100);
  el('entryConstant').checked = entry ? Boolean(entry.constant) : false;
  el('entryEnabled').checked = entry ? entry.enabled !== false : true;
}

function pickedEntryUids() {
  return [...el('entryList').querySelectorAll('input[data-entry-pick]:checked')].map((node) => node.dataset.entryPick);
}

el('bookSelect').addEventListener('change', () => {
  activeBookId = el('bookSelect').value;
  fillBookSelect();
  fillEntryForm(null);
  renderEntries();
});
el('btnNewBook').addEventListener('click', () => {
  activeBookId = '';
  fillBookSelect();
  fillEntryForm(null);
  renderEntries();
  note('bookStatus', msg('已切到新建模式，填写名称后保存即创建新世界书。'));
});
el('bookForm').addEventListener('submit', (event) => {
  event.preventDefault();
  const name = el('bookName').value.trim();
  if (!name) { note('bookStatus', msg('请填写世界书名称。')); return; }
  const book = activeBook();
  // Spread the cached book so saving attributes never drops its entries.
  const payload = { ...(book || {}), name, description: el('bookDescription').value.trim(), enabled: el('bookEnabled').checked, auto_scenario: el('bookAutoScenario').checked };
  if (!book) delete payload.id;
  void postOp('world/worldbooks', { action: 'save', book: payload }, 'bookStatus', '已保存世界书。', loadWorldbooks);
});
el('btnDeleteBook').addEventListener('click', () => {
  const book = activeBook();
  if (!book) { note('bookStatus', msg('请先选择要删除的世界书。')); return; }
  void (async () => {
    if (!await confirmDanger(msg('删除世界书「{0}」及其全部条目？此操作不可撤销。', book.name || book.id))) return;
    await postOp('world/worldbooks', { action: 'delete', book_id: book.id }, 'bookStatus', '已删除世界书。', loadWorldbooks);
  })();
});
el('bookList').addEventListener('click', (event) => {
  const manage = event.target.closest('button[data-manage-book]');
  if (manage) {
    activeBookId = manage.dataset.manageBook;
    fillBookSelect();
    fillEntryForm(null);
    renderEntries();
    el('entryForm').scrollIntoView({ block: 'nearest' });
    return;
  }
  const toggle = event.target.closest('button[data-toggle-book]');
  if (toggle) {
    const book = booksCache.find((b) => String(b.id) === String(toggle.dataset.toggleBook));
    if (!book) return;
    void postOp('world/worldbooks', { action: 'save', book: { ...book, enabled: !book.enabled } }, 'bookStatus', '已切换世界书启停。', loadWorldbooks);
    return;
  }
  const del = event.target.closest('button[data-del-book]');
  if (!del) return;
  const book = booksCache.find((b) => String(b.id) === String(del.dataset.delBook));
  void (async () => {
    if (!await confirmDanger(msg('删除世界书「{0}」及其全部条目？此操作不可撤销。', (book && book.name) || del.dataset.delBook))) return;
    await postOp('world/worldbooks', { action: 'delete', book_id: del.dataset.delBook }, 'bookStatus', '已删除世界书。', loadWorldbooks);
  })();
});
el('entryList').addEventListener('click', (event) => {
  const book = activeBook();
  if (!book) return;
  const entries = Array.isArray(book.entries) ? book.entries : [];
  const edit = event.target.closest('button[data-edit-entry]');
  if (edit) {
    fillEntryForm(entries.find((e) => String(e.uid) === String(edit.dataset.editEntry)) || null);
    note('entryStatus', msg('已载入条目，修改后点「保存条目」。'));
    return;
  }
  const toggle = event.target.closest('button[data-toggle-entry]');
  if (toggle) {
    const entry = entries.find((e) => String(e.uid) === String(toggle.dataset.toggleEntry));
    if (!entry) return;
    void postOp('world/worldbooks/entry', { book_id: book.id, action: 'toggle', entry: { uid: entry.uid, enabled: !entry.enabled } }, 'entryStatus', '已切换条目启停。', loadWorldbooks);
    return;
  }
  const del = event.target.closest('button[data-del-entry]');
  if (!del) return;
  const uid = del.dataset.delEntry;
  void (async () => {
    if (!await confirmDanger(msg('删除条目 {0}？此操作不可撤销。', uid))) return;
    await postOp('world/worldbooks/entry', { book_id: book.id, action: 'delete', entry: { uid } }, 'entryStatus', '已删除条目。', loadWorldbooks);
  })();
});
el('btnEntryNew').addEventListener('click', () => {
  fillEntryForm(null);
  el('entryName').focus();
  note('entryStatus', msg('已清空条目表单，填写后保存为新增。'));
});
el('btnEntryPickAll').addEventListener('click', () => {
  const nodes = [...el('entryList').querySelectorAll('input[data-entry-pick]')];
  const all = nodes.length > 0 && nodes.every((node) => node.checked);
  nodes.forEach((node) => { node.checked = !all; });
  note('entryStatus', all ? msg('已清空批量选择。') : msg('已全选条目。'));
});
async function batchToggleEntries(enabled) {
  if (!activeBookId) { note('entryStatus', msg('请先选择世界书。')); return; }
  const uids = pickedEntryUids();
  if (!uids.length) { note('entryStatus', msg('请先勾选要批量操作的条目。')); return; }
  await postOp('world/worldbooks/batch_toggle', { book_id: activeBookId, uids, enabled }, 'entryStatus',
    enabled ? '已批量启用条目。' : '已批量停用条目。', loadWorldbooks);
}
el('btnBatchEnable').addEventListener('click', () => { void batchToggleEntries(true); });
el('btnBatchDisable').addEventListener('click', () => { void batchToggleEntries(false); });
el('entryForm').addEventListener('submit', (event) => {
  event.preventDefault();
  if (!activeBookId) { note('entryStatus', msg('请先选择世界书。')); return; }
  const content = el('entryContent').value.trim();
  const keys = splitList(el('entryKeys').value);
  if (!content && !keys.length && !el('entryConstant').checked) { note('entryStatus', msg('请填写条目内容或关键词。')); return; }
  const entry = {
    name: el('entryName').value.trim(),
    keys,
    secondary_keys: splitList(el('entrySecondaryKeys').value),
    content,
    behavior: el('entryBehavior').value.trim(),
    scenarios: splitList(el('entryScenarios').value),
    priority: Number(el('entryPriority').value) || 100,
    constant: el('entryConstant').checked,
    enabled: el('entryEnabled').checked,
  };
  const uid = el('entryUid').value.trim();
  if (uid) entry.uid = uid;
  void postOp('world/worldbooks/entry', { book_id: activeBookId, action: 'upsert', entry }, 'entryStatus', '已保存条目。', loadWorldbooks)
    .then((ok) => { if (ok) fillEntryForm(null); });
});
el('previewForm').addEventListener('submit', (event) => {
  event.preventDefault();
  const text = el('previewText').value.trim();
  if (!text) { note('previewStatus', msg('请填写待匹配文本。')); return; }
  void (async () => {
    note('previewStatus', msg('正在匹配…'));
    try {
      const data = await apiPost('world/worldbooks', { action: 'preview', text, scenario: el('previewScenario').value.trim() }, { timeoutMs: 30000 });
      const box = el('previewBox');
      box.innerHTML = escapeHtml(data.preview || msg('（没有命中条目）'));
      box.hidden = false;
      setText(el('previewMeta'), msg('命中 {0} 条（常驻 {1} · 关键词 {2}）· 用字 {3}/{4}（{5}%）· 注入 {6} · 场景 {7}',
        (data.matched_uids || []).length, data.constant_count ?? 0, data.keyword_count ?? 0,
        data.used_chars ?? 0, data.max_chars ?? 0, data.budget_pct ?? 0, data.inject_mode || 'extra', data.auto_scenario || '—'));
      note('previewStatus', msg('匹配预览已生成。'));
    } catch (error) { note('previewStatus', friendlyError(error, msg('预览失败，请重试。'))); }
  })();
});

// ---- projects (GET/POST world/projects, GET world/projects/detail) --------

function fillProjectSelect() {
  const select = el('projectSelect');
  if (!select) return;
  if (!projectsCache.some((p) => String(p.project_id || p.id) === String(activeProjectId))) {
    activeProjectId = projectsCache.length ? String(projectsCache[0].project_id || projectsCache[0].id) : '';
  }
  select.innerHTML = projectsCache.map((p) => {
    const id = String(p.project_id || p.id || '');
    return `<option value="${escapeHtml(id)}"${id === String(activeProjectId) ? ' selected' : ''}>${escapeHtml(p.title || id)}</option>`;
  }).join('') || `<option value="">${escapeHtml(msg('（暂无项目）'))}</option>`;
}

function renderProjects(data) {
  const items = Array.isArray(data.items) ? data.items : [];
  projectsCache = items;
  const box = el('projectList');
  if (!items.length) { box.innerHTML = emptyRow('还没有创作项目，可在下方新建。'); }
  else {
    box.innerHTML = items.map((p) => {
      const parts = Array.isArray(p.parts) ? p.parts : [];
      const id = String(p.project_id || p.id || '');
      return `<li>
        <span class="wd-title">${escapeHtml(p.title || msg('未命名项目'))}</span>
        <span class="wd-tag">${escapeHtml(PROJECT_STATUS[p.status] || p.status || '')}</span>
        <span class="wd-tag">${escapeHtml(PROJECT_STAGE[p.stage] || p.stage || '')}</span>
        <span class="wd-meta">${escapeHtml(msg('段落 {0}/{1} · 修订轮次 {2} · 更新 {3}', parts.length, p.target_parts ?? 3, p.revision ?? 1, formatTs(p.updated_at) || '—'))}</span>
        <div class="wd-body">${escapeHtml(valuePreview(p.outline, 200))}</div>
        <div class="actions">
          <button type="button" data-detail-project="${escapeHtml(id)}">${escapeHtml(msg('章节详情'))}</button>
          <button type="button" data-write-project="${escapeHtml(id)}">${escapeHtml(msg('续写'))}</button>
          <button type="button" data-revise-project="${escapeHtml(id)}">${escapeHtml(msg('修订'))}</button>
          <button type="button" data-pause-project="${escapeHtml(id)}">${escapeHtml(p.status === 'paused' ? msg('恢复') : msg('暂停'))}</button>
          <button type="button" data-finish-project="${escapeHtml(id)}">${escapeHtml(msg('定稿'))}</button>
          <button type="button" data-del-project="${escapeHtml(id)}">${escapeHtml(msg('删除'))}</button>
        </div>
      </li>`;
    }).join('');
  }
  fillProjectSelect();
}

function renderProjectDetail(p) {
  const box = el('projectDetail');
  const parts = Array.isArray(p.parts) ? p.parts : [];
  const chapters = Array.isArray(p.chapters) ? p.chapters : [];
  const rows = parts.length ? parts : chapters;
  box.hidden = false;
  box.innerHTML = `<h3 class="wd-subtitle">${escapeHtml(p.title || '')}</h3>
    <p class="wd-meta">${escapeHtml(msg('状态 {0} · 阶段 {1} · 目标 {2} 段 · 修订轮次 {3}', PROJECT_STATUS[p.status] || p.status || '—', PROJECT_STAGE[p.stage] || p.stage || '—', p.target_parts ?? 3, p.revision ?? 1))}</p>
    <div class="wd-body">${escapeHtml(valuePreview(p.outline, 600))}</div>
    <ul class="records">${rows.map((c, idx) => `<li>
      <span class="wd-title">${escapeHtml(c.title || `第${c.number || c.index || idx + 1}段`)}</span>
      <span class="wd-tag">${escapeHtml(c.revised ? msg('已修订') : msg('初稿'))}</span>
      <div class="wd-body">${escapeHtml(valuePreview(c.text, 1000))}</div>
    </li>`).join('') || emptyRow('还没有章节正文。')}</ul>`;
}

async function loadProjects() {
  const data = await apiGet('world/projects', pidParams());
  if (stopped) return;
  renderProjects(data);
}
async function loadProjectDetail(projectId, quiet = false) {
  if (!quiet) note('projectStatus', msg('正在读取章节…'));
  try {
    const data = await apiGet('world/projects/detail', { project_id: projectId }, { timeoutMs: 20000 });
    if (stopped) return;
    detailProjectId = projectId;
    renderProjectDetail(data || {});
    if (!quiet) note('projectStatus', msg('已载入项目章节详情。'));
  } catch (error) { note('projectStatus', friendlyError(error, msg('读取详情失败，请重试。'))); }
}
async function reloadProjectViews() {
  await loadProjects();
  await loadWorks();
  if (detailProjectId) await loadProjectDetail(detailProjectId, true);
}

el('projectForm').addEventListener('submit', (event) => {
  event.preventDefault();
  const title = el('projTitle').value.trim();
  if (!title) { note('projectStatus', msg('请填写项目标题。')); return; }
  const body = pidParams({ action: 'start', title, outline: el('projOutline').value.trim(), target_parts: Number(el('projParts').value) || 3 });
  void postOp('world/projects', body, 'projectStatus', '已新建创作项目。', reloadProjectViews)
    .then((ok) => { if (ok) el('projectForm').reset(); });
});
el('projectSelect').addEventListener('change', () => { activeProjectId = el('projectSelect').value; });
el('projectEditForm').addEventListener('submit', (event) => {
  event.preventDefault();
  const projectId = el('projectSelect').value;
  if (!projectId) { note('projectStatus', msg('请先选择项目。')); return; }
  const action = el('projAction').value;
  const text = el('projText').value.trim();
  if ((action === 'write' || action === 'revise') && !text) { note('projectStatus', msg('请填写正文内容。')); return; }
  const body = pidParams({ action, project_id: projectId, title: el('projPartTitle').value.trim(), text, section: Number(el('projSection').value) || 1 });
  void postOp('world/projects', body, 'projectStatus', '已提交创作操作。', reloadProjectViews)
    .then((ok) => { if (ok) el('projText').value = ''; });
});
el('projectList').addEventListener('click', (event) => {
  const btn = event.target.closest('button');
  if (!btn) return;
  const ds = btn.dataset;
  const findTitle = (id) => {
    const proj = projectsCache.find((p) => String(p.project_id || p.id) === String(id));
    return (proj && proj.title) || id;
  };
  if (ds.detailProject) { void loadProjectDetail(ds.detailProject); return; }
  if (ds.writeProject || ds.reviseProject) {
    activeProjectId = ds.writeProject || ds.reviseProject;
    el('projectSelect').value = activeProjectId;
    el('projAction').value = ds.writeProject ? 'write' : 'revise';
    el('projText').focus();
    note('projectStatus', msg('已选中项目，填写正文后提交。'));
    return;
  }
  if (ds.pauseProject) {
    const proj = projectsCache.find((p) => String(p.project_id || p.id) === String(ds.pauseProject));
    const action = proj && proj.status === 'paused' ? 'resume' : 'pause';
    void postOp('world/projects', { action, project_id: ds.pauseProject }, 'projectStatus', '已更新项目状态。', reloadProjectViews);
    return;
  }
  if (ds.finishProject) {
    void (async () => {
      if (!await confirmDanger(msg('定稿项目「{0}」？定稿后项目进入已完成状态。', findTitle(ds.finishProject)))) return;
      await postOp('world/projects', { action: 'finish', project_id: ds.finishProject }, 'projectStatus', '已定稿项目。', reloadProjectViews);
    })();
    return;
  }
  if (ds.delProject) {
    void (async () => {
      if (!await confirmDanger(msg('删除创作项目「{0}」及其全部段落？此操作不可撤销。', findTitle(ds.delProject)))) return;
      await postOp('world/projects', { action: 'delete', project_id: ds.delProject }, 'projectStatus', '已删除项目。', reloadProjectViews);
    })();
  }
});

// ---- works (GET world/works) ----------------------------------------------

function renderWorks(data) {
  const stories = Array.isArray(data.projects) ? data.projects : [];
  const commitments = Array.isArray(data.commitments) ? data.commitments : [];
  const notes = Array.isArray(data.carrier_notes) ? data.carrier_notes : [];
  el('worksList').innerHTML = stories.map((w) => `<li>
    <span class="wd-title">${escapeHtml(w.title || '')}</span>
    <span class="wd-tag">${escapeHtml(PROJECT_STAGE[w.stage] || w.stage || '')}</span>
    <span class="wd-meta">${escapeHtml(msg('载体 {0} · {1} 章 · {2} 字 · 更新 {3}', w.carrier_name || '—', w.chapter_count ?? 0, w.total_chars ?? 0, formatTs(w.updated_at) || '—'))}</span>
    <div class="wd-body">${escapeHtml(valuePreview(w.excerpt, 280))}</div>
  </li>`).join('') || emptyRow('还没有生活写作作品。');
  el('commitmentList').innerHTML = commitments.map((c) => `<li>
    <span class="wd-title">${escapeHtml(c.title || msg('聊天约定'))}</span>
    <span class="wd-tag">${escapeHtml(PROJECT_STATUS[c.status] || c.status || '')}</span>
    <span class="wd-meta">${escapeHtml(msg('载体 {0} · 更新 {1}', c.carrier_name || '—', formatTs(c.updated_at) || '—'))}</span>
    <div class="wd-body">${escapeHtml(valuePreview(c.outline, 200))}</div>
  </li>`).join('') || emptyRow('还没有聊天约定。');
  el('carrierNoteList').innerHTML = notes.slice(0, 20).map((n) => `<li>
    <span class="wd-title">${escapeHtml(n.title || '')}</span>
    <span class="wd-meta">${escapeHtml(msg('载体 {0} · {1}', n.carrier || '—', formatTs(n.created_at) || '—'))}</span>
    <div class="wd-body">${escapeHtml(valuePreview(n.text, 200))}</div>
  </li>`).join('') || emptyRow('还没有载体手稿。');
}

async function loadWorks() {
  const data = await apiGet('world/works', pidParams());
  if (stopped) return;
  renderWorks(data || {});
}

// ---- outreach (GET/POST world/outreach) -----------------------------------

function renderOutreachQueue(data) {
  const rows = Array.isArray(data.items) ? data.items : [];
  const box = el('outreachQueueList');
  if (!rows.length) { box.innerHTML = emptyRow('外联队列为空。'); return; }
  box.innerHTML = rows.map((r) => {
    const id = String(r.intent_id || '');
    const closed = ['sent', 'cancelled', 'expired'].includes(String(r.status));
    return `<li>
      <span class="wd-title">${escapeHtml(r.topic || msg('主动联络'))}</span>
      <span class="wd-tag">${escapeHtml(OUTREACH_STATE[r.status] || r.status || '')}</span>
      <span class="wd-meta">${escapeHtml(msg('目标 {0} · 创建 {1} · 过期 {2}', redactId(r.target_umo), formatTs(r.created_at) || '—', Number(r.expires_at) > 0 ? formatTs(r.expires_at) : '—'))}</span>
      <div class="wd-body">${escapeHtml(valuePreview(r.draft_text, 300))}</div>
      <div class="actions">
        <button type="button" data-approve-outreach="${escapeHtml(id)}"${r.status === 'pending' ? '' : ' disabled'}>${escapeHtml(msg('审批认领'))}</button>
        <button type="button" data-send-outreach="${escapeHtml(id)}"${closed ? ' disabled' : ''}>${escapeHtml(msg('标记已发送'))}</button>
        <button type="button" data-cancel-outreach="${escapeHtml(id)}"${closed ? ' disabled' : ''}>${escapeHtml(msg('取消'))}</button>
        <button type="button" data-del-outreach="${escapeHtml(id)}">${escapeHtml(msg('删除'))}</button>
      </div>
    </li>`;
  }).join('');
}

async function loadOutreachQueue() {
  const data = await apiGet('world/outreach', pidParams(outreachFilter ? { status: outreachFilter } : {}));
  if (stopped) return;
  renderOutreachQueue(data || {});
}
async function reloadOutreach() { await loadOutreachQueue(); await loadClock(); }

el('outreachFilter').addEventListener('change', () => {
  outreachFilter = el('outreachFilter').value;
  void loadOutreachQueue().catch((error) => note('outreachStatus', friendlyError(error, msg('读取失败，请重试。'))));
});
el('outreachForm').addEventListener('submit', (event) => {
  event.preventDefault();
  const target = el('outreachTarget').value.trim();
  const draft = el('outreachDraft').value.trim();
  if (!target || !draft) { note('outreachStatus', msg('请填写目标会话 UMO 与草稿正文。')); return; }
  const body = pidParams({ action: 'create', target_umo: target, topic: el('outreachTopic').value.trim() || '主动联络', draft_text: draft });
  void postOp('world/outreach', body, 'outreachStatus', '已创建外联意图。', reloadOutreach)
    .then((ok) => { if (ok) el('outreachForm').reset(); });
});
el('outreachQueueList').addEventListener('click', (event) => {
  const btn = event.target.closest('button');
  if (!btn) return;
  const ds = btn.dataset;
  const run = (action, okText) => postOp('world/outreach', pidParams({ action, intent_id: ds.approveOutreach || ds.sendOutreach || ds.cancelOutreach || ds.delOutreach }), 'outreachStatus', okText, reloadOutreach);
  if (ds.approveOutreach) { void run('approve', '已审批认领意图。'); return; }
  if (ds.sendOutreach) {
    void (async () => {
      if (!await confirmDanger(msg('把意图 {0} 标记为已发送？这里只更新队列状态，不会触发真实发送。', ds.sendOutreach))) return;
      await run('send', '已标记为已发送。');
    })();
    return;
  }
  if (ds.cancelOutreach) {
    void (async () => {
      if (!await confirmDanger(msg('取消外联意图 {0}？取消后不再进入发送队列。', ds.cancelOutreach))) return;
      await run('cancel', '已取消意图。');
    })();
    return;
  }
  if (ds.delOutreach) {
    void (async () => {
      if (!await confirmDanger(msg('删除外联意图 {0}？此操作不可撤销。', ds.delOutreach))) return;
      await run('delete', '已删除意图。');
    })();
  }
});

// ---- map (GET/POST world/map, text-only, no azgaar rendering) -------------

function renderMap(data) {
  const places = Array.isArray(data.places) ? data.places : [];
  const nameOf = (id) => {
    const hit = places.find((p) => String(p.id) === String(id));
    return (hit && hit.name) || id || '—';
  };
  const cells = [
    [msg('地图类型'), data.map_type === 'real' ? msg('现实坐标') : msg('虚拟地点')],
    [msg('修订'), String(data.revision ?? 0)],
    [msg('时区'), data.timezone || '—'],
    [msg('当前地点'), nameOf(data.actor_place_id)],
    [msg('地点数'), String(places.length)],
    [msg('种子'), data.seed || '—'],
  ];
  if (data.map_type === 'real') {
    cells.push([msg('中心坐标'), Array.isArray(data.center) ? data.center.join(', ') : '—']);
    cells.push([msg('步行速度'), `${data.walking_kmh ?? 4.5} km/h`]);
  } else {
    cells.push([msg('画布'), data.width && data.height ? `${data.width}×${data.height}` : '—']);
  }
  el('mapSummary').innerHTML = gridCells(cells);
  setText(el('mapAssetNote'), data.azgaar_available
    ? msg('检测到 azgaar 资产；本面板仍按轻量文本清单展示，不做地图渲染。')
    : msg('未检测到 azgaar 地图资产，已降级为纯文本地点清单。'));
  el('placeList').innerHTML = places.map((p) => `<li>
    <span class="wd-title">${escapeHtml(p.name || p.id || '')}</span>
    <span class="wd-tag">${escapeHtml(PLACE_KIND[p.kind] || p.kind || '')}</span>
    <span class="wd-meta">${escapeHtml(msg('id {0} · 坐标 {1}, {2}{3}', p.id || '—', p.x ?? 0, p.y ?? 0, String(p.id) === String(data.actor_place_id) ? msg(' · 当前所在') : ''))}</span>
    <div class="actions">
      <button type="button" data-route-place="${escapeHtml(p.id)}">${escapeHtml(msg('规划路线'))}</button>
      <button type="button" data-del-place="${escapeHtml(p.id)}">${escapeHtml(msg('删除'))}</button>
    </div>
  </li>`).join('') || emptyRow('还没有地点，可在下方新增。');
}

async function loadMap() {
  const data = await apiGet('world/map', pidParams());
  if (stopped) return;
  renderMap(data || {});
}

el('placeForm').addEventListener('submit', (event) => {
  event.preventDefault();
  const name = el('placeName').value.trim();
  if (!name) { note('mapStatus', msg('请填写地点名称。')); return; }
  const body = pidParams({
    action: 'upsert_place', place_id: el('placeId').value.trim(), name,
    x: Number(el('placeX').value) || 0, y: Number(el('placeY').value) || 0,
    kind: el('placeKind').value.trim() || 'landmark',
  });
  void postOp('world/map', body, 'mapStatus', '已保存地点。', loadMap);
});
el('realMapForm').addEventListener('submit', (event) => {
  event.preventDefault();
  const name = el('realMapName').value.trim();
  const lat = el('realMapLat').value;
  const lon = el('realMapLon').value;
  if (!name || lat === '' || lon === '') { note('mapStatus', msg('现实地图需要名称、纬度与经度。')); return; }
  const body = pidParams({
    mode: 'real', name, latitude: Number(lat), longitude: Number(lon),
    timezone: el('realMapTz').value.trim(), walking_kmh: Number(el('realMapSpeed').value) || 4.5,
  });
  void postOp('world/map', body, 'mapStatus', '已切换到现实坐标地图。', loadMap);
});
el('virtualMapForm').addEventListener('submit', (event) => {
  event.preventDefault();
  void postOp('world/map', pidParams({ seed: el('virtualSeed').value.trim() }), 'mapStatus', '已重设虚拟地图。', loadMap);
});
el('btnMapReset').addEventListener('click', () => {
  void (async () => {
    if (!await confirmDanger(msg('恢复默认虚拟地图？自定义地点与坐标会被覆盖。'))) return;
    await postOp('world/map', pidParams({ action: 'reset' }), 'mapStatus', '已恢复默认地图。', loadMap);
  })();
});
el('placeList').addEventListener('click', (event) => {
  const route = event.target.closest('button[data-route-place]');
  if (route) {
    void (async () => {
      note('mapStatus', msg('正在规划路线…'));
      try {
        const data = await apiPost('world/map', pidParams({ action: 'route', destination_id: route.dataset.routePlace }), { timeoutMs: 30000 });
        setText(el('routeResult'), msg('路线：{0} → {1} · {2} km · 约 {3} 分钟', data.from || '—', data.to || '—', data.distance_km ?? 0, Math.round((Number(data.duration_seconds) || 0) / 60)));
        note('mapStatus', msg('已规划路线并更新当前地点。'));
        await loadMap();
      } catch (error) { note('mapStatus', friendlyError(error, msg('路线规划失败，请重试。'))); }
    })();
    return;
  }
  const del = event.target.closest('button[data-del-place]');
  if (!del) return;
  void (async () => {
    if (!await confirmDanger(msg('删除地点 {0}？', del.dataset.delPlace))) return;
    await postOp('world/map', pidParams({ action: 'delete_place', place_id: del.dataset.delPlace }), 'mapStatus', '已删除地点。', loadMap);
  })();
});

// ---- weather (GET/POST world/weather) -------------------------------------

function renderWeather(data) {
  const cur = data.current || {};
  const cells = [
    [msg('天况'), cur.label || '—'],
    [msg('气温'), `${cur.temperature ?? '—'}°C`],
    [msg('体感'), `${cur.apparent_temperature ?? '—'}°C`],
    [msg('降水'), `${cur.precipitation ?? 0} mm`],
    [msg('风速'), `${cur.wind_speed ?? 0} km/h`],
    [msg('昼夜'), cur.is_day ? msg('白天') : msg('夜间')],
    [msg('来源'), WEATHER_MODE[data.mode] || data.mode || '—'],
    [msg('气候'), CLIMATE_LABEL[data.climate] || data.climate || '—'],
    [msg('时区'), data.timezone || '—'],
    [msg('日出'), formatTs(data.sunrise) || '—'],
    [msg('日落'), formatTs(data.sunset) || '—'],
    [msg('更新时间'), formatTs(data.updated_at) || '—'],
  ];
  el('weatherSummary').innerHTML = gridCells(cells);
  const forecast = Array.isArray(data.forecast) ? data.forecast : [];
  el('forecastList').innerHTML = forecast.map((f) => `<li>
    <span class="wd-title">${escapeHtml(formatTs(f.time) || '—')}</span>
    <span class="wd-tag">${escapeHtml(f.label || '')}</span>
    <span class="wd-meta">${escapeHtml(msg('{0}°C · 降水 {1} mm · 风 {2} km/h', f.temperature ?? '—', f.precipitation ?? 0, f.wind_speed ?? 0))}</span>
  </li>`).join('') || emptyRow('暂无逐时预报（实况模式只返回当前快照）。');
  el('weatherMode').value = data.mode === 'open_meteo' ? 'open_meteo' : 'simulated';
  el('weatherClimate').value = CLIMATE_LABEL[data.climate] ? data.climate : 'temperate';
  el('weatherTimezone').value = data.timezone || '';
}

async function loadWeather(force = false) {
  const data = await apiGet('world/weather', pidParams(force ? { refresh: 1 } : {}), { timeoutMs: force ? 30000 : 15000 });
  if (stopped) return;
  renderWeather(data || {});
}

el('btnWeatherRefresh').addEventListener('click', () => {
  note('weatherStatus', msg('正在刷新天气…'));
  void loadWeather(true)
    .then(() => note('weatherStatus', msg('天气快照已刷新。')))
    .catch((error) => note('weatherStatus', friendlyError(error, msg('刷新失败，请重试。'))));
});
el('weatherForm').addEventListener('submit', (event) => {
  event.preventDefault();
  const lat = el('weatherLat').value;
  const lon = el('weatherLon').value;
  const body = pidParams({ mode: el('weatherMode').value, climate: el('weatherClimate').value, timezone: el('weatherTimezone').value.trim() });
  if (lat !== '' && lon !== '') { body.latitude = Number(lat); body.longitude = Number(lon); }
  void (async () => {
    note('weatherStatus', msg('正在提交…'));
    try {
      const data = await apiPost('world/weather', body, { timeoutMs: 30000 });
      renderWeather((data && data.weather) || {});
      note('weatherStatus', msg('已保存天气来源与气候配置。'));
    } catch (error) { note('weatherStatus', friendlyError(error, msg('操作失败，请重试。'))); }
  })();
});

// ---- stream (GET world/stream) --------------------------------------------

function renderStream(data) {
  streamSeq = Number(data.seq) || 0;
  const events = Array.isArray(data.events) ? data.events : [];
  setText(el('streamMeta'), msg('游标 seq {0} · 本次增量 {1} 条 · 游标重置 {2} · 流支持 {3}',
    streamSeq, events.length, data.reset ? msg('是') : msg('否'), data.stream_supported ? msg('是') : msg('否')));
  const box = el('streamList');
  if (!events.length) { box.innerHTML = emptyRow('没有新的增量事件。'); }
  else {
    box.innerHTML = events.slice(-50).reverse().map((e) => `<li>
      <span class="wd-title">${escapeHtml(e.type || '')}</span>
      <span class="wd-tag">#${escapeHtml(e.seq ?? '')}</span>
      <span class="wd-meta">${escapeHtml(formatTs(e.ts) || '—')}</span>
      <div class="wd-body">${escapeHtml(valuePreview(e.data, 240))}</div>
    </li>`).join('');
  }
  const snap = data.snapshot;
  const snapBox = el('streamSnapshot');
  if (snap) {
    snapBox.hidden = false;
    setText(snapBox, msg('快照：角色 {0} · 状态 {1} · 活动 {2} · 日程 {3} 项 · 动态 {4} 条 · 天气 {5}',
      snap.persona_id || '—', (snap.clock && snap.clock.state) || '—', (snap.clock && snap.clock.activity_label) || '—',
      snap.schedule_count ?? 0, snap.activity_count ?? 0, (snap.weather && snap.weather.current && snap.weather.current.label) || '—'));
  } else { snapBox.hidden = true; }
}

async function loadStream(sinceSeq = streamSeq) {
  const data = await apiGet('world/stream', pidParams({ since_seq: sinceSeq }), { timeoutMs: 30000 });
  if (stopped) return;
  renderStream(data || {});
}

el('btnStreamPoll').addEventListener('click', () => {
  void loadStream(streamSeq).catch((error) => note('streamStatus', friendlyError(error, msg('读取失败，请重试。'))));
});
el('btnStreamReset').addEventListener('click', () => {
  streamSeq = 0;
  void loadStream(0).catch((error) => note('streamStatus', friendlyError(error, msg('读取失败，请重试。'))));
});

// ---- commands (GET world/commands) ----------------------------------------

function renderCommands(data) {
  const cmds = Array.isArray(data.commands) ? data.commands : [];
  const tools = Array.isArray(data.tools) ? data.tools : [];
  setText(el('commandMeta'), msg('已注册命令 {0} 条 · LLM 工具 {1} 个', data.commands_count ?? cmds.length, data.tools_count ?? tools.length));
  el('commandList').innerHTML = cmds.map((c) => `<li>
    <span class="wd-title">${escapeHtml(c.name || '')}</span>
    <span class="wd-tag">${escapeHtml(c.scope || '')}</span>
    <span class="wd-meta">${escapeHtml(msg('用法 {0} · 别名 {1}', c.usage || '—', (c.aliases || []).join('、') || '—'))}</span>
    <div class="wd-body">${escapeHtml(c.desc || '')}</div>
  </li>`).join('') || emptyRow('没有已注册命令。');
  el('toolList').innerHTML = tools.map((t) => `<li>
    <span class="wd-title">${escapeHtml(t.name || '')}</span>
    <span class="wd-tag">${escapeHtml(t.scope || '')}</span>
    <div class="wd-body">${escapeHtml(t.desc || '')}</div>
  </li>`).join('') || emptyRow('没有已注册 LLM 工具。');
}

async function loadCommands() {
  const data = await apiGet('world/commands');
  if (stopped) return;
  renderCommands(data || {});
}

// ---- management refresh orchestration -------------------------------------

const MANAGE_LOADERS = [
  [loadConfig, 'configStatus'],
  [loadProjects, 'projectStatus'],
  [loadWorks, 'worksStatus'],
  [loadOutreachQueue, 'outreachStatus'],
  [loadMap, 'mapStatus'],
  [loadWeather, 'weatherStatus'],
  [loadStream, 'streamStatus'],
  [loadCommands, 'commandStatus'],
];

async function refreshManage() {
  const results = await Promise.all(MANAGE_LOADERS.map(async ([load, noteId]) => {
    try { await load(); return true; }
    catch (error) { note(noteId, friendlyError(error, msg('读取失败，请重试。'))); return false; }
  }));
  const failed = results.filter((ok) => !ok).length;
  setText(el('manageStatus'), failed
    ? msg('管理台有 {0} 个区块读取失败，可在对应区块重试。', failed)
    : msg('管理台已同步 · {0}', new Date().toLocaleTimeString(getLanguage())));
  el('manageStatus').dataset.error = failed ? 'true' : 'false';
}

window.addEventListener('pagehide', () => { stopped = true; });
await readyBridge().catch(() => {});
renderNav('world');
await refresh();