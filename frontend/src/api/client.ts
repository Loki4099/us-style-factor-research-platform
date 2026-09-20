import type { components } from "./schema.generated";

export type ProductArchiveReceipt = components["schemas"]["ProductArchiveReceipt"];
export type FrameworkPromotionRequest = components["schemas"]["FrameworkPromotionRequest"];

export type ProductTimingView = components["schemas"]["ProductTimingView"];
export type ProductTimingAvailability = components["schemas"]["ProductTimingAvailability"];

export type RuntimeStatus = components["schemas"]["CurrentRuntimeStatusResponse"];
export type CurrentAssetPoolCatalog = components["schemas"]["CurrentAssetPoolCatalogResponse"];
export type CurrentAssetPoolSelectableCatalog = components["schemas"]["CurrentAssetPoolSelectableCatalogResponse"];
export type CurrentAssetInformation = components["schemas"]["CurrentAssetInformationResponse"];
export type CurrentExperimentDraft = components["schemas"]["CurrentExperimentDraft"];
export type CurrentExperimentWindowChoices = components["schemas"]["CurrentExperimentWindowChoicesResponse"];
export type CurrentExperimentCompilation = components["schemas"]["CurrentExperimentCompilationResponse"];
export type CurrentExperimentTask = components["schemas"]["CurrentExperimentTaskSummaryResponse"];
export type CurrentExperimentTaskDetail = components["schemas"]["CurrentExperimentTaskResponse"];
export type CurrentExperimentResult = components["schemas"]["CurrentExperimentResultResponse"];
export type CurrentProductPromotionRequest = components["schemas"]["CurrentProductPromotionRequest"];
export type CurrentProductPromotion = components["schemas"]["CurrentProductPromotionResponse"];
export type CurrentProductCatalog = components["schemas"]["CurrentProductCatalogResponse"];
export type CurrentProductDetail = components["schemas"]["CurrentProductDetailResponse"];
export type CurrentProductLifecycle = components["schemas"]["CurrentProductLifecycleResponse"];
export type CurrentProductRun = components["schemas"]["CurrentProductRunResponse"];
export type FactorLibraryPage = components["schemas"]["FactorLibraryPage"];
export type FactorLibraryFacets = components["schemas"]["FactorLibraryFacets"];
export type FactorDefinitionSummary = components["schemas"]["FactorDefinitionSummary"];
export type FactorDefinitionDetail = components["schemas"]["FactorDefinitionDetail"];
export type FactorConstructionGraph = components["schemas"]["FactorConstructionGraph"];
export type FactorSelectionResolution = components["schemas"]["FactorSelectionResolution"];
export type CurrentResearchMethodCatalog = components["schemas"]["CurrentResearchMethodCatalogResponse"];
export type ResearchMethods = components["schemas"]["CurrentResearchMethods"];

export class ApiClientError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code?: string,
    readonly requestId?: string,
    readonly details?: Record<string, unknown>,
  ) {
    super(message);
  }
}

async function apiError(response: Response): Promise<ApiClientError> {
  const payload = await response.json().catch(() => ({})) as {
    message?: string;
    detail?: unknown;
    code?: string;
    request_id?: string;
    details?: Record<string, unknown>;
  };
  return new ApiClientError(
    payload.message ?? (typeof payload.detail === "string" ? payload.detail : `${response.status} ${response.statusText}`),
    response.status,
    payload.code,
    payload.request_id ?? response.headers.get("X-Request-ID") ?? undefined,
    payload.details,
  );
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: {
      Accept: "application/json",
      ...(init?.body ? { "Content-Type": "application/json" } : {}),
      ...init?.headers,
    },
  });
  if (!response.ok) {
    throw await apiError(response);
  }
  if (response.status === 204) return undefined as T;
  return await response.json() as T;
}

export interface CurrentExperimentTaskPoll {
  snapshot: CurrentExperimentTask | null;
  etag: string | null;
}

async function pollExperimentTask(
  taskId: string,
  knownEtag?: string,
): Promise<CurrentExperimentTaskPoll> {
  const response = await fetch(
    `/api/v2/current/experiment-tasks/${encodeURIComponent(taskId)}`,
    {
      headers: {
        Accept: "application/json",
        ...(knownEtag ? { "If-None-Match": knownEtag } : {}),
      },
    },
  );
  const etag = response.headers.get("ETag");
  if (response.status === 304) return { snapshot: null, etag: etag ?? knownEtag ?? null };
  if (!response.ok) throw await apiError(response);
  return { snapshot: await response.json() as CurrentExperimentTask, etag };
}

