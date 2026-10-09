import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import App, { queryClient } from "../App";
import "../i18n";

const PRODUCT_KEY = "us_etf_rotation";
const VERSION_ID = "11111111-1111-4111-8111-111111111111";
const RECOMMENDATION_ID = "22222222-2222-4222-8222-222222222222";
const WINDOW_KEYS = ["full_history", "trailing_10_years", "trailing_4_years", "trailing_1_year"];

const summary = {
  product_definition_id: "33333333-3333-4333-8333-333333333333",
  product_key: PRODUCT_KEY,
  display_name: "US ETF Rotation",
  description: "Weekly ETF allocation with a Ridge score.",
  lifecycle_state: "active",
  deployment_generation: 2,
  active_product_version_id: VERSION_ID,
  latest_version_number: 1,
  decision_schedule_key: "weekly",
  production_activation_channel: "production_us_etf_exact20",
  market_key: "US",
  instrument_family: "etf",
  recommendation_state: "current",
  recommendation_decision_session: "2026-09-04",
  recommendation_effective_session: "2026-09-08",
  warning_codes: ["historical_membership_retrospective"],
  created_at: "2026-09-01T00:00:00Z",
  updated_at: "2026-09-04T00:00:00Z",
} as const;

const recommendation = {
  product_recommendation_id: RECOMMENDATION_ID,
  product_version_id: VERSION_ID,
  decision_session: "2026-09-04",
  decision_cutoff_at: "2026-09-04T21:00:00Z",
  effective_session: "2026-09-08",
  data_known_at: "2026-09-04T20:00:00Z",
  published_at: "2026-09-05T00:00:00Z",
  asset_pool_revision_id: "88888888-8888-4888-8888-888888888888",
  quality_gate_id: "99999999-9999-4999-8999-999999999999",
  schedule_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
  signal_transformation_fingerprint: "b".repeat(64),
  product_model_state_id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
  strategy_identity: "c".repeat(64),
  warning_codes: ["historical_membership_retrospective"],
  members: [
    {
      member_role: "risk",
      member_key: "risk:xlf",
      security_sid: "44444444-4444-4444-8444-444444444444",
      security_key: "v024:xlf",
      symbol: "XLF",
      name: "Financial Select Sector SPDR Fund",
      rank: 1,
      score: 0.82,
      selected: true,
      retained_by_buffer: false,
      target_weight: 0.6,
      missing_reason: null,
    },
    {
      member_role: "risk",
      member_key: "risk:xlk",
      security_sid: "55555555-5555-4555-8555-555555555555",
      security_key: "v024:xlk",
      symbol: "XLK",
      name: "Technology Select Sector SPDR Fund",
      rank: 2,
      score: 0.55,
      selected: false,
      retained_by_buffer: false,
      target_weight: 0,
      missing_reason: null,
    },
    {
      member_role: "reserve",
      member_key: "reserve:cash",
      security_sid: null,
      security_key: null,
      symbol: null,
      name: null,
      rank: null,
      score: null,
      selected: true,
      retained_by_buffer: false,
      target_weight: 0.4,
      missing_reason: null,
    },
  ],
};

const backtests = ["standard_10bps_per_side", "stress_20bps_per_side"].map(
  (costProfile, index) => ({
    cost_profile_key: costProfile,
    coverage_start: "2007-01-03",
    coverage_end: "2026-06-30",
    total_point_count: 4900,
    metrics: WINDOW_KEYS.flatMap((windowKey, windowIndex) => [
      { window_key: windowKey, scope: "strategy", metric_key: "cagr", value: (index === 0 ? 0.12 : 0.115) + windowIndex * 0.001, observation_count: 4900 },
      { window_key: windowKey, scope: "benchmark", metric_key: "cagr", value: 0.1, observation_count: 4900 },
      { window_key: windowKey, scope: "relative", metric_key: "cagr_spread", value: 0.02, observation_count: 4900 },
      { window_key: windowKey, scope: "strategy", metric_key: "sharpe_ratio", value: 0.81, observation_count: 4900 },
      { window_key: windowKey, scope: "strategy", metric_key: "maximum_drawdown", value: -0.23, observation_count: 4900 },
    ]),
    windows: WINDOW_KEYS.map((windowKey) => ({
      window_key: windowKey,
      availability_status: "eligible",
      resolved_start: "2007-01-03",
      resolved_end: "2026-06-30",
      observation_count: 4900,
    })),
    series: [
      { session_date: "2007-01-03", gross_nav: 1, net_nav: 1, benchmark_nav: 1, drawdown: 0 },
      { session_date: "2026-06-30", gross_nav: 6.5, net_nav: 5.9, benchmark_nav: 4.8, drawdown: -0.03 },
    ],
  }),
);

