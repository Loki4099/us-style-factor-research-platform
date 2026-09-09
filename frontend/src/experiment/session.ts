import type { CurrentExperimentDraft } from "../api/client";
import type { ResearchWorkspaceState } from "../research/workspaceState";

const CURRENT_BROWSER_SESSION_KEY = "MigratoryBird-v0.24:browser-session";
const LEGACY_SESSION_KEYS = [
  "MigratoryBird-v0.24:current-experiment-task",
  "MigratoryBird-v0.24:experiment-draft",
  "MigratoryBird-v0.24:research-workspace",
];
const LEGACY_SUBMISSION_PREFIX = "MigratoryBird-v0.24:experiment-submission:";
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const SHA256_PATTERN = /^[0-9a-f]{64}$/;

export type ExperimentTaskSessionStatus =
  | "unknown"
  | "queued"
  | "running"
  | "completed"
  | "incomplete"
  | "failed"
  | "cancelled";

export interface CurrentExperimentSessionDraft {
  schemaVersion: 2;
  draft: CurrentExperimentDraft;
  windowChoiceId: string | null;
  compiledExperimentId: string | null;
  updatedAt: string;
}

export interface CurrentExperimentSessionTask {
  taskId: string;
  compiledExperimentId: string | null;
  status: ExperimentTaskSessionStatus;
  revision: number;
  submittedAt: string;
  lastSeenAt: string;
}

interface CurrentBrowserSession {
  schemaVersion: 2;
  workspaceEpoch: string | null;
  researchWorkspace: ResearchWorkspaceState | null;
  experimentDraft: CurrentExperimentSessionDraft | null;
  experimentTasks: CurrentExperimentSessionTask[];
  selectedExperimentTaskId: string | null;
  submissionKeys: Record<string, string>;
  updatedAt: string;
}

type TaskPatch = Partial<Pick<
  CurrentExperimentSessionTask,
  "compiledExperimentId" | "status" | "revision" | "submittedAt"
>>;

function blankSession(workspaceEpoch: string | null = null): CurrentBrowserSession {
  return {
    schemaVersion: 2,
    workspaceEpoch,
    researchWorkspace: null,
    experimentDraft: null,
    experimentTasks: [],
    selectedExperimentTaskId: null,
    submissionKeys: {},
    updatedAt: new Date().toISOString(),
  };
}

function clearLegacySessionState(): void {
  for (const key of LEGACY_SESSION_KEYS) window.sessionStorage.removeItem(key);
  for (let index = window.sessionStorage.length - 1; index >= 0; index -= 1) {
    const key = window.sessionStorage.key(index);
    if (key?.startsWith(LEGACY_SUBMISSION_PREFIX)) window.sessionStorage.removeItem(key);
  }
}

function readSession(): CurrentBrowserSession {
  try {
    clearLegacySessionState();
    const encoded = window.sessionStorage.getItem(CURRENT_BROWSER_SESSION_KEY);
    if (!encoded) return blankSession();
    const value = JSON.parse(encoded) as Partial<CurrentBrowserSession>;
    if (!isCurrentBrowserSession(value)) {
      window.sessionStorage.removeItem(CURRENT_BROWSER_SESSION_KEY);
      return blankSession();
    }
    return value;
  } catch {
    window.sessionStorage.removeItem(CURRENT_BROWSER_SESSION_KEY);
    return blankSession();
  }
}

function writeSession(session: CurrentBrowserSession): CurrentBrowserSession {
  const value = { ...session, updatedAt: new Date().toISOString() };
  window.sessionStorage.setItem(CURRENT_BROWSER_SESSION_KEY, JSON.stringify(value));
  return value;
}

function updateSession(
  update: (session: CurrentBrowserSession) => CurrentBrowserSession,
): CurrentBrowserSession {
  return writeSession(update(readSession()));
}

export function reconcileCurrentBrowserSessionEpoch(
  workspaceEpoch: string,
): "initialized" | "matched" | "invalidated" {
  if (!workspaceEpoch.trim()) throw new Error("Invalid workspace compatibility epoch");
  const current = readSession();
  if (current.workspaceEpoch === workspaceEpoch) return "matched";
  if (current.workspaceEpoch === null) {
    writeSession({ ...current, workspaceEpoch });
    return "initialized";
  }
  writeSession(blankSession(workspaceEpoch));
  return "invalidated";
}

