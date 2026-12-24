import { navigateToPluginPage } from "./plugin_nav.js";
import {msg, tr, setText} from "../shared/series-ui.js";
import {
  apiGet,
  apiPost,
  escapeHtml,
  formatTs,
  friendlyError,
  readyBridge,
  redactId,
  setLink,
  storageGet,
  storageSet,
} from "./api.js";
import { fillSessionSelect, renderNav } from "./shell.js";

const UMO_KEY = "cd_wire_umo";
const LANE_ZH = {
  speak: "开口",
  manners: "分寸安静",
  media: "媒体安静",
  rhythm: "作息安静",
  arbiter: "仲裁安静",
  proactive: "主动配额",
};

const els = {
  linkLamp: document.getElementById("linkLamp"),
  linkLabel: document.getElementById("linkLabel"),
  sessionSelect: document.getElementById("sessionSelect"),
  sessionDecision: document.getElementById("btnSessionDecision"),
  trackHint: document.getElementById("trackHint"),
  railCounts: document.getElementById("railCounts"),
  replayRail: document.getElementById("replayRail"),
  railEmpty: document.getElementById("railEmpty"),
  detailDialog: document.getElementById("detailDialog"),
  detailTitle: document.getElementById("detailTitle"),
  btnCloseDetail: document.getElementById("btnCloseDetail"),
  blockDetail: document.getElementById("blockDetail"),
  blockMeta: document.getElementById("blockMeta"),
  blockEvents: document.getElementById("blockEvents"),
  tonightNote: document.getElementById("tonightNote"),
  btnRefresh: document.getElementById("btnRefresh"),
  inspectorTopicMeta: document.getElementById("inspectorTopicMeta"),
  inspectorSilenceTags: document.getElementById("inspectorSilenceTags"),
  inspectorWaterfall: document.getElementById("inspectorWaterfall"),
  btnOpenSceneModal: document.getElementById("btnOpenSceneModal"),
  replayRedactionBanner: document.getElementById("replayRedactionBanner"),
  replayRedactionTitle: document.getElementById("replayRedactionTitle"),
  replayRedactionDesc: document.getElementById("replayRedactionDesc"),
  btnToggleTemporaryReveal: document.getElementById("btnToggleTemporaryReveal"),
  dryRunText: document.getElementById("dryRunText"),
  dryRunWake: document.getElementById("dryRunWake"),
  dryRunPresence: document.getElementById("dryRunPresence"),
  dryRunThreshold: document.getElementById("dryRunThreshold"),
  dryRunBackend: document.getElementById("dryRunBackend"),
  dryRunShadow: document.getElementById("dryRunShadow"),
  btnRunDryRun: document.getElementById("btnRunDryRun"),
  dryRunStatus: document.getElementById("dryRunStatus"),
  dryRunResult: document.getElementById("dryRunResult"),
};

let temporaryRevealContent = false;

const SHARED_SCOPE_KEY = "dynamics_active_umo";
function readSharedScope() {
  if (window.DynamicsUI?.getSharedScope) return window.DynamicsUI.getSharedScope();
  const incomingScope = new URLSearchParams(window.location.search);
  if (incomingScope.has("umo")) return String(incomingScope.get("umo") || "").trim();
  try {
    const q = (new URLSearchParams(window.location.search).get("umo") || "").trim();
    if (q) return q;
  } catch {}
  try {
    const s = (window.sessionStorage.getItem(SHARED_SCOPE_KEY) || "").trim();
    if (s) return s;
  } catch {}
  return "";
}
function writeSharedScope(umo) {
  const clean = String(umo || "").trim();
  window.DynamicsUI?.setSharedScope?.(clean, {emit: false, syncUrl: false});
  try {
    if (clean) window.sessionStorage.setItem(SHARED_SCOPE_KEY, clean);
    else window.sessionStorage.removeItem(SHARED_SCOPE_KEY);
  } catch {}
}

let online = false;
let selectedUmo = (new URLSearchParams(window.location.search).has("umo") || window.DynamicsUI?.getSharedScope) ? readSharedScope() : storageGet(UMO_KEY, "");
window.DynamicsGetActiveScope = () => selectedUmo || "";
let busy = false;
let blocks = [];
let replayData = null;
let archivedTopics = [];
let selectedIndex = -1;
let refreshRevision = 0;
let pendingRefreshes = 0;
const TOPIC_COLORS = ["speak", "media", "rhythm", "arbiter", "proactive", "manners"];
const TITLE_STATUS = { pending: "标题待归纳", generating: "正在归纳标题", failed: "标题归纳暂不可用", disabled: "标题归纳已关闭" };
const annotationMessages = document.getElementById("annotationMessages");
const annotationStatus = document.getElementById("annotationStatus");
const annotationMetrics = document.getElementById("annotationMetrics");
let annotationRevision = 0;
let annotationData = null;
const annotationBindings = new WeakMap();
function markAnnotationDirty(row) {
  row.dataset.dirty = "true";
  row.dataset.editVersion = String(Number(row.dataset.editVersion || 0) + 1);
}
const ERROR_LABELS = { correct: "判断正确", topic_merge: "不同话题被合并", topic_split: "同话题被拆分", wrong_assignment: "选错已有话题", premature_assignment: "过早归类", reopen_miss: "遗漏历史话题", unknown: "无法判断" };

// Hand-typed annotations are not saved until the per-message button is pressed,
// and the rows live only in the DOM. Guard every rebuild so switching a block,
// closing the dialog, refreshing or leaving the page cannot silently drop them.
function dirtyAnnotationCount() {
  return annotationMessages.querySelectorAll('.annotation-row[data-dirty="true"]').length;
}

async function confirmDiscardAnnotations() {
  const dirty = dirtyAnnotationCount();
  if (!dirty) return true;
  return window.DynamicsUI.confirm(msg("有 {0} 条标注还没保存，继续会丢掉这些修改。确定继续吗？", dirty));
}

