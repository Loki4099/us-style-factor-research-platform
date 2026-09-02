import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, expect, test, vi } from "vitest";

import { api } from "../api/client";
import i18n from "../i18n";
import { CurrentProductsPage } from "../pages/CurrentProductsPage";

const enrollmentId = "00000000-0000-4000-8000-000000000021";
const evidenceId = "00000000-0000-4000-8000-000000000022";
const item = {
  product_enrollment_id: enrollmentId,
  enrollment_artifact_id: "00000000-0000-4000-8000-000000000023",
  product_key: "momentum_top10",
  name: "Momentum Top 10",
  execution_version_number: 1,
  execution_fingerprint: "a".repeat(64),
  source_result_evidence_snapshot_id: evidenceId,
  configuration_snapshot_id: "00000000-0000-4000-8000-000000000024",
  configuration_fingerprint: "b".repeat(64),
  configuration: {
    factor_selection: {
      ordered_definition_ids: ["core.momentum.w252"],
      model_feature_schema: {
        ordered_definition_ids: ["core.momentum.w252"],
        interactions: [],
      },
    },
    signal_views: [{
      source_definition_id: "core.momentum.w252",
      transform_document: [
        { transform: "cs_rank", direction: 1 },
        { transform: "signed_view", direction: 1 },
      ],
    }],
  },
  display: {
    factor_selection: { definitions: [{ definition_id: "core.momentum.w252", display_name: "12-month momentum" }] },
    aggregation: {
      name: "Ridge regression ensemble",
      family_key: "ridge_regression",
      trainable_ensemble: {
        member_count: 2,
        target_groups: [{
          target_key: "forward_return_h5",
          target_name: "Forward return H5",
          members: [
            { training_preset_key: "ridge_default_v1", training_preset_name: "Ridge default" },
            { training_preset_key: "ridge_strong_v1", training_preset_name: "Ridge strong" },
          ],
        }],
      },
    },
    strategy: { name: "Top 10", parameter_preset: { name: "Top 10" } },
    defense: { name: "No defense", none: true },
  },
  lifecycle: "active",
  health: "observing",
  first_eligible_decision_session_id: "00000000-0000-4000-8000-000000000025",
  frequency: "weekly" as const,
  first_eligible_decision_session: "2026-07-03",
  next_pending_decision_session: "2026-07-03",
  next_pending_decision_cutoff_at: "2026-07-03T20:00:00Z",
  decision_pipeline_state: "scheduled" as const,
  next_product_input_snapshot_id: null,
  next_product_input_available_at: null,
  next_product_runtime_execution_id: null,
  decision_count: 0,
  current_recommendation_available: true,
  completed_decision_count: 0,
  missing_decision_count: 0,
  latest_decision_session: null,
  latest_decision_status: null,
  oos_anchor_cutoff_at: "2026-06-30T20:00:00Z",
  activation_effective_at: "2026-07-01T00:00:00Z",
  product_data_disclosure_id: "00000000-0000-4000-8000-000000000026",
  product_data_disclosure_fingerprint: "c".repeat(64),
  product_eligibility: "eligible_with_warnings" as const,
  warning_codes: [
    "free_data_research_product",
    "closure_review_weekly_adjusted_return_over_50_percent",
  ],
  next_lifecycle_sequence: 1,
  allowed_lifecycle_targets: ["suspended", "retired", "invalidated"] as Array<
    "active" | "suspended" | "retired" | "invalidated"
  >,
  method_inputs: {
    contract_version: "product_method_inputs.v0.23.1",
    model_features: [{ definition_id: "core.momentum.w252", display_name: "12-month momentum", kind: "base", source_definition_ids: ["core.momentum.w252"] }],
    source_factors: [{ definition_id: "core.momentum.w252", display_name: "12-month momentum" }],
    interactions: [],
    signal_views: [{
      source_definition_id: "core.momentum.w252",
      transform_document: [
        { transform: "cs_rank", direction: 1 },
        { transform: "signed_view", direction: 1 },
      ],
    }],
    defense_dependencies: [],
  },
};

