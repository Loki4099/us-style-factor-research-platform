import { useMemo, useSyncExternalStore } from "react";
import { api, type FrameworkDraft, type FrameworkCompiled } from "../api/client";
import { readFramework, writeFramework } from "./frameworkState";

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
  const record: Preparation = {request, signature: JSON.stringify(request), key: crypto.randomUUID(), status: "checking", startedAt: new Date().toISOString()};
  inFlight = true; save(record);
  try {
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
    const fresh = readFramework();
    writeFramework({...fresh, taskIds: [...new Set([...fresh.taskIds, task.task_id])]});
    sessionStorage.setItem(EXPERIMENT_VIEW_KEY, task.task_id);
    inFlight = false; save({...record, status: "submitted", taskId: task.task_id});
    return task.task_id;
  } catch (e) {
    inFlight = false; save({...record, status: "failed", error: explain(e)});
    return null;
  }
}

export function forgetPreparedTask(taskId: string) {
  if (sessionStorage.getItem(EXPERIMENT_VIEW_KEY) === taskId) sessionStorage.removeItem(EXPERIMENT_VIEW_KEY);
  if (read()?.taskId !== taskId || inFlight) return;
  sessionStorage.removeItem(PREPARATION_KEY);
  listeners.forEach(fn => fn());
}
