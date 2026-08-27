import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { expect, test, vi } from "vitest";

import { api } from "../api/client";
import { V023FactorSelectionPanel } from "../components/V023FactorSelectionPanel";

test("ETF Factor selection compiles and saves only the asset-applicable catalog", async () => {
  vi.spyOn(api, "v023FactorLibrary").mockResolvedValue({
    catalog_version: "0.23.0",
    total_count: 2,
    offset: 0,
    limit: 200,
    library_fingerprint: "a".repeat(64),
    items: [{
      definition_id: "core.total_return.w20",
      definition_kind: "asset_factor",
      display_name: "total_return.w20",
      namespace: "core",
      family_key: "total_return",
      applicable_asset_types: ["stock", "adr", "etf", "etp"],
      entity_axis: "asset_panel",
      numeric_contract: "decimal_q18",
      known_at: "session_close",
      required_history_sessions: 20,
      research_status: "canonical",
      deployment_status: "research_only",
      direction: "neutral",
      pack_keys: ["core_technical_28"],
      expression_fingerprint: "b".repeat(64),
      taxonomy: {
        primary_dimension_key: "trend_momentum", primary_dimension_zh: "趋势与动量", primary_dimension_en: "Trend and momentum",
        subdimension_key: "trend_momentum", subdimension_zh: "趋势与动量", subdimension_en: "Trend and momentum",
        research_summary_zh: "研究说明", research_summary_en: "Research summary", caveats_zh: [], caveats_en: [], documentation_fingerprint: "1".repeat(64),
      },
    }, {
      definition_id: "context.rsp_spy_relative_strength.w63",
      definition_kind: "market_context",
      display_name: "RSP/SPY63",
      namespace: "context",
      family_key: "rsp_spy_relative_strength",
      applicable_asset_types: ["stock", "adr", "etf", "etp"],
      entity_axis: "global_context",
      numeric_contract: "decimal_q18",
      known_at: "session_close",
      required_history_sessions: 63,
      research_status: "canonical",
      deployment_status: "research_only",
      direction: "higher_is_better",
      pack_keys: ["market_context_19"],
      expression_fingerprint: "c".repeat(64),
      taxonomy: {
        primary_dimension_key: "trend_momentum", primary_dimension_zh: "趋势与动量", primary_dimension_en: "Trend and momentum",
        subdimension_key: "trend_momentum", subdimension_zh: "趋势与动量", subdimension_en: "Trend and momentum",
        research_summary_zh: "研究说明", research_summary_en: "Research summary", caveats_zh: [], caveats_en: [], documentation_fingerprint: "2".repeat(64),
      },
    }],
  });
  vi.spyOn(api, "v023FeaturePacks").mockResolvedValue({
    catalog_version: "0.23.0",
    asset_type: "etf",
    catalog_fingerprint: "d".repeat(64),
    packs: [{
      pack_key: "core_technical_28",
      name: "Core technical 28",
      description: "Core technical Factors",
      applicable_asset_types: ["stock", "adr", "etf", "etp"],
      ordered_definition_ids: ["core.total_return.w20"],
      pack_fingerprint: "e".repeat(64),
    }],
  });
  const compile = vi.spyOn(api, "v023CompileFeatureSelection").mockResolvedValue({
    asset_type: "etf",
    selected_pack_keys: ["core_technical_28"],
    explicit_definition_ids: [],
    ordered_definition_ids: ["core.total_return.w20"],
    ordered_stage3_occurrences: ["core.total_return.w20@3"],
    context_broadcast_policy: null,
    model_feature_schema: {
      schema_version: "model_feature_numeric_float64_v1",
      ordered_definition_ids: ["core.total_return.w20"],
      preprocessing_scope: "train_fold_only",
      context_broadcast_definition_ids: [],
      maximum_inputs: 256,
      schema_fingerprint: "f".repeat(64),
    },
    selection_fingerprint: "1".repeat(64),
  });
  const save = vi.fn(async () => true);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });

  render(<QueryClientProvider client={client}><V023FactorSelectionPanel
    assetType="etf"
    saved={null}
    disabled={false}
    chinese
    onSave={save}
    onClear={vi.fn(async () => true)}
  /></QueryClientProvider>);

  expect(await screen.findByText("Core technical 28")).toBeInTheDocument();
  expect(screen.queryByText("XS 11")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("checkbox", { name: /Core technical 28/ }));
  fireEvent.click(screen.getByRole("button", { name: "预编译有序选择" }));
  expect(await screen.findByText(/预编译通过/)).toBeInTheDocument();
  expect(compile).toHaveBeenCalledWith({
    assetType: "etf",
    packKeys: ["core_technical_28"],
    explicitDefinitionIds: [],
    broadcastContext: false,
  });
  fireEvent.click(screen.getByRole("button", { name: "保存到当前研究" }));
  await waitFor(() => expect(save).toHaveBeenCalledWith({
    assetType: "etf",
    packKeys: ["core_technical_28"],
    explicitDefinitionIds: [],
    broadcastContext: false,
  }));
});
