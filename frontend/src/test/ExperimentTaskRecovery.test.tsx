import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

import App, { queryClient } from "../App";
import "../i18n";
import { reconcileCurrentBrowserSessionEpoch, storeCurrentExperimentTask } from "../experiment/session";

const TASK_ID = "55555555-5555-4555-8555-555555555555";
const EPOCH = "wp6.2-test-epoch";

interface MockProgress {
  revision: number;
  stage: "resolve_inputs" | "materialize_signals";
  completedStages: number;
  completedUnits: number;
  totalUnits: number;
}

function installApi(progress: MockProgress) {
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === "/api/v2/runtime-status") {
      return Response.json({
        maintenance_read_only: false,
        workspace_compatibility_epoch: EPOCH,
      });
    }
    if (url === `/api/v2/current/experiment-tasks/${TASK_ID}`) {
      const currentEtag = `"revision-${progress.revision}"`;
      const headers = new Headers(init?.headers);
      if (headers.get("If-None-Match") === currentEtag) {
        return new Response(null, { status: 304, headers: { ETag: currentEtag } });
      }
      return Response.json({
        context: { system_version: "0.24.0", read_only: false },
        quality: { state: "partial", codes: [] },
        contract_version: "0.24.0",
        task_id: TASK_ID,
        plan_fingerprint: "a".repeat(64),
        status: "running",
        submitted_at: "2026-09-06T00:00:00Z",
        updated_at: "2026-09-06T00:00:01Z",
        revision: progress.revision,
        current_stage: progress.stage,
        current_stage_completed_units: progress.completedUnits,
        current_stage_total_units: progress.totalUnits,
        current_stage_elapsed_seconds: 1.5,
        completed_stage_count: progress.completedStages,
        total_stage_count: 10,
        result_available: false,
        successful_branch_count: 0,
        failed_branch_count: 0,
        product_promotion_allowed: false,
        attempt_count: 1,
        maximum_attempts: 2,
        cancellation_requested: false,
        retry_available: false,
        failure: null,
        error_summary: null,
      }, { headers: { ETag: currentEtag } });
    }
    return Response.json({ code: "not_found", message: "not found", request_id: "1" }, {
      status: 404,
      headers: { "X-Request-ID": "1" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

beforeEach(() => {
  queryClient.clear();
  window.sessionStorage.clear();
  window.localStorage.setItem("style-rotation-language", "en");
  window.history.replaceState({}, "", "/experiments?lang=en");
  reconcileCurrentBrowserSessionEpoch(EPOCH);
  storeCurrentExperimentTask(TASK_ID, { status: "running", revision: 1 });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

test("mounted navigation round trip restores the same advancing task", async () => {
  const progress: MockProgress = {
    revision: 1,
    stage: "resolve_inputs",
    completedStages: 0,
    completedUnits: 1,
    totalUnits: 4,
  };
  const fetchMock = installApi(progress);
  render(<App />);

  expect(await screen.findByText(/解析输入/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", { name: "API" }));
  expect(await screen.findByRole("heading", { name: "Current API" })).toBeInTheDocument();

  Object.assign(progress, {
    revision: 4,
    stage: "materialize_signals",
    completedStages: 3,
    completedUnits: 2,
    totalUnits: 5,
  });
  fireEvent.click(screen.getByRole("link", { name: "实验" }));

  expect(await screen.findByText(/生成信号/, {}, { timeout: 2_500 }))
    .toBeInTheDocument();
  expect(screen.getByText(/revision 4/)).toBeInTheDocument();
  expect(window.location.search).toContain(`experiment_task=${TASK_ID}`);
  expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith(TASK_ID))).toBe(true);
});

test("browser remount restores the session task without submitting another run", async () => {
  const progress: MockProgress = {
    revision: 2,
    stage: "resolve_inputs",
    completedStages: 1,
    completedUnits: 1,
    totalUnits: 1,
  };
  const fetchMock = installApi(progress);
  const first = render(<App />);
  expect(await screen.findByText(/revision 2/)).toBeInTheDocument();
  first.unmount();

  queryClient.clear();
  window.history.replaceState({}, "", "/experiments?lang=en");
  render(<App />);
  expect(await screen.findByText(/revision 2/)).toBeInTheDocument();

  await waitFor(() => expect(
    fetchMock.mock.calls.filter(([url]) => String(url).endsWith(TASK_ID)).length,
  ).toBeGreaterThanOrEqual(2));
  expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
});
