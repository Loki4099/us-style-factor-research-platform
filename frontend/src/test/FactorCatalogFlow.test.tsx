import { blankFramework, writeFramework } from "../research/frameworkState";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import App, { queryClient } from "../App";
import type { FactorDefinitionSummary } from "../api/client";
import "../i18n";

const makeFactor = (index: number): FactorDefinitionSummary => ({
  definition_id: index === 0
    ? "core.total_return.w20"
    : `core.factor.${String(index).padStart(3, "0")}`,
  display_name: index === 0 ? "total_return.w20" : `factor.${index}`,
  namespace: "core",
  family_key: "test_factor",
  applicable_asset_types: ["stock", "etf"],
  entity_axis: "security_panel",
  numeric_contract: "decimal_q18",
  known_at: "session_close",
  required_history_sessions: 20,
  research_status: "canonical",
  direction: "neutral",
  pack_keys: [],
  expression_fingerprint: String(index).padStart(64, "0"),
  definition_kind: "asset_factor",
  taxonomy: {
    primary_dimension_key: "trend_momentum",
    primary_dimension_zh: "趋势与动量",
    primary_dimension_en: "Trend and momentum",
    subdimension_key: "trend_momentum",
    subdimension_zh: "趋势与动量",
    subdimension_en: "Trend and momentum",
    research_summary_zh: "测试因子",
    research_summary_en: "Test Factor",
    caveats_zh: [],
    caveats_en: [],
    documentation_fingerprint: String(index + 100).padStart(64, "0"),
  },
});

const assetFactors = Array.from({ length: 85 }, (_, index) => makeFactor(index));
const contextFactors = Array.from({ length: 20 }, (_, index) => ({
  ...makeFactor(index + 100),
  definition_id: `context.factor.${String(index).padStart(3, "0")}`,
  display_name: `context.factor.${index}`,
  namespace: "context" as const,
  definition_kind: "market_context" as const,
}));

const factorDetail = {
  catalog_version: "0.24.0",
  definition_id: "core.total_return.w20",
  display_name: "total_return.w20",
  definition_kind: "asset_factor",
  namespace: "core",
  family_key: "total_return",
  entity_axis: "security_panel",
  numeric_contract: "decimal_q18",
  applicable_asset_types: ["stock", "etf"],
  raw_expression: {
    op: "SimpleReturn",
    args: [],
    params: { sessions: 20 },
    dtype: "float64",
    axis: "security_panel",
    unit: "dimensionless",
  },
  score_transform: null,
  stored_terminal: "raw",
  direction: "neutral",
  known_at: "session_close",
  history: { required_history_sessions: 20, required_calendar_history: null },
  status: {
    computability_status: "materializable",
    definition_status: "active",
    research_status: "canonical",
  },
  evidence_source: ["migratorybird.core_technical@0.24.0"],
  source_formula: "C/Ref(C,20)-1",
  source_identity: "migratorybird.core_technical@0.24.0",
  expression_fingerprint: "1".repeat(64),
  value_equivalence: "none",
  pack_keys: ["core_technical"],
  operators: [],
  taxonomy: {
    primary_dimension_key: "trend_momentum",
    primary_dimension_zh: "趋势与动量",
    primary_dimension_en: "Trend and momentum",
    subdimension_key: "total_return",
    subdimension_zh: "区间总收益",
    subdimension_en: "Horizon total return",
    research_summary_zh: "衡量资产最近 20 个交易日的总收益表现。",
    research_summary_en: "Measures total return over the latest 20 sessions.",
    caveats_zh: ["使用候鸟总收益复权价格，不是原始收盘价。"],
    caveats_en: ["Uses MigratoryBird total-return adjusted prices, not raw close."],
    documentation_fingerprint: "2".repeat(64),
  },
  formula_display: {
    formula_plain: "Cₜ / Ref(Cₜ, 20) − 1",
    raw_formula_plain: "Cₜ / Ref(Cₜ, 20) − 1",
    research_view_formula_plain: null,
    stored_terminal: "raw",
    symbol_legend: [{
      symbol: "Cₜ",
      meaning_zh: "t 日总收益复权收盘价",
      meaning_en: "total-return adjusted close",
    }],
    parameter_table: [{ name: "sessions", value: "20" }],
    formula_steps: [{
      ordinal: 1,
      operator_key: "SimpleReturn",
      formula_plain: "Cₜ / Ref(Cₜ, 20) − 1",
      explanation_zh: "计算两个交易日价格之间的简单收益。",
      explanation_en: "Calculate simple return between two session prices.",
    }],
    research_view_steps: [],
    display_fingerprint: "3".repeat(64),
  },
};

