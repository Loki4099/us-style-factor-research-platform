import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import App, { queryClient } from "../App";
import "../i18n";
import { reconcileCurrentBrowserSessionEpoch, storeCurrentExperimentTask } from "../experiment/session";

const TASK_ID = "66666666-6666-4666-8666-666666666666";
const RUN_ID = "77777777-7777-4777-8777-777777777777";
const EPOCH = "wp6.5-test-epoch";

function installApi({ productEligible = false } = {}) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === "/api/v2/runtime-status") {
      return Response.json({
        maintenance_read_only: false,
        workspace_compatibility_epoch: EPOCH,
      });
    }
    if (url === `/api/v2/current/experiment-tasks/${TASK_ID}`) {
      return Response.json({
        context: { system_version: "0.24.0", read_only: false },
        quality: productEligible
          ? { state: "ok", codes: [] }
          : { state: "warning", codes: ["experiment.task_incomplete"] },
        contract_version: "0.24.0",
        task_id: TASK_ID,
        plan_fingerprint: "a".repeat(64),
        status: productEligible ? "completed" : "incomplete",
        submitted_at: "2026-09-06T00:00:00Z",
        updated_at: "2026-09-06T00:01:00Z",
        revision: 12,
        current_stage: "evaluate_results",
        current_stage_completed_units: 2,
        current_stage_total_units: 2,
        current_stage_elapsed_seconds: 0.4,
        completed_stage_count: 10,
        total_stage_count: 10,
        result_available: true,
        successful_branch_count: productEligible ? 2 : 1,
        failed_branch_count: productEligible ? 0 : 1,
        product_promotion_allowed: productEligible,
        attempt_count: 1,
        maximum_attempts: 2,
        cancellation_requested: false,
        retry_available: false,
        failure: null,
        error_summary: null,
      }, { headers: { ETag: '"revision-12"' } });
    }
    if (url === `/api/v2/current/experiment-tasks/${TASK_ID}/result?max_points=600`) {
      return Response.json({
        context: { system_version: "0.24.0", read_only: false },
        quality: productEligible
          ? { state: "ok", codes: [] }
          : { state: "warning", codes: ["experiment.task_incomplete"] },
        contract_version: "0.24.0",
        task_id: TASK_ID,
        task_status: productEligible ? "completed" : "incomplete",
        product_promotion_allowed: productEligible,
        plan_fingerprint: "a".repeat(64),
        run_context_id: "b".repeat(64),
        asset_pool_revision_id: "88888888-8888-4888-8888-888888888888",
        requested_start: "2007-01-03",
        requested_end: "2026-06-30",
        branches: [{
          experiment_run_id: RUN_ID,
          result_id: "99999999-9999-4999-8999-999999999999",
          evaluation_id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
          model_member_id: "model.ridge.alpha1",
          strategy_member_id: "strategy.top_k",
          strategy_variant_key: "cross_section_rank_top_k_large_cap",
          strategy_preset_key: "k10",
          schedule_key: "monthly",
          cost_profile_key: "standard_10bps_per_side",
          defense_variant_key: "none",
          quality_status: "passed",
          execution_stats: {
            session_count: 4_900,
            decision_count: 234,
            trade_count: 1_024,
            unique_traded_security_count: 480,
            input_panel_reused: true,
            gross_path_reused: false,
          },
          windows: [{
            window_key: "full_history",
            availability_status: "eligible",
            exclusion_reason: null,
            requested_start: "2007-01-03",
            requested_end: "2026-06-30",
            resolved_start: "2007-01-03",
            resolved_end: "2026-06-30",
            observation_count: 4_900,
            metrics: [
              { scope: "strategy", metric_key: "cagr", value: 0.12, reason_code: null, observation_count: 4_900 },
              { scope: "benchmark", metric_key: "cagr", value: 0.09, reason_code: null, observation_count: 4_900 },
              { scope: "relative", metric_key: "cagr_spread", value: 0.03, reason_code: null, observation_count: 4_900 },
              { scope: "strategy", metric_key: "sharpe_ratio", value: 0.8, reason_code: null, observation_count: 4_900 },
              { scope: "strategy", metric_key: "maximum_drawdown", value: -0.31, reason_code: null, observation_count: 4_900 },
            ],
          }],
          total_path_points: 4_900,
          returned_path_points: 4,
          series: [
            { session_date: "2007-01-03", gross_nav: 1, net_nav: 1, benchmark_nav: 1, drawdown: 0 },
            { session_date: "2012-05-01", gross_nav: 1.8, net_nav: 1.7, benchmark_nav: 1.4, drawdown: -0.04 },
            { session_date: "2020-03-23", gross_nav: 3.1, net_nav: 2.7, benchmark_nav: 2.4, drawdown: -0.31 },
            { session_date: "2026-06-30", gross_nav: 7.2, net_nav: 6.3, benchmark_nav: 5.1, drawdown: -0.03 },
          ],
        }],
        branch_failures: productEligible ? [] : [{
          cell_request_id: "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
          experiment_run_id: null,
          stage_key: "simulate_backtest",
          blocked_stages: ["evaluate_results"],
          error_type: "ExperimentRuntimeError",
          summary: "The experiment runtime recorded an internal error.",
          occurred_at: "2026-09-06T00:00:30Z",
        }],
      });
    }
    if (
      productEligible
      && url === `/api/v2/current/experiment-tasks/${TASK_ID}/promote-product`
      && init?.method === "POST"
    ) {
      return Response.json({
        context: { system_version: "0.24.0", read_only: false },
        quality: { state: "warning", codes: ["historical_membership_retrospective"] },
        contract_version: "0.24.0",
        product_definition_id: "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
        product_version_id: "dddddddd-dddd-4ddd-8ddd-dddddddddddd",
        product_research_evidence_id: "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee",
        product_key: "monthly_momentum",
        version_number: 1,
        product_version_fingerprint: "c".repeat(64),
        evidence_fingerprint: "d".repeat(64),
        warning_codes: ["historical_membership_retrospective"],
        reused: false,
      }, { status: 201 });
    }
    return Response.json({ code: "not_found", message: "not found", request_id: "1" }, {
      status: 404,
      headers: { "X-Request-ID": "1" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

beforeEach(() => {
  queryClient.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("style-rotation-language", "en");
  window.history.replaceState({}, "", `/experiments?lang=en&experiment_task=${TASK_ID}`);
  reconcileCurrentBrowserSessionEpoch(EPOCH);
  storeCurrentExperimentTask(TASK_ID, { status: "incomplete", revision: 12 });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

test("incomplete task renders successful result, sanitized failure, and Product prohibition together", async () => {
  const fetchMock = installApi();
  render(<App />);

  expect(await screen.findByRole("heading", { name: /本次实验结果|Experiment result/ }))
    .toBeInTheDocument();
  expect(screen.getByText(/1 个成功分支|1 successful branches/)).toBeInTheDocument();
  expect(screen.getByRole("tab", { name: /月频|Monthly/ })).toBeInTheDocument();
  expect(screen.getByRole("img", { name: /净值、毛值和基准|Net, gross and benchmark/ }))
    .toBeInTheDocument();
  expect(screen.getByText(/失败分支诊断|Failed branch diagnostics/)).toBeInTheDocument();
  expect(screen.getByText(/运行服务已记录内部错误|runtime recorded an internal error/))
    .toBeInTheDocument();
  expect(screen.getByText(/禁止晋升为 Product 证据|Product evidence promotion prohibited/))
    .toBeInTheDocument();
  expect(document.body.textContent).not.toContain("password=never-publish");

  const resultRequests = () => fetchMock.mock.calls.filter(
    ([url]) => String(url).includes(`/${TASK_ID}/result?`),
  ).length;
  expect(resultRequests()).toBe(1);
  fireEvent.click(screen.getByRole("link", { name: "API" }));
  expect(await screen.findByRole("heading", { name: "Current API" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", { name: /实验|Experiments/ }));
  expect(await screen.findByRole("heading", { name: /本次实验结果|Experiment result/ }))
    .toBeInTheDocument();
  await waitFor(() => expect(resultRequests()).toBe(1));
});

test("complete task can be explicitly promoted into durable Product evidence", async () => {
  const fetchMock = installApi({ productEligible: true });
  render(<App />);

  expect(await screen.findByText(/将完整实验晋升为 Product|Promote complete experiment to Product/))
    .toBeInTheDocument();
  fireEvent.change(screen.getByLabelText(/Product 标识|Product key/, { selector: "input" }), {
    target: { value: "monthly_momentum" },
  });
  fireEvent.change(screen.getByLabelText(/显示名称|Display name/), {
    target: { value: "Monthly Momentum" },
  });
  fireEvent.click(screen.getByLabelText(/我确认把|I confirm copying/));
  fireEvent.click(screen.getByRole("button", { name: /晋升为 Product|Promote to Product/ }));

  expect(await screen.findByText(/Product 版本已创建|Product version created/)).toBeInTheDocument();
  expect(screen.getByText("monthly_momentum · v1")).toBeInTheDocument();
  expect(screen.getByText(/研究证据现已由 Product 持有|evidence is now Product-owned/)).toBeInTheDocument();
  const promotionCall = fetchMock.mock.calls.find(
    ([url]) => String(url).endsWith(`/${TASK_ID}/promote-product`),
  );
  expect(promotionCall).toBeDefined();
  expect(JSON.parse(String(promotionCall?.[1]?.body))).toMatchObject({
    source_experiment_run_id: RUN_ID,
    product_key: "monthly_momentum",
    display_name: "Monthly Momentum",
    user_confirmation: true,
  });
});
