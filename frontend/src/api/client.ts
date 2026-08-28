import type { components } from "./schema.generated";

export type HealthResponse = components["schemas"]["HealthResponse"];
export type CapabilitiesResponse = components["schemas"]["CapabilitiesResponse"];
export type SessionContextResponse = components["schemas"]["SessionContextResponse"];
export type CurrentRuntimeStatusResponse = components["schemas"]["CurrentRuntimeStatusResponse"];
export type ArtifactListResponse = components["schemas"]["ArtifactListResponse"];
export type ArtifactDetailResponse = components["schemas"]["ArtifactDetailResponse"];
export type LineageManifestResponse = components["schemas"]["LineageManifestResponse"];
export type AssetCatalogResponse = components["schemas"]["AssetCatalogResponse"];
export type AssetSeriesResponse = components["schemas"]["AssetSeriesResponse"];
export type AssetDataExportPreviewResponse = components["schemas"]["AssetDataExportPreviewResponse"];
export type AssetDataExportJobResponse = components["schemas"]["AssetDataExportJobResponse"];
export type WorkspaceOptionsResponse = components["schemas"]["WorkspaceOptionsResponse"];
export type WorkspaceCompilePreviewResponse = components["schemas"]["WorkspaceCompilePreviewResponse"];
export type WorkspaceDraftResponse = components["schemas"]["WorkspaceDraftResponse"];
export type ReleaseGateResponse = components["schemas"]["ReleaseGateResponse"];
export type WorkspaceSuiteSubmitResponse = components["schemas"]["WorkspaceSuiteSubmitResponse"];
export type WorkspaceSuiteStatusResponse = components["schemas"]["WorkspaceSuiteStatusResponse"];
export type WorkspaceSuiteCancelResponse = components["schemas"]["WorkspaceSuiteCancelResponse"];
export type GraphWorkspacePreviewResponse = components["schemas"]["GraphWorkspacePreviewResponse"];
export type GraphDraftDerivedViewResponse = components["schemas"]["GraphDraftDerivedViewResponse"];
export type GraphDraftSnapshotResponse = components["schemas"]["GraphDraftSnapshotResponse"];
export type GraphChangePreviewResponse = components["schemas"]["GraphChangePreviewResponse"];
export type GraphDraftCompileResponse = components["schemas"]["GraphDraftCompileResponse"];
export type GraphSuiteSubmitResponse = components["schemas"]["GraphSuiteSubmitResponse"];
export type GraphSuiteLaunchBatchResponse = components["schemas"]["GraphSuiteLaunchBatchResponse"];
export type GraphSuiteStatusResponse = components["schemas"]["GraphSuiteStatusResponse"];
export type GraphSuiteListResponse = components["schemas"]["GraphSuiteListResponse"];
export type GraphSuiteResultsResponse = components["schemas"]["GraphSuiteResultsResponse"];
export type GraphSuiteRuntimeReadinessResponse = components["schemas"]["GraphSuiteRuntimeReadinessResponse"];
export type GraphStageFamilyPageResponse = components["schemas"]["GraphStageFamilyPageResponse"];
export type PromotionQualificationResponse = components["schemas"]["PromotionQualificationResponse"];
export type ProductPromotionResponse = components["schemas"]["ProductPromotionResponse"];
export type ProductLifecycleChangeResponse = components["schemas"]["ProductLifecycleChangeResponse"];
export type ProductAlertChangeResponse = components["schemas"]["ProductAlertChangeResponse"];
export type ProductReviewResponse = components["schemas"]["ProductReviewResponse"];
export type ProductCatalogResponse = components["schemas"]["ProductCatalogResponse"];
export type ProductDetailResponse = components["schemas"]["ProductDetailResponse"];
export type DataRequirementResponse = components["schemas"]["DataRequirementResponse"];
export type DataOverviewResponse = components["schemas"]["DataOverviewResponse"];
export type FactorOverviewResponse = components["schemas"]["FactorOverviewResponse"];
export type SignalOverviewResponse = components["schemas"]["SignalOverviewResponse"];
export type SignalResearchExportJobResponse = components["schemas"]["SignalResearchExportJobResponse"];
export type ModelOverviewResponse = components["schemas"]["ModelOverviewResponse"];
export type StrategyOverviewResponse = components["schemas"]["StrategyOverviewResponse"];
export type StrategyTargetPathResponse = components["schemas"]["StrategyTargetPathResponse"];
export type ExperimentOverviewResponse = components["schemas"]["ExperimentOverviewResponse"];
export type ExperimentResultResponse = components["schemas"]["ExperimentResultResponse"];
export type ProductRankingResponse = components["schemas"]["ProductRankingResponse"];
export type ProductCompareResponse = components["schemas"]["ProductCompareResponse"];
export type DecisionExplorerResponse = components["schemas"]["DecisionExplorerResponse"];
export type CurrentExperimentIdentityCatalogResponse = components["schemas"]["CurrentExperimentIdentityCatalogResponse"];
export type CurrentExperimentIdentityDetailResponse = components["schemas"]["CurrentExperimentIdentityDetailResponse"];
export type CurrentExperimentLeaderboardResponse = components["schemas"]["CurrentExperimentLeaderboardResponse"];
export type CurrentExperimentSeriesResponse = components["schemas"]["CurrentExperimentSeriesResponse"];
export type CurrentResultIntervalDiagnosticResponse = components["schemas"]["CurrentResultIntervalDiagnosticResponse"];
export type CurrentResultIntervalSeriesResponse = components["schemas"]["CurrentResultIntervalSeriesResponse"];
export type CurrentProductCandidateResponse = components["schemas"]["CurrentProductCandidateResponse"];
export type CurrentProductPromotionResponse = components["schemas"]["CurrentProductPromotionResponse"];
export type CurrentProductEnrollmentResponse = components["schemas"]["CurrentProductEnrollmentResponse"];
export type CurrentProductIdentityCatalogResponse = components["schemas"]["CurrentProductIdentityCatalogResponse"];
export type CurrentProductIdentityDetailResponse = components["schemas"]["CurrentProductIdentityDetailResponse"];
export type CurrentProductLifecycleResponse = components["schemas"]["CurrentProductLifecycleResponse"];
export type CurrentProductRecommendationResponse = components["schemas"]["CurrentProductRecommendationResponse"];
export type CurrentRecommendationRankingResponse = components["schemas"]["CurrentRecommendationRankingResponse"];
export type ResearchProductCatalogResponse = components["schemas"]["ResearchProductCatalogResponse"];
type GeneratedV023FactorLibraryPage = components["schemas"]["FactorLibraryPage"];
export type V023FactorSummary = GeneratedV023FactorLibraryPage["items"][number] & {
  definition_kind: "asset_factor" | "market_context";
  taxonomy: V023FactorTaxonomy;
};
export type V023FactorLibraryPage = Omit<GeneratedV023FactorLibraryPage, "items"> & {
  items: V023FactorSummary[];
};
export type V023FeaturePackCatalog = components["schemas"]["FeaturePackCatalog"];
export type V023CompiledFeatureSelection = components["schemas"]["CompiledFeaturePackSelection"];

