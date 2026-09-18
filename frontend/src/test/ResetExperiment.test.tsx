import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, afterEach, expect, test, vi } from "vitest";
import { ResetExperiment } from "../research/ResetExperiment";
import { blankFramework, readFramework, writeFramework } from "../research/frameworkState";
import { PREPARATION_KEY, EXPERIMENT_VIEW_KEY } from "../research/frameworkPreparation";
import { api } from "../api/client";

function Location() { return <output>{useLocation().pathname}</output>; }
beforeEach(() => {
  sessionStorage.clear();
  const draft = blankFramework();
  draft.investment.activation_channel = "my-pool";
  draft.branches.timing.enabled = true;
  draft.taskIds = ["existing-task"];
  draft.start = "2020-01-01";
  writeFramework(draft);
});
afterEach(() => vi.restoreAllMocks());
const show = () => render(<MemoryRouter initialEntries={["/experiments"]}><ResetExperiment zh/><Location/></MemoryRouter>);

test("cancel retains draft; confirmed reset retains tasks and returns to investment selection", async () => {
  sessionStorage.setItem(PREPARATION_KEY, JSON.stringify({status: "submitted", taskId: "existing-task"}));
  show();
  fireEvent.click(screen.getByRole("button", {name: "重置实验配置"}));
  fireEvent.click(screen.getByRole("button", {name: "取消"}));
  expect(readFramework().investment.activation_channel).toBe("my-pool");
  fireEvent.click(screen.getByRole("button", {name: "重置实验配置"}));
  fireEvent.click(screen.getByRole("button", {name: "确认重置"}));
  await waitFor(() => expect(screen.getByText("/research-context")).toBeInTheDocument());
  expect(readFramework()).toEqual({...blankFramework(), taskIds: ["existing-task"]});
  expect(sessionStorage.getItem(PREPARATION_KEY)).toBeNull();
  expect(sessionStorage.getItem(EXPERIMENT_VIEW_KEY)).toBe("configure");
});

test("release failure preserves draft and preparation for retry", async () => {
  const prepared = JSON.stringify({status: "ready", compiled: {compiled_id: "plan"}});
  sessionStorage.setItem(PREPARATION_KEY, prepared);
  vi.spyOn(api, "releaseFrameworkCompilation").mockRejectedValue(new Error("offline"));
  show();
  fireEvent.click(screen.getByRole("button", {name: "重置实验配置"}));
  fireEvent.click(screen.getByRole("button", {name: "确认重置"}));
  expect(await screen.findByRole("alert")).toHaveTextContent("offline");
  expect(readFramework().investment.activation_channel).toBe("my-pool");
  expect(sessionStorage.getItem(PREPARATION_KEY)).toBe(prepared);
});