const RECIPIENT_ERRORS = { correct: "判断正确", missed_bot: "漏判 Bot", false_bot: "误判为对 Bot 说", wrong_recipient: "收件人错误", missing_recipient: "遗漏收件人", subject_confusion: "混淆提及与称呼", unknown: "无法判断" };
const RECIPIENT_BOOLS = { recipient_correct: "收件人判断正确", bot_targeted: "在对 Bot 说话", expected_reply: "Bot 应该回复" };
// Only combine evidence from the same recorded message. Topic events can
// refer to other turns and an action recommendation is not a send receipt.
function turnSummary(trace) {
  const gate = trace?.decision_stages?.gate;
  const allowed = trace?.decision_finalized === true ? trace.participation?.should_reply : null;
  const permission = allowed === true ? "放行" : allowed === false ? "否决" : "未记录";
  const outcome = trace?.outcome;
  const labels = {
    delivered: "已确认送达", suppressed: "未发送", generation_failed: "生成失败",
    delivery_failed: "发送失败", not_attempted: "未尝试", in_flight: "处理中",
  };
  const code = outcome?.final_outcome;
  const receipt = Object.hasOwn(labels, code) ? labels[code] : "待确认";
  const reasons = [...new Set([trace?.decision_branch, gate?.reason_code, outcome?.suppression_reason].filter(Boolean))];
  return [`最终裁决 ${permission}`, ...reasons, `回执 ${receipt}`].join(" · ");
}

function traceView(trace) {
  if (!trace || ![2, 3].includes(trace.trace_schema_version ?? trace.routing_schema_version)) return '<p class="ops-note" data-series-text="暂无决策记录">暂无决策记录</p>';
  const yesNo = value => value === true ? "是" : value === false ? "否" : "待决";
  const recipient = trace.recipient || {}, topic = trace.topic || {}, participation = trace.participation || {};
  const ids = trace.identifiers_redacted ? "ID 已隐藏" : (recipient.ids || []).join(", ") || "未确定";
  const summary = `收件人：${ids} · 对 Bot：${yesNo(recipient.bot_targeted)} · 话题歧义：${yesNo(topic.ambiguous)} · 收件人歧义：${yesNo(recipient.ambiguous)} · 参与：${participation.level || "待决"} · 应回复：${yesNo(participation.should_reply)}`;
  const parent = trace.parent || {};
  const routingRows = [["话题", topic.topic_id, topic.confidence], ["父消息", parent.parent_id || parent.message_id, parent.confidence], ["收件人", ids, recipient.confidence]];
  const routingHtml = routingRows.map(([name, id, score]) => `<p class="ops-note">${escapeHtml(name)}：${escapeHtml(trace.identifiers_redacted ? "ID 已隐藏" : id || "未确定")} · 分数 ${escapeHtml(score ?? "—")}</p>`).join("");
  const evidenceHtml = (trace.ledger?.entries || []).map(entry => `<li>${escapeHtml(entry.domain)} · ${escapeHtml(entry.code)}：${escapeHtml(entry.raw_value)}${entry.contribution == null ? "" : ` · 贡献 ${escapeHtml(entry.contribution)}`}</li>`).join("");
  const judgement = trace.decision_stages?.judgement;
  const actionLabels = { reply: "回复", acknowledge: "简短回应", clarify: "澄清", close: "收尾", ignore: "不回复" };
  const recipientLabels = { bot: "Bot", other: "其他成员", member: "其他成员", group: "公开群聊", unclear: "不明确" };
  const score = value => typeof value === "number" && value >= 0 && value <= 1 ? `${Math.round(value * 100)}%` : "未记录";
  const modelRecipient = judgement && "focus_message_id" in judgement
    ? judgement.current_addressees?.find(row => row.selected) || judgement.recipient
    : judgement?.current_addressees?.at(-1) || judgement?.recipient;
  const modelHtml = judgement ? `<p class="ops-note" data-model-judgement>模型动作：${escapeHtml(actionLabels[judgement.action?.choice] || "未记录")}（${escapeHtml(score(judgement.action?.confidence))}） · 对象：${escapeHtml(recipientLabels[modelRecipient?.kind || modelRecipient?.choice] || "未记录")}（${escapeHtml(score(modelRecipient?.confidence))}） · 采用规则：${escapeHtml(trace.decision_branch || trace.decision_stages?.persona?.reason_code || "未记录")}</p>` : "";
  const wfAction = actionLabels[judgement?.action?.choice] || "未记录";
  const wfSpeak = wfAction === "回复" || wfAction === "简短回应" || wfAction === "澄清";
  const waterfallBadges = `<div class="jev-waterfall-strip"><span class="jev-wf-badge">01 话题 · ${escapeHtml(score(topic.confidence))}</span><span class="jev-wf-badge">02 对 Bot · ${escapeHtml(yesNo(recipient.bot_targeted))}</span><span class="jev-wf-badge" data-tone="${wfSpeak ? "speak" : "quiet"}">03 模型建议 · ${escapeHtml(wfAction)}</span></div><p class="ops-note" data-turn-result>${escapeHtml(turnSummary(trace))}</p>`;
  return `${waterfallBadges}${routingHtml}${modelHtml}<details><summary>判断依据（启发式分数，未经概率校准）</summary><ul>${evidenceHtml || "<li>暂无证据明细</li>"}</ul></details><p class="ops-note" data-trace-summary>${escapeHtml(summary)}</p><details><summary>查看决策记录</summary><pre class="decision-trace">${escapeHtml(JSON.stringify(trace, null, 2))}</pre></details>`;
}

function blockDecisionCounts(block) {
  if (block.is_unassigned) {
    const outcomes = (block.messages || []).map(message => message.decision_trace?.outcome || {});
    return { speak: outcomes.filter(outcome => outcome.delivered === true).length,
      silent: outcomes.filter(outcome => outcome.final_outcome === "suppressed").length };
  }
  const events = block.events || [];
  return { speak: events.filter(event => event.action === "speak").length,
    silent: events.filter(event => event.action !== "speak").length };
}