export interface V023ExpressionNode {
  op: string;
  args: V023ExpressionNode[];
  params: Record<string, unknown>;
  dtype: string;
  axis: string;
  unit: string;
}

export interface V023OperatorSpec {
  operator_key: string;
  semantic_version: number;
  category: string;
  min_args: number;
  max_args: number | null;
  window_direction: string;
  default_min_periods: number | string | null;
  missing_policy: string;
  tie_policy: string | null;
  numeric_notes: string;
}

export interface V023FactorTaxonomy {
  primary_dimension_key: string;
  primary_dimension_zh: string;
  primary_dimension_en: string;
  subdimension_key: string;
  subdimension_zh: string;
  subdimension_en: string;
  research_summary_zh: string;
  research_summary_en: string;
  caveats_zh: string[];
  caveats_en: string[];
  documentation_fingerprint: string;
}

export interface V023FormulaDisplay {
  formula_plain: string;
  raw_formula_plain: string;
  research_view_formula_plain: string | null;
  stored_terminal: "raw" | "score";
  symbol_legend: Array<{ symbol: string; meaning_zh: string; meaning_en: string }>;
  parameter_table: Array<{ name: string; value: string }>;
  formula_steps: Array<{
    ordinal: number;
    operator_key: string;
    formula_plain: string;
    explanation_zh: string;
    explanation_en: string;
  }>;
  research_view_steps: Array<{
    ordinal: number;
    operator_key: string;
    formula_plain: string;
    explanation_zh: string;
    explanation_en: string;
  }>;
  display_fingerprint: string;
}

export interface V023FactorDetail {
  catalog_version: "0.23.0";
  definition_id: string;
  display_name: string;
  definition_kind: "asset_factor" | "market_context";
  namespace: string;
  family_key: string;
  entity_axis: string;
  numeric_contract: string;
  applicable_asset_types: string[];
  raw_expression: V023ExpressionNode;
  score_transform: V023ExpressionNode | null;
  stored_terminal: string;
  direction: string;
  known_at: string;
  history: {
    required_history_sessions: number;
    earliest_materializable_date: string;
    available_on_2007_01_01: boolean;
    history_basis: string;
    insufficient_history_policy: "shift_common_effective_start";
  };
  status: { research_status: string; deployment_status: string };
  evidence_source: string[];
  source_formula: string;
  source_identity: string;
  expression_fingerprint: string;
  value_equivalence: string;
  pack_keys: string[];
  operators: V023OperatorSpec[];
  taxonomy: V023FactorTaxonomy;
  formula_display: V023FormulaDisplay;
}

export interface V023FactorFacets {
  scope_counts: Record<string, number>;
  namespace_counts: Record<string, number>;
  family_counts: Record<string, number>;
  primary_dimension_counts: Record<string, number>;
  subdimension_counts: Record<string, number>;
  pack_counts: Record<string, number>;
  operator_count: number;
}

export interface V023FactorConstructionGraph {
  definition_id: string;
  contract_version: "v0.23.factor_construction_graph.v2";
  root_fingerprint: string;
  raw_root_fingerprint: string;
  research_view_root_fingerprint: string | null;
  stored_terminal_fingerprint: string;
  stored_terminal: "raw" | "score";
  research_view_binding: "raw_factor_value_binds_raw_root" | null;
  nodes: Array<{
    node_fingerprint: string;
    expression_fingerprint: string;
    operator_key: string;
    role: "input" | "intermediate" | "terminal";
    root_roles: Array<"raw" | "research_view" | "stored_terminal">;
    depth: number;
    formula_plain: string;
    explanation_zh: string;
    explanation_en: string;
    dtype: string;
    axis: string;
    unit: string;
    known_at: string;
    operator_semantic_version: number;
    parameters: Record<string, unknown>;
    meaningful: boolean;
    diagnostic_eligible: boolean;
    diagnostic_types: Array<"distribution" | "rank_ic" | "event_return">;
  }>;
  edges: Array<{ parent_fingerprint: string; child_fingerprint: string; ordinal: number }>;
  graph_fingerprint: string;
}

export interface V023ProcessingDiagnosticResponse {
  availability: "not_requested" | "queued" | "running" | "available" | "partial" | "failed" | "cancelled";
  diagnostic: null | {
    processing_diagnostic_set_id: string;
    artifact_id: string;
    diagnostic_fingerprint: string;
    metric_engine_version: string;
    coverage_start: string;
    coverage_end: string;
    periodic_payload_manifest: Record<string, unknown>;
    node_summaries: Array<{
      semantic_node_fingerprint: string;
      metric_family: "continuous" | "event" | "na";
      eligible: boolean;
      reason_code: string | null;
      expected_count: number;
      observed_count: number;
      coverage_ratio: number;
      summary_document: Record<string, unknown>;
    }>;
    edge_diagnostics: Array<{
      parent_fingerprint: string;
      child_fingerprint: string;
      ordinal: number;
      diagnostic_document: Record<string, unknown>;
    }>;
    edge_interpretation: "descriptive_change_not_causal_contribution";
  };
  job: Record<string, unknown> | null;
}

