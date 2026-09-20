import type { components } from "../api/schema.generated";
import { blankFramework, type BranchDraft, type FrameworkKey } from "./frameworkState";
export type OwnedSelection = components["schemas"]["FactorExperimentSelection-Input"];
export type OwnedChain = components["schemas"]["FactorSignalChain"];
export type OwnedBranch = Omit<BranchDraft, "signals"> & {signals: OwnedChain};
export interface OwnedWorkspace {
  version: 1; investment: OwnedSelection["investment"]; editing: FrameworkKey;
  branches: Record<FrameworkKey, OwnedBranch>; start: string; end: string; maximumAge: number;
}
export const OWNED_WORKSPACE_KEY = "MigratoryBird:v026:factor-workspace";
export function blankOwned(): OwnedWorkspace {
  const base = blankFramework();
  const branch = (key: FrameworkKey): OwnedBranch => ({...base.branches[key], signals: {
    factors: [], model: base.branches[key].signals.model, model_dimension_keys: [],
    dimension_policy: "catalog_v026", output: key === "timing" ? "market_scalar" : "investment_security",
  }});
  return {version: 1, investment: base.investment, editing: "cross_sectional",
    branches: {cross_sectional: branch("cross_sectional"), timing: branch("timing")},
    start: "", end: "", maximumAge: 10};
}
export function readOwned(): OwnedWorkspace | null {
  const raw = sessionStorage.getItem(OWNED_WORKSPACE_KEY);
  if (!raw) return blankOwned();
  try {
    const s = JSON.parse(raw) as OwnedWorkspace;
    if (s.version !== 1 || !s.investment?.selection || !["cross_sectional", "timing"].includes(s.editing)
      || ![s.branches?.cross_sectional, s.branches?.timing].every(b => b?.signals?.model && Array.isArray(b.signals.factors) && typeof b.signals.output === "string" && Array.isArray(b.frequencies) && b.rule)) return null;
    return s;
  } catch { return null; }
}
export function ownedSelection(state: OwnedWorkspace): OwnedSelection {
  const branches: OwnedSelection["branches"] = [];
  for (const key of ["cross_sectional", "timing"] as const) {
    const b = state.branches[key];
    if (!b.enabled) continue;
    const keys = b.signals.factors.map(f => f.signal_key);
    const order = b.signals.model.ordered_signal_keys;
    const stableOrder = order.length === keys.length && order.every(k => keys.includes(k)) ? order : keys;
    const common = {signals: {...b.signals, model: {...b.signals.model, ordered_signal_keys: stableOrder}}, frequencies: b.frequencies};
    branches.push(key === "cross_sectional" ? {...common, framework: key, top_k: b.topK, holding_buffer_rank: b.bufferEnabled ? b.bufferRank : null, allocation: "equal_weight_selected"} : {...common, framework: key, rule: b.rule, triggered_target_exposure_percent: b.exposure, neutral_target_exposure_percent: 100});
  }
  return {schema_version: "v0.26.framework_experiment.v1", investment: state.investment, branches,
    execution: {composition: "latest_base_target_times_exposure", independent_timing_base: "equal_weight_eligible_investments_at_decision", simultaneous_update: "apply_both_then_net_once", execution: "next_legal_investment_session_open", cash: "zero_return_no_leverage", blocked_execution: "preserve_frozen_scale_buy_increments_retry_until_superseded"}};
}
export function applyMigrated(selection: OwnedSelection): OwnedWorkspace {
  const state = blankOwned();
  state.investment = selection.investment;
  state.branches.cross_sectional.enabled = false;
  for (const b of selection.branches) {
    const old = state.branches[b.framework];
    state.branches[b.framework] = {...old, enabled: true, signals: b.signals, frequencies: b.frequencies,
      ...(b.framework === "cross_sectional" ? {topK: b.top_k, bufferEnabled: b.holding_buffer_rank != null, bufferRank: b.holding_buffer_rank ?? undefined}
        : {rule: b.rule, exposure: Number(b.triggered_target_exposure_percent)})};
  }
  return state;
}
