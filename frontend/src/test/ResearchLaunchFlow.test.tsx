import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import App, { queryClient } from "../App";
import "../i18n";

const WINDOW_CHOICE_ID = "b".repeat(64);
const COMPILED_ID = "44444444-4444-4444-8444-444444444444";
const TASK_ID = "55555555-5555-4555-8555-555555555555";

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
  strategies: [
    {
      family_key: "cross_section_rank_top_k",
      variant_key: "cross_section_rank_top_k_large_cap",
      name: "Stock top-k",
      applicable_instrument_families: ["stock"],
      decision_schedule_keys: ["weekly", "monthly"],
    },
    {
      family_key: "cross_section_rank_top_k",
      variant_key: "cross_section_rank_top_k_etf",
      name: "ETF top-k",
      applicable_instrument_families: ["etf"],
      decision_schedule_keys: ["weekly", "monthly"],
    },
  ],
  strategy_presets: [
    {
      strategy_variant_key: "cross_section_rank_top_k_large_cap",
      preset_key: "k10",
      name: "K10",
      description: "stock",
      target_k: 10,
    },
    {
      strategy_variant_key: "cross_section_rank_top_k_etf",
      preset_key: "k2",
      name: "K2",
      description: "etf",
      target_k: 2,
    },
  ],
  defenses: [{
    variant_key: "rsp_spy63_relative_strength_defense",
    name: "RSP/SPY63",
    research_status: "exploratory",
  }],
};

const factorDefinition = {
  definition_id: "core.total_return.w20",
  display_name: "total_return.w20",
  namespace: "core",
  family_key: "total_return",
  applicable_asset_types: ["stock", "etf"],
  entity_axis: "security_panel",
  numeric_contract: "decimal_q18",
  known_at: "session_close",
  required_history_sessions: 20,
  research_status: "canonical",
  direction: "neutral",
  pack_keys: [],
  expression_fingerprint: "e".repeat(64),
  definition_kind: "asset_factor",
  taxonomy: {
    primary_dimension_key: "trend_momentum",
    primary_dimension_zh: "趋势与动量",
    primary_dimension_en: "Trend and momentum",
    subdimension_key: "total_return",
    subdimension_zh: "总收益",
    subdimension_en: "Total return",
    research_summary_zh: "总收益测试因子",
    research_summary_en: "Total-return test Factor",
    caveats_zh: [],
    caveats_en: [],
    documentation_fingerprint: "f".repeat(64),
  },
};

interface CapturedRequest {
  url: string;
  method: string;
  body: Record<string, unknown> | null;
}

