import { watchDraft } from '../shared/draft-guard.js';
import { apiGet, apiPost, readyBridge, friendlyError, escapeHtml } from './api.js';
import { renderNav } from './shell.js';
import { msg, setText } from '../shared/series-ui.js';

const el = (id) => document.getElementById(id);

const FIELDS = [
  { key: 'persona_inject_logic', zone: 'logic' },
  { key: 'persona_inject_language', zone: 'language' },
  { key: 'persona_inject_planner', zone: 'planner' },
  { key: 'persona_inject_jev', zone: 'jev' },
];

const ZONE_LABEL = { logic: '逻辑区', language: '语言区', planner: 'planner', jev: 'jev' };

let busy = false;
let baseline = null;
let revision;

function setBusy(value) {
  busy = value;
  el('refresh').disabled = busy;
  updateEdits();
  for (const id of ['btnSave', 'btnImport', 'btnClear', ...FIELDS.map(field => field.key)]) {
    el(id).disabled = busy || !baseline;
  }
}

function setStatus(text, isError = false) {
  const node = el('status');
  if (!node) return;
  setText(node, text);
  node.setAttribute('data-error', isError ? 'true' : 'false');
}

function countLabel(zone) {
  const box = el(`persona_inject_${zone}`);
  const out = el(`count_${zone}`);
  if (!box || !out) return;
  setText(out, String((box.value || '').length));
}

/** 文本域一律用 textContent 赋值：内容是用户写的人设，绝不拼进 HTML。 */
function fillFields(fields, partial = false) {
  const source = fields && typeof fields === 'object' ? fields : {};
  for (const { key, zone } of FIELDS) {
    const box = el(key);
    if (!box || (partial && typeof source[key] !== 'string')) continue;
    box.value = typeof source[key] === 'string' ? source[key] : '';
    countLabel(zone);
  }
}

function readFields() {
  const payload = {};
  for (const { key } of FIELDS) {
    const box = el(key);
    if (box && box.value !== baseline?.[key]) payload[key] = box.value;
  }
  return payload;
}

function renderPersona(persona) {
  const data = persona && typeof persona === 'object' ? persona : {};
  setText(el('personaId'), data.persona_id || '—');
  setText(el('personaChars'), String(data.chars ?? 0));
  const sections = Array.isArray(data.sections) ? data.sections : [];
  setText(el('personaSections'), String(sections.length));

  const list = el('sectionList');
  if (!list) return;
  const rows = sections.map((section) => {
    const title = String(section?.title || '').trim() || '（首段）';
    const zone = String(section?.zone || 'logic');
    const chars = Number(section?.chars ?? 0);
    return `<li><span class="pi-title">${escapeHtml(title)}</span>` +
      `<span class="pi-zone pi-zone-${escapeHtml(zone)}">${escapeHtml(ZONE_LABEL[zone] || zone)}</span>` +
      `<span class="pi-chars">${escapeHtml(String(chars))} 字</span></li>`;
  });
  list.innerHTML = rows.join('') || '<li class="ops-note">当前人设为空或读不到。</li>';
}

async function refresh() {
  if (busy) return;
  if (baseline && Object.keys(readFields()).length && !window.confirm('重新读取将丢弃未保存的人设草稿，继续吗？')) return;
  setBusy(true);
  setStatus(msg('正在读取…'));
  try {
    await readyBridge();
    const data = await apiGet('persona/overview');
    if (!data?.fields || typeof data.fields !== 'object') throw new Error('缺少人设数据');
    fillFields(data.fields);
    // Compare the DOM values so CRLF normalization cannot dirty an untouched field.
    baseline = Object.fromEntries(FIELDS.map(({ key }) => [key, el(key).value]));
    revision = data.revision;
    setText(el('saveStatus'), '');
    renderPersona(data?.persona);
    setStatus(msg('已读取。'));
  } catch (error) {
    setStatus(friendlyError(error, '读取失败，请稍后重试。'), true);
  } finally {
    setBusy(false);
  }
}

