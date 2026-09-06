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
    decision_schedule_keys: ["weekly", "monthly"],
  }],
  strategy_presets: [{
    strategy_variant_key: "cross_section_rank_top_k_large_cap",
    preset_key: "k10",
    name: "K10",
    description: "stock",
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
        activation_channel: "research_us_stock_sp500_historical",
        universe_key: "S&P 500 Research Pool",
        coverage_start: "2007-01-03",
        coverage_end: "2026-06-30",
        eligible_security_count: 500,
      }] });
    }
    if (url === "/api/v2/current/research-methods") {
      return Response.json({ methods });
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
    if (url.startsWith("/api/v2/current/factor-library/facets?")) {
      return Response.json({
        asset_type: "stock",
        scope_counts: { asset: assetFactors.length, context: contextFactors.length },
        namespace_counts: { core: assetFactors.length, context: contextFactors.length },
        family_counts: { test_factor: assetFactors.length + contextFactors.length },
        primary_dimension_counts: { trend_momentum: assetFactors.length + contextFactors.length },
        subdimension_counts: { trend_momentum: assetFactors.length + contextFactors.length },
        pack_counts: {},
        operator_count: 1,
      });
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
  expect(screen.getAllByRole("checkbox")).toHaveLength(85);
  expect(new Set(screen.getAllByRole("checkbox").map(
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

test("Asset Pool route does not eagerly fetch method or Factor catalogs", async () => {
  window.history.replaceState({}, "", "/research-context?lang=zh-CN");
  const requests = installApi();
  render(<App />);

  expect(await screen.findByText("S&P 500 Research Pool")).toBeInTheDocument();
  expect(requests.some((item) => item.url.includes("research-methods"))).toBe(false);
  expect(requests.some((item) => item.url.includes("factor-library"))).toBe(false);
  expect(requests.some((item) => item.url.includes("factor-selections/resolve"))).toBe(false);
});