beforeEach(async () => {
  vi.restoreAllMocks();
  await i18n.changeLanguage("en");
  vi.spyOn(api, "currentProducts").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.22.0", read_only: true },
    quality: { state: "ok", codes: [] },
    items: [item],
  });
  vi.spyOn(api, "currentExperiment").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.22.0", read_only: true },
    quality: { state: "ok", codes: [] },
    result_evidence_snapshot_id: evidenceId,
    evidence_artifact_id: "00000000-0000-4000-8000-000000000031",
    result_artifact_id: "00000000-0000-4000-8000-000000000032",
    evidence_class: "backtest",
    configuration_snapshot_id: item.configuration_snapshot_id,
    configuration_fingerprint: item.configuration_fingerprint,
    configuration: { frequency: "weekly" },
    display: item.display,
    created_at: "2026-07-01T00:00:00Z",
    evidence: {}, evidence_quality: {}, comparisons: [], matched_baselines: [],
    comparison_context: null,
    outcome: "accepted", quality_status: "passed",
    effective_start: "2007-01-03", effective_end: "2026-06-30",
    core_metrics: { cagr: "0.18", benchmark_cagr: "0.10", cagr_spread: "0.08", sharpe_ratio: "1.4", maximum_drawdown: "-0.22" },
    metrics: {},
    product: { is_candidate: true, is_enrolled: true, product_candidate_definition_id: null, execution_version_id: null, qualification_version_id: null, product_enrollment_id: enrollmentId },
  } as never);
  vi.spyOn(api, "currentResultIntervalDiagnostic").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.23.0", read_only: true },
    quality: { state: "ok", codes: [] },
    result_interval_diagnostic_id: "00000000-0000-4000-8000-000000000035",
    diagnostic_artifact_id: "00000000-0000-4000-8000-000000000036",
    result_evidence_snapshot_id: evidenceId,
    source_result_artifact_id: "00000000-0000-4000-8000-000000000032",
    methodology_key: "current-result-interval-carry-in-v1",
    methodology_fingerprint: "c".repeat(64),
    diagnostic_fingerprint: "d".repeat(64),
    as_of_date: "2026-06-30",
    windows: (["full_history", "trailing_10_years", "trailing_4_years", "trailing_1_year"] as const).map((window_key) => ({
      window_key,
      initialization_policy: window_key === "full_history" ? "source_path" as const : "carry_in" as const,
      availability_status: "eligible" as const,
      exclusion_reason: null,
      requested_start: "2007-01-03", requested_end: "2026-06-30",
      resolved_start: "2007-01-03", resolved_end: "2026-06-30",
      normalization_nav_date: null, observation_count: 2,
      strategy: { metrics: { cagr: { value: "0.18" }, sharpe_ratio: { value: "1.4" }, maximum_drawdown: { value: "-0.22" } } },
      benchmark: { metrics: { cagr: { value: "0.10" } } },
      relative: { metrics: { cagr_spread: { value: "0.08" } } },
    })),
  });
  vi.spyOn(api, "currentResultIntervalSeries").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.22.0", read_only: true },
    quality: { state: "ok", codes: [] },
    result_interval_diagnostic_id: "00000000-0000-4000-8000-000000000035",
    diagnostic_fingerprint: "d".repeat(64), methodology_key: "current-result-interval-carry-in-v1",
    window_key: "full_history", requested_start: "2007-01-03", requested_end: "2026-06-30",
    resolved_start: "2007-01-03", resolved_end: "2026-06-30", normalization_nav_date: null,
    total_points: 2, returned_points: 2,
    points: [
      { session_date: "2007-01-03", strategy_nav: "1", benchmark_nav: "1", excess_nav: "1", drawdown: "0" },
      { session_date: "2026-06-30", strategy_nav: "4", benchmark_nav: "2", excess_nav: "2", drawdown: "-0.10" },
    ],
  });
  vi.spyOn(api, "currentProductRecommendation").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.23.0", read_only: true },
    quality: { state: "warning", codes: ["product.recommendation.pending_successor"] },
    product_enrollment_id: enrollmentId,
    available: true,
    recommendation_state: "pending_successor",
    executable: true,
    current_recommendation: {
      product_recommendation_id: "00000000-0000-4000-8000-000000000041",
      recommendation_fingerprint: "e".repeat(64),
      source_kind: "bootstrap_research",
      decision_session: "2026-06-26",
      decision_cutoff_at: "2026-06-26T20:00:00Z",
      data_known_at: "2026-06-26T20:00:00Z",
      oos_eligible: false,
      recommendation_document: { target_identity: { risk_budget: "0.8", defense_budget: "0.1" } },
    },
    successor: {
      decision_session: "2026-07-03", decision_cutoff_at: "2026-07-03T20:00:00Z",
      status: "running", recommendation_work_item_id: "00000000-0000-4000-8000-000000000061",
      root_cause_code: null,
    },
    current_pricing_coverage: {
      freshness_status: "stale",
      freshness_reason: "awaiting_current_session",
      required_target_count: 1,
      covered_target_count: 1,
      coverage_complete: true,
      amounts_available: false,
      shares_available: false,
    },
    target_members: [
      {
        ordinal: 0, member_role: "risk", security_id: "00000000-0000-4000-8000-000000000051",
        asset_key: "us_etf.spy", asset_registry_release_id: "00000000-0000-4000-8000-000000000052",
        security_profile_id: "00000000-0000-4000-8000-000000000053", symbol: "SPY", name: "SPDR S&P 500 ETF",
        model_rank: 1, model_score: "0.42", selectable: true, rankable: true, missing_reason: null,
        selected: true, retained_by_buffer: false, target_weight: "0.8",
      },
      {
        ordinal: 1, member_role: "reserve", security_id: null, asset_key: "__reserve__",
        asset_registry_release_id: null, security_profile_id: null, symbol: null, name: null,
        model_rank: null, model_score: null, selectable: true, rankable: false,
        missing_reason: "aggregation_signal_missing", selected: true, retained_by_buffer: false,
        target_weight: "0.2",
      },
    ],
  });
  vi.spyOn(api, "currentProductRecommendationRanking").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.23.0", read_only: true },
    quality: { state: "ok", codes: [] }, product_enrollment_id: enrollmentId,
    product_recommendation_id: "00000000-0000-4000-8000-000000000041",
    recommendation_fingerprint: "e".repeat(64), total: 1, limit: 50, next_cursor: null,
    items: [{
      ordinal: 0, member_role: "risk", security_id: "00000000-0000-4000-8000-000000000051",
      asset_key: "us_etf.spy", asset_registry_release_id: "00000000-0000-4000-8000-000000000052",
      security_profile_id: "00000000-0000-4000-8000-000000000053", symbol: "SPY", name: "SPDR S&P 500 ETF",
      model_rank: 1, model_score: "0.42", selectable: true, rankable: true, missing_reason: null,
      selected: true, retained_by_buffer: false, target_weight: "0.8",
    }],
  });
});

