import { beforeEach, expect, test } from "vitest";

import type { CurrentExperimentDraft } from "../api/client";
import { buildNavigationSearch } from "../components/AppShell";
import {
  CURRENT_BROWSER_SESSION_KEY,
  clearCurrentExperimentDraft,
  currentExperimentSubmissionKey,
  readCurrentExperimentDraft,
  readCurrentExperimentTaskId,
  readCurrentExperimentTasks,
  reconcileCurrentBrowserSessionEpoch,
  removeCurrentExperimentTask,
  storeCurrentExperimentDraft,
  storeCurrentExperimentTask,
} from "../experiment/session";

const draft: CurrentExperimentDraft = {
  profile: "research_backtest",
  activation_channel: "research_us_stock_sp500_historical",
  asset_selection: { mode: "all_pool", security_sids: [] },
  signals: [{
    selection_key: "momentum",
    definition_id: "core.total_return.w20",
    transforms: [{ transform: "cs_rank", direction: 1 }],
    broadcast_context: false,
  }],
  models: [{
    selection_key: "ridge",
    family_key: "ridge_cross_sectional_regression",
    ordered_signal_selection_keys: ["momentum"],
    target_key: "forward_rank_h5",
    training_preset_key: "expanding_daily_ridge_alpha1_standardized_v2",
    dimension_keys: [],
  }],
  strategies: [{
    selection_key: "top10",
    model_selection_key: "ridge",
    strategy_variant_key: "cross_section_rank_top_k_large_cap",
    strategy_preset_key: "k10",
    schedules: ["weekly", "monthly"],
    research_mode: "exploratory",
    defense_variant_key: "none",
  }],
};

beforeEach(() => {
  window.sessionStorage.clear();
});

test("experiment draft stays in the current browser session with server identities", () => {
  const stored = storeCurrentExperimentDraft(draft, {
    windowChoiceId: "a".repeat(64),
    compiledExperimentId: "44444444-4444-4444-8444-444444444444",
  });

  expect(stored.draft).toEqual(draft);
  expect(readCurrentExperimentDraft()).toEqual(stored);

  clearCurrentExperimentDraft();
  expect(readCurrentExperimentDraft()).toBeNull();
});

test("invalid or obsolete session draft is discarded fail-closed", () => {
  window.sessionStorage.setItem(CURRENT_BROWSER_SESSION_KEY, JSON.stringify({
    schemaVersion: 0,
    updatedAt: new Date().toISOString(),
  }));

  expect(readCurrentExperimentDraft()).toBeNull();
  expect(window.sessionStorage.getItem(CURRENT_BROWSER_SESSION_KEY)).toBeNull();
});

test("a compiled experiment reuses one submission idempotency key in the session", () => {
  const compiledId = "44444444-4444-4444-8444-444444444444";

  const first = currentExperimentSubmissionKey(compiledId);

  expect(currentExperimentSubmissionKey(compiledId)).toBe(first);
  expect(() => currentExperimentSubmissionKey("not-a-uuid"))
    .toThrow("Invalid compiled experiment identity");
});

test("experiment navigation restores the same backend task after visiting another page", () => {
  const taskId = "55555555-5555-4555-8555-555555555555";
  expect(storeCurrentExperimentTask(taskId, { status: "running", revision: 3 })).toBe(true);

  const otherPage = buildNavigationSearch("?lang=zh-CN", "zh-CN", "weekly", "/factors");
  expect(new URLSearchParams(otherPage).has("experiment_task")).toBe(false);
  expect(readCurrentExperimentTaskId()).toBe(taskId);

  const experimentPage = buildNavigationSearch(otherPage, "zh-CN", "weekly", "/experiments");
  expect(new URLSearchParams(experimentPage).get("experiment_task")).toBe(taskId);
});

test("a new submission preserves prior tasks and removing one preserves the rest", () => {
  const first = "55555555-5555-4555-8555-555555555555";
  const second = "66666666-6666-4666-8666-666666666666";
  const firstCompilation = "77777777-7777-4777-8777-777777777777";
  const secondCompilation = "88888888-8888-4888-8888-888888888888";
  storeCurrentExperimentDraft(draft);
  const firstSubmission = currentExperimentSubmissionKey(firstCompilation);
  const secondSubmission = currentExperimentSubmissionKey(secondCompilation);
  storeCurrentExperimentTask(first, { status: "running", revision: 2 });
  storeCurrentExperimentTask(second, { status: "queued", revision: 0 });

  expect(readCurrentExperimentTasks().map((item) => item.taskId)).toEqual([second, first]);
  expect(readCurrentExperimentTaskId()).toBe(second);

  expect(removeCurrentExperimentTask(second)).toBe(first);
  expect(readCurrentExperimentTasks().map((item) => item.taskId)).toEqual([first]);
  expect(readCurrentExperimentDraft()?.draft).toEqual(draft);
  expect(currentExperimentSubmissionKey(firstCompilation)).toBe(firstSubmission);
  expect(currentExperimentSubmissionKey(secondCompilation)).toBe(secondSubmission);
});

test("workspace epoch invalidates an incompatible browser session", () => {
  const taskId = "55555555-5555-4555-8555-555555555555";
  expect(reconcileCurrentBrowserSessionEpoch("epoch-a")).toBe("initialized");
  storeCurrentExperimentTask(taskId, { status: "running", revision: 1 });
  storeCurrentExperimentDraft(draft);

  expect(reconcileCurrentBrowserSessionEpoch("epoch-a")).toBe("matched");
  expect(readCurrentExperimentTaskId()).toBe(taskId);
  expect(reconcileCurrentBrowserSessionEpoch("epoch-b")).toBe("invalidated");
  expect(readCurrentExperimentTaskId()).toBeNull();
  expect(readCurrentExperimentDraft()).toBeNull();
});