export interface V023DataRefreshStatusResponse {
  enabled: boolean;
  quality: { state: "ok" | "partial" | "warning" | "error"; codes: string[] };
  latest_runs: Array<{
    data_refresh_run_id: string;
    dataset_key: string;
    target_session: string;
    refresh_mode: string;
    generation_ordinal: number;
    status: string;
    requested_at: string;
    published_at: string | null;
    first_root_cause_code: string | null;
    first_root_cause_message: string | null;
  }>;
  channels: Array<{
    dataset_key: string;
    channel_key: string;
    sequence_number: number;
    dataset_revision_manifest_id: string;
    dataset_publication_id: string | null;
    gate_assessment_id: string | null;
    activated_at: string;
    reason: string;
    coverage_start: string;
    coverage_end: string;
    quality_status: string;
    ranking_eligibility: string | null;
    product_eligibility: string | null;
    blocker_count: number | null;
    warning_count: number | null;
  }>;
  current_pricing: {
    current_pricing_snapshot_id: string;
    dataset_key: string;
    pricing_session: string;
    fetched_at: string;
    provider_key: string;
    freshness_status: "fresh" | "stale" | "failed";
    freshness_reason: string;
    observation_count: number;
  } | null;
  first_root_cause: Record<string, unknown> | null;
}

export interface V023FactorClosurePreview {
  ordered_asset_definition_ids: string[];
  ordered_context_definition_ids: string[];
  ordered_model_definition_ids: string[];
  operator_keys: string[];
  raw_input_keys: string[];
  reference_input_keys: string[];
  shared_expression_fingerprints: string[];
  maximum_required_history_sessions: number;
  effective_start_estimate: string;
  blockers: string[];
  selection_fingerprint: string;
  closure_fingerprint: string;
}

export class ApiClientError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code?: string,
    readonly details?: Record<string, unknown>,
  ) {
    super(message);
  }
}

async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(path, { headers: { Accept: "application/json" } });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({})) as {
      message?: string;
      code?: string;
      details?: Record<string, unknown>;
    };
    throw new ApiClientError(
      payload.message ?? `${response.status} ${response.statusText}`,
      response.status,
      payload.code,
      payload.details,
    );
  }
  return (await response.json()) as T;
}

async function postJson<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(path, {
    method: "POST",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({})) as { message?: string; code?: string; details?: Record<string, unknown> };
    throw new ApiClientError(payload.message ?? `${response.status} ${response.statusText}`, response.status, payload.code, payload.details);
  }
  return await response.json() as T;
}

async function putJson<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(path, {
    method: "PUT",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const payload = await response.json().catch(() => ({})) as { message?: string; code?: string; details?: Record<string, unknown> };
    throw new ApiClientError(payload.message ?? `${response.status} ${response.statusText}`, response.status, payload.code, payload.details);
  }
  return await response.json() as T;
}

let sessionPromise: Promise<SessionContextResponse> | undefined;

function authenticatedSession(): Promise<SessionContextResponse> {
  sessionPromise ??= getJson<SessionContextResponse>("/api/v2/session").catch((error: unknown) => {
    sessionPromise = undefined;
    throw error;
  });
  return sessionPromise;
}

async function authenticatedActorKey(): Promise<string> {
  return (await authenticatedSession()).actor_key;
}

interface AssetCatalogFilters {
  search?: string;
  category?: string;
  maturity?: string;
  tradability?: string;
  limit?: number;
  offset?: number;
}

function assetCatalogPage(filters: AssetCatalogFilters = {}) {
  const search = new URLSearchParams();
  Object.entries(filters).forEach(([key, value]) => {
    if (value !== undefined && value !== "") search.set(key, String(value));
  });
  const suffix = search.size ? `?${search.toString()}` : "";
  return getJson<AssetCatalogResponse>(`/api/v2/catalog/assets${suffix}`);
}

