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
export type ReleaseGateResponse = components["schemas"]["ReleaseGateResponse"];
export type GraphWorkspacePreviewResponse = components["schemas"]["GraphWorkspacePreviewResponse"];
export type GraphDraftDerivedViewResponse = components["schemas"]["GraphDraftDerivedViewResponse"];
export type GraphDraftSnapshotResponse = components["schemas"]["GraphDraftSnapshotResponse"];
export type GraphChangePreviewResponse = components["schemas"]["GraphChangePreviewResponse"];
export type GraphDraftCompileResponse = components["schemas"]["GraphDraftCompileResponse"];
export type GraphSuiteLaunchBatchResponse = components["schemas"]["GraphSuiteLaunchBatchResponse"];
export type GraphSuiteLaunchBatchListResponse = components["schemas"]["GraphSuiteLaunchBatchListResponse"];
export type GraphSuiteStatusResponse = components["schemas"]["GraphSuiteStatusResponse"];
export type GraphSuiteListResponse = components["schemas"]["GraphSuiteListResponse"];
export type GraphSuiteResultsResponse = components["schemas"]["GraphSuiteResultsResponse"];
export type GraphSuiteRuntimeReadinessResponse = components["schemas"]["GraphSuiteRuntimeReadinessResponse"];
export type DataRequirementResponse = components["schemas"]["DataRequirementResponse"];
export type DataOverviewResponse = components["schemas"]["DataOverviewResponse"];
export type FactorOverviewResponse = components["schemas"]["FactorOverviewResponse"];
export type SignalOverviewResponse = components["schemas"]["SignalOverviewResponse"];
export type SignalResearchExportJobResponse = components["schemas"]["SignalResearchExportJobResponse"];
export type ModelOverviewResponse = components["schemas"]["ModelOverviewResponse"];
export type StrategyOverviewResponse = components["schemas"]["StrategyOverviewResponse"];
export type StrategyTargetPathResponse = components["schemas"]["StrategyTargetPathResponse"];
export type CurrentExperimentIdentityCatalogResponse = components["schemas"]["CurrentExperimentIdentityCatalogResponse"];
export type CurrentExperimentIdentityDetailResponse = components["schemas"]["CurrentExperimentIdentityDetailResponse"];
export type CurrentExperimentLeaderboardResponse = components["schemas"]["CurrentExperimentLeaderboardResponse"];
export type CurrentExperimentRankingScopeResponse = components["schemas"]["CurrentExperimentRankingScopeResponse"];
export type CurrentExperimentSeriesResponse = components["schemas"]["CurrentExperimentSeriesResponse"];
export type CurrentResultIntervalDiagnosticResponse = components["schemas"]["CurrentResultIntervalDiagnosticResponse"];
export type CurrentResultIntervalSeriesResponse = components["schemas"]["CurrentResultIntervalSeriesResponse"];
export type CurrentProductPromotionResponse = components["schemas"]["CurrentProductPromotionResponse"];
export type CurrentProductIdentityCatalogResponse = components["schemas"]["CurrentProductIdentityCatalogResponse"];
export type CurrentProductIdentityDetailResponse = components["schemas"]["CurrentProductIdentityDetailResponse"];
export type CurrentProductLifecycleResponse = components["schemas"]["CurrentProductLifecycleResponse"];
export type CurrentProductDeletionResponse = components["schemas"]["CurrentProductDeletionResponse"];
export type CurrentProductRecommendationResponse = components["schemas"]["CurrentProductRecommendationResponse"];
export type CurrentRecommendationRankingResponse = components["schemas"]["CurrentRecommendationRankingResponse"];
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

