export interface SavedV023FeatureSelection {
  asset_type: "stock" | "etf";
  selected_pack_keys: string[];
  explicit_definition_ids: string[];
  ordered_definition_ids: string[];
  selection_fingerprint: string;
  context_broadcast_policy?: {
    ordered_definition_ids?: string[];
  } | null;
  interaction_source_mode?: "append" | "interaction_only";
  model_feature_schema?: {
    interactions?: Array<{
      asset_definition_id: string;
      context_definition_id: string;
      output_key: string;
    }>;
  };
}