function installApi(timing = false, catalogItems: Array<Record<string, unknown>> = [summary]) {
  const calls: Array<{ url: string; method: string; body: string | null }> = [];
  let retired = false;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    calls.push({ url, method, body: init?.body ? String(init.body) : null });
    if (timing && url === "/api/v2/current/product-timing") {
      return Response.json([{ product_key: PRODUCT_KEY, product_version_id: VERSION_ID, can_run: true }]);
    }
    if (timing && url.startsWith(`/api/v2/current/products/${PRODUCT_KEY}/timing`)) {
      return Response.json({
        schema_version: "product_timing_view.v1", product_key: PRODUCT_KEY, product_version_id: VERSION_ID,
        decision_session: "2026-09-10", effective_session: "2026-09-11", parent_decision_session: "2026-09-04",
        known_at: "2026-09-10T07:00:00Z", state: "defensive", ready: true, raw_value: 0.04, percentile: 0.9,
        risk_scalar: "0.5", cash_weight: "0.5", emit_target: false, target_identity: "timing-target",
        weights: [{ security_sid: recommendation.members[0].security_sid, target_weight: "0.5" }],
        published_sessions: [], reused: method === "POST",
      });
    }
    if (url === "/api/v2/runtime-status") {
      return Response.json({
        maintenance_read_only: false,
        workspace_compatibility_epoch: "products-page-test",
      });
    }
    if (url === "/api/v2/current/products") {
      return Response.json({
        context: { system_version: "0.24.0", read_only: false },
        quality: { state: "warning", codes: summary.warning_codes },
        contract_version: "0.24.0",
        items: retired ? [] : catalogItems,
      });
    }
    if (url.startsWith(`/api/v2/current/products/${PRODUCT_KEY}?`)) {
      return Response.json({
        context: { system_version: "0.24.0", read_only: false },
        quality: { state: "warning", codes: summary.warning_codes },
        contract_version: "0.24.0",
        summary,
        versions: [{
          product_version_id: VERSION_ID,
          version_number: 1,
          semantic_fingerprint: "a".repeat(64),
          decision_schedule_key: "weekly",
          production_activation_channel: "production_us_etf_exact20",
          market_execution_environment_key: "us_etf_v1",
          model_keys: ["model/ridge_cross_sectional_regression/ridge_alpha1"],
          strategy_keys: ["strategy/cross_section_rank_top_k_etf/k3"],
          warning_codes: summary.warning_codes,
          created_at: "2026-09-01T00:00:00Z",
        }],
        selected_version_id: VERSION_ID,
        evidence: {
          product_research_evidence_id: "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
          source_experiment_identity: "experiment-task:fixture:cohort:weekly",
          source_plan_fingerprint: "d".repeat(64),
          benchmark_subject_security_key: "v024:spy",
          benchmark_dataset_revision_id: "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
          coverage_start: "2007-01-03",
          coverage_end: "2026-06-30",
          manifest_hash: "e".repeat(64),
          warning_codes: summary.warning_codes,
        },
        method: {
          factors: [{
            definition_id: "core.total_return.w20",
            display_name: "20-day total return",
            source_formula: "close_adj / lag(close_adj, 20) - 1",
          }],
          signals: [{ signal_definition_id: "signal.momentum", ordered_transform_document: [] }],
          model: { name: "Ridge", objective_semantics: "Predict forward cross-sectional rank." },
          strategy: { name: "ETF Top-K", research_hypothesis: "Hold the highest-ranked ETFs.", parameters: { target_k: 3 } },
          defense: null,
        },
        backtests,
        current_recommendation: recommendation,
        recommendation_history: [recommendation],
        runs: [{
          product_run_id: "66666666-6666-4666-8666-666666666666",
          product_version_id: VERSION_ID,
          decision_session: "2026-09-04",
          status: "completed",
          requested_at: "2026-09-05T00:00:00Z",
          started_at: "2026-09-05T00:00:00Z",
          finished_at: "2026-09-05T00:01:00Z",
          asset_pool_revision_id: "88888888-8888-4888-8888-888888888888",
          product_recommendation_id: RECOMMENDATION_ID,
          attempt_count: 1,
          failure_code: null,
          warning_codes: summary.warning_codes,
        }],
      });
    }
    if (url === `/api/v2/current/products/${PRODUCT_KEY}/run` && method === "POST") {
      return Response.json({
        context: { system_version: "0.24.0", read_only: false },
        quality: { state: "warning", codes: summary.warning_codes },
        contract_version: "0.24.0",
        product_key: PRODUCT_KEY,
        product_version_id: VERSION_ID,
        product_run_id: "77777777-7777-4777-8777-777777777777",
        decision_session: "2026-09-04",
        status: "completed",
        product_recommendation_id: RECOMMENDATION_ID,
        reused: true,
        warning_codes: summary.warning_codes,
        failure_code: null,
      });
    }
    if (url === "/api/v2/current/product-archives" && method === "POST") {
      return Response.json({archive_id: "a".repeat(64), archive_sha256: "b".repeat(64), verified: true, product_keys: [PRODUCT_KEY], file_count: 4, byte_count: 100});
    }
    if (url === `/api/v2/current/products/${PRODUCT_KEY}` && method === "DELETE") {
      retired = true;
      return new Response(null, { status: 204 });
    }
    return Response.json({ code: "not_found", message: "not found", request_id: "1" }, {
      status: 404,
      headers: { "X-Request-ID": "1" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return calls;
}

beforeEach(() => {
  queryClient.clear();
  window.localStorage.setItem("style-rotation-language", "zh-CN");
  window.history.replaceState({}, "", `/products/${PRODUCT_KEY}?lang=zh-CN`);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

test("Product page closes the method, evidence, allocation, and run-management loop", async () => {
  const calls = installApi();
  render(<App />);

  expect(await screen.findByRole("heading", { name: "US ETF Rotation" })).toBeInTheDocument();
  expect(screen.getAllByText("XLF")).toHaveLength(2);
  expect(screen.getAllByText("60.00%")).toHaveLength(2);
  expect(screen.getByText("40.00%")).toBeInTheDocument();
  expect(screen.getByText("20-day total return")).toBeInTheDocument();
  expect(screen.getByText("Ridge")).toBeInTheDocument();
  expect(screen.getByText("ETF Top-K")).toBeInTheDocument();
  expect(screen.getByRole("img", { name: "Product backtest NAV" })).toBeInTheDocument();
  expect(screen.getByText("全区间")).toBeInTheDocument();
  expect(screen.getByText("近 10 年")).toBeInTheDocument();
  expect(screen.getByText("近 4 年")).toBeInTheDocument();
  expect(screen.getByText("近 1 年")).toBeInTheDocument();
  expect(screen.getAllByText("最大回撤")).toHaveLength(4);
  expect(screen.getAllByText("-23.00%")).toHaveLength(4);
  expect(screen.getByText("v024:spy")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "20 bps / side" })).toBeInTheDocument();
  expect(screen.getByText("historical_membership_retrospective")).toBeInTheDocument();

  await waitFor(() => expect(screen.getByRole("button", { name: "立即生成推荐" })).toBeEnabled());
  fireEvent.click(screen.getByRole("button", { name: "立即生成推荐" }));
  await waitFor(() => expect(calls).toContainEqual({
    url: `/api/v2/current/products/${PRODUCT_KEY}/run`,
    method: "POST",
    body: null,
  }));
});

test("registered timing uses the version-bound timing action and hides the unscaled target", async () => {
  const calls = installApi(true);
  render(<App />);
  expect(await screen.findByRole("heading", { name: "择时后的目标配置" })).toBeInTheDocument();
  expect(await screen.findByText("防御配置")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "立即生成推荐" })).not.toBeInTheDocument();
  expect(screen.queryByText("60.00%")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "更新择时推荐" }));
  await waitFor(() => expect(calls).toContainEqual({
    url: `/api/v2/current/products/${PRODUCT_KEY}/timing/run?expected_product_version_id=${VERSION_ID}`,
    method: "POST", body: null,
  }));
  expect(calls.some(call => call.url.endsWith(`/${PRODUCT_KEY}/run`))).toBe(false);
});

