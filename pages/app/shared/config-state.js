// Model availability belongs to the running control chain, even when a draft changes its mode.
export const STAGE_LABELS = { jev: "Jev 意图判断", planner: "Planner 建议", logic: "Logic 推理" };
export const stageKey = stage => "sovereign_" + stage + "_provider_id";
export const usesStageModels = control => control?.legacy_models === false ||
  (control?.legacy_models == null && Array.isArray(control?.stages));

export function activeStages(control) {
  if (!usesStageModels(control) || !Array.isArray(control.stages)) return [];
  return [...new Set(control.stages.filter(stage => Object.hasOwn(STAGE_LABELS, stage)))];
}

export function invalidStageModels(keys, value, providers) {
  if (!providers.loaded) return [];
  return keys.filter(key => {
    const id = String(value(key) ?? "").trim();
    return id && !providers.chat.some(row => row.id === id && !row.systemone && !row.decision);
  });
}

export function groupNumber(id) {
  return /^.+:GroupMessage:([^:]+)$/.exec(id)?.[1] || id;
}

// A bare exclusion applies across platforms. An explicit UMO never excludes another known UMO.
export function excludedGroup(exclusions, id) {
  if (exclusions.has(id) || exclusions.has(groupNumber(id))) return true;
  // Without a platform we cannot safely send a bare target that may resolve to an excluded UMO.
  return !id.includes(":") && [...exclusions].some(item => groupNumber(item) === id);
}

export function groupTargets(selected, exclusions, rows) {
  const excluded = new Set(exclusions);
  const byGroup = new Map();
  for (const row of rows) {
    const umo = String(row.umo || row.session_key || "").trim();
    const gid = String(row.group_id || groupNumber(umo)).trim();
    if (!gid) continue;
    if (!byGroup.has(gid)) byGroup.set(gid, new Set());
    if (umo && umo !== gid) byGroup.get(gid).add(umo);
  }
  const targets = new Set();
  for (const id of selected ?? byGroup.keys()) {
    if (!id || excluded.has(id)) continue;
    const candidates = byGroup.get(id);
    for (const candidate of candidates?.size ? candidates : [id]) {
      if (!excludedGroup(excluded, candidate)) targets.add(candidate);
    }
  }
  return [...targets];
}

export function applicationStatus(panel = {}) {
  const keys = list => Array.isArray(list) ? list.filter(key => typeof key === "string") : [];
  const mismatches = new Set(keys(panel.mismatches));
  const reload = new Set(Array.isArray(panel.pending_reload) ? keys(panel.pending_reload)
    : [...mismatches].filter(key => key.startsWith("sovereign_")));
  const pending = new Set([...reload, ...mismatches]);
  const applied = new Set(keys(panel.applied_keys).filter(key => !pending.has(key)));
  return { pending, reload, applied, reasons: panel.pending_reasons || {} };
}

// A resolved bridge call can still carry a failure, an uncertain commit or
// a runtime-only result. Legacy hosts return the panel without status flags.
export function requireConfigReceipt(panel, updates) {
  if (panel?.persistence_uncertain === true) {
    throw new Error("保存结果待核对，请重新读取配置并检查持久化状态。");
  }
  if (panel?.saved === false && panel.persisted !== false) {
    throw new Error("配置未保存，请重新读取后核对。");
  }
  const returned = key => Object.hasOwn(panel?.stored ?? {}, key);
  if (!panel || (panel.saved !== true && typeof panel.persisted !== "boolean" &&
      !Object.keys(updates).every(returned))) {
    throw new Error("未收到完整保存回执，结果待核对，请重新读取配置。");
  }
}

export function applicationSummary(panel, prefix) {
  const { pending, reload, applied } = applicationStatus(panel);
  const parts = [panel?.persisted === false ? "宿主未提供持久化保存，仅本次运行有效" : prefix];
  if (applied.size) parts.push(`已应用 ${applied.size} 项`);
  if (reload.size) parts.push(`${reload.size} 项待重载`);
  if (pending.size > reload.size) parts.push(`${pending.size - reload.size} 项与运行值不一致`);
  return parts.join(" · ");
}
