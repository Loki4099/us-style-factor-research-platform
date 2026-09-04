import type { CurrentExperimentDraft } from "../api/client";

const CURRENT_EXPERIMENT_TASK_KEY = "MigratoryBird-v0.24:current-experiment-task";
const CURRENT_EXPERIMENT_DRAFT_KEY = "MigratoryBird-v0.24:experiment-draft";
const CURRENT_EXPERIMENT_SUBMISSION_PREFIX = "MigratoryBird-v0.24:experiment-submission:";
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const SHA256_PATTERN = /^[0-9a-f]{64}$/;

export interface CurrentExperimentSessionDraft {
  schemaVersion: 1;
  draft: CurrentExperimentDraft;
  windowChoiceId: string | null;
  compiledExperimentId: string | null;
  updatedAt: string;
}

export function readCurrentExperimentDraft(): CurrentExperimentSessionDraft | null {
  try {
    const encoded = window.sessionStorage.getItem(CURRENT_EXPERIMENT_DRAFT_KEY);
    if (!encoded) return null;
    const value = JSON.parse(encoded) as Partial<CurrentExperimentSessionDraft>;
    if (
      value.schemaVersion !== 1
      || !isExperimentDraft(value.draft)
      || (value.windowChoiceId !== null && !SHA256_PATTERN.test(value.windowChoiceId ?? ""))
      || (value.compiledExperimentId !== null && !UUID_PATTERN.test(value.compiledExperimentId ?? ""))
      || typeof value.updatedAt !== "string"
    ) {
      window.sessionStorage.removeItem(CURRENT_EXPERIMENT_DRAFT_KEY);
      return null;
    }
    return value as CurrentExperimentSessionDraft;
  } catch {
    window.sessionStorage.removeItem(CURRENT_EXPERIMENT_DRAFT_KEY);
    return null;
  }
}

export function storeCurrentExperimentDraft(
  draft: CurrentExperimentDraft,
  state: { windowChoiceId?: string | null; compiledExperimentId?: string | null } = {},
): CurrentExperimentSessionDraft {
  const value: CurrentExperimentSessionDraft = {
    schemaVersion: 1,
    draft,
    windowChoiceId: state.windowChoiceId ?? null,
    compiledExperimentId: state.compiledExperimentId ?? null,
    updatedAt: new Date().toISOString(),
  };
  if (
    (value.windowChoiceId !== null && !SHA256_PATTERN.test(value.windowChoiceId))
    || (value.compiledExperimentId !== null && !UUID_PATTERN.test(value.compiledExperimentId))
  ) {
    throw new Error("Invalid server-owned experiment identity");
  }
  window.sessionStorage.setItem(CURRENT_EXPERIMENT_DRAFT_KEY, JSON.stringify(value));
  return value;
}

export function clearCurrentExperimentDraft(): void {
  window.sessionStorage.removeItem(CURRENT_EXPERIMENT_DRAFT_KEY);
}

export function readCurrentExperimentTaskId(): string | null {
  try {
    const value = window.sessionStorage.getItem(CURRENT_EXPERIMENT_TASK_KEY);
    return value && UUID_PATTERN.test(value) ? value : null;
  } catch {
    return null;
  }
}

export function storeCurrentExperimentTaskId(taskId: string): boolean {
  if (!UUID_PATTERN.test(taskId)) {
    return false;
  }
  window.sessionStorage.setItem(CURRENT_EXPERIMENT_TASK_KEY, taskId);
  return true;
}

export function clearCurrentExperimentTaskId(expectedTaskId?: string): void {
  if (
    expectedTaskId === undefined
    || window.sessionStorage.getItem(CURRENT_EXPERIMENT_TASK_KEY) === expectedTaskId
  ) {
    window.sessionStorage.removeItem(CURRENT_EXPERIMENT_TASK_KEY);
  }
}

export function currentExperimentSubmissionKey(compiledExperimentId: string): string {
  if (!UUID_PATTERN.test(compiledExperimentId)) {
    throw new Error("Invalid compiled experiment identity");
  }
  const storageKey = `${CURRENT_EXPERIMENT_SUBMISSION_PREFIX}${compiledExperimentId}`;
  const existing = window.sessionStorage.getItem(storageKey);
  if (existing && UUID_PATTERN.test(existing)) return existing;
  const value = crypto.randomUUID();
  window.sessionStorage.setItem(storageKey, value);
  return value;
}

function isExperimentDraft(value: unknown): value is CurrentExperimentDraft {
  if (!value || typeof value !== "object") return false;
  const draft = value as Partial<CurrentExperimentDraft>;
  return draft.profile === "research_backtest"
    && typeof draft.activation_channel === "string"
    && draft.activation_channel.length > 0
    && Array.isArray(draft.signals)
    && draft.signals.length > 0
    && Array.isArray(draft.models)
    && draft.models.length > 0
    && Array.isArray(draft.strategies)
    && draft.strategies.length > 0;
}

export { CURRENT_EXPERIMENT_DRAFT_KEY, CURRENT_EXPERIMENT_TASK_KEY };
