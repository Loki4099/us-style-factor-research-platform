import type {
  CurrentExperimentDraft,
  ResearchMethods,
} from "../api/client";
import type {
  ResearchAssetType,
  ResearchWorkspaceState,
} from "../research/workspaceState";

export interface ExperimentFactorChoice {
  definition_id: string;
  definition_kind: "asset_factor" | "market_context";
  taxonomy: { primary_dimension_key: string };
}

export function buildCurrentExperimentDraft(
  state: ResearchWorkspaceState,
  methods: ResearchMethods,
  factorChoices: ExperimentFactorChoice[],
  assetType: ResearchAssetType,
): CurrentExperimentDraft {
  const model = methods.models.find((item) => item.family_key === state.modelFamilyKey);
  if (!model) throw new Error("current_experiment_model_is_unknown");
  if (!state.selectedFactorIds.length) {
    throw new Error("current_experiment_factor_selection_is_required");
  }
  if (
    state.selectedFactorIds.length < model.minimum_inputs
    || state.selectedFactorIds.length > model.maximum_inputs
  ) {
    throw new Error("current_experiment_model_input_count_is_outside_contract");
  }
  const factors = state.selectedFactorIds.map((definitionId) => {
    const factor = factorChoices.find((item) => item.definition_id === definitionId);
    if (!factor) throw new Error(`current_experiment_factor_is_unknown:${definitionId}`);
    return factor;
  });
  const signalKeys = factors.map((_, index) => `signal_${index + 1}`);
  if (model.execution_mode === "supervised") {
    if (state.targetKey === null || !model.target_keys.includes(state.targetKey)) {
      throw new Error("current_experiment_model_target_is_not_supported");
    }
    if (
      state.trainingPresetKey === null
      || !model.training_preset_keys.includes(state.trainingPresetKey)
    ) {
      throw new Error("current_experiment_training_preset_is_not_supported");
    }
  }
  const strategy = methods.strategies.find(
    (item) => item.variant_key === state.strategyVariantKey,
  );
  if (!strategy) throw new Error("current_experiment_strategy_is_unknown");
  if (!strategy.applicable_instrument_families.includes(assetType)) {
    throw new Error("current_experiment_strategy_asset_type_is_not_supported");
  }
  const strategyPreset = methods.strategy_presets.find((item) => (
    item.strategy_variant_key === strategy.variant_key
    && item.preset_key === state.strategyPresetKey
  ));
  if (!strategyPreset) {
    throw new Error("current_experiment_strategy_preset_is_not_supported");
  }
  if (
    state.assetSelectionMode === "subset"
    && state.selectedSecuritySids.length < strategyPreset.target_k
  ) {
    throw new Error("current_experiment_asset_subset_is_smaller_than_strategy");
  }
  const unsupportedSchedules = state.schedules.filter(
    (key) => !strategy.decision_schedule_keys.includes(key),
  );
  if (!state.schedules.length || unsupportedSchedules.length) {
    throw new Error("current_experiment_strategy_schedule_is_not_supported");
  }
  if (
    state.defenseVariantKey !== "none"
    && !methods.defenses.some((item) => item.variant_key === state.defenseVariantKey)
  ) {
    throw new Error("current_experiment_defense_is_unknown");
  }

  return {
    profile: "research_backtest",
    activation_channel: state.activationChannel,
    asset_selection: {
      mode: state.assetSelectionMode,
      security_sids: state.assetSelectionMode === "subset"
        ? [...state.selectedSecuritySids].sort()
        : [],
    },
    signals: factors.map((factor, index) => ({
      selection_key: signalKeys[index],
      definition_id: factor.definition_id,
      transforms: [
        factor.definition_kind === "market_context" || model.execution_mode === "supervised"
          ? { transform: "signed_view", direction: 1 }
          : { transform: "cs_rank", direction: 1 },
      ],
      broadcast_context: factor.definition_kind === "market_context",
    })),
    models: [{
      selection_key: "model_1",
      family_key: model.family_key,
      ordered_signal_selection_keys: signalKeys,
      target_key: model.execution_mode === "supervised" ? state.targetKey : null,
      training_preset_key: model.execution_mode === "supervised"
        ? state.trainingPresetKey
        : null,
      dimension_keys: model.family_key === "hierarchical_weighted_mean"
        ? factors.map((item) => item.taxonomy.primary_dimension_key)
        : [],
    }],
    strategies: [{
      selection_key: "strategy_1",
      model_selection_key: "model_1",
      strategy_variant_key: state.strategyVariantKey,
      strategy_preset_key: state.strategyPresetKey,
      schedules: [...state.schedules].sort(),
      research_mode: "exploratory",
      defense_variant_key: state.defenseVariantKey,
      ...(state.timing ? { timing: state.timing } : {}),
    }],
  };
}
