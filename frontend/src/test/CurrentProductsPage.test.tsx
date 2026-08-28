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
  configuration: {},
  display: {
    direct_inputs: [{ name: "12-month momentum", variant_key: "momentum_w252" }],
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
};

beforeEach(async () => {
  vi.restoreAllMocks();
  await i18n.changeLanguage("en");
  vi.spyOn(api, "currentProducts").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.22.0", read_only: true },
    quality: { state: "ok", codes: [] },
    items: [item],
  });
  vi.spyOn(api, "researchProducts").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.23.0", read_only: false },
    quality: { state: "ok", codes: [] },
    schema: "migratory-bird.research-product-catalog.v1",
    catalog_key: "us.xb06.final-research-products",
    catalog_version: "1.0.0",
    market_key: "US",
    source_program: "XB06",
    source_repository: "FactorMachineLearning/MomentumRversionMethod",
    source_registry: {}, source_path_metrics: {}, source_manifest: {}, source_exit_registry: {},
    governance: {}, shared_execution: {}, preprocessing: {}, training: {}, canonical_factors: {},
    defense_axes: {
      portfolio_risk: ["NONE", "P00_RSP_SPY63"],
      position_exit: ["NONE", "STOP_ATR2", "TAKE_ATR3", "BOTH_ATR2_ATR3"],
    },
    products: Array.from({ length: 10 }, (_, index) => ({
      product_key: `us.research.xb06.product_${index + 1}`,
      candidate_id: `XB06_${index + 1}`,
      display_name: `XB06 Research ${index + 1}`,
      description: `Frozen research candidate ${index + 1}`,
      candidate_type: "raw_single_factor",
      frequency: index === 0 ? "weekly" : "monthly",
      target: "Y_RET_RANK_H21",
      top_k: 20,
      primary_cost_bps: 5,
      factor_ids: ["xs.XS003_MOM_12_7"],
      aggregation: { kind: "direct_rank" },
      source_strategy_id: null,
      p00_policy: "P00_SYNC",
      metrics: { cagr: 0.2, sharpe: 0.8, maximum_drawdown: -0.3 },
      runtime_state: "research_ready",
    })),
  } as never);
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
    latest_completed_oos_decision: null,
    latest_attempt: null,
    next_pipeline: { status: "running", first_root_cause_code: null },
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
  expect(screen.getByText("Awaiting current decision")).toBeInTheDocument();
  expect(screen.getByText("2026-07-03")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /v1.*Active.*Observing/i })).toHaveAttribute("href", `/products/${enrollmentId}`);
});

test("all XB06 research Products and independent defenses are selectable", async () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/products"]}><CurrentProductsPage /></MemoryRouter></QueryClientProvider>);

  expect(await screen.findByText("All ten research Products")).toBeInTheDocument();
  expect(screen.getAllByText("Research ready")).toHaveLength(10);
  expect(screen.getByText("XB06 Research 1")).toBeInTheDocument();
  expect(screen.getByText("XB06 Research 10")).toBeInTheDocument();

  fireEvent.change(screen.getByLabelText("Portfolio risk"), {
    target: { value: "P00_RSP_SPY63" },
  });
  fireEvent.change(screen.getByLabelText("Position exit"), {
    target: { value: "BOTH_ATR2_ATR3" },
  });
  expect(screen.getByText("P00_RSP_SPY63 + BOTH_ATR2_ATR3")).toBeInTheDocument();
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

  fireEvent.click(screen.getByRole("button", { name: "Performance" }));
  expect(screen.getByText("Frozen backtest · interval diagnostics")).toBeInTheDocument();
  expect(screen.getByText("Strategy NAV vs SPY")).toBeInTheDocument();
  expect(screen.getByText("18%")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Risk & Exposure" }));
  expect(screen.getByText("Active model state")).toBeInTheDocument();
  expect(screen.getByText("2")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Overview" }));
  expect(screen.getByText("Candidate ranking and alternatives")).toBeInTheDocument();
  expect(await screen.findByText(/#1 · SPY/)).toBeInTheDocument();
  expect(screen.getByText("pending_successor")).toBeInTheDocument();

  fireEvent.click(screen.getByRole("button", { name: "Method & Assumptions" }));
  expect(screen.getByText("12-month momentum")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /Open source evidence/ })).toHaveAttribute("href", `/experiments/results/${evidenceId}`);
});

test("current Product lifecycle uses the server sequence and requires a reason", async () => {
  vi.spyOn(api, "currentProduct").mockResolvedValue({
    context: { api_version: "v2", system_version: "0.22.0", read_only: true },
    quality: { state: "ok", codes: [] },
    ...item,
    qualification: { status: "published" }, monitoring_policy: {}, lifecycle_events: [], monitoring_snapshots: [],
    decisions: [], latest_decision: null, data_disclosure: { product_class: "research_product" },
  });
  const lifecycle = vi.spyOn(api, "changeCurrentProductLifecycle").mockResolvedValue({} as never);
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/products/${enrollmentId}`]}><Routes><Route path="/products/:enrollmentId" element={<CurrentProductsPage />} /></Routes></MemoryRouter></QueryClientProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "Retire" }));
  expect(screen.getByText(/irreversible terminal state/i)).toBeInTheDocument();
  const confirm = screen.getByRole("button", { name: "Confirm and record event" });
  expect(confirm).toBeDisabled();
  fireEvent.change(screen.getByRole("textbox"), { target: { value: "Superseded by the current version" } });
  fireEvent.click(confirm);
  await waitFor(() => expect(lifecycle).toHaveBeenCalledWith(enrollmentId, expect.objectContaining({
    expectedSequence: 1,
    target: "retired",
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