export function readResearchWorkspaceState(
  fallback: ResearchWorkspaceState,
): ResearchWorkspaceState {
  return readSession().researchWorkspace ?? fallback;
}

export function storeResearchWorkspaceState(state: ResearchWorkspaceState): void {
  if (!isResearchWorkspaceState(state)) throw new Error("Invalid research workspace state");
  updateSession((session) => ({ ...session, researchWorkspace: state }));
}

export function readCurrentExperimentDraft(): CurrentExperimentSessionDraft | null {
  return readSession().experimentDraft;
}

export function storeCurrentExperimentDraft(
  draft: CurrentExperimentDraft,
  state: { windowChoiceId?: string | null; compiledExperimentId?: string | null } = {},
): CurrentExperimentSessionDraft {
  const value: CurrentExperimentSessionDraft = {
    schemaVersion: 2,
    draft,
    windowChoiceId: state.windowChoiceId ?? null,
    compiledExperimentId: state.compiledExperimentId ?? null,
    updatedAt: new Date().toISOString(),
  };
  if (!isExperimentSessionDraft(value)) {
    throw new Error("Invalid server-owned experiment identity");
  }
  updateSession((session) => ({ ...session, experimentDraft: value }));
  return value;
}

export function clearCurrentExperimentDraft(): void {
  updateSession((session) => ({ ...session, experimentDraft: null }));
}

export function readCurrentExperimentTasks(): CurrentExperimentSessionTask[] {
  return readSession().experimentTasks;
}

export function readCurrentExperimentTaskId(): string | null {
  return readSession().selectedExperimentTaskId;
}

export function storeCurrentExperimentTask(
  taskId: string,
  patch: TaskPatch = {},
  options: { select?: boolean } = {},
): boolean {
  if (!UUID_PATTERN.test(taskId)) return false;
  const now = new Date().toISOString();
  updateSession((session) => {
    const existing = session.experimentTasks.find((item) => item.taskId === taskId);
    const task: CurrentExperimentSessionTask = {
      taskId,
      compiledExperimentId: patch.compiledExperimentId ?? existing?.compiledExperimentId ?? null,
      status: patch.status ?? existing?.status ?? "unknown",
      revision: patch.revision ?? existing?.revision ?? 0,
      submittedAt: patch.submittedAt ?? existing?.submittedAt ?? now,
      lastSeenAt: now,
    };
    return {
      ...session,
      experimentTasks: [task, ...session.experimentTasks.filter((item) => item.taskId !== taskId)],
      selectedExperimentTaskId: options.select === false
        ? session.selectedExperimentTaskId
        : taskId,
    };
  });
  return true;
}

export function selectCurrentExperimentTask(taskId: string): boolean {
  const session = readSession();
  if (!session.experimentTasks.some((item) => item.taskId === taskId)) return false;
  writeSession({ ...session, selectedExperimentTaskId: taskId });
  return true;
}

export function removeCurrentExperimentTask(taskId: string): string | null {
  const session = updateSession((current) => {
    const remaining = current.experimentTasks.filter((item) => item.taskId !== taskId);
    return {
      ...current,
      experimentTasks: remaining,
      selectedExperimentTaskId: current.selectedExperimentTaskId === taskId
        ? remaining[0]?.taskId ?? null
        : current.selectedExperimentTaskId,
    };
  });
  return session.selectedExperimentTaskId;
}

export function currentExperimentSubmissionKey(compiledExperimentId: string): string {
  if (!UUID_PATTERN.test(compiledExperimentId)) {
    throw new Error("Invalid compiled experiment identity");
  }
  const session = readSession();
  const existing = session.submissionKeys[compiledExperimentId];
  if (existing && UUID_PATTERN.test(existing)) return existing;
  const value = crypto.randomUUID();
  writeSession({
    ...session,
    submissionKeys: { ...session.submissionKeys, [compiledExperimentId]: value },
  });
  return value;
}

