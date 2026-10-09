import { blankOwned, OWNED_WORKSPACE_KEY } from "./ownedFrameworkState";
import { useMemo, useSyncExternalStore } from "react";
import { api, ApiClientError, type FrameworkDraft, type FrameworkCompiled } from "../api/client";
import { blankFramework, readFramework, writeFramework } from "./frameworkState";

export const EXPERIMENT_VIEW_KEY = "MigratoryBird:experiment-view";
export const PREPARATION_KEY = "MigratoryBird:framework-preparation";
type Status = "checking" | "ready" | "submitting" | "submitted" | "failed" | "interrupted";
export interface Preparation {
  signature: string;
  request: FrameworkDraft;
  key: string;
  status: Status;
  startedAt: string;
  compiled?: FrameworkCompiled;
  error?: string;
  taskId?: string;
}
const listeners = new Set<() => void>();
let inFlight = false;
const snapshot = () => sessionStorage.getItem(PREPARATION_KEY);
const subscribe = (fn: () => void) => { listeners.add(fn); return () => {listeners.delete(fn);}; };
function read(): Preparation | null {
  try { return JSON.parse(snapshot() ?? "null"); } catch { return null; }
}
function save(record: Preparation) {
  sessionStorage.setItem(PREPARATION_KEY, JSON.stringify(record));
  listeners.forEach(fn => fn());
}
export function usePreparation() {
  const raw = useSyncExternalStore(subscribe, snapshot);
  return useMemo(() => {
    let value: Preparation | null;
    try { value = JSON.parse(raw ?? "null"); } catch { return null; }
    if (value && !inFlight && ["checking", "submitting"].includes(value.status)) {
      return {...value, status: "interrupted" as const};
    }
    return value;
  }, [raw]);
}
export async function prepareFramework(request: FrameworkDraft, explain: (e: unknown) => string) {
  if (inFlight) return;
  const previous = read();
  const record: Preparation = {request, signature: JSON.stringify(request), key: crypto.randomUUID(), status: "checking", startedAt: new Date().toISOString()};
  inFlight = true; save(record);
  try {
    if (previous?.compiled && !previous.taskId && previous.signature !== JSON.stringify(request)) {
      try { await api.releaseFrameworkCompilation(previous.compiled.compiled_id); }
      catch (e) { if (!(e instanceof ApiClientError && [404,409].includes(e.status))) throw e; }
    }
    const compiled = await api.compileFramework(request);
    inFlight = false; save({...record, compiled, status: "ready"});
  } catch (e) {
    inFlight = false; save({...record, status: "failed", error: explain(e)});
  }
}
export async function submitPrepared(explain: (e: unknown) => string) {
  const record = read();
  if (!record?.compiled || inFlight) return null;
  if (record.status === "submitted") return record.taskId ?? null;
  inFlight = true; save({...record, status: "submitting"});
  try {
    const task = await api.submitFramework(record.compiled.compiled_id, record.key);
    if (record.request.selection.schema_version === "v0.25.framework_experiment.v1") {
      const fresh = readFramework();
      writeFramework({...fresh, taskIds: [...new Set([...fresh.taskIds, task.task_id])]});
    }
    sessionStorage.setItem(EXPERIMENT_VIEW_KEY, task.task_id);
    inFlight = false; save({...record, status: "submitted", taskId: task.task_id});
    return task.task_id;
  } catch (e) {
    inFlight = false;
    save({...record, status: "failed", compiled: e instanceof ApiClientError && e.status === 404 ? undefined : record.compiled,
      error: e instanceof ApiClientError && (e.message + JSON.stringify(e)).includes("framework_automatic_window_inputs_changed_recompile") ? "数据已更新，请重新配置实验以使用最新合法区间。" : e instanceof ApiClientError && e.status === 404 ? "服务重启或预检已释放，请重新配置实验；当前草稿已保留。" : explain(e)});
    return null;
  }
}

export function forgetPreparedTask(taskId: string) {
  if (sessionStorage.getItem(EXPERIMENT_VIEW_KEY) === taskId) sessionStorage.removeItem(EXPERIMENT_VIEW_KEY);
  if (read()?.taskId !== taskId || inFlight) return;
  sessionStorage.removeItem(PREPARATION_KEY);
  listeners.forEach(fn => fn());
}


export const FRAMEWORK_EPOCH_KEY = "MigratoryBird:framework-epoch";
export function reconcileFrameworkEpoch(epoch: string) {
  const previous = sessionStorage.getItem(FRAMEWORK_EPOCH_KEY);
  sessionStorage.setItem(FRAMEWORK_EPOCH_KEY, epoch);
  if (!previous || previous === epoch) return;
  // Preserve the user's upstream draft; incompatible server plan IDs are never reused.
  const record = read();
  if (record) save({...record, compiled: undefined, status: "interrupted",
    error: "系统契约已更新，请重新校验配置；原草稿已保留。"});
}

// Clear only the editable draft. Submitted task identities and evidence survive.
export async function resetFrameworkDraft(owned = false) {
  if (inFlight) throw new Error("配置校验或提交进行中，请完成后再重置。");
  const record = read();
  if (record?.compiled && !record.taskId && ["submitting", "interrupted"].includes(record.status)) {
    throw new Error("上次提交状态尚未确认，请先重试原提交以恢复任务状态。");
  }
  inFlight = true;
  try {
    if (record?.compiled && !record.taskId) {
      try { await api.releaseFrameworkCompilation(record.compiled.compiled_id); }
      catch (e) { if (!(e instanceof ApiClientError && [404, 409].includes(e.status))) throw e; }
    }
    const fresh = {...blankFramework(), taskIds: readFramework().taskIds};
    if (owned) sessionStorage.setItem(OWNED_WORKSPACE_KEY, JSON.stringify(blankOwned()));
    else writeFramework(fresh);
    sessionStorage.removeItem(PREPARATION_KEY);
    sessionStorage.setItem(EXPERIMENT_VIEW_KEY, "configure");
    return fresh;
  } finally {
    inFlight = false;
    listeners.forEach(fn => fn());
  }
}