test("Product retirement submits the exact confirmation and clears stale detail", async () => {
  const calls = installApi();
  render(<App />);

  expect(await screen.findByRole("heading", { name: "US ETF Rotation" })).toBeInTheDocument();
  const confirmation = screen.getByRole("textbox", { name: /输入产品键确认/ });
  const retire = screen.getByRole("button", { name: "永久删除" });
  expect(retire).toBeDisabled();

  fireEvent.change(confirmation, { target: { value: PRODUCT_KEY } });
  expect(retire).toBeDisabled();
  fireEvent.click(screen.getByRole("button", {name: /归档并核验全部产品/}));
  await waitFor(() => expect(retire).toBeEnabled());
  fireEvent.click(retire);

  await waitFor(() => expect(calls).toContainEqual({
    url: `/api/v2/current/products/${PRODUCT_KEY}`,
    method: "DELETE",
    body: JSON.stringify({ confirmation: PRODUCT_KEY, archive_id: "a".repeat(64) }),
  }));
  expect(await screen.findByRole("heading", { name: "还没有产品" })).toBeInTheDocument();
  expect(screen.queryByText("操作失败")).not.toBeInTheDocument();
});

test("Product catalog opens one independent complete detail page", async () => {
  installApi();
  window.history.replaceState({}, "", "/products?lang=zh-CN");
  render(<App />);

  expect(await screen.findByRole("heading", { name: "产品管理" })).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "当前推荐仓位" })).not.toBeInTheDocument();
  fireEvent.click(await screen.findByRole("link", { name: /查看完整详情/ }));
  expect(await screen.findByRole("heading", { name: "US ETF Rotation" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /返回产品目录/ })).toBeInTheDocument();
});