function installApi() {
  const requests: CapturedRequest[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? "GET";
    requests.push({
      url,
      method,
      body: typeof init?.body === "string"
        ? JSON.parse(init.body) as Record<string, unknown>
        : null,
    });
    if (url === "/api/v2/runtime-status") {
      return Response.json({
        maintenance_read_only: false,
        workspace_compatibility_epoch: "wp6.3-test-epoch",
      });
    }
    if (url === "/api/v2/current/asset-pools?profile=research_backtest") {
      return Response.json({ items: [
        {
          asset_pool_revision_id: "77777777-7777-4777-8777-777777777777",
          profile: "research_backtest",
          activation_channel: "research_us_stock_sp500_historical",
          universe_key: "S&P 500 Research Pool",
          membership_mode: "reconstructed",
          coverage_start: "2006-01-03",
          coverage_end: "2026-06-30",
          available_security_count: 500,
          release_fingerprint: "c".repeat(64),
          generation: 1,
          market_keys: ["US"],
          instrument_families: ["stock"],
          currencies: ["USD"],
          calendar_keys: ["XNYS"],
        },
        {
          asset_pool_revision_id: "77777777-7777-4777-8777-777777777777",
          profile: "research_backtest",
          activation_channel: "research_us_etf_exact20",
          universe_key: "ETF Research Pool",
          membership_mode: "fixed_research_selection",
          coverage_start: "1993-01-29",
          coverage_end: "2026-06-30",
          available_security_count: 20,
          release_fingerprint: "c".repeat(64),
          generation: 1,
          market_keys: ["US"],
          instrument_families: ["etf"],
          currencies: ["USD"],
          calendar_keys: ["XNYS"],
        },
        {
          asset_pool_revision_id: "77777777-7777-4777-8777-777777777777",
          profile: "research_backtest",
          activation_channel: "research_cn_etf_style9_plus_star1",
          universe_key: "A股风格 ETF 9+1",
          membership_mode: "fixed_research_selection",
          coverage_start: "2005-02-23",
          coverage_end: "2026-08-27",
          available_security_count: 10,
          release_fingerprint: "c".repeat(64),
          generation: 1,
          market_keys: ["CN"],
          instrument_families: ["etf"],
          currencies: ["CNY"],
          calendar_keys: ["XSHG", "XSHE"],
        },
      ] });
    }
    if (url.includes("/api/v2/current/asset-pools/") && url.includes("/assets?")) {
      const cn = url.includes("research_cn_etf_style9_plus_star1");
      const etf = cn || url.includes("research_us_etf_exact20");
      const assetCount = etf && !cn ? 2 : 10;
      return Response.json({
        asset_pool_revision_id: "77777777-7777-4777-8777-777777777777",
        activation_channel: cn
          ? "research_cn_etf_style9_plus_star1"
          : etf
            ? "research_us_etf_exact20"
            : "research_us_stock_sp500_historical",
        release_fingerprint: "c".repeat(64),
        items: Array.from({ length: assetCount }, (_, index) => ({
          security_sid: `${String(index + 1).padStart(8, "0")}-1111-4111-8111-${String(index + 1).padStart(12, "0")}`,
          security_key: cn
            ? `cn:xshg:${510300 + index}`
            : etf ? `v024:etf-${index + 1}` : `v024:stock-${index + 1}`,
          symbol: cn
            ? String(510300 + index)
            : index === 0 ? (etf ? "SPY" : "AAPL") : `${etf ? "ETF" : "STK"}${index + 1}`,
          name: index === 0
            ? (cn ? "300ETF" : etf ? "SPDR S&P 500 ETF Trust" : "Apple Inc.")
            : `${etf ? "ETF" : "Stock"} ${index + 1}`,
          market_key: cn ? "CN" : "US",
          instrument_family: etf ? "etf" : "stock",
          venue_mic: cn ? "XSHG" : "XNAS",
          currency: cn ? "CNY" : "USD",
          calendar_key: cn ? "XSHG" : "XNYS",
          available_from: "2006-01-03",
          available_to: null,
          interval_count: 1,
          currently_available: true,
        })),
      });
    }
    if (url.includes("/api/v2/current/asset-pools/") && url.includes("/information?")) {
      const securitySid = url.split("/assets/", 2)[1].split("/information", 1)[0];
      return Response.json({
        context: { api_version: "v2", system_version: "0.24.0", read_only: false },
        quality: { state: "partial", codes: ["asset_information.identity_only"] },
        contract_version: "0.24.0",
        security_sid: securitySid,
        security_key: "aapl",
        symbol: "AAPL",
        name: "Apple Inc.",
        market_key: "US",
        instrument_family: "stock",
        venue_mic: "XNAS",
        currency: "USD",
        calendar_key: "XNYS",
        available_from: "2006-01-03",
        available_to: null,
        currently_available: true,
        information_version: "0.24.0",
        information_quality: "identity_only",
        summary_zh: "Apple Inc.（AAPL）是候鸟资产目录中的美国上市个股。",
        summary_en: "Apple Inc. (AAPL) is a US-listed stock identity.",
        research_notes_zh: "公司业务和行业说明尚未经过 v0.24 专门复核。",
        research_notes_en: "Company business and sector facts are not yet curated.",
        classification: {
          classification_key: "identity_only",
          classification_role: "descriptive_only",
        },
        sources: [{
          source_type: "reviewed_internal",
          label: "v0.24 已迁移资产身份与上市证据",
          uri: "catalog.security/catalog.listing",
          as_of: null,
        }],
        information_fingerprint: "f".repeat(64),
        updated_at: "2026-09-09T00:00:00Z",
      });
    }
    if (url.startsWith("/api/v2/current/research-methods?")) {
      const activationChannel = new URLSearchParams(url.split("?", 2)[1]).get(
        "activation_channel",
      ) ?? "";
      const cn = activationChannel === "research_cn_etf_style9_plus_star1";
      const etf = cn || activationChannel === "research_us_etf_exact20";
      const strategyVariant = etf
        ? "cross_section_rank_top_k_etf"
        : "cross_section_rank_top_k_large_cap";
      return Response.json({
        scope: {
          asset_pool_revision_id: "77777777-7777-4777-8777-777777777777",
          activation_channel: activationChannel,
          release_fingerprint: "c".repeat(64),
          universe_key: cn
            ? "A股风格 ETF 9+1"
            : etf ? "ETF Research Pool" : "S&P 500 Research Pool",
          market_key: cn ? "CN" : "US",
          instrument_family: etf ? "etf" : "stock",
          currency: cn ? "CNY" : "USD",
          calendar_keys: cn ? ["XSHG", "XSHE"] : ["XNYS"],
          market_execution_environment_key: cn
            ? "cn_domestic_equity_etf_v1"
            : etf ? "us_etf_v1" : "us_sp500_stock_v1",
        },
        methods: {
          ...methods,
          strategies: methods.strategies.filter(
            (item) => item.variant_key === strategyVariant,
          ),
          strategy_presets: methods.strategy_presets.filter(
            (item) => item.strategy_variant_key === strategyVariant,
          ),
          defenses: etf ? [] : methods.defenses,
        },
      });
    }
    if (url === "/api/v2/current/factor-selections/resolve") {
      const body = typeof init?.body === "string"
        ? JSON.parse(init.body) as { asset_type: string; definition_ids: string[] }
        : { asset_type: "stock", definition_ids: [] };
      const available = body.definition_ids.filter(
        (definitionId) => definitionId === "core.total_return.w20",
      );
      return Response.json({
        asset_type: body.asset_type,
        requested_definition_ids: body.definition_ids,
        items: available.map(() => factorDefinition),
        missing_definition_ids: body.definition_ids.filter(
          (definitionId) => !available.some((item) => item === definitionId),
        ),
        library_fingerprint: "e".repeat(64),
      });
    }
    if (url.startsWith("/api/v2/current/factor-library/facets?")) {
      return Response.json({
        asset_type: "stock",
        scope_counts: { asset: 1, context: 0 },
        namespace_counts: { core: 1 },
        family_counts: { total_return: 1 },
        primary_dimension_counts: { trend_momentum: 1 },
        subdimension_counts: { total_return: 1 },
        pack_counts: {},
        operator_count: 1,
      });
    }
    if (url.startsWith("/api/v2/current/factor-library?")) {
      const params = new URLSearchParams(url.split("?", 2)[1]);
      const isContext = params.get("scope") === "context";
      const isEtf = params.get("asset_type") === "etf";
      const item = isEtf ? {
        ...factorDefinition,
        definition_id: "etf.total_return.w20",
      } : factorDefinition;
      return Response.json({
        total_count: isContext ? 0 : 1,
        offset: Number(params.get("offset") ?? 0),
        limit: Number(params.get("limit") ?? 40),
        items: isContext ? [] : [item],
        library_fingerprint: "e".repeat(64),
      });
    }
    if (url === "/api/v2/current/experiment-window-choices") {
      return Response.json({ choices: [{
        choice_id: WINDOW_CHOICE_ID,
        policy_choice_key: "earliest_complete",
        label: "Earliest complete configuration · 2006-11-10",
        is_default: true,
        asset_pool_revision_id: "77777777-7777-4777-8777-777777777777",
        asset_pool_release_fingerprint: "c".repeat(64),
        asset_selection_mode: "all_pool",
        eligibility_algorithm_key: "dynamic_time_local_pool_v1",
        selected_security_count: 500,
        required_factor_history_sessions: 20,
        required_model_readiness_sessions: 189,
        minimum_strategy_population: 10,
        required_start_population: 290,
        active_start_population: 500,
        factor_ready_start_population: 498,
        expected_member_start_population: 500,
        minimum_member_coverage_ratio: 0.58,
        minimum_factor_coverage_ratio: 0.9,
        history_dataset_roles: ["calendar", "valuation_market"],
        result_dataset_roles: ["benchmark_market", "calendar", "valuation_market"],
        history_coverage_start: "2006-01-03",
        result_coverage_start: "2006-11-10",
        configuration_coverage_end: "2026-06-30",
        window: {
          requested_start: "2006-11-10",
          requested_end: "2026-06-30",
          input_history_start: "2006-01-03",
          first_factor_ready_session: "2006-02-01",
          first_model_prediction_session: "2006-11-10",
          first_decision_session: "2006-11-17",
          first_execution_session: "2006-11-20",
          last_valid_decision_session: "2026-06-29",
          last_valid_execution_session: "2026-06-30",
          result_end_session: "2026-06-30",
        },
      }] });
    }
    if (url === "/api/v2/current/experiment-compilations") {
      return Response.json({
        compiled_experiment_id: COMPILED_ID,
        plan_fingerprint: "d".repeat(64),
        compiled_at: "2026-09-06T00:00:00Z",
        window_choice_id: WINDOW_CHOICE_ID,
        asset_pool_revision_id: "77777777-7777-4777-8777-777777777777",
        signal_count: 1,
        model_count: 1,
        branch_count: 4,
        schedule_keys: ["weekly", "monthly"],
      }, { status: 201 });
    }
    if (url === "/api/v2/current/experiment-tasks" && method === "POST") {
      return Response.json({
        task_id: TASK_ID,
        status: "queued",
        revision: 0,
        submitted_at: "2026-09-06T00:00:00Z",
      }, { status: 202 });
    }
    if (url === `/api/v2/current/experiment-tasks/${TASK_ID}`) {
      return Response.json({
        context: { system_version: "0.24.0", read_only: false },
        quality: { state: "partial", codes: [] },
        contract_version: "0.24.0",
        task_id: TASK_ID,
        plan_fingerprint: "d".repeat(64),
        status: "queued",
        submitted_at: "2026-09-06T00:00:00Z",
        updated_at: "2026-09-06T00:00:00Z",
        revision: 0,
        current_stage: null,
        current_stage_completed_units: 0,
        current_stage_total_units: 0,
        current_stage_elapsed_seconds: null,
        completed_stage_count: 0,
        total_stage_count: 10,
        result_available: false,
        successful_branch_count: 0,
        failed_branch_count: 0,
        product_promotion_allowed: false,
        attempt_count: 0,
        maximum_attempts: 2,
        cancellation_requested: false,
        retry_available: false,
      }, { headers: { ETag: '"revision-0"' } });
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
  window.history.replaceState({}, "", "/experiment-launch?lang=zh-CN");
});

afterEach(() => {
  vi.unstubAllGlobals();
});

test("a legal window is rendered but compilation waits for explicit confirmation", async () => {
  const requests = installApi();
  render(<App />);

  const windowSelect = await screen.findByRole("combobox", {
    name: /回测评价起点/,
  });
  const launch = screen.getByRole("button", {
    name: /确认窗口并启动实验|Confirm window and launch/,
  });
  expect(windowSelect).toHaveValue("");
  expect(launch).toBeDisabled();
  expect(requests.some((item) => item.url.endsWith("experiment-compilations"))).toBe(false);

  fireEvent.change(windowSelect, { target: { value: WINDOW_CHOICE_ID } });
  expect(windowSelect).toHaveValue(WINDOW_CHOICE_ID);
  expect(launch).toBeEnabled();
  expect(screen.getByText(/配置数据：暖机依赖从 2006-01-03 可用/)).toBeInTheDocument();
  expect(screen.getByText(/2006-11-10 以现金净值、策略净值及 SPY 基准均为 1/))
    .toBeInTheDocument();
  expect(requests.some((item) => item.url.endsWith("experiment-compilations"))).toBe(false);
  fireEvent.click(launch);

  await waitFor(() => expect(
    requests.some((item) => item.url === "/api/v2/current/experiment-tasks"),
  ).toBe(true));
  const compilation = requests.find((item) => item.url.endsWith("experiment-compilations"));
  expect(compilation?.body?.window_choice_id).toBe(WINDOW_CHOICE_ID);
  const compilationIndex = requests.indexOf(compilation!);
  const submissionIndex = requests.findIndex((item) => item.url === "/api/v2/current/experiment-tasks");
  expect(compilationIndex).toBeLessThan(submissionIndex);
});

test("an incompatible Asset Pool change is reconciled across routes and blocks launch", async () => {
  window.history.replaceState({}, "", "/research-context?lang=zh-CN");
  const requests = installApi();
  render(<App />);

  const etfPool = await screen.findByRole("radio", { name: /ETF Research Pool/ });
  fireEvent.click(etfPool);
  expect(await screen.findByText(/旧策略与当前资产类型不兼容/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("radio", { name: /严格人工子集/ }));
  const spy = await screen.findByRole("checkbox", { name: /SPY.*SPDR S&P 500 ETF Trust/ });
  fireEvent.click(spy);
  expect(spy).toBeChecked();
  fireEvent.click(screen.getByRole("link", { name: "5 · Launch" }));

  expect(await screen.findByText(/配置尚不可运行|Configuration is not runnable/))
    .toBeInTheDocument();
  expect(screen.getByRole("button", {
    name: /确认窗口并启动实验|Confirm window and launch/,
  })).toBeDisabled();
  expect(requests.filter((item) => item.url.endsWith("experiment-window-choices"))).toHaveLength(0);
});

test("A-share ETF navigation exposes only pool-compatible research methods", async () => {
  window.history.replaceState({}, "", "/research-context?lang=zh-CN");
  installApi();
  render(<App />);

  fireEvent.click(await screen.findByRole("radio", { name: /A股风格 ETF 9\+1/ }));
  fireEvent.click(screen.getByRole("link", { name: "4 · Strategy" }));

  expect(await screen.findByRole("radio", { name: /ETF top-k/ })).toBeInTheDocument();
  expect(screen.queryByRole("radio", { name: /Stock top-k/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("option", { name: /RSP\/SPY63/ })).not.toBeInTheDocument();
});

test("the Asset Pool page supports an explicit Security subset", async () => {
  window.history.replaceState({}, "", "/research-context?lang=zh-CN");
  const requests = installApi();
  render(<App />);

  fireEvent.click(await screen.findByRole("radio", { name: /严格人工子集/ }));
  expect(screen.getByText(/不等于动态整池/)).toBeInTheDocument();
  fireEvent.click(await screen.findByRole("button", { name: /全部加入固定子集/ }));

  expect(screen.getByRole("checkbox", { name: /AAPL.*Apple Inc\./ })).toBeChecked();
  expect(screen.getByText(/10 个已选/)).toBeInTheDocument();

  fireEvent.click(screen.getByRole("link", { name: "5 · Launch" }));
  await screen.findByRole("combobox", { name: /回测评价起点/ });
  const choiceRequest = requests.find((item) => item.url.endsWith("experiment-window-choices"));
  const draft = choiceRequest?.body?.draft as {
    asset_selection: { mode: string; security_sids: string[] };
  };
  expect(draft.asset_selection.mode).toBe("subset");
  expect(draft.asset_selection.security_sids).toHaveLength(10);
});

test("the Asset Pool page exposes information without changing dynamic membership", async () => {
  window.history.replaceState({}, "", "/research-context?lang=zh-CN");
  const requests = installApi();
  render(<App />);

  expect(await screen.findByRole("radio", { name: /动态整池/ })).toBeChecked();
  fireEvent.click(await screen.findByRole("button", { name: /查看 AAPL 资料/ }));

  expect(await screen.findByRole("heading", { name: /AAPL · Apple Inc\./ }))
    .toBeInTheDocument();
  expect(screen.getByText(/仅供研究理解，不参与实验准入/)).toBeInTheDocument();
  expect(screen.getByText(/公司业务和行业说明尚未经过/)).toBeInTheDocument();
  expect(screen.getByRole("radio", { name: /动态整池/ })).toBeChecked();
  expect(requests.some((item) => item.url.includes("/information?profile=research_backtest")))
    .toBe(true);
});

test("mounted main journey crosses every research step and hands one task to the run page", async () => {
  window.history.replaceState({}, "", "/research-context?lang=zh-CN");
  const requests = installApi();
  render(<App />);

  expect(await screen.findByRole("heading", { level: 1, name: /资产池|Asset Pool/ }))
    .toBeInTheDocument();
  expect(await screen.findByRole("radio", { name: /S&P 500 Research Pool/ }))
    .toBeChecked();

  fireEvent.click(screen.getByRole("link", { name: "2 · Factors" }));
  expect(await screen.findByRole("heading", { level: 1, name: /因子与信号|Factors and signals/ }))
    .toBeInTheDocument();
  expect(await screen.findByRole("checkbox", { name: "Remove core.total_return.w20" }))
    .toBeChecked();

  fireEvent.click(screen.getByRole("link", { name: "3 · Model" }));
  expect(await screen.findByRole("heading", { level: 1, name: /模型|Model/ }))
    .toBeInTheDocument();
  expect(await screen.findByRole("radio", { name: /Ridge/ })).toBeChecked();

  fireEvent.click(screen.getByRole("link", { name: "4 · Strategy" }));
  expect(await screen.findByRole("heading", { level: 1, name: /策略与调仓|Strategy and schedules/ }))
    .toBeInTheDocument();
  expect(await screen.findByRole("radio", { name: /Stock top-k/ })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "weekly" })).toBeChecked();
  expect(screen.getByRole("checkbox", { name: "monthly" })).toBeChecked();

  fireEvent.click(screen.getByRole("link", { name: "5 · Launch" }));
  const windowChoice = await screen.findByRole("combobox", {
    name: /回测评价起点/,
  });
  fireEvent.change(windowChoice, { target: { value: WINDOW_CHOICE_ID } });
  fireEvent.click(screen.getByRole("button", {
    name: /确认窗口并启动实验|Confirm window and launch/,
  }));

  expect(await screen.findByRole("heading", { level: 1, name: /当前实验运行|Current experiment run/ }))
    .toBeInTheDocument();
  expect(await screen.findByText(/实验已排队|Experiment queued/)).toBeInTheDocument();
  expect(await screen.findByRole("progressbar")).toHaveAttribute("aria-valuenow", "0");
  expect(window.location.pathname).toBe("/experiments");
  expect(window.location.search).toContain(`experiment_task=${TASK_ID}`);
  expect(requests.filter((item) => item.url === "/api/v2/current/experiment-compilations"))
    .toHaveLength(1);
  expect(requests.filter((item) => item.url === "/api/v2/current/experiment-tasks"
    && item.method === "POST")).toHaveLength(1);
});
