import type { components } from "./schema.generated";

export type RuntimeStatus = components["schemas"]["CurrentRuntimeStatusResponse"];
export type CurrentAssetPoolCatalog = components["schemas"]["CurrentAssetPoolCatalogResponse"];
export type CurrentExperimentDraft = components["schemas"]["CurrentExperimentDraft"];
export type CurrentExperimentWindowChoices = components["schemas"]["CurrentExperimentWindowChoicesResponse"];
export type CurrentExperimentCompilation = components["schemas"]["CurrentExperimentCompilationResponse"];
export type CurrentExperimentTask = components["schemas"]["CurrentExperimentTaskResponse"];
export type CurrentExperimentResult = components["schemas"]["CurrentExperimentResultResponse"];
export type FactorLibraryPage = components["schemas"]["FactorLibraryPage"];

export interface ResearchModelDefinition {
  family_key: string;
  name: string;
  execution_mode: "deterministic" | "supervised";
  minimum_inputs: number;
  maximum_inputs: number;
  parameter_preset_keys: string[];
  target_keys: string[];
  training_preset_keys: string[];
}

export interface ResearchNamedPreset {
  preset_key: string;
  name: string;
  description: string;
  model_key?: string;
  strategy_variant_key?: string;
}

export interface ResearchStrategyDefinition {
  variant_key: string;
  family_key: string;
  name: string;
  decision_schedule_keys: Array<"weekly" | "monthly">;
}

export interface ResearchDefenseDefinition {
  variant_key: "rsp_spy63_relative_strength_defense";
  name: string;
  research_status: "exploratory" | "formal";
}

export interface ResearchMethods {
  contract_version: "0.24.0";
  models: ResearchModelDefinition[];
  model_parameter_presets: ResearchNamedPreset[];
  training_presets: ResearchNamedPreset[];
  strategies: ResearchStrategyDefinition[];
  strategy_presets: ResearchNamedPreset[];
  defenses: ResearchDefenseDefinition[];
}

export interface CurrentResearchMethodCatalog {
  context: components["schemas"]["ApiContext"];
  quality: components["schemas"]["QualitySummary"];
  contract_version: "0.24.0";
  methods: ResearchMethods;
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
  if (response.status === 204) return undefined as T;
  return await response.json() as T;
}

let actorKeyPromise: Promise<string> | null = null;

async function authenticatedActorKey(): Promise<string> {
  actorKeyPromise ??= requestJson<components["schemas"]["SessionContextResponse"]>(
    "/api/v2/session",
  ).then((session) => session.actor_key).catch((error) => {
    actorKeyPromise = null;
    throw error;
  });
  return actorKeyPromise;
}

export const api = {
  runtimeStatus: () => requestJson<RuntimeStatus>("/api/v2/runtime-status"),
  assetPools: (profile: "research_backtest" | "production_current" = "research_backtest") =>
    requestJson<CurrentAssetPoolCatalog>(
      `/api/v2/current/asset-pools?${new URLSearchParams({ profile })}`,
    ),
  researchMethods: () => requestJson<CurrentResearchMethodCatalog>(
    "/api/v2/current/research-methods",
  ),
  allFactors: (input: {
    assetType: "stock" | "etf";
    scope?: "asset" | "context";
    search?: string;
  }) => requestJson<FactorLibraryPage>(
    `/api/v2/current/factor-library?${new URLSearchParams({
      asset_type: input.assetType,
      scope: input.scope ?? "asset",
      search: input.search ?? "",
      limit: "200",
    })}`,
  ),
  experimentWindowChoices: async (draft: CurrentExperimentDraft) =>
    requestJson<CurrentExperimentWindowChoices>(
      "/api/v2/current/experiment-window-choices",
      {
        method: "POST",
        body: JSON.stringify({ researcher_id: await authenticatedActorKey(), draft }),
      },
    ),
  compileExperiment: async (draft: CurrentExperimentDraft, windowChoiceId: string) =>
    requestJson<CurrentExperimentCompilation>(
      "/api/v2/current/experiment-compilations",
      {
        method: "POST",
        body: JSON.stringify({
          researcher_id: await authenticatedActorKey(),
          draft,
          window_choice_id: windowChoiceId,
        }),
      },
    ),
  submitExperimentTask: async (compiledExperimentId: string, idempotencyKey: string) =>
    requestJson<CurrentExperimentTask>("/api/v2/current/experiment-tasks", {
      method: "POST",
      body: JSON.stringify({
        researcher_id: await authenticatedActorKey(),
        compiled_experiment_id: compiledExperimentId,
        idempotency_key: idempotencyKey,
      }),
    }),
  currentExperimentTask: (taskId: string) => requestJson<CurrentExperimentTask>(
    `/api/v2/current/experiment-tasks/${encodeURIComponent(taskId)}`,
  ),
  currentExperimentResult: (taskId: string, maxPoints = 600) =>
    requestJson<CurrentExperimentResult>(
      `/api/v2/current/experiment-tasks/${encodeURIComponent(taskId)}/result?${new URLSearchParams({
        max_points: String(maxPoints),
      })}`,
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
