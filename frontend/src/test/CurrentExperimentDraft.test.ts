import { expect, test } from "vitest";

import type { ResearchMethods } from "../api/client";
import { buildCurrentExperimentDraft } from "../experiment/draft";
import type { ResearchWorkspaceState } from "../research/ResearchWorkspaceContext";

const state: ResearchWorkspaceState = {
  schemaVersion: 1,
  activationChannel: "research_us_stock_sp500_historical",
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
  model_parameter_presets: [],
  training_presets: [],
  strategies: [{
    variant_key: "cross_section_rank_top_k_large_cap",
    family_key: "cross_section_rank_top_k",
    name: "Large cap top-k",
    decision_schedule_keys: ["weekly", "monthly"],
  }],
  strategy_presets: [],
  defenses: [],
};

test("Ridge uses one daily model and shares it across weekly and monthly schedules", () => {
  const draft = buildCurrentExperimentDraft(state, methods, [{
    definition_id: "core.total_return.w20",
    definition_kind: "asset_factor",
    taxonomy: { primary_dimension_key: "trend_momentum" },
  }]);

  expect(draft.signals[0].transforms).toEqual([{ transform: "signed_view", direction: 1 }]);
  expect(draft.models).toHaveLength(1);
  expect(draft.models[0]).toMatchObject({
    family_key: "ridge_cross_sectional_regression",
    target_key: "forward_rank_h21",
    training_preset_key: "expanding_daily_ridge_alpha1_standardized_v2",
  });
  expect(draft.strategies[0].schedules).toEqual(["monthly", "weekly"]);
});

test("unknown factor identity fails closed", () => {
  expect(() => buildCurrentExperimentDraft(state, methods, [])).toThrow(
    "current_experiment_factor_is_unknown:core.total_return.w20",
  );
});