function recipientEditor(index) {
  const select = (key, label, options) => `<label for="recipient-${key}-${index}" data-series-text="${escapeHtml(label)}">${label}</label><select id="recipient-${key}-${index}" data-recipient="${key}"><option value="" data-series-text="未标注">未标注</option>${options}</select>`;
  return `<details class="recipient-editor"><summary data-series-text="收件人与回复纠错（可选）">收件人与回复纠错（可选）</summary>${Object.entries(RECIPIENT_BOOLS).map(([key, label]) => select(key, label, '<option value="true" data-series-text="是">是</option><option value="false" data-series-text="否">否</option>')).join("")}
    ${["recipient_ids", "subject_ids"].map(key => {
      const label = key === "recipient_ids" ? "收件人 ID" : "被讨论对象 ID";
      return `<label for="recipient-${key}-${index}" data-series-text="${label}">${label}</label><input id="recipient-${key}-${index}" data-recipient="${key}" type="text" aria-describedby="recipient-help-${index}" placeholder="多个 ID 用逗号分隔" data-series-placeholder="多个 ID 用逗号分隔">`;
    }).join("")}
    <p id="recipient-help-${index}" class="ops-note">留空表示未标注；输入 [] 表示没有对象。每项最多 256 字符，最多 64 项。</p>
    ${select("recipient_error_type", "收件人错误类型", Object.entries(RECIPIENT_ERRORS).map(([key, label]) => `<option value="${key}" data-series-text="${escapeHtml(label)}">${label}</option>`).join(""))}</details><p data-saved-annotation class="ops-note"></p>`;
}
function applyAnnotationData(data, block, prefill = false) {
  annotationData = data;
  annotationMetrics.textContent = `已标注 ${data.metrics.total} 条 · 收件人标注 ${data.recipient_metrics?.total || 0} 条 · ${Object.entries(data.metrics.error_counts).map(([key, count]) => `${ERROR_LABELS[key] || key} ${count}`).join(" · ")}。${data.metrics.sample_note}`;
  (block.messages || []).forEach((message, index) => {
    const row = annotationMessages.children[index];
    if (!row) return;
    // Bind the token to the values loaded into this editor. Saving another
    // row must not refresh this token while its editor still shows old data.
    if (prefill) annotationBindings.get(row).expectedRevision = data.revisions?.[message.msg_id] || data.empty_revision;
    const record = (data.records || []).find(item => item.msg_id === message.msg_id);
    if (!record) return;
    const descriptions = Object.entries(RECIPIENT_BOOLS).filter(([key]) => typeof record[key] === "boolean").map(([key, label]) => `${label}：${record[key] ? "是" : "否"}`);
    for (const [key, label] of [["recipient_ids", "收件人"], ["subject_ids", "讨论对象"]]) {
      if (Array.isArray(record[key])) descriptions.push(`${label}：${record.hidden_fields?.includes(key) ? "已隐藏" : record[key].join(", ") || "无"}`);
    }
    if (record.recipient_error_type) descriptions.push(RECIPIENT_ERRORS[record.recipient_error_type] || record.recipient_error_type);
    row.querySelector("[data-saved-annotation]").textContent = `已保存：话题 ${record.topic_reviewed === false ? "未审核" : record.expected_topic}${descriptions.length ? " · " + descriptions.join(" · ") : ""}`;
    if (prefill && !row.dataset.dirty) {
      const target = row.querySelector("[data-target]");
      target.value = record.topic_reviewed === false ? "UNREVIEWED" : record.error_type === "correct" ? "CORRECT" : record.expected_topic;
      if (!target.value) target.value = "CORRECT";
      if (record.error_type !== "correct") row.querySelector("[data-error]").value = record.error_type;
      row.querySelectorAll("[data-recipient]").forEach(input => {
        const value = record[input.dataset.recipient];
        const hidden = record.hidden_fields?.includes(input.dataset.recipient);
        input.disabled = Boolean(hidden);
        if (hidden) input.placeholder = "已隐藏，保留原标注";
        input.value = hidden ? "" : Array.isArray(value) ? value.length ? value.join(", ") : "[]" : value === undefined ? "" : String(value);
      });
    }
  });
}
function recipientValues(row) {
  const result = {};
  row.querySelectorAll("[data-recipient]").forEach(input => {
    const key = input.dataset.recipient, value = input.value.trim();
    if (input.disabled || !input.dataset.edited) return;
    if (!value) {
      (result.clear_recipient_fields ||= []).push(key);
      return;
    }
    if (key.endsWith("_ids")) {
      const ids = value === "[]" ? [] : [...new Set(value.split(/[,，]/).map(id => id.trim()).filter(Boolean))];
      if (ids.length > 64 || ids.some(id => id.length > 256)) throw new Error("ID 最多 64 项，每项最多 256 字符。");
      result[key] = ids;
    } else result[key] = key in RECIPIENT_BOOLS ? value === "true" : value;
  });
  return result;
}

function messageDiagnosticsHtml(message) {
  if (!message || typeof message !== "object") return "";
  const pills = [];
  if (message.recalled) {
    pills.push('<span class="jev-wf-badge" data-tone="quiet" data-recalled-badge>已撤回</span>');
  }
  const tl = message.turn_latency;
  const fmt = seconds => Number.isFinite(seconds) && seconds >= 0 ? `${Math.round(seconds * 1000)}ms` : "未知";
  const timings = [`首次发送 ${fmt(tl?.first_send_seconds)}`];
  for (const [key, seconds] of Object.entries(tl?.stages ?? {})) {
    timings.push(`${key} ${fmt(seconds)}`);
  }
  if (Array.isArray(tl?.degraded) && tl.degraded.length) timings.push(`降级 ${tl.degraded.join(",")}`);
  pills.push(`<span class="jev-wf-badge" data-turn-latency>${escapeHtml(timings.join(" / "))}</span>`);
  const rt = message.rhythm_trace && typeof message.rhythm_trace === "object" ? message.rhythm_trace : null;
  if (rt && Object.keys(rt).length) {
    const rtSummary = [
      rt.action ? `动作 ${rt.action}` : "",
      rt.mode ? `模式 ${rt.mode}` : "",
      rt.reason ? String(rt.reason) : "",
    ].filter(Boolean).join(" · ") || JSON.stringify(rt).slice(0, 120);
    pills.push(`<span class="jev-wf-badge" data-rhythm-trace>节奏：${escapeHtml(rtSummary)}</span>`);
  }
  const mf = message.merged_followups && typeof message.merged_followups === "object" ? message.merged_followups : null;
  if (mf && Number(mf.count || 0) > 0) {
    const snips = Array.isArray(mf.snippets) ? mf.snippets.filter(Boolean).slice(0, 2).join(" / ") : "";
    const detail = snips ? `（${snips}）` : "";
    pills.push(`<span class="jev-wf-badge" data-tone="speak" data-merged-followups>已合并追问 ×${escapeHtml(String(mf.count))}${escapeHtml(detail)}</span>`);
  }
  const sa = message.slow_turn_ack && typeof message.slow_turn_ack === "object" ? message.slow_turn_ack : null;
  if (sa && sa.mode) {
    const modeLabel = sa.mode === "typing" ? "输入态" : "微确认";
    pills.push(`<span class="jev-wf-badge" data-slow-turn-ack>长耗时轻态：${escapeHtml(modeLabel)} (${escapeHtml(String(sa.elapsed_seconds ?? ""))}s)</span>`);
  }
  return pills.length ? `<div class="jev-waterfall-strip" data-message-diagnostics>${pills.join("")}</div>` : "";
}

