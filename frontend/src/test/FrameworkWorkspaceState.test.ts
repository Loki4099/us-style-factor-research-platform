import { expect, test } from "vitest";
import { blankFramework, branchCount, frameworkSelection, updateBranch, frameworkBlockers } from "../research/frameworkState";

test("investment selection never infers a signal source", () => {
  const state = blankFramework();
  state.investment.activation_channel = "investments";
  expect(state.branches.cross_sectional.signals.sources).toEqual([]);
  expect(frameworkBlockers(state).some(e => e.includes("signal sources"))).toBe(true);
});
test("editing and enabling are independent and disabled configuration is retained", () => {
  const state = blankFramework();
  const edited = updateBranch(state, "timing", {topK: 7, exposure: 30, frequencies: ["daily"]});
  const enabled = updateBranch(edited, "timing", {enabled: true});
  const disabled = updateBranch(enabled, "timing", {enabled: false});
  expect(disabled.branches.timing.exposure).toBe(30);
  expect(disabled.branches.timing.frequencies).toEqual(["daily"]);
  expect(disabled.editing).toBe("cross_sectional");
  expect(disabled.branches.cross_sectional).toBe(state.branches.cross_sectional);
});
test("two three-frequency frameworks expand to eighteen independent cost paths", () => {
  const state = blankFramework();
  state.branches.cross_sectional.frequencies = ["daily", "weekly", "monthly"];
  state.branches.timing.frequencies = ["daily", "weekly", "monthly"];
  expect(branchCount(state)).toBe(6);
  state.branches.timing.enabled = true;
  expect(branchCount(state)).toBe(18);
  state.branches.cross_sectional.enabled = false;
  expect(branchCount(state)).toBe(6);
  expect(frameworkSelection(state).branches.map(b => b.framework)).toEqual(["timing"]);
});
test("model input keys are built from each branch's own factors", () => {
  const state = blankFramework();
  state.branches.timing.enabled = true;
  state.branches.cross_sectional.signals.factors = [{signal_key: "a", source_key: "one", definition_id: "factorA", transforms: []}];
  state.branches.timing.signals.factors = [{signal_key: "b", source_key: "two", definition_id: "factorB", transforms: []}];
  const selection = frameworkSelection(state);
  expect(selection.branches[0].signals.model.ordered_signal_keys).toEqual(["a"]);
  expect(selection.branches[1].signals.model.ordered_signal_keys).toEqual(["b"]);
  state.editing = "timing";
  expect(frameworkSelection(state)).toEqual(selection);
});
test("zero exposure is allowed and invalid manual numbers block submission", () => {
  const state = blankFramework();
  state.branches.timing.enabled = true;
  state.branches.timing.exposure = 0;
  expect(frameworkBlockers(state).some(e => e.includes("Exposure range"))).toBe(false);
  state.branches.timing.exposure = 101;
  state.branches.cross_sectional.topK = 1.5;
  expect(frameworkBlockers(state).some(e => e.includes("Exposure range"))).toBe(true);
  expect(frameworkBlockers(state).some(e => e.includes("positive integer"))).toBe(true);
});


test("manual buffer validates immediately and disabled buffer is omitted from execution", () => {
  let state = blankFramework();
  state = updateBranch(state, "cross_sectional", {topK: 20, bufferEnabled: true});
  expect(frameworkBlockers(state).some(e => e.includes("缓冲"))).toBe(true);
  state = updateBranch(state, "cross_sectional", {bufferRank: 30});
  expect(frameworkBlockers(state).some(e => e.includes("缓冲"))).toBe(false);
  expect(frameworkSelection(state).branches[0]).toMatchObject({holding_buffer_rank: 30});
  state = updateBranch(state, "cross_sectional", {topK: 40});
  expect(frameworkBlockers(state).some(e => e.includes("缓冲"))).toBe(true);
  state = updateBranch(state, "cross_sectional", {bufferEnabled: false});
  expect(frameworkBlockers(state).some(e => e.includes("缓冲"))).toBe(false);
  expect(frameworkSelection(state).branches[0]).not.toHaveProperty("holding_buffer_rank");
  expect(state.branches.cross_sectional.bufferRank).toBe(30);
});