const factorConstruction = {
  contract_version: "v0.24.factor_construction_graph.v1",
  definition_id: "core.total_return.w20",
  root_fingerprint: "4".repeat(64),
  raw_root_fingerprint: "4".repeat(64),
  research_view_root_fingerprint: null,
  stored_terminal_fingerprint: "4".repeat(64),
  stored_terminal: "raw",
  research_view_binding: null,
  nodes: [{
    node_fingerprint: "4".repeat(64),
    expression_fingerprint: "5".repeat(64),
    operator_key: "SimpleReturn",
    role: "terminal",
    root_roles: ["raw", "stored_terminal"],
    depth: 0,
    formula_plain: "Cₜ / Ref(Cₜ, 20) − 1",
    explanation_zh: "计算两个交易日价格之间的简单收益。",
    explanation_en: "Calculate simple return between two session prices.",
    dtype: "float64",
    axis: "security_panel",
    unit: "dimensionless",
    known_at: "session_close",
    operator_semantic_version: 1,
    parameters: { sessions: 20 },
    meaningful: true,
    diagnostic_eligible: true,
    diagnostic_types: ["distribution", "rank_ic"],
  }, {
    node_fingerprint: "6".repeat(64),
    expression_fingerprint: "7".repeat(64),
    operator_key: "Field",
    role: "input",
    root_roles: [],
    depth: 1,
    formula_plain: "Cₜ",
    explanation_zh: "读取总收益复权收盘价。",
    explanation_en: "Read total-return adjusted close.",
    dtype: "float64",
    axis: "security_panel",
    unit: "price",
    known_at: "session_close",
    operator_semantic_version: 1,
    parameters: { field_key: "close_adj" },
    meaningful: false,
    diagnostic_eligible: true,
    diagnostic_types: ["distribution", "rank_ic"],
  }],
  edges: [{
    parent_fingerprint: "4".repeat(64),
    child_fingerprint: "6".repeat(64),
    ordinal: 0,
  }],
  graph_fingerprint: "8".repeat(64),
};

const methods = {
  contract_version: "0.24.0",
  models: [{
    family_key: "ridge_cross_sectional_regression",
    name: "Ridge",
    execution_mode: "supervised",
    minimum_inputs: 1,
    maximum_inputs: 256,
    parameter_preset_keys: ["ridge_alpha1"],
    target_keys: ["forward_rank_h21"],
    training_preset_keys: ["expanding_daily_ridge_alpha1_standardized_v2"],
  }],
  strategies: [{
    family_key: "cross_section_rank_top_k",
    variant_key: "cross_section_rank_top_k_large_cap",
    name: "Stock top-k",
    applicable_instrument_families: ["stock"],
    decision_schedule_keys: ["weekly", "monthly"],
  }],
  strategy_presets: [{
    strategy_variant_key: "cross_section_rank_top_k_large_cap",
    preset_key: "k10",
    name: "K10",
    description: "stock",
    target_k: 10,
  }],
  defenses: [],
};