async function renderAnnotations(block) {
  const revision = ++annotationRevision;
  annotationData = null;
  annotationMessages.replaceChildren();
  annotationStatus.textContent = "";
  annotationMetrics.textContent = "";
  if (!block) return;
  const topics = [...(replayData?.topic_blocks || blocks), ...archivedTopics].filter(b => b.session_id === block.session_id && b.topic_id && b.topic_id !== "UNKNOWN");
  annotationMessages.innerHTML = (block.messages || []).map((message, index) => {
    const targetId = `annotation-target-${index}`;
    const errorId = `annotation-error-${index}`;
    return `<div class="annotation-row"><p>${escapeHtml(replayData?.topic_content_redacted === true ? "消息内容已隐藏" : message.text)}</p>${messageDiagnosticsHtml(message)}<p class="ops-note">系统判断：${escapeHtml(message.topic_id)} · ${escapeHtml(message.confidence)}${message.ambiguous ? " · 待确认" : ""}</p><label for="${targetId}">应归属</label><select id="${targetId}" data-target><option value="UNREVIEWED">话题未审核</option><option value="CORRECT" selected>判断正确</option><option value="NEW">新话题</option><option value="UNKNOWN">无法判断</option>${topics.map(t => `<option value="${escapeHtml(t.topic_id)}">${escapeHtml(t.topic_title)} (${escapeHtml(t.topic_id)})</option>`).join("")}</select><label for="${errorId}">错误类型</label><select id="${errorId}" data-error>${Object.entries(ERROR_LABELS).filter(([key]) => key !== "correct").map(([key, label]) => `<option value="${key}">${label}</option>`).join("")}</select>${traceView(message.decision_trace)}${recipientEditor(index)}<button type="button" class="button" data-annotate="${index}" aria-label="保存第 ${index + 1} 条消息的标注">保存标注</button></div>`;
  }).join("");
  (block.messages || []).forEach((message, index) => {
    annotationBindings.set(annotationMessages.children[index], { block, message });
    if (!Array.isArray(message.candidates) || !message.candidates.length) return;
    const hint = document.createElement("p");
    hint.className = "ops-note";
    hint.textContent = `候选证据（非概率）：${message.candidates.filter(Array.isArray).map(c => `${c[1]}: ${Number(c[0]).toFixed(2)}`).join(" · ")}`;
    annotationMessages.children[index].append(hint);
  });
  try {
    const data = await apiGet("topic_annotations", { session_key: block.session_id });
    if (revision !== annotationRevision) return;
    applyAnnotationData(data, block, true);
  } catch (err) {
    if (revision === annotationRevision) {
      annotationStatus.textContent = friendlyError(err, "标注读取失败，请稍后重试。");
    }
  }
}

function renderInspector() {
  if (!els.inspectorTopicMeta || !els.inspectorSilenceTags || !els.inspectorWaterfall) return;
  const tagCounts = new Map();
  for (const b of blocks) {
    for (const ev of b.events || []) {
      const label = ev.action === "speak" ? "开口回应" : (LANE_ZH[ev.lane] || ev.reason_zh || "安静保持");
      tagCounts.set(label, (tagCounts.get(label) || 0) + 1);
    }
    if (b.is_unassigned) {
      const c = blockDecisionCounts(b);
      if (c.speak) tagCounts.set("开口回应", (tagCounts.get("开口回应") || 0) + c.speak);
      if (c.silent) tagCounts.set("未归话题静默", (tagCounts.get("未归话题静默") || 0) + c.silent);
    }
  }
  els.inspectorSilenceTags.innerHTML = tagCounts.size
    ? Array.from(tagCounts.entries()).slice(0, 6).map(([k, v]) => `<span class="silence-chip">${escapeHtml(k)} <b>${v}</b></span>`).join("")
    : '<span class="silence-chip">当前筛选暂无判定分流标签</span>';

  const inspectedIndex = selectedIndex >= 0 && blocks[selectedIndex] ? selectedIndex : (blocks.length ? blocks.length - 1 : -1);
  const activeBlock = inspectedIndex >= 0 ? blocks[inspectedIndex] : null;
  if (!activeBlock) {
    els.inspectorTopicMeta.textContent = "点选时间块固定检视，出现新讨论后这里常驻展示 JEV 判定瀑布。";
    els.inspectorWaterfall.innerHTML = '<div class="wf-stage"><div class="wf-stage-head"><strong>等待话题样本</strong><span>IDLE</span></div><p>暂无活跃话题，留白属正常状态。</p></div>';
    if (els.btnOpenSceneModal) els.btnOpenSceneModal.classList.add("hidden");
    return;
  }
  const counts = blockDecisionCounts(activeBlock);
  const pinnedLabel = selectedIndex >= 0 ? "已固定检视" : "最近主题速览";
  els.inspectorTopicMeta.textContent = `${pinnedLabel}：${activeBlock.topic_title || "未关联主题"} · 开口 ${counts.speak} / 安静 ${counts.silent}`;
  if (els.btnOpenSceneModal) {
    els.btnOpenSceneModal.classList.remove("hidden");
    els.btnOpenSceneModal.dataset.inspectIndex = String(inspectedIndex);
  }
  const lastMessage = activeBlock.messages?.at(-1);
  const lastTrace = lastMessage?.decision_trace;
  const pct = value => Number.isFinite(value) && value >= 0 && value <= 1 ? Math.round(value * 100) : null;
  const bar = value => pct(value) == null ? "" : `<div class="wf-bar"><i style="width:${pct(value)}%"></i></div>`;
  const topicConf = lastTrace?.topic?.confidence ?? lastMessage?.confidence;
  const recConf = lastTrace?.decision_stages?.judgement?.recipient?.confidence ?? lastTrace?.recipient?.confidence;
  const target = lastTrace?.recipient?.bot_targeted;
  const actChoice = lastTrace?.decision_stages?.judgement?.action?.choice || "未记录";
  const actConf = lastTrace?.decision_stages?.judgement?.action?.confidence;
  els.inspectorWaterfall.innerHTML = `
    <div class="wf-stage">
      <div class="wf-stage-head"><strong>01 话题归属</strong><span>${pct(topicConf) == null ? "未记录" : `${pct(topicConf)}%`}</span></div>
      <p>${escapeHtml(activeBlock.topic_title || "未关联主题")}（${activeBlock.message_count || 0} 条消息）</p>
      ${bar(topicConf)}
    </div>
    <div class="wf-stage">
      <div class="wf-stage-head"><strong>02 对象识别</strong><span>${target === true ? "对 Bot" : target === false ? "群内交流" : "未记录"}</span></div>
      <p>${escapeHtml(lastTrace?.recipient?.ambiguous ? "对象存在歧义，审慎接话" : target == null ? "暂无对象判断" : "按上下文与呼唤规则完成识别")}</p>
      ${bar(recConf)}
    </div>
    <div class="wf-stage">
      <div class="wf-stage-head"><strong>03 模型建议</strong><span>${escapeHtml(String(actChoice))}</span></div>
      <p>${escapeHtml(turnSummary(lastTrace))}</p>
      ${bar(actConf)}
    </div>`;
}

