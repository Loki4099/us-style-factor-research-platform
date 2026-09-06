import { expect, test } from "vitest";

import type { ResearchMethods } from "../api/client";
import {
  DEFAULT_RESEARCH_WORKSPACE_STATE,
  transitionResearchWorkspace,
  validateResearchWorkspace,
  type ResearchWorkspaceCatalog,
  type ResearchWorkspaceState,
} from "../research/workspaceState";

const methods: ResearchMethods = {
  contract_version: "0.24.0",
  models: [
    {
      family_key: "ridge_cross_sectional_regression",
      name: "Ridge",
      execution_mode: "supervised",
      minimum_inputs: 1,
      maximum_inputs: 256,
      parameter_preset_keys: ["ridge_alpha1"],
      target_keys: ["forward_rank_h21"],
      training_preset_keys: ["expanding_daily_ridge_alpha1_standardized_v2"],
    },
    {
      family_key: "single_signal_identity",
      name: "Single signal",
      execution_mode: "deterministic",
      minimum_inputs: 1,
      maximum_inputs: 1,
      parameter_preset_keys: [],
      target_keys: [],
      training_preset_keys: [],
    },
  ],
  strategies: [
    {
      family_key: "cross_section_rank_top_k",
      variant_key: "cross_section_rank_top_k_large_cap",
      name: "Stock top-k",
      decision_schedule_keys: ["weekly", "monthly"],
    },
    {
      family_key: "cross_section_rank_top_k",
      variant_key: "cross_section_rank_top_k_etf",
      name: "ETF top-k",
      decision_schedule_keys: ["weekly", "monthly"],
    },
  ],
  strategy_presets: [
    {
      strategy_variant_key: "cross_section_rank_top_k_large_cap",
      preset_key: "k10",
      name: "K10",
      description: "stock",
    },
    {
      strategy_variant_key: "cross_section_rank_top_k_etf",
      preset_key: "k2",
      name: "K2",
      description: "etf",
    },
  ],
  defenses: [{
    variant_key: "rsp_spy63_relative_strength_defense",
    name: "RSP/SPY63",
    research_status: "exploratory",
  }],
};

const stockCatalog: ResearchWorkspaceCatalog = {
  methods,
  activationChannels: [
    { activationChannel: "research_us_stock_sp500_historical", assetType: "stock" },
    { activationChannel: "research_us_etf_exact20", assetType: "etf" },
  ],
  availableFactorIds: ["core.total_return.w20", "shared.factor"],
};

test("a compatible Model change preserves upstream Factors and Strategy while clearing invalid axes", () => {
  const result = transitionResearchWorkspace(
    DEFAULT_RESEARCH_WORKSPACE_STATE,
    { type: "select_model", familyKey: "single_signal_identity" },
    stockCatalog,
  );

  expect(result.state.selectedFactorIds).toEqual(["core.total_return.w20"]);
  expect(result.state.strategyVariantKey).toBe("cross_section_rank_top_k_large_cap");
  expect(result.state.targetKey).toBeNull();
  expect(result.state.trainingPresetKey).toBeNull();
  expect(result.changes.map((item) => item.code)).toEqual([
    "target_cleared",
    "training_preset_cleared",
  ]);
  expect(validateResearchWorkspace(result.state, stockCatalog)).toEqual([]);
});

test("an Asset Pool change preserves shared factors and clears incompatible downstream state", () => {
  const state: ResearchWorkspaceState = {
    ...DEFAULT_RESEARCH_WORKSPACE_STATE,
    selectedFactorIds: ["shared.factor", "stock.only"],
    defenseVariantKey: "rsp_spy63_relative_strength_defense",
  };
  const etfCatalog: ResearchWorkspaceCatalog = {
    ...stockCatalog,
    availableFactorIds: ["shared.factor", "etf.only"],
  };
  const changed = transitionResearchWorkspace(
    state,
    { type: "select_asset_pool", activationChannel: "research_us_etf_exact20" },
    etfCatalog,
  );

  expect(changed.state.selectedFactorIds).toEqual(["shared.factor"]);
  expect(changed.state.modelFamilyKey).toBe(state.modelFamilyKey);
  expect(changed.state.strategyVariantKey).toBe("");
  expect(changed.state.strategyPresetKey).toBe("");
  expect(changed.state.schedules).toEqual([]);
  expect(changed.state.defenseVariantKey).toBe("none");
  expect(changed.changes.map((item) => item.code)).toEqual([
    "factors_removed_for_asset_pool",
    "strategy_cleared_for_asset_pool",
    "strategy_preset_cleared",
    "schedules_cleared",
    "defense_cleared",
  ]);
  expect(validateResearchWorkspace(changed.state, etfCatalog).map((item) => item.code))
    .toEqual(["strategy_is_unknown_or_incompatible"]);
});

test("an incompatible input count remains explicit and cannot produce a runnable state", () => {
  const state: ResearchWorkspaceState = {
    ...DEFAULT_RESEARCH_WORKSPACE_STATE,
    selectedFactorIds: ["core.total_return.w20", "shared.factor"],
    modelFamilyKey: "single_signal_identity",
    targetKey: null,
    trainingPresetKey: null,
  };
  expect(validateResearchWorkspace(state, stockCatalog).map((item) => item.code))
    .toContain("model_input_count_is_outside_contract");
});