test("current Product catalog links each enrollment to its own detail", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/products"]}><CurrentProductsPage /></MemoryRouter></QueryClientProvider>);
  expect(await screen.findByText("Momentum Top 10")).toBeInTheDocument();
  expect(screen.getByText("Strategy families and versions")).toBeInTheDocument();
  expect(screen.getByText("Current decision ready")).toBeInTheDocument();
  expect(screen.getByText("Factors / Aggregation")).toBeInTheDocument();
  expect(screen.getByText("12-month momentum · Ridge regression ensemble · CSRank")).toBeInTheDocument();
  expect(screen.queryByText(/Higher is stronger|Lower is stronger/)).not.toBeInTheDocument();
  expect(screen.getByText("2026-07-03")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /v1.*Active.*Observing/i })).toHaveAttribute("href", `/products/${enrollmentId}`);
});

test("current Product detail links back to its exact frozen experiment", async () => {
  vi.spyOn(api, "currentProduct").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.22.0", read_only: true },
    quality: { state: "ok", codes: [] },
    ...item,
    qualification: { status: "published" },
    monitoring_policy: {},
    lifecycle_events: [],
    monitoring_snapshots: [],
    decisions: [],
    latest_decision: null,
    data_disclosure: { product_class: "research_product" },
    active_ensemble_state: {
      product_ensemble_state_id: "00000000-0000-4000-8000-000000000027",
      artifact_id: "00000000-0000-4000-8000-000000000028",
      state_version_number: 1,
      member_count: 2,
      state_fingerprint: "d".repeat(64),
      activated_session: "2026-07-03",
      state_document: {
        failure_policy: "retain_previous_complete_state",
        members: [
          { ordinal: 0, target_key: "forward_return_h5", training_preset_key: "ridge_default_v1", adapter_key: "ridge_v1" },
          { ordinal: 1, target_key: "forward_return_h5", training_preset_key: "ridge_strong_v1", adapter_key: "ridge_v1" },
        ],
      },
    },
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/products/${enrollmentId}`]}><Routes><Route path="/products/:enrollmentId" element={<CurrentProductsPage />} /></Routes></MemoryRouter></QueryClientProvider>);
  expect(await screen.findByText("Current selection recommendation and data update")).toBeInTheDocument();
  expect(screen.getByText("Research Product using free data sources")).toBeInTheDocument();
  expect(screen.getByText("free_data_research_product")).toBeInTheDocument();
  expect(screen.getByText("Daily adjusted moves above 50% remain recorded for review in the weekly closure")).toBeInTheDocument();
  expect(api.currentResultIntervalSeries).not.toHaveBeenCalled();

  fireEvent.click(screen.getByRole("button", { name: "Performance" }));
  await waitFor(() => expect(api.currentResultIntervalSeries).toHaveBeenCalledTimes(1));
  expect(await screen.findByText("Frozen backtest · interval diagnostics")).toBeInTheDocument();
  expect(screen.getByText("Strategy NAV vs SPY")).toBeInTheDocument();
  expect(screen.getByText("18%")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Risk & Exposure" }));
  expect(screen.getByText("Active model state")).toBeInTheDocument();
  expect(screen.getByText("2")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Overview" }));
  expect(await screen.findByText("Recommended target holdings")).toBeInTheDocument();
  expect(await screen.findByText("Full candidate ranking and alternatives")).toBeInTheDocument();
  expect(screen.getAllByText("80.00%").length).toBeGreaterThan(0);
  expect(screen.getByText("20.00%")).toBeInTheDocument();
  expect(screen.getByText(/RESERVE/)).toBeInTheDocument();
  expect(await screen.findByText(/#1 · SPY/)).toBeInTheDocument();
  expect(api.currentProductRecommendationRanking).toHaveBeenCalledWith(
    enrollmentId,
    expect.objectContaining({ recommendationFingerprint: "e".repeat(64) }),
  );
  expect(screen.getByText("pending_successor")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Method & Assumptions" }));
  expect(screen.getAllByText(/12-month momentum/)).toHaveLength(1);
  expect(screen.getByText(/Ridge regression ensemble · CSRank · Higher is stronger/)).toBeInTheDocument();
  expect(screen.queryByText("Exact model inputs (ordered)")).not.toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Open source evidence/ })).toHaveAttribute("href", `/experiments/results/${evidenceId}`);
});

test("current Product retirement physically deletes with the server sequence and a reason", async () => {
  vi.spyOn(api, "currentProduct").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.22.0", read_only: true },
    quality: { state: "ok", codes: [] },
    ...item,
    qualification: { status: "published" }, monitoring_policy: {}, lifecycle_events: [], monitoring_snapshots: [],
    decisions: [], latest_decision: null, data_disclosure: { product_class: "research_product" },
  });
  const deletion = vi.spyOn(api, "deleteCurrentProduct").mockResolvedValue({} as never);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/products/${enrollmentId}`]}><Routes><Route path="/products/:enrollmentId" element={<CurrentProductsPage />} /></Routes></MemoryRouter></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "Retire" }));
  expect(screen.getByText(/physically deleted/i)).toBeInTheDocument();
  const confirm = screen.getByRole("button", { name: "Confirm physical deletion" });
  expect(confirm).toBeDisabled();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Superseded by the current version" } });
  fireEvent.click(confirm);
  await waitFor(() => expect(deletion).toHaveBeenCalledWith(enrollmentId, expect.objectContaining({
    expectedSequence: 1,
    reason: "Superseded by the current version",
  })));
});