async function selectBlock(index, discardConfirmed = false) {
  if (!discardConfirmed && !await confirmDiscardAnnotations()) return false;
  selectedIndex = index;
  const nodes = els.replayRail.querySelectorAll(".replay-block");
  nodes.forEach(node => {
    const selected = Number(node.dataset.index) === index;
    node.classList.toggle("is-selected", selected);
    node.setAttribute("aria-pressed", String(selected));
  });
  els.blockEvents.replaceChildren();
  const block = blocks[index];
  void renderAnnotations(block);
  if (!block) {
    els.detailDialog.close();
    setText(els.blockDetail, msg("点时间轨上的色块。"));
    els.blockMeta.textContent = "";
    els.tonightNote.textContent = "";
    renderInspector();
    return;
  }
  els.detailTitle.textContent = block.topic_title || "未关联主题";
  const { speak, silent } = blockDecisionCounts(block);
  els.blockDetail.textContent = `开口 ${speak} 次 · 安静 ${silent} 次`;
  els.blockMeta.textContent = `${formatTs(block.start_ts)} — ${formatTs(block.end_ts)} · ${block.message_count || 0} 条消息`;
  if (TITLE_STATUS[block.title_status]) els.blockMeta.textContent += ` · ${TITLE_STATUS[block.title_status]}`;
  const events = Array.isArray(block.events) && block.events.length ? block.events : [];
  els.blockEvents.innerHTML = events.map(event => `<li><time>${escapeHtml(formatTs(event.ts))}</time><div><strong>${escapeHtml(event.reason_zh || "未记录具体原因")}</strong><span>${escapeHtml([event.action === "speak" ? "开口" : "安静", LANE_ZH[event.lane] || "", event.association || "", event.session_id ? `会话 ${redactId(event.session_id)}` : "", event.reason_code || ""].filter(Boolean).join(" · "))}</span></div></li>`).join("");
  if (!speak) {
    els.tonightNote.textContent = "这段主题没有开口记录。可按需要调整全局参与程度。";
  } else {
    els.tonightNote.textContent = "可在「对话主控」调整全局参与程度，分群覆盖仍然优先。";
  }
  renderInspector();
}