export const api = {
  health: () => getJson<HealthResponse>("/api/v2/health"),
  session: authenticatedSession,
  runtimeStatus: () => getJson<CurrentRuntimeStatusResponse>("/api/v2/runtime-status"),
  capabilities: () => getJson<CapabilitiesResponse>("/api/v2/capabilities"),
  v023DataRefreshStatus: () => getJson<V023DataRefreshStatusResponse>(
    "/api/v2/current/data-refresh/status",
  ),
  assets: assetCatalogPage,
  allAssets: async (filters: Omit<AssetCatalogFilters, "limit" | "offset"> = {}) => {
    const first = await assetCatalogPage({ ...filters, limit: 200, offset: 0 });
    const items = [...first.items];
    while (items.length < first.total) {
      const page = await assetCatalogPage({ ...filters, limit: 200, offset: items.length });
      if (!page.items.length) break;
      items.push(...page.items);
    }
    return { ...first, items, limit: items.length, offset: 0 };
  },
  v023FactorLibrary: (input: {
    assetType: "stock" | "adr" | "etf" | "etp";
    scope?: "asset" | "context";
    namespace?: "core" | "qlib_alpha158_no_vwap_v0_9_7" | "xs" | "context";
    search?: string;
    offset?: number;
    limit?: number;
  }) => {
    const search = new URLSearchParams({ asset_type: input.assetType });
    search.set("scope", input.scope ?? "asset");
    if (input.namespace) search.set("namespace", input.namespace);
    if (input.search) search.set("search", input.search);
    search.set("offset", String(input.offset ?? 0));
    search.set("limit", String(input.limit ?? 200));
    return getJson<V023FactorLibraryPage>(`/api/v2/current/factor-library?${search}`);
  },
  v023FactorFacets: (assetType: "stock" | "adr" | "etf" | "etp") =>
    getJson<V023FactorFacets>(
      `/api/v2/current/factor-library/facets?asset_type=${encodeURIComponent(assetType)}`,
    ),
  v023FactorDetail: (definitionId: string) => getJson<V023FactorDetail>(
    `/api/v2/current/factor-library/${encodeURIComponent(definitionId)}`,
  ),
  v023FactorConstruction: (definitionId: string) => getJson<V023FactorConstructionGraph>(
    `/api/v2/current/factor-library/${encodeURIComponent(definitionId)}/construction`,
  ),
  v023ProcessingDiagnostics: (resultId: string, definitionId: string) =>
    getJson<V023ProcessingDiagnosticResponse>(
      `/api/v2/current/experiment-results/${encodeURIComponent(resultId)}/factors/`
      + `${encodeURIComponent(definitionId)}/processing-diagnostics`,
    ),
  requestV023FullPathDiagnostics: (
    resultId: string,
    definitionId: string,
    expectedConstructionFingerprint: string,
  ) => postJson<V023ProcessingDiagnosticResponse>(
    `/api/v2/current/experiment-results/${encodeURIComponent(resultId)}/factors/`
    + `${encodeURIComponent(definitionId)}/processing-diagnostics`,
    {
      mode: "full_path",
      expected_construction_fingerprint: expectedConstructionFingerprint,
    },
  ),
  retryV023ProcessingDiagnostics: (jobId: string) => postJson<{
    job: Record<string, unknown>;
  }>(
    `/api/v2/current/processing-diagnostic-jobs/${encodeURIComponent(jobId)}/retry`,
    {},
  ),
  cancelV023ProcessingDiagnostics: (jobId: string) => postJson<{
    job: Record<string, unknown>;
  }>(
    `/api/v2/current/processing-diagnostic-jobs/${encodeURIComponent(jobId)}/cancel`,
    {},
  ),
  v023Operators: () => getJson<{
    total_count: number;
    items: V023OperatorSpec[];
    catalog_fingerprint: string;
  }>("/api/v2/current/operators"),
  v023FactorClosurePreview: (input: {
    assetType: "stock" | "adr" | "etf" | "etp";
    packKeys: string[];
    explicitAssetDefinitionIds: string[];
    contextDefinitionIds: string[];
    broadcastContext: boolean;
  }) => postJson<V023FactorClosurePreview>(
    "/api/v2/current/factor-selections/closure-preview",
    {
      asset_type: input.assetType,
      pack_keys: input.packKeys,
      explicit_asset_definition_ids: input.explicitAssetDefinitionIds,
      context_definition_ids: input.contextDefinitionIds,
      broadcast_context: input.broadcastContext,
    },
  ),
  v023FeaturePacks: (assetType: "stock" | "adr" | "etf" | "etp") =>
    getJson<V023FeaturePackCatalog>(
      `/api/v2/current/feature-packs?asset_type=${encodeURIComponent(assetType)}`,
    ),
  v023CompileFeatureSelection: (input: {
    assetType: "stock" | "adr" | "etf" | "etp";
    packKeys: string[];
    explicitDefinitionIds: string[];
    broadcastContext: boolean;
  }) => postJson<V023CompiledFeatureSelection>(
    "/api/v2/current/feature-packs/compile-preview",
    {
      asset_type: input.assetType,
      pack_keys: input.packKeys,
      explicit_definition_ids: input.explicitDefinitionIds,
      broadcast_context: input.broadcastContext,
    },
  ),
  assetSeries: (securityId: string) =>
    getJson<AssetSeriesResponse>(`/api/v2/catalog/assets/${securityId}/series`),
  workspaceOptions: (input: {
    frequency: "weekly" | "monthly";
    factorVariantKeys: string[];
    signalVersionKeys: string[];
    modelPresetKeys?: string[];
    modelTargetKeys?: string[];
    strategyPresetKeys?: string[];
    assetSecurityIds?: string[];
    assetDataInputs?: Record<string, string[]>;
  }) => {
    const search = new URLSearchParams({ frequency: input.frequency });
    input.factorVariantKeys.forEach((key) => search.append("selected_factor_variant", key));
    input.signalVersionKeys.forEach((key) => search.append("selected_signal", key));
    input.modelPresetKeys?.forEach((key) => search.append("selected_model", key));
    input.modelTargetKeys?.forEach((key) => search.append("selected_target", key));
    input.strategyPresetKeys?.forEach((key) => search.append("selected_strategy", key));
    input.assetSecurityIds?.forEach((key) => search.append("selected_asset", key));
    if (input.assetDataInputs) {
      input.assetSecurityIds?.forEach((securityId) => {
        const selectedInputs = input.assetDataInputs?.[securityId] ?? [];
        if (!selectedInputs.length) search.append("selected_asset_data_input", `${securityId}:`);
        selectedInputs.forEach((inputKey) => search.append("selected_asset_data_input", `${securityId}:${inputKey}`));
      });
    }
    return getJson<WorkspaceOptionsResponse>(`/api/v2/workspace/options?${search.toString()}`);
  },
  workspaceCompilePreview: (input: {
    frequency: "weekly" | "monthly";
    assetSecurityIds: string[];
    assetDataInputs: Record<string, string[]>;
    factorVariantKeys: string[];
    signalVersionKeys: string[];
    modelPresetKeys: string[];
    modelTargetKeys: string[];
    strategyPresetKeys: string[];
  }) => postJson<WorkspaceCompilePreviewResponse>("/api/v2/workspace/compile-preview", {
    frequency: input.frequency,
    asset_security_ids: input.assetSecurityIds,
    asset_data_inputs: input.assetDataInputs,
    factor_variant_keys: input.factorVariantKeys,
    signal_version_keys: input.signalVersionKeys,
    model_preset_keys: input.modelPresetKeys,
    model_target_keys: input.modelTargetKeys,
    strategy_preset_keys: input.strategyPresetKeys,
  }),
  graphWorkspacePreview: (input: {
    frequency: "weekly" | "monthly";
    explicitFeatures: Array<{ featureKey: string; stageNo: 0 | 1 | 2 | 3 }>;
    aggregationFamilyKeys: string[];
    aggregationParameterPresetKeys?: Record<string, string[]>;
    strategyKeys?: string[];
    strategyParameterPresetKeys?: Record<string, string[]>;
    defenseKeys?: string[];
  }) => postJson<GraphWorkspacePreviewResponse>("/api/v2/workspace/graph-preview", {
    frequency: input.frequency,
    explicit_features: input.explicitFeatures.map((item) => ({
      feature_key: item.featureKey,
      stage_no: item.stageNo,
    })),
    aggregation_family_keys: input.aggregationFamilyKeys,
    aggregation_parameter_preset_keys: input.aggregationParameterPresetKeys,
    strategy_keys: input.strategyKeys,
    strategy_parameter_preset_keys: input.strategyParameterPresetKeys,
    defense_keys: input.defenseKeys,
  }),
  createGraphDraft: async (input: {
    idempotencyKey: string;
    draftKey?: string;
    frequency?: "weekly" | "monthly";
  }) => postJson<GraphDraftSnapshotResponse>("/api/v2/workspace/graph-drafts", {
    researcher_key: await authenticatedActorKey(),
    draft_key: input.draftKey ?? "browser_default_v1",
    name: "v0.23 Graph Workspace",
    idempotency_key: input.idempotencyKey,
    frequency: input.frequency ?? "weekly",
    asset_context_key: null,
    data_input_keys: [],
  }),
  graphDraft: (graphDraftId: string) =>
    getJson<GraphDraftSnapshotResponse>(
      `/api/v2/workspace/graph-drafts/${encodeURIComponent(graphDraftId)}`,
    ),
  graphDraftByKey: (draftKey: string) =>
    getJson<GraphDraftSnapshotResponse>(
      `/api/v2/workspace/graph-drafts/by-key/${encodeURIComponent(draftKey)}`,
    ),
  currentGraphDraftCompile: (graphDraftId: string) =>
    getJson<GraphDraftCompileResponse>(
      `/api/v2/workspace/graph-drafts/${encodeURIComponent(graphDraftId)}/current-compile`,
    ),
  resetGraphDraft: async (graphDraftId: string, expectedRevision: number) =>
    postJson<GraphDraftSnapshotResponse>(
      `/api/v2/workspace/graph-drafts/${encodeURIComponent(graphDraftId)}/reset`,
      {
        expected_revision: expectedRevision,
        actor_key: await authenticatedActorKey(),
        idempotency_key: crypto.randomUUID(),
      },
    ),
  cloneGraphDraftRevision: async (graphDraftId: string, input: {
    sourceRevision: number;
    draftKey: string;
    name: string;
  }) => postJson<GraphDraftSnapshotResponse>(
    `/api/v2/workspace/graph-drafts/${encodeURIComponent(graphDraftId)}/clones`,
    {
      source_revision: input.sourceRevision,
      researcher_key: await authenticatedActorKey(),
      draft_key: input.draftKey,
      name: input.name,
      idempotency_key: crypto.randomUUID(),
    },
  ),
  graphStageFamilies: (graphDraftId: string, input: {
    stageNo: 0 | 1 | 2 | 3;
    search?: string;
    selectionFilter?: "all" | "selected" | "locked";
    availabilityFilter?: "all" | "ready" | "requires_ancestors" | "hard_incompatible";
    cursor?: string;
    limit?: number;
  }) => {
    const limit = input.limit ?? 12;
    if (!Number.isInteger(limit) || limit < 1 || limit > 50) {
      throw new RangeError("Graph Stage Family limit must be an integer between 1 and 50");
    }
    const search = new URLSearchParams();
    if (input.search) search.set("search", input.search);
    if (input.selectionFilter) search.set("selection_filter", input.selectionFilter);
    if (input.availabilityFilter) search.set("availability_filter", input.availabilityFilter);
    if (input.cursor) search.set("cursor", input.cursor);
    search.set("limit", String(limit));
    return getJson<GraphStageFamilyPageResponse>(
      `/api/v2/workspace/graph-drafts/${encodeURIComponent(graphDraftId)}`
      + `/stages/${input.stageNo}/families?${search.toString()}`,
    );
  },
  applyGraphDraftEvent: async (graphDraftId: string, input: {
    expectedRevision: number;
    eventType: string;
    event: Record<string, unknown>;
  }) => postJson<GraphDraftSnapshotResponse>(
    `/api/v2/workspace/graph-drafts/${encodeURIComponent(graphDraftId)}/events`,
    {
      expected_revision: input.expectedRevision,
      actor_key: await authenticatedActorKey(),
      idempotency_key: crypto.randomUUID(),
      event_type: input.eventType,
      event: input.event,
    },
  ),
  previewGraphDraftChange: async (graphDraftId: string, input: {
    expectedRevision: number;
    featureKey: string;
    stageNo: 0 | 1 | 2 | 3;
  }) => postJson<GraphChangePreviewResponse>(
    `/api/v2/workspace/graph-drafts/${encodeURIComponent(graphDraftId)}/change-previews`,
    {
      expected_revision: input.expectedRevision,
      actor_key: await authenticatedActorKey(),
      feature_key: input.featureKey,
      stage_no: input.stageNo,
    },
  ),
  previewGraphCatalogRebase: async (graphDraftId: string, expectedRevision: number) =>
    postJson<GraphChangePreviewResponse>(
      `/api/v2/workspace/graph-drafts/${encodeURIComponent(graphDraftId)}/rebase-previews`,
      { expected_revision: expectedRevision, actor_key: await authenticatedActorKey() },
    ),
  confirmGraphDraftChange: async (graphDraftId: string, impactToken: string, expectedRevision: number) =>
    postJson<GraphDraftSnapshotResponse>(
      `/api/v2/workspace/graph-drafts/${encodeURIComponent(graphDraftId)}/change-previews/${encodeURIComponent(impactToken)}/confirm`,
      {
        expected_revision: expectedRevision,
        actor_key: await authenticatedActorKey(),
        idempotency_key: crypto.randomUUID(),
      },
    ),
  compileGraphDraft: async (graphDraftId: string, expectedRevision: number) =>
    postJson<GraphDraftCompileResponse>(
      `/api/v2/workspace/graph-drafts/${encodeURIComponent(graphDraftId)}/compile`,
      {
        expected_revision: expectedRevision,
        actor_key: await authenticatedActorKey(),
        idempotency_key: crypto.randomUUID(),
      },
    ),
  workspaceDraft: async (draftKey = "default") => {
    const researcherId = await authenticatedActorKey();
    return getJson<WorkspaceDraftResponse>(
      `/api/v2/workspace/drafts/${encodeURIComponent(researcherId)}/${encodeURIComponent(draftKey)}`,
    );
  },
  saveWorkspaceDraft: (input: {
    draftKey?: string;
    name: string;
    expectedRevision: number | null;
    selection: {
      frequency: "weekly" | "monthly";
      assetSecurityIds: string[];
      assetDataInputs: Record<string, string[]>;
      factorVariantKeys: string[];
      signalVersionKeys: string[];
      modelPresetKeys: string[];
      modelTargetKeys: string[];
      strategyPresetKeys: string[];
    };
  }) => authenticatedActorKey().then((researcherId) => {
    const draftKey = input.draftKey ?? "default";
    return putJson<WorkspaceDraftResponse>(
      `/api/v2/workspace/drafts/${encodeURIComponent(researcherId)}/${encodeURIComponent(draftKey)}`,
      {
        idempotency_key: crypto.randomUUID(),
        researcher_id: researcherId,
        draft_key: draftKey,
        name: input.name,
        expected_revision: input.expectedRevision,
        selection: {
          frequency: input.selection.frequency,
          asset_security_ids: input.selection.assetSecurityIds,
          asset_data_inputs: input.selection.assetDataInputs,
          factor_variant_keys: input.selection.factorVariantKeys,
          signal_version_keys: input.selection.signalVersionKeys,
          model_preset_keys: input.selection.modelPresetKeys,
          model_target_keys: input.selection.modelTargetKeys,
          strategy_preset_keys: input.selection.strategyPresetKeys,
        },
      },
    );
  }),
  releaseGates: () => getJson<ReleaseGateResponse>("/api/v2/release-gates"),
  submitWorkspaceSuite: async (
    expectedRevision: number,
    suiteMode: "formal" | "exploratory" = "exploratory",
  ) =>
    postJson<WorkspaceSuiteSubmitResponse>("/api/v2/workspace/suites", {
      idempotency_key: crypto.randomUUID(),
      researcher_id: await authenticatedActorKey(),
      draft_key: "default",
      expected_revision: expectedRevision,
      suite_mode: suiteMode,
    }),
  workspaceSuiteStatus: (suiteId: string) =>
    getJson<WorkspaceSuiteStatusResponse>(`/api/v2/workspace/suites/${suiteId}`),
  submitGraphSuite: async (
    compiledResearchGraphId: string,
    idempotencyKey: string,
    graphDraftId: string,
    graphDraftRevision: number,
  ) => postJson<GraphSuiteSubmitResponse>("/api/v2/workspace/graph-suites", {
    actor_key: await authenticatedActorKey(),
    idempotency_key: idempotencyKey,
    compiled_research_graph_id: compiledResearchGraphId,
    graph_draft_id: graphDraftId,
    graph_draft_revision: graphDraftRevision,
    suite_mode: "exploratory",
  }),
  submitGraphSuiteLaunchBatch: async (input: {
    compiledResearchGraphId: string;
    idempotencyKey: string;
    graphDraftId: string;
    graphDraftRevision: number;
    frequencies: Array<"weekly" | "monthly">;
  }) => postJson<GraphSuiteLaunchBatchResponse>(
    "/api/v2/workspace/graph-suite-launch-batches",
    {
      actor_key: await authenticatedActorKey(),
      idempotency_key: input.idempotencyKey,
      source_compiled_research_graph_id: input.compiledResearchGraphId,
      source_graph_draft_id: input.graphDraftId,
      source_graph_draft_revision: input.graphDraftRevision,
      frequencies: input.frequencies,
      suite_mode: "exploratory",
    },
  ),
  graphSuiteLaunchBatchStatus: (batchId: string) =>
    getJson<GraphSuiteLaunchBatchResponse>(
      `/api/v2/workspace/graph-suite-launch-batches/${encodeURIComponent(batchId)}`,
    ),
  rerunGraphSuiteLaunchBatch: async (batchId: string) =>
    postJson<GraphSuiteLaunchBatchResponse>(
      `/api/v2/workspace/graph-suite-launch-batches/${encodeURIComponent(batchId)}/rerun`,
      {
        actor_key: await authenticatedActorKey(),
        idempotency_key: crypto.randomUUID(),
      },
    ),
  graphSuiteStatus: (suiteId: string) =>
    getJson<GraphSuiteStatusResponse>(`/api/v2/workspace/graph-suites/${suiteId}`),
  graphSuiteRuntimeReadiness: () =>
    getJson<GraphSuiteRuntimeReadinessResponse>(
      "/api/v2/workspace/graph-suite-runtime/readiness",
    ),
  graphSuites: (limit = 50, offset = 0) =>
    getJson<GraphSuiteListResponse>(
      `/api/v2/workspace/graph-suites?${new URLSearchParams({
        limit: String(limit), offset: String(offset),
      })}`,
    ),
  graphSuiteResults: (suiteId: string) =>
    getJson<GraphSuiteResultsResponse>(
      `/api/v2/workspace/graph-suites/${encodeURIComponent(suiteId)}/results`,
    ),
  previewAssetDataExport: async (input: {
    graphDraftId: string;
    graphDraftRevision: number;
    exportFormat: "parquet" | "csv";
    exportScope?: "saved_universe" | "full_experiment_dataset";
    startDate?: string;
    endDate?: string;
  }) => postJson<AssetDataExportPreviewResponse>(
    "/api/v2/current/asset-data-exports/preview",
    {
      researcher_key: await authenticatedActorKey(),
      graph_draft_id: input.graphDraftId,
      graph_draft_revision: input.graphDraftRevision,
      export_format: input.exportFormat,
      export_scope: input.exportScope ?? "saved_universe",
      start_date: input.startDate ?? null,
      end_date: input.endDate ?? null,
    },
  ),
  createAssetDataExport: async (input: {
    graphDraftId: string;
    graphDraftRevision: number;
    exportFormat: "parquet" | "csv";
    exportScope?: "saved_universe" | "full_experiment_dataset";
    startDate?: string;
    endDate?: string;
  }) => postJson<AssetDataExportJobResponse>(
    "/api/v2/current/asset-data-exports",
    {
      researcher_key: await authenticatedActorKey(),
      graph_draft_id: input.graphDraftId,
      graph_draft_revision: input.graphDraftRevision,
      export_format: input.exportFormat,
      export_scope: input.exportScope ?? "saved_universe",
      start_date: input.startDate ?? null,
      end_date: input.endDate ?? null,
    },
  ),
  assetDataExportStatus: (exportJobId: string) =>
    getJson<AssetDataExportJobResponse>(
      `/api/v2/current/asset-data-exports/${encodeURIComponent(exportJobId)}`,
    ),
  cancelAssetDataExport: (exportJobId: string) =>
    postJson<AssetDataExportJobResponse>(
      `/api/v2/current/asset-data-exports/${encodeURIComponent(exportJobId)}/cancel`,
      {},
    ),
  exportSelectedSignals: (input: {
    frequency: "weekly" | "monthly";
    assetSecurityIds: string[];
    assetDataInputs: Record<string, string[]>;
    signalVersionKeys: string[];
    includeTargets: boolean;
  }) => postJson<SignalResearchExportJobResponse>("/api/v2/signals/research-export.zip", {
    frequency: input.frequency,
    asset_security_ids: input.assetSecurityIds,
    asset_data_inputs: input.assetDataInputs,
    signal_version_keys: input.signalVersionKeys,
    include_targets: input.includeTargets,
  }),
  signalExportStatus: (exportJobId: string) =>
    getJson<SignalResearchExportJobResponse>(
      `/api/v2/signals/research-exports/${encodeURIComponent(exportJobId)}`,
    ),
  cancelWorkspaceSuite: (suiteId: string) =>
    postJson<WorkspaceSuiteCancelResponse>(`/api/v2/workspace/suites/${suiteId}/cancel`, {
      idempotency_key: crypto.randomUUID(),
    }),
  products: () => getJson<ProductCatalogResponse>("/api/v2/products"),
  currentExperiments: () =>
    getJson<CurrentExperimentIdentityCatalogResponse>("/api/v2/current/experiments"),
  currentExperiment: (evidenceId: string) =>
    getJson<CurrentExperimentIdentityDetailResponse>(`/api/v2/current/experiments/${evidenceId}`),
  currentExperimentLeaderboard: (input: {
    frequency: "weekly" | "monthly";
    sort: "sharpe_ratio" | "cagr" | "cagr_spread" | "maximum_drawdown";
    limit?: number;
    offset?: number;
  }) => getJson<CurrentExperimentLeaderboardResponse>(
    `/api/v2/current/experiments/leaderboard?${new URLSearchParams({
      frequency: input.frequency,
      sort: input.sort,
      limit: String(input.limit ?? 200),
      offset: String(input.offset ?? 0),
    })}`,
  ),
  currentExperimentSeries: (evidenceId: string, maxPoints = 600) =>
    getJson<CurrentExperimentSeriesResponse>(
      `/api/v2/current/experiments/${encodeURIComponent(evidenceId)}/series?${new URLSearchParams({
        max_points: String(maxPoints),
      })}`,
    ),
  currentResultIntervalDiagnostic: (evidenceId: string) =>
    getJson<CurrentResultIntervalDiagnosticResponse>(
      `/api/v2/current/experiments/${encodeURIComponent(evidenceId)}/interval-diagnostics`,
    ),
  currentResultIntervalSeries: (
    evidenceId: string,
    windowKey: "full_history" | "trailing_10_years" | "trailing_4_years" | "trailing_1_year",
    maxPoints = 600,
  ) => getJson<CurrentResultIntervalSeriesResponse>(
    `/api/v2/current/experiments/${encodeURIComponent(evidenceId)}`
      + `/interval-diagnostics/${windowKey}/series?${new URLSearchParams({
        max_points: String(maxPoints),
      })}`,
  ),
  promoteAndEnrollCurrentProduct: async (evidenceId: string, input: {
    idempotencyKey: string;
    productKey: string;
    name: string;
    description?: string;
    versionNumber?: number;
  }) => postJson<CurrentProductPromotionResponse>(
    `/api/v2/current/experiment-results/${encodeURIComponent(evidenceId)}/promote-and-enroll`,
    {
      idempotency_key: input.idempotencyKey,
      researcher_id: await authenticatedActorKey(),
      product_key: input.productKey,
      name: input.name,
      description: input.description ?? "",
      version_number: input.versionNumber ?? 1,
    },
  ),
  promoteCurrentProductCandidate: async (evidenceId: string, input: {
    idempotencyKey: string;
    productKey: string;
    name: string;
    description?: string;
    versionNumber?: number;
  }) => postJson<CurrentProductCandidateResponse>(
    `/api/v2/current/experiments/${encodeURIComponent(evidenceId)}/promote`,
    {
      idempotency_key: input.idempotencyKey,
      researcher_id: await authenticatedActorKey(),
      product_key: input.productKey,
      name: input.name,
      description: input.description ?? "",
      version_number: input.versionNumber ?? 1,
    },
  ),
  enrollCurrentProductCandidate: async (executionVersionId: string, input: {
    idempotencyKey: string;
    qualificationVersionId: string;
    monitoringPolicyVersionId: string;
    scheduleKey: string;
    scheduleVersionNumber?: number;
    frequency: "weekly" | "monthly";
    sessions: Array<{ sessionDate: string; decisionCutoffAt: string }>;
    oosAnchorCutoffAt: string;
    activationEffectiveAt: string;
  }) => postJson<CurrentProductEnrollmentResponse>(
    `/api/v2/current/product-candidates/${encodeURIComponent(executionVersionId)}/enroll`,
    {
      idempotency_key: input.idempotencyKey,
      researcher_id: await authenticatedActorKey(),
      qualification_version_id: input.qualificationVersionId,
      monitoring_policy_version_id: input.monitoringPolicyVersionId,
      schedule_key: input.scheduleKey,
      schedule_version_number: input.scheduleVersionNumber ?? 1,
      frequency: input.frequency,
      sessions: input.sessions.map((item) => ({
        session_date: item.sessionDate,
        decision_cutoff_at: item.decisionCutoffAt,
      })),
      oos_anchor_cutoff_at: input.oosAnchorCutoffAt,
      activation_effective_at: input.activationEffectiveAt,
    },
  ),
  currentProducts: () =>
    getJson<CurrentProductIdentityCatalogResponse>("/api/v2/current/products"),
  researchProducts: () =>
    getJson<ResearchProductCatalogResponse>("/api/v2/current/research-products"),
  currentProductRuntimeReadiness: () =>
    getJson<GraphSuiteRuntimeReadinessResponse>(
      "/api/v2/current/products/runtime/readiness",
    ),
  currentProduct: (enrollmentId: string) =>
    getJson<CurrentProductIdentityDetailResponse>(`/api/v2/current/products/${enrollmentId}`),
  currentProductRecommendation: (enrollmentId: string) =>
    getJson<CurrentProductRecommendationResponse>(
      `/api/v2/current/products/${encodeURIComponent(enrollmentId)}/recommendation`,
    ),
  currentProductRecommendationRanking: (
    enrollmentId: string,
    input: { limit?: number; cursor?: string | null; search?: string } = {},
  ) => {
    const parameters = new URLSearchParams({ limit: String(input.limit ?? 50) });
    if (input.cursor) parameters.set("cursor", input.cursor);
    if (input.search?.trim()) parameters.set("search", input.search.trim());
    return getJson<CurrentRecommendationRankingResponse>(
      `/api/v2/current/products/${encodeURIComponent(enrollmentId)}`
        + `/recommendation/ranking?${parameters}`,
    );
  },
  changeCurrentProductLifecycle: async (enrollmentId: string, input: {
    idempotencyKey: string;
    expectedSequence: number;
    target: "active" | "suspended" | "retired" | "invalidated";
    reasonCode: string;
    reason: string;
    effectiveAt: string;
  }) => postJson<CurrentProductLifecycleResponse>(
    `/api/v2/current/products/${encodeURIComponent(enrollmentId)}/lifecycle`,
    {
      idempotency_key: input.idempotencyKey,
      researcher_id: await authenticatedActorKey(),
      expected_sequence: input.expectedSequence,
      target: input.target,
      reason_code: input.reasonCode,
      reason: input.reason,
      requested_at: new Date().toISOString(),
      effective_at: input.effectiveAt,
    },
  ),
  productDetail: (enrollmentId: string) =>
    getJson<ProductDetailResponse>(`/api/v2/products/${enrollmentId}`),
  changeProductLifecycle: async (enrollmentId: string, input: {
    target: "active" | "suspended" | "retired" | "invalidated";
    expectedRevision: number;
    reason: string;
    effectiveAt: string;
  }) => postJson<ProductLifecycleChangeResponse>(
    `/api/v2/products/${enrollmentId}/lifecycle`,
    {
      idempotency_key: crypto.randomUUID(),
      target: input.target,
      expected_revision: input.expectedRevision,
      reason_code: `manual_${input.target}`,
      reason: input.reason,
      researcher_id: await authenticatedActorKey(),
      requested_at: new Date().toISOString(),
      effective_at: input.effectiveAt,
    },
  ),
  changeProductAlert: async (
    alertId: string,
    target: "acknowledged" | "resolved" | "superseded",
  ) => postJson<ProductAlertChangeResponse>(
    `/api/v2/products/alerts/${alertId}/status`,
    {
      idempotency_key: crypto.randomUUID(),
      target,
      researcher_id: await authenticatedActorKey(),
      note: null,
      occurred_at: new Date().toISOString(),
    },
  ),
  recordProductReview: async (
    enrollmentId: string,
    input: { decision: "continue" | "suspend" | "retire" | "replace"; reason: string },
  ) => postJson<ProductReviewResponse>(
    `/api/v2/products/${enrollmentId}/reviews`,
    {
      idempotency_key: crypto.randomUUID(),
      decision: input.decision,
      researcher_id: await authenticatedActorKey(),
      reason: input.reason,
      evidence: {},
      reviewed_at: new Date().toISOString(),
    },
  ),
  dataRequirements: () =>
    getJson<DataRequirementResponse>("/api/v2/catalog/data-requirements"),
  dataOverview: () => getJson<DataOverviewResponse>("/api/v2/data/overview"),
  factorOverview: () => getJson<FactorOverviewResponse>("/api/v2/factors/overview"),
  signalOverview: (frequency: "weekly" | "monthly") =>
    getJson<SignalOverviewResponse>(`/api/v2/signals/overview?frequency=${frequency}`),
  modelOverview: (frequency: "weekly" | "monthly") =>
    getJson<ModelOverviewResponse>(`/api/v2/models/overview?frequency=${frequency}`),
  strategyOverview: () =>
    getJson<StrategyOverviewResponse>("/api/v2/strategies/overview"),
  strategyTargetPath: (artifactId: string) =>
    getJson<StrategyTargetPathResponse>(`/api/v2/strategies/targets/${artifactId}`),
  experimentOverview: (filters: {
    researchSuiteId?: string;
    status?: string;
    templateKey?: string;
    frequency?: "weekly" | "monthly";
    costBpsPerSide?: number;
    rankingMetric?: string;
    limit?: number;
    offset?: number;
  } = {}) => {
    const search = new URLSearchParams();
    if (filters.researchSuiteId) search.set("research_suite_id", filters.researchSuiteId);
    if (filters.status && filters.status !== "all") search.set("status", filters.status);
    if (filters.templateKey) search.set("template_key", filters.templateKey);
    if (filters.frequency) search.set("frequency", filters.frequency);
    if (filters.costBpsPerSide !== undefined) search.set("cost_bps_per_side", String(filters.costBpsPerSide));
    if (filters.rankingMetric) search.set("ranking_metric", filters.rankingMetric);
    if (filters.limit !== undefined) search.set("limit", String(filters.limit));
    if (filters.offset !== undefined) search.set("offset", String(filters.offset));
    const suffix = search.size ? `?${search.toString()}` : "";
    return getJson<ExperimentOverviewResponse>(`/api/v2/experiments/overview${suffix}`);
  },
  experimentResult: (artifactId: string) =>
    getJson<ExperimentResultResponse>(`/api/v2/experiments/results/${artifactId}`),
  promotionQualification: (artifactId: string) =>
    getJson<PromotionQualificationResponse>(
      `/api/v2/experiments/results/${artifactId}/qualification`,
    ),
  promoteResult: async (artifactId: string, input: {
    name: string;
    selectionReason: string;
    note?: string;
  }) => postJson<ProductPromotionResponse>(
    `/api/v2/experiments/results/${artifactId}/promote`,
    {
      idempotency_key: crypto.randomUUID(),
      name: input.name,
      researcher_id: await authenticatedActorKey(),
      selection_reason: input.selectionReason,
      note: input.note || null,
    },
  ),
  productRanking: (metric: string, cohortArtifactId = "") => {
    const search = new URLSearchParams({ metric });
    if (cohortArtifactId) search.set("cohort_artifact_id", cohortArtifactId);
    return getJson<ProductRankingResponse>(`/api/v2/rankings/products?${search.toString()}`);
  },
  productCompare: (resultArtifactIds: string[]) => {
    const search = new URLSearchParams();
    resultArtifactIds.forEach((item) => search.append("result_artifact_id", item));
    return getJson<ProductCompareResponse>(`/api/v2/compare/products?${search.toString()}`);
  },
  decisionExplorer: (resultArtifactId: string, decisionDate = "") => {
    const search = new URLSearchParams();
    if (decisionDate) search.set("decision_date", decisionDate);
    const suffix = search.size ? `?${search.toString()}` : "";
    return getJson<DecisionExplorerResponse>(
      `/api/v2/experiments/results/${resultArtifactId}/decisions${suffix}`,
    );
  },
  artifacts: (statuses = ["published"]) => {
    const search = new URLSearchParams();
    statuses.forEach((status) => search.append("status", status));
    search.set("limit", "100");
    return getJson<ArtifactListResponse>(`/api/v2/artifacts?${search.toString()}`);
  },
  artifact: (artifactId: string) =>
    getJson<ArtifactDetailResponse>(`/api/v2/artifacts/${artifactId}`),
  lineage: (artifactId: string) =>
    getJson<LineageManifestResponse>(`/api/v2/artifacts/${artifactId}/lineage`),
};