test("v0.22 Product detail explains when a due session is waiting for data", async () => {
  vi.spyOn(api, "currentProduct").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.22.0", read_only: true },
    quality: { state: "ok", codes: [] },
    ...item,
    decision_pipeline_state: "waiting_for_input",
    qualification: { status: "published" },
    monitoring_policy: {},
    lifecycle_events: [],
    monitoring_snapshots: [],
    decisions: [],
    latest_decision: null,
    data_disclosure: { product_class: "research_product" },
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/products/${enrollmentId}`]}><Routes><Route path="/products/:enrollmentId" element={<CurrentProductsPage />} /></Routes></MemoryRouter></QueryClientProvider>);
  expect((await screen.findAllByText(/waiting for eligible data/i)).length).toBeGreaterThan(0);
  expect(screen.getAllByText(/waiting for a same-methodology, fully covered Dataset Gate/i).length).toBeGreaterThan(0);
});

test("bootstrap failure replaces the misleading future-session message", async () => {
  vi.spyOn(api, "currentProduct").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.22.0", read_only: true },
    quality: { state: "ok", codes: [] },
    ...item,
    qualification: { status: "published" }, monitoring_policy: {}, lifecycle_events: [],
    monitoring_snapshots: [], decisions: [], latest_decision: null,
    data_disclosure: { product_class: "research_product" },
  });
  vi.spyOn(api, "currentProductRecommendation").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.23.0", read_only: true },
    quality: { state: "warning", codes: ["product.recommendation.unavailable"] },
    product_enrollment_id: enrollmentId,
    available: false,
    recommendation_state: "unavailable",
    executable: false,
    current_recommendation: null,
    successor: {
      decision_session: "2026-06-26",
      decision_cutoff_at: "2026-06-26T20:00:00Z",
      status: "failed",
      recommendation_work_item_id: "00000000-0000-4000-8000-000000000061",
      root_cause_code: "ProgrammingError",
      retryable: false,
      next_attempt_at: null,
      attempt_count: 1,
      max_attempts: 4,
    },
    current_pricing_coverage: null,
    target_members: [],
  });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/products/${enrollmentId}`]}><Routes><Route path="/products/:enrollmentId" element={<CurrentProductsPage />} /></Routes></MemoryRouter></QueryClientProvider>);

  expect(await screen.findByText(/current recommendation failed \(ProgrammingError\)/i)).toBeInTheDocument();
  expect(screen.getByText(/is not retryable/i)).toBeInTheDocument();
  expect(screen.getByText("2026-06-26")).toBeInTheDocument();
  expect(screen.queryByText(/not yet reached the next frozen schedule date/i)).not.toBeInTheDocument();
});
