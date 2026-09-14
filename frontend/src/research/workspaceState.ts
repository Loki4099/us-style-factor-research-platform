import type { ResearchMethods } from "../api/client";

export type ScheduleKey = "weekly" | "monthly";
export type ResearchAssetType = "stock" | "etf";

export interface StrategyTimingSelection {
  method_key: string;
  factor_definition_id: string;
  anchor_activation_channel: string;
  anchor_security: string;
}

export interface ResearchWorkspaceState {
  timing?: StrategyTimingSelection | null;
  schemaVersion: 2;
  activationChannel: string;
  assetSelectionMode: "all_pool" | "subset";
  selectedSecuritySids: string[];
  selectedFactorIds: string[];
  modelFamilyKey: string;
  targetKey: string | null;
  trainingPresetKey: string | null;
  strategyVariantKey: string;
  strategyPresetKey: string;
  schedules: ScheduleKey[];
  defenseVariantKey: "none" | "rsp_spy63_relative_strength_defense";
}

export interface ResearchWorkspaceCatalog {
  methods: ResearchMethods;
  activationChannels: Array<{
    activationChannel: string;
    assetType: ResearchAssetType;
  }>;
  availableFactorIds: string[];
  availableSecuritySids: string[];
}

export type ResearchWorkspaceAction =
  | { type: "select_asset_pool"; activationChannel: string }
  | { type: "select_asset_selection_mode"; mode: ResearchWorkspaceState["assetSelectionMode"] }
  | { type: "toggle_asset"; securitySid: string }
  | { type: "select_assets"; securitySids: string[] }
  | { type: "clear_selected_assets" }
  | { type: "toggle_factor"; definitionId: string }
  | { type: "select_model"; familyKey: string }
  | { type: "select_target"; targetKey: string | null }
  | { type: "select_training_preset"; trainingPresetKey: string | null }
  | { type: "select_strategy"; variantKey: string }
  | { type: "select_strategy_preset"; presetKey: string }
  | { type: "toggle_schedule"; scheduleKey: ScheduleKey }
  | { type: "select_timing"; timing: StrategyTimingSelection | null }
  | { type: "select_defense"; variantKey: ResearchWorkspaceState["defenseVariantKey"] };

export interface ResearchWorkspaceChange {
  code:
    | "catalog_revalidation_pending"
    | "factors_removed_for_asset_pool"
    | "assets_removed_for_asset_pool"
    | "model_cleared"
    | "target_cleared"
    | "training_preset_cleared"
    | "strategy_cleared_for_asset_pool"
    | "strategy_preset_cleared"
    | "schedules_cleared"
    | "schedules_removed"
    | "defense_cleared";
  field: string;
  count?: number;
}

export interface ResearchWorkspaceBlocker {
  code:
    | "asset_pool_is_unknown"
    | "asset_subset_is_required"
    | "asset_is_not_available"
    | "asset_subset_is_smaller_than_strategy"
    | "factor_selection_is_required"
    | "factor_is_not_available"
    | "model_is_unknown"
    | "model_input_count_is_outside_contract"
    | "model_target_is_required"
    | "model_training_preset_is_required"
    | "strategy_is_unknown_or_incompatible"
    | "strategy_preset_is_required"
    | "strategy_schedule_is_required_or_incompatible"
    | "defense_is_unknown";
  field: string;
}

export interface ResearchWorkspaceReconciliation {
  state: ResearchWorkspaceState;
  changes: ResearchWorkspaceChange[];
}

