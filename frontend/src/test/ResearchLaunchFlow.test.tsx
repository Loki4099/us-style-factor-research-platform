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
      decision_schedule_keys: ["weekly", "monthly"],
    },
    {
      family_key: "cross_section_rank_top_k",
      variant_key: "cross_section_rank_top_k_etf",
      name: "ETF top-k",
      decision_schedule_keys: ["weekly", "monthly"],
    },
  ],
  strategy_presets: [
    {
      strategy_variant_key: "cross_section_rank_top_k_large_cap",
      preset_key: "k10",
      name: "K10",
      description: "stock",
    },
    {
      strategy_variant_key: "cross_section_rank_top_k_etf",
      preset_key: "k2",
      name: "K2",
      description: "etf",
    },
  ],
  defenses: [],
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
          activation_channel: "research_us_stock_sp500_historical",
          universe_key: "S&P 500 Research Pool",
          coverage_start: "2007-01-03",
          coverage_end: "2026-06-30",
          eligible_security_count: 500,
        },
        {
          activation_channel: "research_us_etf_exact20",
          universe_key: "ETF Research Pool",
          coverage_start: "2007-01-03",
          coverage_end: "2026-06-30",
          eligible_security_count: 20,
        },
      ] });
    }
    if (url === "/api/v2/current/research-methods") {
      return Response.json({ methods });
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
        policy_choice_key: "full_cycle_2007",
        label: "2007 full-cycle research baseline",
        is_default: true,
        asset_pool_revision_id: "77777777-7777-4777-8777-777777777777",
        asset_pool_release_fingerprint: "c".repeat(64),
        window: {
          requested_start: "2007-01-03",
          requested_end: "2026-06-30",
          input_history_start: "2006-01-03",
          first_factor_ready_session: "2006-02-01",
          first_model_prediction_session: "2007-01-03",
          first_decision_session: "2007-01-05",
          first_execution_session: "2007-01-08",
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

  const windowRadio = await screen.findByRole("radio", {
    name: /2007 full-cycle research baseline/,
  });
  const launch = screen.getByRole("button", {
    name: /确认窗口并启动实验|Confirm window and launch/,
  });
  expect(windowRadio).not.toBeChecked();
  expect(launch).toBeDisabled();
  expect(requests.some((item) => item.url.endsWith("experiment-compilations"))).toBe(false);

  fireEvent.click(windowRadio);
  expect(launch).toBeEnabled();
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
  fireEvent.click(screen.getByRole("link", { name: "5 · Launch" }));

  expect(await screen.findByText(/配置尚不可运行|Configuration is not runnable/))
    .toBeInTheDocument();
  expect(screen.getByRole("button", {
    name: /确认窗口并启动实验|Confirm window and launch/,
  })).toBeDisabled();
  expect(requests.filter((item) => item.url.endsWith("experiment-window-choices"))).toHaveLength(0);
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
  const windowChoice = await screen.findByRole("radio", {
    name: /2007 full-cycle research baseline/,
  });
  fireEvent.click(windowChoice);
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
