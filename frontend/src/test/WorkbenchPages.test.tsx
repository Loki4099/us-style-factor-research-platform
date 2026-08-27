import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { api } from "../api/client";
import i18n from "../i18n";
import { FactorWorkbenchPage } from "../pages/FactorWorkbenchPage";

const graphState = vi.hoisted(() => ({ current: {} as Record<string, unknown> }));

vi.mock("../workspace/GraphDraftContext", () => ({
  useGraphDraft: () => graphState.current,
}));

const selection = {
  asset_type: "etf",
  selected_pack_keys: ["core_technical_28", "market_context_19"],
  explicit_definition_ids: [],
  ordered_definition_ids: ["context.SPY_RET_21", "core.total_return.w20"],
  selection_fingerprint: "a".repeat(64),
  context_broadcast_policy: {
    ordered_definition_ids: ["context.SPY_RET_21"],
  },
};

function graph(snapshot: Record<string, unknown> | undefined, loading = false) {
  return {
    snapshot,
    derived: { aggregations: [] },
    loading,
    locked: false,
    busy: false,
    error: null,
    setV023FeatureSelection: vi.fn().mockResolvedValue(true),
    clearV023FeatureSelection: vi.fn().mockResolvedValue(true),
    setV023SignalViews: vi.fn().mockResolvedValue(true),
    clearV023SignalViews: vi.fn().mockResolvedValue(true),
  };
}

function snapshot(intent: Record<string, unknown>) {
  return {
    graph_draft_id: "11111111-1111-4111-8111-111111111111",
    revision: 7,
    status: "draft",
    intent,
    asset_context: { selection_group: "fund" },
  };
}

function client() {
  return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

beforeEach(async () => {
  vi.restoreAllMocks();
  await i18n.changeLanguage("zh-CN");
  graphState.current = graph(undefined, true);
});

describe("FactorWorkbenchPage", () => {
  it("hydrates saved packs after the Graph Draft arrives asynchronously", async () => {
    vi.spyOn(api, "v023FactorLibrary").mockImplementation(async (input) => ({
      catalog_version: "0.23.0",
      total_count: input.scope === "context" ? 1 : 1,
      offset: 0,
      limit: 200,
      library_fingerprint: "b".repeat(64),
      items: [],
    }));
    vi.spyOn(api, "v023FeaturePacks").mockResolvedValue({
      catalog_version: "0.23.0",
      asset_type: "etf",
      catalog_fingerprint: "c".repeat(64),
      packs: [{
        pack_key: "core_technical_28",
        name: "Core technical 28",
        description: "Core",
        applicable_asset_types: ["etf"],
        ordered_definition_ids: ["core.total_return.w20"],
        pack_fingerprint: "d".repeat(64),
      }, {
        pack_key: "market_context_19",
        name: "Market Context 19",
        description: "Context",
        applicable_asset_types: ["etf"],
        ordered_definition_ids: ["context.SPY_RET_21"],
        pack_fingerprint: "e".repeat(64),
      }],
    });
    vi.spyOn(api, "v023FactorFacets").mockResolvedValue({
      scope_counts: { asset: 1, context: 1 },
      namespace_counts: { core: 1, context: 1 },
      family_counts: { total_return: 1 },
      primary_dimension_counts: { trend_momentum: 1 },
      subdimension_counts: { trend_momentum: 1 },
      pack_counts: { core_technical_28: 1, market_context_19: 1 },
      operator_count: 53,
    });
    vi.spyOn(api, "v023FactorClosurePreview").mockResolvedValue({
      ordered_asset_definition_ids: ["core.total_return.w20"],
      ordered_context_definition_ids: ["context.SPY_RET_21"],
      ordered_model_definition_ids: selection.ordered_definition_ids,
      operator_keys: ["Field"],
      shared_expression_fingerprints: [],
      raw_input_keys: ["close_adj"],
      reference_input_keys: [],
      maximum_required_history_sessions: 20,
      effective_start_estimate: "2005-01-31",
      blockers: [],
      selection_fingerprint: "a".repeat(64),
      closure_fingerprint: "9".repeat(64),
    });
    const queryClient = client();
    const view = render(<QueryClientProvider client={queryClient}>
      <FactorWorkbenchPage />
    </QueryClientProvider>);

    expect(screen.getByText("正在恢复当前研究")).toBeInTheDocument();
    graphState.current = graph(snapshot({ v023_feature_selection: selection }));
    view.rerender(<QueryClientProvider client={queryClient}>
      <FactorWorkbenchPage />
    </QueryClientProvider>);

    expect(await screen.findByRole("checkbox", { name: /Core technical 28/ }))
      .toBeChecked();
    expect(screen.getByRole("checkbox", { name: /Market Context 19/ }))
      .toBeChecked();
    expect(screen.getByText("2 个已选")).toBeInTheDocument();
  });
});