async function renderRail(data, discardConfirmed = false) {
  if (!discardConfirmed && !await confirmDiscardAnnotations()) return false;
  replayData = data;
  archivedTopics = Array.isArray(data.archived_topics) ? data.archived_topics : [];
  blocks = (Array.isArray(data.topic_blocks) ? data.topic_blocks : []).filter(block => block.is_unassigned || block.topic_id && block.topic_id !== "UNKNOWN" && (!block.topic_status || block.topic_status === "committed"));
  const allBlocks = blocks;
  const query = document.getElementById("topicSearch").value.trim().toLocaleLowerCase();
  document.getElementById("archivedTopicsPanel").classList.toggle("hidden", !archivedTopics.length);
  document.getElementById("archivedTopicCount").textContent = archivedTopics.length;
  const history = archivedTopics.filter(topic => !query || (topic.topic_title || "").toLocaleLowerCase().includes(query));
  document.getElementById("archivedTopicList").innerHTML = history.length
    ? history.map(topic => `<li><strong>${escapeHtml(topic.topic_title || "历史话题")}</strong>${!selectedUmo && topic.session_id ? ` <small>会话 ${escapeHtml(redactId(topic.session_id))}</small>` : ""}</li>`).join("")
    : '<li data-series-text="没有符合筛选条件的历史话题。">没有符合筛选条件的历史话题。</li>';
  const decision = document.getElementById("decisionFilter").value;
  const speaks = block => blockDecisionCounts(block).speak > 0;
  const counts = allBlocks.map(blockDecisionCounts);
  document.getElementById("summaryTopics").textContent = allBlocks.filter(block => !block.is_unassigned).length;
  document.getElementById("summaryMessages").textContent = allBlocks.reduce((sum, block) => sum + (Number(block.message_count) || 0), 0);
  document.getElementById("summaryDecisions").textContent = `${counts.reduce((sum, count) => sum + count.speak, 0)} / ${counts.reduce((sum, count) => sum + count.silent, 0)}`;
  document.getElementById("topicTitleNote").textContent = data.topic_titles_redacted
    ? "话题小标题已隐藏，可在插件参数配置中开启“回放显示话题小标题”。"
    : allBlocks.some(block => !block.is_unassigned && block.title_status && block.title_status !== "ready")
      ? "已形成的话题会先显示，归纳完成后自动更新小标题。归纳失败或关闭时，可在详情查看状态。"
      : "";
  blocks = allBlocks.filter(block => (!query || (block.topic_title || "").toLocaleLowerCase().includes(query)) && (decision === "all" || (decision === "speak" ? speaks(block) : !speaks(block))));
  setText(els.railEmpty, msg(allBlocks.length ? "没有符合筛选条件的主题。试试其他关键词或参与情况。" : archivedTopics.length ? "当前没有活跃话题，已归档话题可在下方查看。" : "目前没有形成话题，留白是正常状态。出现新的讨论后会显示话题。"));
  const unassigned = Math.max(0, Number(data.unassigned_message_count) || 0);
  document.getElementById("unassignedNote").textContent = unassigned
    ? `有 ${unassigned} 条消息尚未归入话题。点击“未归话题消息”可检查回复、对象判断与发送结果。`
    : "未归入话题的消息也会保留判断记录。";
  const unassignedGroups = blocks.filter(block => block.is_unassigned).length;
  els.railCounts.textContent = `${blocks.filter(block => !block.is_unassigned).length} 个主题场景${unassignedGroups ? ` · ${unassignedGroups} 组未归话题消息` : ""}`;
  els.trackHint.textContent = selectedUmo ? `会话 ${redactId(selectedUmo)}` : "总览最近判断";
  if (Number.isInteger(data.message_limit) && Number.isInteger(data.retained_message_count)) {
    els.trackHint.textContent += ` · 当前回看 ${data.retained_message_count} 条 · 每会话最多 ${data.message_limit} 条`;
  }
  if (!blocks.length) {
    els.replayRail.innerHTML = "";
    els.railEmpty.classList.remove("hidden");
    selectBlock(-1, true);
    return;
  }
  els.railEmpty.classList.add("hidden");
  const timestamp = value => Number.isFinite(Number(value)) ? Number(value) : 0;
  const first = Math.min(...blocks.map(block => timestamp(block.start_ts)));
  const last = Math.max(first + 1, ...blocks.map(block => timestamp(block.end_ts)));
  const span = last - first;
  const axis = Array.from({ length: 5 }, (_, i) => `<time>${escapeHtml(formatTs(first + span * i / 4))}</time>`).join("");
  els.replayRail.innerHTML = `<div class="gantt-chart"><div class="gantt-heading">聊天主题 / 时间</div><div class="gantt-axis">${axis}</div>${blocks.map((block, index) => {
    const lane = TOPIC_COLORS[index % TOPIC_COLORS.length];
    const left = Math.max(0, Math.min(99.5, (timestamp(block.start_ts) - first) / span * 100));
    const width = Math.max(0.5, Math.min(100 - left, (timestamp(block.end_ts) - timestamp(block.start_ts)) / span * 100));
    const title = block.topic_title || "未关联主题";
    const label = escapeHtml(title);
    const titleState = TITLE_STATUS[block.title_status];
    const session = !selectedUmo && block.session_id ? `<small>会话 ${escapeHtml(redactId(block.session_id))}</small>` : "";
    return `<div class="gantt-label lane-${lane}"><span>${label}${titleState ? `<small>${escapeHtml(titleState)}</small>` : ""}${session}</span></div><div class="gantt-track"><button type="button" class="replay-block lane-${lane}" data-index="${index}" style="left:min(${left}%, calc(100% - 84px));width:clamp(84px, ${width}%, 100%)" title="${label}" aria-label="${escapeHtml(`${title} · ${formatTs(block.start_ts)} · 查看详情`)}" aria-haspopup="dialog" aria-pressed="false"><span class="scene-reason">${label}</span></button></div>`;
  }).join("")}</div>`;
  selectBlock(-1, true);

}

async function refresh({ automatic = false } = {}) {
  if (automatic && (document.hidden || pendingRefreshes || els.detailDialog.open || dirtyAnnotationCount())) return;
  const revision = ++refreshRevision;
  if (!automatic) els.sessionDecision.hidden = true;
  pendingRefreshes += 1;
  try {
    const params = {};
    if (selectedUmo) params.umo = selectedUmo;
    if (temporaryRevealContent) params.show_content = "1";
    const data = await apiGet("replay", params);
    if (revision !== refreshRevision) return;
    if (automatic && (els.detailDialog.open || dirtyAnnotationCount())) return;
    if (!await confirmDiscardAnnotations()) return;
    if (revision !== refreshRevision) return;
    online = true;
    setLink(els, true, tr("已连接"));
    fillSessionSelect(els.sessionSelect, data.sessions || [], selectedUmo);
    if (selectedUmo !== els.sessionSelect.value) {
      selectedUmo = els.sessionSelect.value;
      storageSet(UMO_KEY, selectedUmo);
      writeSharedScope(selectedUmo);
    }
    els.sessionDecision.hidden = !selectedUmo;
    updateRedactionBanner(data);
    renderRail(data, true);
  } catch (err) {
    if (revision !== refreshRevision) return;
    online = false;
    setLink(els, false, friendlyError(err, tr("离线")));
    if (automatic) return;
    if (dirtyAnnotationCount()) return;
    els.replayRail.innerHTML = "";
    blocks = [];
    replayData = null;
    for (const id of ["summaryTopics", "summaryMessages", "summaryDecisions"]) document.getElementById(id).textContent = "—";
    setText(els.railEmpty, msg("回放暂时不可用，请检查连接后刷新。"));
    selectBlock(-1, true);
    els.railCounts.textContent = "主题 —";
    els.railEmpty.classList.remove("hidden");
    setText(els.blockDetail, msg("回放暂时不可用，请稍后刷新。"));
  } finally {
    pendingRefreshes -= 1;
  }
}

window.addEventListener("dynamics-scopechange", async event => {
  const next = String(event.detail?.umo || "").trim();
  if (next === selectedUmo) return;
  const previous = selectedUmo;
  if (!await confirmDiscardAnnotations()) {
    window.DynamicsUI?.setSharedScope?.(previous, {emit: false, syncUrl: false});
    return;
  }
  ++refreshRevision;
  ++annotationRevision;
  await selectBlock(-1, true);
  selectedUmo = next;
  els.sessionSelect.value = next;
  storageSet(UMO_KEY, next);
  void refresh();
});