async function deleteJson<T>(path: string, body: unknown): Promise<T> {
  const response = await fetch(path, {
    method: "DELETE",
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

interface V023FactorLibraryFilters {
  assetType: "stock" | "adr" | "etf" | "etp";
  scope?: "asset" | "context";
  namespace?: "core" | "qlib_alpha158_no_vwap_v0_9_7" | "xs" | "context";
  search?: string;
  offset?: number;
  limit?: number;
}

function v023FactorLibraryPage(input: V023FactorLibraryFilters) {
  const search = new URLSearchParams({ asset_type: input.assetType });
  search.set("scope", input.scope ?? "asset");
  if (input.namespace) search.set("namespace", input.namespace);
  if (input.search) search.set("search", input.search);
  search.set("offset", String(input.offset ?? 0));
  search.set("limit", String(input.limit ?? 200));
  return getJson<V023FactorLibraryPage>(`/api/v2/current/factor-library?${search}`);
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
  v023FactorLibrary: v023FactorLibraryPage,
  allV023Factors: async (input: Omit<V023FactorLibraryFilters, "offset" | "limit">) => {
    const first = await v023FactorLibraryPage({ ...input, offset: 0, limit: 200 });
    const items = [...first.items];
    while (items.length < first.total_count) {
      const page = await v023FactorLibraryPage({
        ...input,
        offset: items.length,
        limit: 200,
      });
      if (!page.items.length) break;
      items.push(...page.items);
    }
    return { ...first, items, offset: 0, limit: items.length };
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
    interactionPairs?: Array<[string, string]>;
    interactionSourceMode?: "append" | "interaction_only";
  }) => postJson<V023CompiledFeatureSelection>(
    "/api/v2/current/feature-packs/compile-preview",
    {
      asset_type: input.assetType,
      pack_keys: input.packKeys,
      explicit_definition_ids: input.explicitDefinitionIds,
      broadcast_context: input.broadcastContext,
      interaction_pairs: input.interactionPairs ?? [],
      interaction_source_mode: input.interactionSourceMode ?? "append",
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
    defenseConfiguration?: {
      portfolioDefenseKey: string | null;
      positionDefenseKey: "NONE" | "STOP_ATR2" | "TAKE_ATR3" | "BOTH_ATR2_ATR3" | null;
    };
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
    defense_configuration: input.defenseConfiguration ? {
      portfolio_defense_key: input.defenseConfiguration.portfolioDefenseKey,
      position_defense_key: input.defenseConfiguration.positionDefenseKey,
    } : undefined,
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
  releaseGates: () => getJson<ReleaseGateResponse>("/api/v2/release-gates"),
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
  graphSuiteLaunchBatches: (draftKey: string, limit = 20) =>
    getJson<GraphSuiteLaunchBatchListResponse>(
      `/api/v2/workspace/graph-suite-launch-batches?${new URLSearchParams({
        draft_key: draftKey,
        limit: String(limit),
      })}`,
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
  graphSuites: (draftKey: string, limit = 50, offset = 0) =>
    getJson<GraphSuiteListResponse>(
      `/api/v2/workspace/graph-suites?${new URLSearchParams({
        draft_key: draftKey, limit: String(limit), offset: String(offset),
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
  currentExperiments: () =>
    getJson<CurrentExperimentIdentityCatalogResponse>("/api/v2/current/experiments"),
  currentExperimentRankingScope: () =>
    getJson<CurrentExperimentRankingScopeResponse>(
      "/api/v2/current/experiments/ranking-scope",
    ),
  currentExperiment: (evidenceId: string) =>
    getJson<CurrentExperimentIdentityDetailResponse>(`/api/v2/current/experiments/${evidenceId}`),
  currentExperimentLeaderboard: (input: {
    rankingCohortReleaseId: string;
    researchSuiteId?: string;
    frequency: "weekly" | "monthly";
    sort: "sharpe_ratio" | "cagr" | "cagr_spread" | "maximum_drawdown";
    limit?: number;
    offset?: number;
  }) => {
    const params = new URLSearchParams({
      ranking_cohort_release_id: input.rankingCohortReleaseId,
      frequency: input.frequency,
      sort: input.sort,
      limit: String(input.limit ?? 200),
      offset: String(input.offset ?? 0),
    });
    if (input.researchSuiteId) params.set("research_suite_id", input.researchSuiteId);
    return getJson<CurrentExperimentLeaderboardResponse>(
      `/api/v2/current/experiments/leaderboard?${params}`,
    );
  },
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
  currentProducts: () =>
    getJson<CurrentProductIdentityCatalogResponse>("/api/v2/current/products"),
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
    input: { recommendationFingerprint: string; limit?: number; cursor?: string | null; search?: string },
  ) => {
    const parameters = new URLSearchParams({
      limit: String(input.limit ?? 50),
      recommendation_fingerprint: input.recommendationFingerprint,
    });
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
  }) => {
    const researcherId = await authenticatedActorKey();
    const eventAt = new Date().toISOString();
    return postJson<CurrentProductLifecycleResponse>(
      `/api/v2/current/products/${encodeURIComponent(enrollmentId)}/lifecycle`,
      {
      idempotency_key: input.idempotencyKey,
      researcher_id: researcherId,
      expected_sequence: input.expectedSequence,
      target: input.target,
      reason_code: input.reasonCode,
      reason: input.reason,
      requested_at: eventAt,
      effective_at: eventAt,
      },
    );
  },
  deleteCurrentProduct: async (enrollmentId: string, input: {
    idempotencyKey: string;
    expectedSequence: number;
    reason: string;
  }) => deleteJson<CurrentProductDeletionResponse>(
    `/api/v2/current/products/${encodeURIComponent(enrollmentId)}`,
    {
      idempotency_key: input.idempotencyKey,
      researcher_id: await authenticatedActorKey(),
      expected_sequence: input.expectedSequence,
      reason: input.reason,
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
