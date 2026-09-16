import type { FrameworkSelection } from "../api/client";
import type { components } from "../api/schema.generated";

export type FrameworkKey = "cross_sectional" | "timing";
export type Frequency = "daily" | "weekly" | "monthly";
export type Chain = components["schemas"]["SignalChain"];
export interface BranchDraft {
  enabled: boolean;
  signals: Chain;
  frequencies: Frequency[];
  topK: number;
  bufferEnabled?: boolean;
  bufferRank?: number;
  exposure: number;
  rule: components["schemas"]["TimingRule-Input"];
}
export interface FrameworkWorkspace {
  schemaVersion: 3;
  investment: FrameworkSelection["investment"];
  editing: FrameworkKey;
  branches: Record<FrameworkKey, BranchDraft>;
  start: string;
  end: string;
  maximumAge: number;
  taskIds: string[];
}
export const FRAMEWORK_SESSION_KEY = "MigratoryBird:framework-workspace";
export const LEGACY_BROWSER_KEY = "MigratoryBird-v0.24:browser-session";

function branch(timing: boolean): BranchDraft {
  return {
    enabled: !timing, frequencies: ["weekly", "monthly"], topK: 3, exposure: 50,
    signals: { sources: [], factors: [], model: {family_key: "flat_equal_weight_mean", ordered_signal_keys: [], parameter_preset_key: null, training_preset_key: null, target_key: null},
      output: timing ? {axis: "portfolio_scalar", method: "single_subject"} : {axis: "investment_security", method: "same_security_identity"}},
    rule: {method: "expanding_percentile_hysteresis", minimum_reference_observations: 252, entry_percentile: "0.8", exit_percentile: "0.6", risk_map: 1, first_ready_policy: "neutral", reference_frequency: "daily", reference_policy: "finite_observations_strictly_before_current", percentile_tie_policy: "historical_less_than_or_equal", pre_ready_state: "neutral", post_ready_missing_state: "carry_last_valid"},
  };
}
export function blankFramework(): FrameworkWorkspace {
  return {schemaVersion: 3, investment: {activation_channel: "", selection: {mode: "all_pool", subject_keys: []}}, editing: "cross_sectional", branches: {cross_sectional: branch(false), timing: branch(true)}, start: "", end: "", maximumAge: 10, taskIds: []};
}
export function hasPreviousResearch(): boolean {
  const current = sessionStorage.getItem(FRAMEWORK_SESSION_KEY);
  if (current) {
    try { return !isFramework(JSON.parse(current)); } catch { return true; }
  }
  try {
    const old = JSON.parse(sessionStorage.getItem(LEGACY_BROWSER_KEY) ?? "null");
    return !!(old?.researchWorkspace || old?.experimentDraft || old?.experimentTasks?.length);
  } catch { return true; }
}
function isFramework(value: unknown): value is FrameworkWorkspace {
  if (!value || typeof value !== "object") return false;
  const s = value as FrameworkWorkspace;
  const selectionValid = (v: FrameworkWorkspace["investment"]["selection"]) => v && ["all_pool", "subset"].includes(v.mode) && Array.isArray(v.subject_keys);
  return s.schemaVersion === 3 && ["cross_sectional", "timing"].includes(s.editing)
    && !!s.investment && selectionValid(s.investment.selection) && Array.isArray(s.taskIds)
    && [s.branches?.cross_sectional, s.branches?.timing].every(b => b && typeof b.enabled === "boolean"
      && Array.isArray(b.frequencies) && b.rule && b.signals?.model && b.signals?.output
      && Array.isArray(b.signals.factors) && Array.isArray(b.signals.sources)
      && b.signals.sources.every(src => selectionValid(src.selection)));
}
export function recoveryContent(): string {
  return sessionStorage.getItem(FRAMEWORK_SESSION_KEY) ?? sessionStorage.getItem(LEGACY_BROWSER_KEY) ?? "{}";
}
export function readFramework(): FrameworkWorkspace {
  try {
    const state = JSON.parse(sessionStorage.getItem(FRAMEWORK_SESSION_KEY) ?? "null") as FrameworkWorkspace | null;
    if (isFramework(state)) return state;
  } catch { /* Keep the stored content available for explicit recovery. */ }
  return blankFramework();
}
export function writeFramework(state: FrameworkWorkspace) {
  sessionStorage.setItem(FRAMEWORK_SESSION_KEY, JSON.stringify(state));
}
export function updateBranch(state: FrameworkWorkspace, key: FrameworkKey, patch: Partial<BranchDraft>): FrameworkWorkspace {
  return {...state, branches: {...state.branches, [key]: {...state.branches[key], ...patch}}};
}
export function frameworkSelection(state: FrameworkWorkspace): FrameworkSelection {
  const branches: FrameworkSelection["branches"] = [];
  for (const key of ["cross_sectional", "timing"] as const) {
    const b = state.branches[key];
    if (!b.enabled) continue;
    const common = {signals: {...b.signals, model: {...b.signals.model, ordered_signal_keys: b.signals.factors.map(f => f.signal_key)}}, frequencies: b.frequencies};
    branches.push(key === "cross_sectional" ? {...common, framework: key, top_k: b.topK, ...(b.bufferEnabled ? {holding_buffer_rank: b.bufferRank} : {}), allocation: "equal_weight_selected"} : {...common, framework: key, rule: b.rule, triggered_target_exposure_percent: b.exposure, neutral_target_exposure_percent: 100});
  }
  return {schema_version: "v0.25.framework_experiment.v1", investment: state.investment, branches, execution: {composition: "latest_base_target_times_exposure", independent_timing_base: "equal_weight_eligible_investments_at_decision", simultaneous_update: "apply_both_then_net_once", execution: "next_legal_investment_session_open", cash: "zero_return_no_leverage", blocked_execution: "preserve_frozen_scale_buy_increments_retry_until_superseded"}};
}
export function branchCount(state: FrameworkWorkspace) {
  const active = Object.values(state.branches).filter(b => b.enabled);
  return active.length ? active.reduce((n, b) => n * b.frequencies.length, 1) * 2 : 0;
}
export function frameworkBlockers(state: FrameworkWorkspace): string[] {
  const errors: string[] = [];
  if (!state.investment.activation_channel) errors.push("投资资产池尚未选择 / Select investments");
  if (state.investment.selection.mode === "subset" && !state.investment.selection.subject_keys.length) errors.push("投资资产至少选择一个 / Select an investment");
  if (!branchCount(state)) errors.push("至少启用一个策略，并选择频率 / Enable a framework and frequency");
  for (const [key, b] of Object.entries(state.branches)) {
    if (!b.enabled) continue;
    const label = key === "timing" ? "择时 Timing" : "横截面 Cross-section";
    if (!b.signals.sources.length || b.signals.sources.some(s => !s.activation_channel || (s.selection.mode === "subset" && !s.selection.subject_keys.length))) errors.push(`${label}：明确选择信号来源 / Choose signal sources`);
    if (b.signals.model.family_key === "single_signal_identity" && b.signals.factors.length > 1) errors.push(`${label}：单因子模型只能接收一个因子 / Single-signal model requires one factor`);
    if (key === "timing" && !(Number(b.rule.exit_percentile) >= 0 && Number(b.rule.entry_percentile) <= 1 && Number(b.rule.exit_percentile) < Number(b.rule.entry_percentile))) errors.push(`${label}：风险分位必须满足 0 ≤ 退出 < 进入 ≤ 1`);
    if (key === "timing" && (!Number.isInteger(b.rule.minimum_reference_observations) || b.rule.minimum_reference_observations < 1)) errors.push(`${label}：历史参考观察数必须为正整数`);
    if (!b.signals.factors.length) errors.push(`${label}：选择因子 / Choose factors`);
    if (!b.frequencies.length) errors.push(`${label}：选择频率 / Choose frequency`);
    if (key === "cross_sectional" && (!Number.isInteger(b.topK) || b.topK <= 0)) errors.push(`${label}：K 必须为正整数 / K must be a positive integer`);
    if (key === "cross_sectional" && b.bufferEnabled && (!Number.isInteger(b.bufferRank) || (b.bufferRank ?? 0) < b.topK)) errors.push(`${label}：缓冲排名上限必须为不小于 K 的整数 / Buffer rank must be an integer ≥ K`);
    if (key === "timing" && (!Number.isFinite(b.exposure) || b.exposure < 0 || b.exposure > 100)) errors.push(`${label}：仓位范围 0–100% / Exposure range 0–100%`);
  }
  return errors;
}