function updateRedactionBanner(data) {
  if (!els.replayRedactionBanner) return;
  const redacted = Boolean(data?.topic_content_redacted);
  const revealedTemp = Boolean(data?.temporary_reveal) || temporaryRevealContent;
  els.replayRedactionBanner.classList.toggle("hidden", !redacted && !revealedTemp);
  if (revealedTemp) {
    if (els.replayRedactionTitle) els.replayRedactionTitle.textContent = "已临时解密查看本次回放原文";
    if (els.replayRedactionDesc) els.replayRedactionDesc.textContent = "仅当前管理员会话可见，刷新页面或点击右侧按钮即可恢复默认脱敏状态。";
    if (els.btnToggleTemporaryReveal) els.btnToggleTemporaryReveal.textContent = "恢复脱敏视图";
  } else {
    if (els.replayRedactionTitle) els.replayRedactionTitle.textContent = "当前处于隐私脱敏模式";
    if (els.replayRedactionDesc) els.replayRedactionDesc.textContent = "默认不展示群友原文与真实账号 ID。如需排障，管理员可临时解密查看本次会话回放（仅作用于当前页面，不改全局配置）。";
    if (els.btnToggleTemporaryReveal) els.btnToggleTemporaryReveal.textContent = "管理员临时解密查看";
  }
}

async function runDryRunSimulation() {
  if (!els.btnRunDryRun || !els.dryRunResult) return;
  const text = String(els.dryRunText?.value || "").trim();
  const messageId = document.getElementById("dryRunMessageId").value.trim();
  if (messageId && !selectedUmo) {
    els.dryRunStatus.textContent = "请先选择历史消息所在的会话。";
    return;
  }
  if (!messageId && !text) {
    if (els.dryRunStatus) els.dryRunStatus.textContent = "请先输入一条要试跑的模拟消息文本。";
    return;
  }
  const overrides = {};
  if (els.dryRunPresence?.value) overrides.presence_knob = els.dryRunPresence.value;
  if (els.dryRunThreshold?.value !== "" && els.dryRunThreshold?.value != null) {
    const n = Number(els.dryRunThreshold.value);
    if (Number.isFinite(n)) overrides.reply_probability_threshold = n;
  }
  if (els.dryRunBackend?.value) overrides.decision_backend = els.dryRunBackend.value;
  if (els.dryRunShadow?.value === "true") overrides.shadow_mode = true;
  if (els.dryRunShadow?.value === "false") overrides.shadow_mode = false;

  const requestedSession = selectedUmo;
  els.dryRunResult.replaceChildren();
  els.btnRunDryRun.disabled = true;
  if (els.dryRunStatus) els.dryRunStatus.textContent = "正在干跑对比…";
  try {
    const res = await apiPost("dry_run", {
      session_key: selectedUmo || "",
      text: messageId ? "" : text,
      msg_id: messageId,
      wake_kind: els.dryRunWake?.value || "ambient",
      draft_overrides: overrides,
    });
    if (requestedSession !== selectedUmo || messageId !== document.getElementById("dryRunMessageId").value.trim()) {
      els.dryRunStatus.textContent = "会话或消息已切换，请重新查询。";
      return;
    }
    const base = res.baseline || {};
    if (messageId) {
      const past = res.historical || {};
      const rule = base.recipient_rule;
      const local = res.local_admission;
      const reasons = {cooling:"深度冷却",energy:"能量不对称",private:"私密话题",gate_veto:"群聊门控否决",
        arbiter_veto:"仲裁未放行",arbiter_pass:"仲裁放行",idle_exception:"明确请求",proactive:"允许补位",rhythm:"作息许可"};
      const admitted = past.admitted === true ? "允许" : past.admitted === false ? "否决" : "无记录";
      const rows = [
        ["历史放行", admitted + (past.branch ? " · " + past.branch : "")],
        ["合并前规则重算", typeof local?.allowed === "boolean"
          ? (local.allowed ? "允许" : "否决") + " · " + (reasons[local.reason] || "已有记录")
          : "缺少当时的门控输入"],
        ["送达记录", past.outcome || "没有可核验的回执"],
        ["对象规则", rule ? rule.rule + (rule.targeted ? " · 指向机器人" : " · 未指向机器人") : "缺少可重算的对象证据"],
        ["当前接管", res.control?.summary || "无法确认"],
      ];
      els.dryRunResult.replaceChildren(...rows.map(([label, value]) => {
        const line = document.createElement("p");
        line.className = "ops-note";
        line.textContent = label + " · " + value;
        return line;
      }));
      els.dryRunResult.classList.remove("hidden");
      els.dryRunStatus.textContent = base.source === "missing_trace" ? "当前会话没有可用记录。" :
        "历史输入不完整，无法重算整轮决策。历史放行不代表已发送。";
      return;
    }
    const draft = res.draft || {};
    const diffs = Array.isArray(res.param_diffs) ? res.param_diffs : [];
    const renderSide = (title, side) => `
      <div class="dry-run-col">
        <strong>${escapeHtml(title)}</strong>
        <p class="ops-note">结论：<b>${escapeHtml(side.effective_delivery || side.action || "—")}</b>（动作 ${escapeHtml(side.action || "—")}）</p>
        <p class="ops-note">原因：${escapeHtml(side.reason_code || "—")} · 概率 ${side.join_probability != null ? Math.round(side.join_probability * 100) + "%" : "—"} / 门槛 ${Math.round((side.join_threshold || 0) * 100)}%</p>
        <p class="ops-note">分寸：${escapeHtml(side.presence_label || side.presence_knob || "—")} · 后端：${escapeHtml(side.decision_backend || "—")}</p>
      </div>`;
    els.dryRunResult.innerHTML =
      renderSide("旧问卷 · 当前参数", base) +
      renderSide("旧问卷 · 草稿参数", draft) +
      `<p class="ops-note">${res.outcome_changed ? "⚠️ 判定结果已变化" : "✅ 判定结果一致"}${diffs.length ? " · 参数差异：" + escapeHtml(diffs.map(d => `${d.key}: ${d.baseline} → ${d.draft}`).join(" / ")) : ""}</p>`;
    els.dryRunResult.classList.remove("hidden");
    if (els.dryRunStatus) els.dryRunStatus.textContent = "合成问卷对比完成。结果不能预测统御实际发言。";
  } catch (err) {
    if (els.dryRunStatus) els.dryRunStatus.textContent = friendlyError(err, "干跑对比失败，请稍后重试。");
  } finally {
    els.btnRunDryRun.disabled = false;
  }
}

