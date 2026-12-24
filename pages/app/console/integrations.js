/** Display only known inventory identifiers and states. Never echo provider payloads. */
const $ = (id) => document.getElementById(id);
const COMPANIONS = [
  ["fish_heart", "鱼的心", "公开情绪与作息"],
  ["livingmemory", "LivingMemory", "长期记忆召回与反思由宿主原生钩子调度"],
  ["visual_media", "视觉工坊", "表情、图片与生图"],
];
const INTERNAL = [
  ["learning", "学习", "表达与社交学习"],
  ["horizons", "见闻", "见闻素材"],
  ["world", "世界", "角色与世界设定"],
];
const STATES = {
  ready: "已就绪", disabled: "已停用", missing: "未发现", loading: "初始化中",
  partial: "接口不完整", conflict: "实例冲突", error: "读取失败", unknown: "状态未知",
};

function el(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function inventoryRows(catalog, rows) {
  return catalog.map(([id, name, role]) => {
    const matches = Array.isArray(rows) ? rows.filter(row => row?.id === id) : [];
    const value = matches.length === 1 ? matches[0].state : null;
    const state = matches.length > 1 ? "conflict"
      : typeof value === "string" && Object.hasOwn(STATES, value) ? value : "unknown";
    return {id, name, role, state};
  });
}

function card({id, name, role, state}) {
  const node = el("article", "inventory-card");
  node.dataset.integration = id;
  node.dataset.state = state;
  const badge = el("span", "integration-badge", STATES[state]);
  badge.dataset.state = state === "ready" ? "connected"
    : ["partial", "conflict", "error"].includes(state) ? "degraded"
    : ["disabled", "missing"].includes(state) ? "missing" : "unknown";
  node.append(el("h4", "", name), badge, el("p", "ops-note", role));
  return node;
}

export function renderIntegrations(snapshot, enabled) {
  const valid = snapshot?.schema_version === 1;
  const peers = inventoryRows(COMPANIONS, valid ? snapshot.companions : null);
  const modules = inventoryRows(INTERNAL, valid ? snapshot.internal : null);
  const owner = {
    id: "sovereign", name: "对话主控", role: "群聊接管与回复调度",
    state: enabled === true ? "ready" : enabled === false ? "disabled" : "unknown",
  };
  const rows = [owner, ...peers, ...modules];
  const ready = items => items.filter(row => row.state === "ready").length;
  const count = items => items.every(row => row.state === "unknown") ? "—" : ready(items) + " / " + items.length;
  const status = $("integrationStatus");
  const unknown = [...peers, ...modules].every(row => row.state === "unknown");
  const degraded = rows.some(row => ["partial", "conflict", "error"].includes(row.state));
  status.dataset.state = unknown ? "unknown" : degraded ? "degraded"
    : ready(rows) === rows.length ? "connected" : "missing";
  status.textContent = unknown ? "暂无清单" : degraded ? "需要检查"
    : ready(rows) === rows.length ? "全部就绪" : "部分未就绪";
  $("integrationOwner").textContent = STATES[owner.state];
  $("integrationProviderCount").textContent = count(peers);
  $("integrationCount").textContent = count(modules);
  $("integrationProviders").replaceChildren(...[owner, ...peers].map(card));
  $("integrationInternal").replaceChildren(...modules.map(card));
  $("statPartner").textContent = count(peers);
  $("statPartnerHint").textContent = unknown ? "尚未取得插件清单"
    : peers.map(row => row.name + " · " + STATES[row.state]).join(" / ");
}

const DECISION_STATES = {
  available: "已就绪",
  configured: "已配置 · 尚未调用",
  disabled: "未启用",
  missing: "未配置",
};

// The two named layers answer the same typed questions through interchangeable
// transports, so one card describes either and only the naming differs. Each
// `payload[<layer>]` carries that layer's own endpoint and counters, while its
// `backend` names whichever layer is currently selected.
const DECISION_BACKENDS = { jev: {label: "Jev 决策模型", who: "所选 Jev / System One 模型"},
  llm: {label: "普通 LLM 参与决策", who: "所选普通聊天模型"} };

/** The decision layer's own status: which backend decides, and how it has answered. */
export function renderDecisionLayer(layer) {
  const panel = $("integrationPanel");
  if (!panel) return;
  let section = $("decisionLayer");
  if (!section) {
    section = el("section", "integration-registry");
    section.id = "decisionLayer";
    panel.append(section);
  }
  const data = layer != null && typeof layer === "object" ? layer : {};
  const backend = Object.hasOwn(DECISION_BACKENDS, data.backend) ? DECISION_BACKENDS[data.backend] : null;
  const status = String(data.status || "");
  const note = layer == null
    ? "尚未取得决策层诊断；连接恢复后自动更新。"
    : backend
      ? `在线决策使用 ${backend.who}；回复正文由回复模型生成。服务失败时采用本地保守计划。`
      : "没有可确认的决策模型；请检查配置页和运行日志。";
  const stateText = status === "degraded"
    ? `降级中（${/^[A-Za-z0-9_.:-]{1,64}$/.test(data.error_code || "") ? data.error_code : "未知原因"}）`
    : DECISION_STATES[status] || "状态未知";
  const model = String(data.model || "");
  const served = String(data.served_model || "");
  const rows = [
    ["后端", backend ? backend.label : "未确认"],
    ["状态", layer == null ? "—" : stateText],
    ["端点", String(data.endpoint_host || "") || "—"],
    ["模型", [model, served && served !== model ? `实答 ${served}` : ""].filter(Boolean).join(" · ") || "—"],
    ["调用", layer == null ? "—" : `${Number(data.calls) || 0} 次 · 失败 ${Number(data.failures) || 0} 次`],
    ["请求 ID", String(data.request_id || "") || "—"],
    ["置信度门槛", layer != null && Number.isFinite(Number(data.min_confidence)) ? String(data.min_confidence) : "—"],
  ];
  section.replaceChildren(el("h3", "", "决策层"), el("p", "ops-note", note));
  rows.forEach(([name, value]) => {
    const row = el("p", "ops-note");
    row.append(el("strong", "", name), document.createTextNode(` · ${value}`));
    section.append(row);
  });
}