export type FrameworkDraft = components["schemas"]["FrameworkDraft-Input"];
export type FrameworkSelection = components["schemas"]["FrameworkExperimentSelection-Input"];
export type FrameworkCompiled = components["schemas"]["FrameworkCompiled"];
export type FrameworkTaskDetail = components["schemas"]["FrameworkTaskDetail"];
export type FrameworkTask = components["schemas"]["FrameworkTask"];
export type FrameworkResult = components["schemas"]["FrameworkResultSummary"];
export type FrameworkPathDetail = components["schemas"]["FrameworkPathDetail"];
export type FrameworkEvidence = components["schemas"]["FrameworkEvidence"];

export const api = {
  factorCapabilities: () => requestJson<components["schemas"]["CatalogCapabilities"]>("/api/v2/current/factor-catalog/capabilities"),
  ownedFactorPage: (filters: Record<string, string>) => requestJson<components["schemas"]["CatalogPage"]>(`/api/v2/current/factor-catalog?${new URLSearchParams(filters)}`),
  ownedFactorDetail: (id: string) => requestJson<components["schemas"]["CatalogProfile"]>(`/api/v2/current/factor-catalog/${encodeURIComponent(id)}`),
  migrateFactors: (selection: FrameworkSelection) => requestJson<components["schemas"]["CatalogMigration"]>("/api/v2/current/factor-catalog/migrate", {method: "POST", body: JSON.stringify(selection)}),
  checkFramework: (draft: FrameworkDraft) => requestJson<Record<string,string>>("/api/v2/current/framework/configuration-check", {method: "POST", body: JSON.stringify(draft)}),
  sourceReadiness: (channel: string) => requestJson<Record<string,string>>(`/api/v2/current/framework/source-readiness/${encodeURIComponent(channel)}`),
  frameworkWindow: (draft: FrameworkDraft) => requestJson<components["schemas"]["FrameworkWindow"]>("/api/v2/current/framework/window", {method: "POST", body: JSON.stringify(draft)}),
  compileFramework: (draft: FrameworkDraft) => requestJson<FrameworkCompiled>("/api/v2/current/framework/compilations", {method: "POST", body: JSON.stringify(draft)}),
  submitFramework: (compiledId: string, submissionKey: string) => requestJson<FrameworkTask>("/api/v2/current/framework/tasks", {method: "POST", body: JSON.stringify({compiled_id: compiledId, submission_key: submissionKey})}),
  frameworkTask: async (id: string, previous?: FrameworkTask): Promise<FrameworkTask> => {
    const response = await fetch(`/api/v2/current/framework/tasks/${encodeURIComponent(id)}`, {headers: {
      Accept: "application/json", ...(previous ? {"If-None-Match": `"framework-${id}-${previous.revision}"`} : {}),
    }});
    if (response.status === 304 && previous) return previous;
    if (!response.ok) throw await apiError(response);
    return await response.json() as FrameworkTask;
  },
  frameworkTasks: () => requestJson<FrameworkTask[]>("/api/v2/current/framework/tasks"),
  frameworkTaskDetail: (id: string) => requestJson<FrameworkTaskDetail>(`/api/v2/current/framework/tasks/${encodeURIComponent(id)}/detail`),
  retryFramework: (id: string) => requestJson<FrameworkTask>(`/api/v2/current/framework/tasks/${encodeURIComponent(id)}/retry`, {method: "POST"}),
  releaseFrameworkCompilation: (id: string) => requestJson<void>(`/api/v2/current/framework/compilations/${encodeURIComponent(id)}`, {method: "DELETE"}),
  releaseFramework: (id: string) => requestJson<void>(`/api/v2/current/framework/tasks/${encodeURIComponent(id)}`, {method: "DELETE"}),
  cancelFramework: (id: string) => requestJson<FrameworkTask>(`/api/v2/current/framework/tasks/${encodeURIComponent(id)}/cancel`, {method: "POST"}),
  frameworkResult: (id: string) => requestJson<FrameworkResult>(`/api/v2/current/framework/tasks/${encodeURIComponent(id)}/result`),
  frameworkDetail: (id: string, result: string) => requestJson<FrameworkPathDetail>(`/api/v2/current/framework/tasks/${encodeURIComponent(id)}/result/${encodeURIComponent(result)}/detail`),
  frameworkEvidence: (id: string, result: string) => requestJson<FrameworkEvidence>(`/api/v2/current/framework/tasks/${encodeURIComponent(id)}/result/${encodeURIComponent(result)}`),
  runtimeStatus: () => requestJson<RuntimeStatus>("/api/v2/runtime-status"),
  assetPools: (profile: "research_backtest" | "production_current" = "research_backtest") =>
    requestJson<CurrentAssetPoolCatalog>(
      `/api/v2/current/asset-pools?${new URLSearchParams({ profile })}`,
    ),
  assetPoolAssets: (
    activationChannel: string,
    profile: "research_backtest" | "production_current" = "research_backtest",
  ) => requestJson<CurrentAssetPoolSelectableCatalog>(
    `/api/v2/current/asset-pools/${encodeURIComponent(activationChannel)}/assets?${new URLSearchParams({ profile })}`,
  ),
  assetInformation: (
    activationChannel: string,
    securitySid: string,
    profile: "research_backtest" | "production_current" = "research_backtest",
  ) => requestJson<CurrentAssetInformation>(
    `/api/v2/current/asset-pools/${encodeURIComponent(activationChannel)}/assets/`
    + `${encodeURIComponent(securitySid)}/information?${new URLSearchParams({ profile })}`,
  ),
  researchMethods: (activationChannel: string) => requestJson<CurrentResearchMethodCatalog>(
    `/api/v2/current/research-methods?${new URLSearchParams({
      activation_channel: activationChannel,
    })}`,
  ),
  factorPage: (input: {
    assetType?: "stock" | "etf";
    scope?: "asset" | "context";
    namespace?: "core" | "qlib_alpha158_no_vwap_v0_9_7" | "xs" | "context";
    search?: string;
    offset?: number;
    limit?: number;
  }) => {
    const query = new URLSearchParams({
      scope: input.scope ?? "asset",
      search: input.search ?? "",
      offset: String(input.offset ?? 0),
      limit: String(input.limit ?? 40),
    });
    if (input.assetType) query.set("asset_type", input.assetType);
    if (input.namespace) query.set("namespace", input.namespace);
    return requestJson<FactorLibraryPage>(`/api/v2/current/factor-library?${query}`);
  },
  factorFacets: (assetType?: "stock" | "etf") => requestJson<FactorLibraryFacets>(
    `/api/v2/current/factor-library/facets${assetType
      ? `?${new URLSearchParams({ asset_type: assetType })}`
      : ""}`,
  ),
  factorDetail: (definitionId: string) => requestJson<FactorDefinitionDetail>(
    `/api/v2/current/factor-library/${encodeURIComponent(definitionId)}`,
  ),
  factorConstruction: (definitionId: string) => requestJson<FactorConstructionGraph>(
    `/api/v2/current/factor-library/${encodeURIComponent(definitionId)}/construction`,
  ),
  resolveFactorSelection: (
    assetType: "stock" | "etf",
    definitionIds: string[],
  ) => requestJson<FactorSelectionResolution>(
    "/api/v2/current/factor-selections/resolve",
    {
      method: "POST",
      body: JSON.stringify({
        asset_type: assetType,
        definition_ids: definitionIds,
      }),
    },
  ),
  experimentWindowChoices: async (draft: CurrentExperimentDraft) =>
    requestJson<CurrentExperimentWindowChoices>(
      "/api/v2/current/experiment-window-choices",
      {
        method: "POST",
        body: JSON.stringify({ draft }),
      },
    ),
  compileExperiment: async (draft: CurrentExperimentDraft, windowChoiceId: string) =>
    requestJson<CurrentExperimentCompilation>(
      "/api/v2/current/experiment-compilations",
      {
        method: "POST",
        body: JSON.stringify({
          draft,
          window_choice_id: windowChoiceId,
        }),
      },
    ),
  submitExperimentTask: async (compiledExperimentId: string, idempotencyKey: string) =>
    requestJson<CurrentExperimentTask>("/api/v2/current/experiment-tasks", {
      method: "POST",
      body: JSON.stringify({
        compiled_experiment_id: compiledExperimentId,
        idempotency_key: idempotencyKey,
      }),
    }),
  currentExperimentTask: pollExperimentTask,
  currentExperimentTaskDetail: (taskId: string) => requestJson<CurrentExperimentTaskDetail>(
    `/api/v2/current/experiment-tasks/${encodeURIComponent(taskId)}/detail`,
  ),
  currentExperimentResult: (taskId: string, maxPoints = 600) =>
    requestJson<CurrentExperimentResult>(
      `/api/v2/current/experiment-tasks/${encodeURIComponent(taskId)}/result?${new URLSearchParams({
        max_points: String(maxPoints),
      })}`,
    ),
  promoteExperimentToProduct: (
    taskId: string,
    request: CurrentProductPromotionRequest,
  ) => requestJson<CurrentProductPromotion>(
    `/api/v2/current/experiment-tasks/${encodeURIComponent(taskId)}/promote-product`,
    {
      method: "POST",
      body: JSON.stringify(request),
    },
  ),
  assetMarket: (channel: string, sid: string) => requestJson<components["schemas"]["AssetMarketView"]>(`/api/v2/current/framework/asset-market/${encodeURIComponent(channel)}/${encodeURIComponent(sid)}`),
  products: () => requestJson<CurrentProductCatalog>("/api/v2/current/products"),
  product: (productKey: string, productVersionId?: string, maxPoints = 600) => {
    const query = new URLSearchParams({ max_points: String(maxPoints) });
    if (productVersionId) query.set("product_version_id", productVersionId);
    return requestJson<CurrentProductDetail>(
      `/api/v2/current/products/${encodeURIComponent(productKey)}?${query}`,
    );
  },
  updateProduct: (
    productKey: string,
    input: { display_name: string; description: string | null },
  ) => requestJson<CurrentProductDetail>(
    `/api/v2/current/products/${encodeURIComponent(productKey)}`,
    { method: "PATCH", body: JSON.stringify(input) },
  ),
  activateProduct: (
    productKey: string,
    productVersionId: string,
    expectedGeneration: number,
  ) => requestJson<CurrentProductLifecycle>(
    `/api/v2/current/products/${encodeURIComponent(productKey)}/activate`,
    {
      method: "POST",
      body: JSON.stringify({
        product_version_id: productVersionId,
        expected_generation: expectedGeneration,
      }),
    },
  ),
  suspendProduct: (productKey: string, expectedGeneration: number) =>
    requestJson<CurrentProductLifecycle>(
      `/api/v2/current/products/${encodeURIComponent(productKey)}/suspend`,
      {
        method: "POST",
        body: JSON.stringify({ expected_generation: expectedGeneration }),
      },
    ),
  runProduct: (productKey: string) => requestJson<CurrentProductRun>(
    `/api/v2/current/products/${encodeURIComponent(productKey)}/run`,
    { method: "POST" },
  ),
  productTimingAvailability: async (): Promise<ProductTimingAvailability[]> => {
    try {
      return await requestJson<ProductTimingAvailability[]>("/api/v2/current/product-timing");
    } catch (error) {
      if (error instanceof ApiClientError && error.status === 404) return [];
      throw error;
    }
  },
  productTiming: (productKey: string) => requestJson<ProductTimingView>(
    `/api/v2/current/products/${encodeURIComponent(productKey)}/timing`,
  ),
  runProductTiming: (productKey: string, versionId: string) => requestJson<ProductTimingView>(
    `/api/v2/current/products/${encodeURIComponent(productKey)}/timing/run?expected_product_version_id=${encodeURIComponent(versionId)}`,
    { method: "POST" },
  ),
  promoteFramework: (taskId: string, input: FrameworkPromotionRequest) => requestJson<components["schemas"]["ProductPromotionResult"]>(
    `/api/v2/current/framework/tasks/${encodeURIComponent(taskId)}/promote-product`,
    {method: "POST", body: JSON.stringify(input)},
  ),
  archiveProducts: () => requestJson<ProductArchiveReceipt>("/api/v2/current/product-archives", {method: "POST"}),
  verifyProductArchive: (id: string) => requestJson<ProductArchiveReceipt>(`/api/v2/current/product-archives/${encodeURIComponent(id)}`),
  retireProduct: (productKey: string, confirmation: string, archiveId: string) => requestJson<void>(
    `/api/v2/current/products/${encodeURIComponent(productKey)}`,
    { method: "DELETE", body: JSON.stringify({ confirmation, archive_id: archiveId }) },
  ),
  cancelCurrentExperimentTask: (taskId: string) => requestJson<CurrentExperimentTask>(
    `/api/v2/current/experiment-tasks/${encodeURIComponent(taskId)}/cancel`,
    { method: "POST" },
  ),
  retryCurrentExperimentTask: (taskId: string) => requestJson<CurrentExperimentTask>(
    `/api/v2/current/experiment-tasks/${encodeURIComponent(taskId)}/retry`,
    { method: "POST" },
  ),
  releaseCurrentExperimentTask: (taskId: string) => requestJson<void>(
    `/api/v2/current/experiment-tasks/${encodeURIComponent(taskId)}`,
    { method: "DELETE" },
  ),
};