function installApi() {
  const requests: Array<{ url: string; method: string }> = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    requests.push({ url, method });
    if (url === "/api/v2/runtime-status") {
      return Response.json({
        maintenance_read_only: false,
        workspace_compatibility_epoch: "wp6.4-test-epoch",
      });
    }
    if (url === "/api/v2/current/asset-pools?profile=research_backtest") {
      return Response.json({ items: [{
        asset_pool_revision_id: "77777777-7777-4777-8777-777777777777",
        profile: "research_backtest",
        activation_channel: "research_us_stock_sp500_historical",
        universe_key: "S&P 500 Research Pool",
        membership_mode: "reconstructed",
        coverage_start: "2007-01-03",
        coverage_end: "2026-06-30",
        available_security_count: 500,
        release_fingerprint: "c".repeat(64),
        generation: 1,
        market_keys: ["US"],
        instrument_families: ["stock"],
        currencies: ["USD"],
        calendar_keys: ["XNYS"],
      }] });
    }
    if (url.includes("/api/v2/current/asset-pools/") && url.includes("/assets?")) {
      return Response.json({
        asset_pool_revision_id: "77777777-7777-4777-8777-777777777777",
        activation_channel: "research_us_stock_sp500_historical",
        release_fingerprint: "c".repeat(64),
        items: [{
          security_sid: "11111111-1111-4111-8111-111111111111",
          security_key: "v024:aapl",
          symbol: "AAPL",
          name: "Apple Inc.",
          market_key: "US",
          instrument_family: "stock",
          venue_mic: "XNAS",
          currency: "USD",
          calendar_key: "XNYS",
          available_from: "2006-01-03",
          available_to: null,
          interval_count: 1,
          currently_available: true,
        }],
      });
    }
    if (url.startsWith("/api/v2/current/research-methods?")) {
      return Response.json({
        scope: {
          asset_pool_revision_id: "77777777-7777-4777-8777-777777777777",
          activation_channel: "research_us_stock_sp500_historical",
          release_fingerprint: "c".repeat(64),
          universe_key: "S&P 500 Research Pool",
          market_key: "US",
          instrument_family: "stock",
          currency: "USD",
          calendar_keys: ["XNYS"],
          market_execution_environment_key: "us_sp500_stock_v1",
        },
        methods,
      });
    }
    if (url === "/api/v2/current/factor-selections/resolve") {
      const body = JSON.parse(String(init?.body)) as {
        asset_type: "stock" | "etf";
        definition_ids: string[];
      };
      const all = [...assetFactors, ...contextFactors];
      const items = body.definition_ids.flatMap((definitionId) => {
        const found = all.find((item) => item.definition_id === definitionId);
        return found ? [found] : [];
      });
      return Response.json({
        asset_type: body.asset_type,
        requested_definition_ids: body.definition_ids,
        items,
        missing_definition_ids: body.definition_ids.filter(
          (definitionId) => !items.some((item) => item.definition_id === definitionId),
        ),
        library_fingerprint: "a".repeat(64),
      });
    }
    if (url.startsWith("/api/v2/current/factor-library/facets")) {
      return Response.json({
        asset_type: null,
        scope_counts: { asset: assetFactors.length, context: contextFactors.length },
        namespace_counts: { core: assetFactors.length, context: contextFactors.length },
        family_counts: { test_factor: assetFactors.length + contextFactors.length },
        primary_dimension_counts: { trend_momentum: assetFactors.length + contextFactors.length },
        subdimension_counts: { trend_momentum: assetFactors.length + contextFactors.length },
        pack_counts: {},
        operator_count: 1,
      });
    }
    if (url === "/api/v2/current/factor-library/core.total_return.w20") {
      return Response.json(factorDetail);
    }
    if (url === "/api/v2/current/factor-library/core.total_return.w20/construction") {
      return Response.json(factorConstruction);
    }
    if (url.startsWith("/api/v2/current/factor-library?")) {
      const params = new URLSearchParams(url.split("?", 2)[1]);
      const source = params.get("scope") === "context" ? contextFactors : assetFactors;
      const search = (params.get("search") ?? "").toLocaleLowerCase();
      const filtered = source.filter((item) => (
        !search
        || item.definition_id.toLocaleLowerCase().includes(search)
        || item.display_name.toLocaleLowerCase().includes(search)
      ));
      const offset = Number(params.get("offset") ?? 0);
      const limit = Number(params.get("limit") ?? 40);
      return Response.json({
        total_count: filtered.length,
        offset,
        limit,
        items: filtered.slice(offset, offset + limit),
        library_fingerprint: "a".repeat(64),
      });
    }
    return Response.json({ code: "not_found", message: "not found", request_id: "1" }, {
      status: 404,
      headers: { "X-Request-ID": "1" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return requests;
}

beforeEach(() => {
  queryClient.clear();
  window.sessionStorage.clear();
  const state = blankFramework();
  state.investment.activation_channel = "research_us_stock_sp500_historical";
  state.branches.cross_sectional.signals.sources = [{source_key: "source", source_kind: "ohlcv", activation_channel: "research_us_stock_sp500_historical", dataset_role: "valuation_market", selection: {mode: "all_pool", subject_keys: []}}];
  state.branches.cross_sectional.signals.factors = [{signal_key: "f", source_key: "source", definition_id: "core.total_return.w20", transforms: []}];
  writeFramework(state);
  window.history.replaceState({}, "", "/factors?lang=zh-CN");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

test("mounted Factor catalog reaches every unique definition across pages", async () => {
  const requests = installApi();
  render(<App />);

  expect(await screen.findByText("40 / 85")).toBeInTheDocument();
  expect(screen.queryByText("core.factor.084")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: /加载下一页|Load next page/ }));
  await screen.findByText("80 / 85");
  fireEvent.click(screen.getByRole("button", { name: /加载下一页|Load next page/ }));

  expect(await screen.findByText("85 / 85")).toBeInTheDocument();
  expect(screen.getAllByRole("checkbox", {name: /^(Select|Remove) /})).toHaveLength(85);
  expect(new Set(screen.getAllByRole("checkbox", {name: /^(Select|Remove) /}).map(
    (item) => item.getAttribute("aria-label"),
  )).size).toBe(85);
  expect(screen.getByRole("checkbox", {
    name: "Remove core.total_return.w20",
  })).toBeChecked();
  const last = screen.getByRole("checkbox", { name: "Select core.factor.084" });
  fireEvent.click(last);
  await waitFor(() => expect(last).toBeChecked());
  expect(requests.filter((item) => item.url.includes("factor-library?")).map((item) => (
    new URLSearchParams(item.url.split("?", 2)[1]).get("offset")
  ))).toEqual(["0", "40", "80"]);
});

test("Factor information exposes semantics, formula, provenance, and construction without changing selection", async () => {
  const requests = installApi();
  render(<App />);

  const selected = await screen.findByRole("checkbox", {
    name: "Remove core.total_return.w20",
  });
  expect(selected).toBeChecked();
  fireEvent.click(screen.getByRole("button", {
    name: "查看 core.total_return.w20 资料",
  }));

  const heading = await screen.findByRole("heading", {
    name: "total_return.w20 · core.total_return.w20",
  });
  expect(heading).toBeInTheDocument();
  expect(screen.getByRole("dialog", {
    name: "total_return.w20 · core.total_return.w20",
  })).toBeVisible();
  expect(screen.getByRole("button", { name: "关闭" })).toHaveFocus();
  expect(screen.getByText("衡量资产最近 20 个交易日的总收益表现。")).toBeInTheDocument();
  expect(screen.getByText("使用候鸟总收益复权价格，不是原始收盘价。")).toBeInTheDocument();
  expect(screen.getAllByText("Cₜ / Ref(Cₜ, 20) − 1").length).toBeGreaterThan(0);
  expect(screen.getByText("2 个节点 · 1 条依赖")).toBeInTheDocument();
  expect(screen.getAllByText("migratorybird.core_technical@0.24.0")).toHaveLength(2);
  expect(selected).toBeChecked();
  expect(requests.some((item) => (
    item.url === "/api/v2/current/factor-library/core.total_return.w20"
  ))).toBe(true);
  expect(requests.some((item) => (
    item.url === "/api/v2/current/factor-library/core.total_return.w20/construction"
  ))).toBe(true);

  fireEvent.click(screen.getByRole("button", { name: "关闭" }));
  expect(screen.queryByRole("heading", {
    name: "total_return.w20 · core.total_return.w20",
  })).not.toBeInTheDocument();
});

test("Asset Pool route does not eagerly fetch method or Factor catalogs", async () => {
  window.history.replaceState({}, "", "/research-context?lang=zh-CN");
  const requests = installApi();
  render(<App />);

  expect(await screen.findByText("S&P 500 Research Pool")).toBeInTheDocument();
  expect(requests.some((item) => item.url.includes("research-methods"))).toBe(false);
  expect(requests.some((item) => item.url.includes("factor-library"))).toBe(false);
  expect(requests.some((item) => item.url.includes("factor-selections/resolve"))).toBe(false);
});