async function importPersona() {
  if (busy || !baseline) return;
  if (Object.keys(readFields()).length && !window.confirm('导入将覆盖当前草稿，继续吗？')) return;
  setBusy(true);
  setStatus(msg('正在导入并分节…'));
  try {
    await readyBridge();
    const data = await apiPost('persona/import', {}, { timeoutMs: 30000 });
    fillFields(data?.fields, true);
    renderPersona(data?.persona);
    const note = data?.note ? ` ${data.note}` : ' planner 已由模型压缩成简单人设。';
    setText(el('saveStatus'), msg('已分节填入文本域，审阅后点保存才写入配置。') + note);
    setStatus(msg('导入完成，未写配置。'));
  } catch (error) {
    setStatus(friendlyError(error, '导入失败，请稍后重试。'), true);
  } finally {
    setBusy(false);
  }
}

async function save() {
  if (busy || !baseline) return;
  const patch = readFields();
  const count = Object.keys(patch).length;
  if (!count) {
    setText(el('saveStatus'), msg('没有需要保存的修改。'));
    return;
  }
  if (typeof revision === 'string') patch.revision = revision;
  setBusy(true);
  setStatus(msg('正在保存…'));
  try {
    await readyBridge();
    const data = await apiPost('persona/save', patch);
    if (data?.saved === false && data?.persisted !== false) throw new Error('未保存，请重新读取后核对。');
    for (const { key } of FIELDS) {
      if (Object.hasOwn(patch, key)) baseline[key] = patch[key];
    }
    if (typeof data?.revision === 'string') revision = data.revision;
    setText(el('saveStatus'), data?.persisted === false ? msg('仅本次运行有效，未持久保存。') : msg('已保存 {0} 处修改。', count));
    setStatus(msg('保存完成。'));
  } catch (error) {
    const text = friendlyError(error, '保存失败，请稍后重试。');
    setText(el('saveStatus'), text);
    setStatus(text, true);
  } finally {
    setBusy(false);
  }
}

function clearFields() {
  if (busy || !baseline) return;
  fillFields({});
  updateEdits();
  setText(el('saveStatus'), msg('文本域已清空（尚未保存，点保存才会写进配置）。'));
  setStatus(msg('已清空文本域。'));
}

function updateEdits() {
  const changes = baseline ? readFields() : {};
  const count = Object.keys(changes).length;
  el('btnSave').toggleAttribute('data-edited', count > 0);
  for (const {key,zone} of FIELDS) {
    const field = el(key).closest('.pi-field');
    const changed = Object.hasOwn(changes, key);
    field.toggleAttribute('data-edited', changed);
    const undo = field.querySelector('[data-revert-zone]');
    undo.disabled = busy || !changed;
    undo.setAttribute('aria-label', msg('撤销此段') + ' · ' + ZONE_LABEL[zone]);
  }
}

function bind() {
  watchDraft(() => baseline && Object.keys(readFields()).length > 0, () => busy && !!baseline);
  for (const {key,zone} of FIELDS) {
    document.querySelector('[data-revert-zone="' + zone + '"]').addEventListener('click', () => {
      if (busy || !baseline) return;
      const box = el(key);
      box.value = baseline[key];
      box.dispatchEvent(new Event('input', { bubbles:true }));
      box.focus();
    });
  }
  for (const { zone } of FIELDS) {
    const box = el(`persona_inject_${zone}`);
    if (box) box.addEventListener('input', () => { updateEdits(); countLabel(zone); setText(el('saveStatus'), msg('{0} 处未保存修改', Object.keys(readFields()).length)); });
  }
  el('btnImport')?.addEventListener('click', () => { void importPersona(); });
  el('btnSave')?.addEventListener('click', () => { void save(); });
  el('btnClear')?.addEventListener('click', clearFields);
  el('refresh')?.addEventListener('click', () => { void refresh(); });
}

renderNav('persona');
bind();
void refresh();