export const DEFAULT_RESEARCH_WORKSPACE_STATE: ResearchWorkspaceState = {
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

export function assetTypeFromInstrumentFamilies(
  instrumentFamilies: string[] | undefined,
): ResearchAssetType | null {
  if (!instrumentFamilies || instrumentFamilies.length !== 1) return null;
  const [assetType] = instrumentFamilies;
  return assetType === "stock" || assetType === "etf" ? assetType : null;
}

export function applyResearchWorkspaceAction(
  state: ResearchWorkspaceState,
  action: ResearchWorkspaceAction,
): ResearchWorkspaceState {
  switch (action.type) {
    case "select_asset_pool":
      return {
        ...state,
        activationChannel: action.activationChannel,
        timing: null,
        assetSelectionMode: "all_pool",
        selectedSecuritySids: [],
      };
    case "select_asset_selection_mode":
      return {
        ...state,
        assetSelectionMode: action.mode,
        selectedSecuritySids: action.mode === "all_pool" ? [] : state.selectedSecuritySids,
      };
    case "toggle_asset":
      return {
        ...state,
        selectedSecuritySids: (state.selectedSecuritySids.includes(action.securitySid)
          ? state.selectedSecuritySids.filter((item) => item !== action.securitySid)
          : [...state.selectedSecuritySids, action.securitySid]
        ).sort(),
      };
    case "select_assets":
      return { ...state, selectedSecuritySids: [...new Set(action.securitySids)].sort() };
    case "clear_selected_assets":
      return { ...state, selectedSecuritySids: [] };
    case "toggle_factor":
      return {
        ...state,
        selectedFactorIds: state.selectedFactorIds.includes(action.definitionId)
          ? state.selectedFactorIds.filter((item) => item !== action.definitionId)
          : [...state.selectedFactorIds, action.definitionId],
      };
    case "select_model":
      return { ...state, modelFamilyKey: action.familyKey };
    case "select_target":
      return { ...state, targetKey: action.targetKey };
    case "select_training_preset":
      return { ...state, trainingPresetKey: action.trainingPresetKey };
    case "select_strategy":
      return { ...state, strategyVariantKey: action.variantKey };
    case "select_strategy_preset":
      return { ...state, strategyPresetKey: action.presetKey };
    case "toggle_schedule":
      return {
        ...state,
        schedules: state.schedules.includes(action.scheduleKey)
          ? state.schedules.filter((item) => item !== action.scheduleKey)
          : [...state.schedules, action.scheduleKey].sort(),
      };
    case "select_timing":
      return { ...state, timing: action.timing, defenseVariantKey: "none" };
    case "select_defense":
      return { ...state, defenseVariantKey: action.variantKey, timing: null };
  }
}

export function transitionResearchWorkspace(
  state: ResearchWorkspaceState,
  action: ResearchWorkspaceAction,
  catalog: ResearchWorkspaceCatalog,
): ResearchWorkspaceReconciliation {
  return reconcileResearchWorkspace(applyResearchWorkspaceAction(state, action), catalog);
}

export function reconcileResearchWorkspace(
  state: ResearchWorkspaceState,
  catalog: ResearchWorkspaceCatalog,
): ResearchWorkspaceReconciliation {
  let next = state;
  const changes: ResearchWorkspaceChange[] = [];
  const set = <K extends keyof ResearchWorkspaceState>(
    field: K,
    value: ResearchWorkspaceState[K],
    change: ResearchWorkspaceChange,
  ) => {
    if (JSON.stringify(next[field]) === JSON.stringify(value)) return;
    next = { ...next, [field]: value };
    changes.push(change);
  };

  const availableFactors = new Set(catalog.availableFactorIds);
  const availableAssets = new Set(catalog.availableSecuritySids);
  const assets = next.selectedSecuritySids.filter((item) => availableAssets.has(item));
  set("selectedSecuritySids", assets, {
    code: "assets_removed_for_asset_pool",
    field: "selectedSecuritySids",
    count: next.selectedSecuritySids.length - assets.length,
  });
  const factors = next.selectedFactorIds.filter((item) => availableFactors.has(item));
  set("selectedFactorIds", factors, {
    code: "factors_removed_for_asset_pool",
    field: "selectedFactorIds",
    count: next.selectedFactorIds.length - factors.length,
  });

  const model = catalog.methods.models.find((item) => item.family_key === next.modelFamilyKey);
  if (!model) {
    set("modelFamilyKey", "", { code: "model_cleared", field: "modelFamilyKey" });
    set("targetKey", null, { code: "target_cleared", field: "targetKey" });
    set("trainingPresetKey", null, {
      code: "training_preset_cleared",
      field: "trainingPresetKey",
    });
  } else if (model.execution_mode === "deterministic") {
    set("targetKey", null, { code: "target_cleared", field: "targetKey" });
    set("trainingPresetKey", null, {
      code: "training_preset_cleared",
      field: "trainingPresetKey",
    });
  } else {
    if (next.targetKey === null || !model.target_keys.includes(next.targetKey)) {
      set("targetKey", null, { code: "target_cleared", field: "targetKey" });
    }
    if (
      next.trainingPresetKey === null
      || !model.training_preset_keys.includes(next.trainingPresetKey)
    ) {
      set("trainingPresetKey", null, {
        code: "training_preset_cleared",
        field: "trainingPresetKey",
      });
    }
  }

  const assetType = catalog.activationChannels.find(
    (item) => item.activationChannel === next.activationChannel,
  )?.assetType;
  const strategy = catalog.methods.strategies.find(
    (item) => item.variant_key === next.strategyVariantKey,
  );
  if (
    !strategy
    || assetType === undefined
    || !strategy.applicable_instrument_families.includes(assetType)
  ) {
    set("strategyVariantKey", "", {
      code: "strategy_cleared_for_asset_pool",
      field: "strategyVariantKey",
    });
    set("strategyPresetKey", "", {
      code: "strategy_preset_cleared",
      field: "strategyPresetKey",
    });
    set("schedules", [], { code: "schedules_cleared", field: "schedules" });
    set("defenseVariantKey", "none", {
      code: "defense_cleared",
      field: "defenseVariantKey",
    });
  } else {
    const presetIsValid = catalog.methods.strategy_presets.some((item) => (
      item.strategy_variant_key === strategy.variant_key
      && item.preset_key === next.strategyPresetKey
    ));
    if (!presetIsValid) {
      set("strategyPresetKey", "", {
        code: "strategy_preset_cleared",
        field: "strategyPresetKey",
      });
    }
    const supportedSchedules = next.schedules.filter((item) => (
      strategy.decision_schedule_keys.includes(item)
    ));
    set("schedules", supportedSchedules, {
      code: "schedules_removed",
      field: "schedules",
      count: next.schedules.length - supportedSchedules.length,
    });
  }

  if (
    next.defenseVariantKey !== "none"
    && !catalog.methods.defenses.some((item) => item.variant_key === next.defenseVariantKey)
  ) {
    set("defenseVariantKey", "none", {
      code: "defense_cleared",
      field: "defenseVariantKey",
    });
  }
  return { state: next, changes };
}

export function validateResearchWorkspace(
  state: ResearchWorkspaceState,
  catalog: ResearchWorkspaceCatalog,
): ResearchWorkspaceBlocker[] {
  const blockers: ResearchWorkspaceBlocker[] = [];
  const pool = catalog.activationChannels.find(
    (item) => item.activationChannel === state.activationChannel,
  );
  if (!pool) blockers.push({ code: "asset_pool_is_unknown", field: "activationChannel" });
  const availableAssets = new Set(catalog.availableSecuritySids);
  if (state.assetSelectionMode === "subset" && !state.selectedSecuritySids.length) {
    blockers.push({ code: "asset_subset_is_required", field: "selectedSecuritySids" });
  } else if (state.selectedSecuritySids.some((item) => !availableAssets.has(item))) {
    blockers.push({ code: "asset_is_not_available", field: "selectedSecuritySids" });
  }

  const availableFactors = new Set(catalog.availableFactorIds);
  if (!state.selectedFactorIds.length) {
    blockers.push({ code: "factor_selection_is_required", field: "selectedFactorIds" });
  } else if (state.selectedFactorIds.some((item) => !availableFactors.has(item))) {
    blockers.push({ code: "factor_is_not_available", field: "selectedFactorIds" });
  }

  const model = catalog.methods.models.find((item) => item.family_key === state.modelFamilyKey);
  if (!model) {
    blockers.push({ code: "model_is_unknown", field: "modelFamilyKey" });
  } else {
    if (
      state.selectedFactorIds.length < model.minimum_inputs
      || state.selectedFactorIds.length > model.maximum_inputs
    ) blockers.push({
      code: "model_input_count_is_outside_contract",
      field: "selectedFactorIds",
    });
    if (model.execution_mode === "supervised") {
      if (state.targetKey === null || !model.target_keys.includes(state.targetKey)) {
        blockers.push({ code: "model_target_is_required", field: "targetKey" });
      }
      if (
        state.trainingPresetKey === null
        || !model.training_preset_keys.includes(state.trainingPresetKey)
      ) blockers.push({
        code: "model_training_preset_is_required",
        field: "trainingPresetKey",
      });
    }
  }

  const strategy = catalog.methods.strategies.find(
    (item) => item.variant_key === state.strategyVariantKey,
  );
  if (
    !strategy
    || !pool
    || !strategy.applicable_instrument_families.includes(pool.assetType)
  ) {
    blockers.push({
      code: "strategy_is_unknown_or_incompatible",
      field: "strategyVariantKey",
    });
  } else {
    const preset = catalog.methods.strategy_presets.find((item) => (
      item.strategy_variant_key === strategy.variant_key
      && item.preset_key === state.strategyPresetKey
    ));
    if (!preset) blockers.push({
      code: "strategy_preset_is_required",
      field: "strategyPresetKey",
    });
    if (
      preset
      && state.assetSelectionMode === "subset"
      && state.selectedSecuritySids.length < preset.target_k
    ) blockers.push({
      code: "asset_subset_is_smaller_than_strategy",
      field: "selectedSecuritySids",
    });
    if (
      !state.schedules.length
      || state.schedules.some((item) => !strategy.decision_schedule_keys.includes(item))
    ) blockers.push({
      code: "strategy_schedule_is_required_or_incompatible",
      field: "schedules",
    });
  }

  if (
    state.defenseVariantKey !== "none"
    && !catalog.methods.defenses.some((item) => item.variant_key === state.defenseVariantKey)
  ) blockers.push({ code: "defense_is_unknown", field: "defenseVariantKey" });
  return blockers;
}
