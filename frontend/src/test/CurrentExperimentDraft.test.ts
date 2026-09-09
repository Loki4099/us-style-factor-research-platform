import { expect, test } from "vitest";

import type { ResearchMethods } from "../api/client";
import { buildCurrentExperimentDraft } from "../experiment/draft";
import type { ResearchWorkspaceState } from "../research/workspaceState";

const state: ResearchWorkspaceState = {
  schemaVersion: 2,
  activationChannel: "research_us_stock_sp500_historical",
  assetSelectionMode: "all_pool",
  selectedSecuritySids: [],
  selectedFactorIds: ["core.total_return.w20"],
  modelFamilyKey: "ridge_cross_sectional_regression",
  targetKey: "forward_rank_h21",
  trainingPresetKey: "expanding_daily_ridge_alpha1_standardized_v2",
  strategyVariantKey: "cross_section_rank_top_k_large_cap",
  strategyPresetKey: "k10",
  schedules: ["weekly", "monthly"],
  defenseVariantKey: "none",
};

const methods: ResearchMethods = {
  contract_version: "0.24.0",
  models: [{
    family_key: "ridge_cross_sectional_regression",
    name: "Ridge",
    execution_mode: "supervised",
    minimum_inputs: 1,
    maximum_inputs: 32,
    parameter_preset_keys: ["ridge_alpha1"],
    target_keys: ["forward_rank_h21"],
    training_preset_keys: ["expanding_daily_ridge_alpha1_standardized_v2"],
  }],
  strategies: [{
    variant_key: "cross_section_rank_top_k_large_cap",
    family_key: "cross_section_rank_top_k",
    name: "Large cap top-k",
    applicable_instrument_families: ["stock"],
    decision_schedule_keys: ["weekly", "monthly"],
  }],
  strategy_presets: [{
    strategy_variant_key: "cross_section_rank_top_k_large_cap",
    preset_key: "k10",
    name: "Top 10",
    description: "Top ten eligible stocks",
    target_k: 10,
  }],
  defenses: [],
};

test("Ridge uses one daily model and shares it across weekly and monthly schedules", () => {
  const draft = buildCurrentExperimentDraft(state, methods, [{
    definition_id: "core.total_return.w20",
    definition_kind: "asset_factor",
    taxonomy: { primary_dimension_key: "trend_momentum" },
  }], "stock");

  expect(draft.signals[0].transforms).toEqual([{ transform: "signed_view", direction: 1 }]);
  expect(draft.asset_selection).toEqual({ mode: "all_pool", security_sids: [] });
  expect(draft.models).toHaveLength(1);
  expect(draft.models[0]).toMatchObject({
    family_key: "ridge_cross_sectional_regression",
    target_key: "forward_rank_h21",
    training_preset_key: "expanding_daily_ridge_alpha1_standardized_v2",
  });
  expect(draft.strategies[0].schedules).toEqual(["monthly", "weekly"]);
});

test("unknown factor identity fails closed", () => {
  expect(() => buildCurrentExperimentDraft(state, methods, [], "stock")).toThrow(
    "current_experiment_factor_is_unknown:core.total_return.w20",
  );
});

test("a custom asset subset is canonicalized into the server draft", () => {
  const selectedSecuritySids = Array.from(
    { length: 10 },
    (_, index) => `00000000-0000-4000-8000-${String(index).padStart(12, "0")}`,
  ).reverse();
  const draft = buildCurrentExperimentDraft({
    ...state,
    assetSelectionMode: "subset",
    selectedSecuritySids,
  }, methods, [{
    definition_id: "core.total_return.w20",
    definition_kind: "asset_factor",
    taxonomy: { primary_dimension_key: "trend_momentum" },
  }], "stock");

  expect(draft.asset_selection).toEqual({
    mode: "subset",
    security_sids: [...selectedSecuritySids].sort(),
  });
});

test.each([
  [
    { targetKey: "unknown_target" },
    "current_experiment_model_target_is_not_supported",
  ],
  [
    { trainingPresetKey: "unknown_training" },
    "current_experiment_training_preset_is_not_supported",
  ],
  [
    { strategyPresetKey: "unknown_preset" },
    "current_experiment_strategy_preset_is_not_supported",
  ],
  [
    { activationChannel: "research_us_etf_exact20" },
    "current_experiment_strategy_asset_type_is_not_supported",
  ],
] as const)("stale downstream selection fails closed: %s", (patch, error) => {
  expect(() => buildCurrentExperimentDraft({ ...state, ...patch }, methods, [{
    definition_id: "core.total_return.w20",
    definition_kind: "asset_factor",
    taxonomy: { primary_dimension_key: "trend_momentum" },
  }], "activationChannel" in patch ? "etf" : "stock")).toThrow(error);
});

test("unknown defense fails closed", () => {
  expect(() => buildCurrentExperimentDraft({
    ...state,
    defenseVariantKey: "rsp_spy63_relative_strength_defense",
  }, methods, [{
    definition_id: "core.total_return.w20",
    definition_kind: "asset_factor",
    taxonomy: { primary_dimension_key: "trend_momentum" },
  }], "stock")).toThrow("current_experiment_defense_is_unknown");
});