async function boot() {
  renderNav("replay");
  els.sessionDecision.addEventListener("click", () => {
    if (selectedUmo && selectedUmo === els.sessionSelect.value) {
      void navigateToPluginPage("sovereign", els.sessionDecision);
    }
  });
  document.getElementById("btnOpenParticipation").addEventListener("click", () => { storageSet("cd_console_next_view", "policy"); void navigateToPluginPage("console"); });
  document.getElementById("topicSearch").addEventListener("input", () => { if (replayData) renderRail(replayData); });
  document.getElementById("decisionFilter").addEventListener("change", () => { if (replayData) renderRail(replayData); });
  const markDirty = event => {
    if (event.target.matches('[data-recipient]')) event.target.dataset.edited = "true";
    const row = event.target.closest(".annotation-row");
    if (row) markAnnotationDirty(row);
  };
  annotationMessages.addEventListener("input", markDirty);
  annotationMessages.addEventListener("change", event => {
    markDirty(event);
    if (!event.target.matches("[data-target]")) return;
    const row = event.target.closest(".annotation-row");
    row.querySelector("[data-error]").value = event.target.value === "UNKNOWN" ? "premature_assignment" : event.target.value === "NEW" ? "topic_merge" : "wrong_assignment";
  });
  annotationMessages.addEventListener("click", async event => {
    const button = event.target.closest("[data-annotate]");
    if (!button || button.disabled) return;
    const row = button.closest(".annotation-row");
    const binding = annotationBindings.get(row) || {};
    const { block, message } = binding;
    if (!message) return;
    const editVersion = row.dataset.editVersion;
    const expected = row.querySelector("[data-target]").value;
    const error = expected === "UNREVIEWED" ? "unreviewed" : row.querySelector("[data-error]").value;
    const revision = annotationRevision;
    button.disabled = true;
    try {
      if (!annotationData) throw new Error("请先等待标注加载完成。");
      if (typeof binding.expectedRevision !== "string") throw new Error("标注版本未加载，请刷新后重新确认。");
      const saved = await apiPost("topic_annotations", { session_key: block.session_id, msg_id: message.msg_id, expected_topic: expected, error_type: error, ...recipientValues(row), expected_revision: binding.expectedRevision });
      if (revision !== annotationRevision) return;
      binding.expectedRevision = saved.revision;
      const data = await apiGet("topic_annotations", { session_key: block.session_id });
      if (revision !== annotationRevision) return;
      applyAnnotationData(data, block);
      // The reload above is async; clear the dirty mark first so the guard does
      // not fire on a block switch that happens right after a successful save.
      if (row.dataset.editVersion === editVersion) {
        delete row.dataset.dirty;
        row.querySelectorAll('[data-recipient]').forEach(input => delete input.dataset.edited);
      }
      if (!row.querySelector("[data-saved-annotation]").textContent) {
        setText(row.querySelector("[data-saved-annotation]"), msg("已保存标注。"));
      }
      setText(annotationStatus, msg(row.dataset.dirty ? "已保存提交时的标注；后续修改尚未保存。" : "已保存标注。"));

    } catch (err) {
      if (revision === annotationRevision) {
        annotationStatus.textContent = friendlyError(err, "标注保存失败，请稍后重试。");
      }
    } finally { button.disabled = false; }
  });
  document.getElementById("btnExportAnnotations").addEventListener("click", () => {
    if (!annotationData) { setText(annotationStatus, msg("请先等待标注加载完成。")); return; }
    const blob = new Blob([JSON.stringify(annotationData, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url; link.download = "topic-annotations.json"; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  try {
    await readyBridge();
  } catch {
    /* bridge may still work for api calls */
  }
  els.sessionSelect.addEventListener("change", async () => {
    if (!await confirmDiscardAnnotations()) {
      els.sessionSelect.value = selectedUmo;
      return;
    }
    selectBlock(-1, true);
    selectedUmo = els.sessionSelect.value || "";
    ++annotationRevision;
    storageSet(UMO_KEY, selectedUmo);
    writeSharedScope(selectedUmo);
    void refresh();
  });
  if (els.btnOpenSceneModal) {
    els.btnOpenSceneModal.addEventListener("click", async () => {
      const idx = Number(els.btnOpenSceneModal.dataset.inspectIndex ?? -1);
      if (idx >= 0 && blocks[idx]) {
        if (await selectBlock(idx) === false) return;
        els.detailDialog.showModal();
      }
    });
  }
  els.replayRail.addEventListener("click", async (event) => {
    const btn = event.target.closest(".replay-block");
    if (!btn) return;
    if (await selectBlock(Number(btn.getAttribute("data-index"))) === false) return;
    els.detailDialog.showModal();
  });
  els.btnCloseDetail.addEventListener("click", async () => {
    if (!await confirmDiscardAnnotations()) return;
    els.detailDialog.close();
  });
  els.detailDialog.addEventListener("cancel", async (event) => {
    event.preventDefault();
    if (await confirmDiscardAnnotations()) els.detailDialog.close();
  });
  let navigationDiscardConfirmed = false;
  window.SovereignBeforeNavigate = async () => {
    if (!await confirmDiscardAnnotations()) return false;
    navigationDiscardConfirmed = true;
    setTimeout(() => { navigationDiscardConfirmed = false; }, 1000);
    return true;
  };
  window.addEventListener("beforeunload", (event) => {
    if (navigationDiscardConfirmed || !dirtyAnnotationCount()) return;
    event.preventDefault();
    event.returnValue = "";
  });
  els.btnRefresh.addEventListener("click", () => void refresh());
  if (els.btnToggleTemporaryReveal) {
    els.btnToggleTemporaryReveal.addEventListener("click", async () => {
      if (!temporaryRevealContent) {
        const ok = await window.DynamicsUI.confirm(msg("临时解密查看仅对当前管理员页面生效，不会修改全局脱敏设置。确认继续？"));
        if (!ok) return;
      }
      temporaryRevealContent = !temporaryRevealContent;
      void refresh();
    });
  }
  if (els.btnRunDryRun) {
    els.btnRunDryRun.addEventListener("click", () => void runDryRunSimulation());
  }
  await refresh();
  const refreshTimer = setInterval(() => void refresh({ automatic: true }), 5000);
  window.addEventListener("pagehide", () => clearInterval(refreshTimer), { once: true });
}

boot();