test("market and asset dropdowns filter locally and preserve selection on detail return", async () => {
  const calls = installApi(false, [summary,
    { ...summary, product_key: "cn_etf", display_name: "China ETF", market_key: "CN" },
    { ...summary, product_key: "us_stock", display_name: "US Stocks", instrument_family: "stock" },
  ]);
  window.history.replaceState({}, "", "/products?lang=zh-CN");
  render(<App />);
  expect(await screen.findByText("China ETF")).toBeInTheDocument();
  expect(screen.getByText("US Stocks")).toBeInTheDocument();
  expect(screen.getByLabelText("市场")).toHaveValue("");
  expect(screen.getByLabelText("资产类别")).toHaveValue("");
  fireEvent.change(screen.getByLabelText("市场"), { target: { value: "CN" } });
  expect(screen.queryByText("US Stocks")).not.toBeInTheDocument();
  expect(screen.getByText("China ETF")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("资产类别"), { target: { value: "stock" } });
  expect(screen.getByText("没有符合筛选条件的产品")).toBeInTheDocument();
  fireEvent.click(screen.getAllByRole("button", { name: "清除筛选" })[0]);
  expect(screen.getByText("US Stocks")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("市场"), { target: { value: "US" } });
  fireEvent.change(screen.getByLabelText("资产类别"), { target: { value: "etf" } });
  expect(screen.queryByText("US Stocks")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", { name: /查看完整详情/ }));
  expect(await screen.findByRole("heading", { name: "US ETF Rotation" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", { name: /返回产品目录/ }));
  expect(await screen.findByLabelText("市场")).toHaveValue("US");
  expect(screen.getByLabelText("资产类别")).toHaveValue("etf");
  expect(calls.filter(call => call.url === "/api/v2/current/products" && call.method !== "GET")).toHaveLength(0);
});


test("an active product can activate a different selected version without running it early", async () => {
  installApi();
  const original = globalThis.fetch;
  const nextVersion = "aaaaaaaa-1111-4111-8111-111111111111";
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const response = await original(input, init);
    const url = String(input);
    if (url.startsWith(`/api/v2/current/products/${PRODUCT_KEY}`) && (init?.method ?? "GET") === "GET"
      && !url.includes("timing")) {
      const body = await response.json();
      if (body.versions) {
        body.selected_version_id = nextVersion;
        body.versions.unshift({ ...body.versions[0], product_version_id: nextVersion, version_number: 2 });
      }
      return Response.json(body);
    }
    return response;
  });
  render(<App />);
  expect(await screen.findByRole("button", { name: "激活此版本 · v2" })).toBeEnabled();
  expect(screen.getByRole("button", { name: "立即生成推荐" })).toBeDisabled();
});


test.each([false, true])("framework version is independent of legacy timing availability failure=%s", async (unavailable) => {
  const calls = installApi(true);
  const original = globalThis.fetch;
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    if (unavailable && String(input).endsWith("/product-timing")) return Response.json({}, {status: 503});
    const response = await original(input, init);
    if (String(input).startsWith(`/api/v2/current/products/${PRODUCT_KEY}?`)) {
      const body = await response.json();
      body.method.strategy.framework_configuration = {selection: {
        investment: {activation_channel: "production_us_etf_exact20", selection: {mode: "all_pool"}},
        branches: [],
      }};
      return Response.json(body);
    }
    return response;
  });
  render(<App />);
  expect(await screen.findByRole("heading", {name: "上游配置总览"})).toBeInTheDocument();
  expect(screen.getByRole("button", {name: "立即生成推荐"})).toBeEnabled();
  expect(calls.some(call => call.url.endsWith("/product-timing"))).toBe(false);
  expect(screen.queryByText("当前择时绑定与所选版本不同，请切换到当前产品版本。")).not.toBeInTheDocument();
});


test("candidate exclusion reasons explain qualification separately from ranking", async () => {
  installApi();
  const original = globalThis.fetch;
  vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
    const response = await original(input, init);
    if (String(input).startsWith(`/api/v2/current/products/${PRODUCT_KEY}?`)) {
      const body = await response.json();
      if (body.current_recommendation) {
        const member = body.current_recommendation.members.find((m: {selected: boolean}) => !m.selected);
        if (member) member.missing_reason = "factor_history_not_ready";
      }
      return Response.json(body);
    }
    return response;
  });
  render(<App />);
  expect(await screen.findByText("因子所需有效历史不足")).toBeInTheDocument();
});