function isCurrentBrowserSession(value: Partial<CurrentBrowserSession>): value is CurrentBrowserSession {
  if (
    value.schemaVersion !== 2
    || (value.workspaceEpoch !== null && typeof value.workspaceEpoch !== "string")
    || (value.researchWorkspace !== null && !isResearchWorkspaceState(value.researchWorkspace))
    || (value.experimentDraft !== null && !isExperimentSessionDraft(value.experimentDraft))
    || !Array.isArray(value.experimentTasks)
    || !value.experimentTasks.every(isExperimentSessionTask)
    || new Set(value.experimentTasks.map((item) => item.taskId)).size !== value.experimentTasks.length
    || (value.selectedExperimentTaskId !== null
      && !value.experimentTasks.some((item) => item.taskId === value.selectedExperimentTaskId))
    || !isSubmissionKeys(value.submissionKeys)
    || typeof value.updatedAt !== "string"
  ) return false;
  return true;
}

function isExperimentSessionDraft(value: unknown): value is CurrentExperimentSessionDraft {
  if (!value || typeof value !== "object") return false;
  const sessionDraft = value as Partial<CurrentExperimentSessionDraft>;
  return sessionDraft.schemaVersion === 2
    && isExperimentDraft(sessionDraft.draft)
    && (sessionDraft.windowChoiceId === null
      || SHA256_PATTERN.test(sessionDraft.windowChoiceId ?? ""))
    && (sessionDraft.compiledExperimentId === null
      || UUID_PATTERN.test(sessionDraft.compiledExperimentId ?? ""))
    && typeof sessionDraft.updatedAt === "string";
}

function isExperimentSessionTask(value: unknown): value is CurrentExperimentSessionTask {
  if (!value || typeof value !== "object") return false;
  const task = value as Partial<CurrentExperimentSessionTask>;
  return typeof task.taskId === "string"
    && UUID_PATTERN.test(task.taskId)
    && (task.compiledExperimentId === null
      || (typeof task.compiledExperimentId === "string" && UUID_PATTERN.test(task.compiledExperimentId)))
    && ["unknown", "queued", "running", "completed", "incomplete", "failed", "cancelled"]
      .includes(task.status ?? "")
    && Number.isInteger(task.revision)
    && (task.revision ?? -1) >= 0
    && typeof task.submittedAt === "string"
    && typeof task.lastSeenAt === "string";
}

function isSubmissionKeys(value: unknown): value is Record<string, string> {
  return !!value && typeof value === "object"
    && Object.entries(value).every(([compiledId, key]) => (
      UUID_PATTERN.test(compiledId) && typeof key === "string" && UUID_PATTERN.test(key)
    ));
}

function isResearchWorkspaceState(value: unknown): value is ResearchWorkspaceState {
  if (!value || typeof value !== "object") return false;
  const state = value as Partial<ResearchWorkspaceState>;
  return state.schemaVersion === 2
    && typeof state.activationChannel === "string"
    && (state.assetSelectionMode === "all_pool" || state.assetSelectionMode === "subset")
    && Array.isArray(state.selectedSecuritySids)
    && state.selectedSecuritySids.every((item) => typeof item === "string")
    && Array.isArray(state.selectedFactorIds)
    && state.selectedFactorIds.every((item) => typeof item === "string")
    && typeof state.modelFamilyKey === "string"
    && (state.targetKey === null || typeof state.targetKey === "string")
    && (state.trainingPresetKey === null || typeof state.trainingPresetKey === "string")
    && typeof state.strategyVariantKey === "string"
    && typeof state.strategyPresetKey === "string"
    && Array.isArray(state.schedules)
    && state.schedules.every((item) => item === "weekly" || item === "monthly")
    && (state.defenseVariantKey === "none"
      || state.defenseVariantKey === "rsp_spy63_relative_strength_defense");
}

function isExperimentDraft(value: unknown): value is CurrentExperimentDraft {
  if (!value || typeof value !== "object") return false;
  const draft = value as Partial<CurrentExperimentDraft>;
  return draft.profile === "research_backtest"
    && typeof draft.activation_channel === "string"
    && draft.activation_channel.length > 0
    && !!draft.asset_selection
    && (draft.asset_selection.mode === "all_pool" || draft.asset_selection.mode === "subset")
    && Array.isArray(draft.asset_selection.security_sids)
    && Array.isArray(draft.signals)
    && draft.signals.length > 0
    && Array.isArray(draft.models)
    && draft.models.length > 0
    && Array.isArray(draft.strategies)
    && draft.strategies.length > 0;
}

export { CURRENT_BROWSER_SESSION_KEY };
