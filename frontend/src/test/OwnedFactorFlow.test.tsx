import { useState } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor, cleanup } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import registry from "../../../v0.26/contracts/registries/factors.v0.26.0.json";
import { api } from "../api/client";
import { OwnedFactorCatalog, type OwnedCatalog } from "../research/OwnedFactorCatalog";
import { applyMigrated, blankOwned, ownedSelection, OWNED_WORKSPACE_KEY, readOwned } from "../research/ownedFrameworkState";
import { MemoryRouter } from "react-router-dom";
import { OwnedResearchWorkspacePage } from "../pages/OwnedResearchWorkspacePage";
import "../i18n";
import { blankFramework, FRAMEWORK_SESSION_KEY, writeFramework } from "../research/frameworkState";
import { resetFrameworkDraft } from "../research/frameworkPreparation";

const catalog = registry.catalog as OwnedCatalog;
test("migration preserves model order and resetting owned draft preserves the original", async () => {
  const state = blankOwned();
  const chain = state.branches.cross_sectional.signals;
  chain.factors = [
    {signal_key: "first", factor_id: "core.total_return.w5", transforms: []},
    {signal_key: "second", factor_id: "core.total_return.w20", transforms: []},
  ];
  chain.model.ordered_signal_keys = ["second", "first"];
  chain.model_dimension_keys = ["group_b", "group_a"];
  chain.dimension_policy = "v025_snapshot";
  const migrated = applyMigrated(ownedSelection(state));
  expect(ownedSelection(migrated).branches[0].signals.model.ordered_signal_keys).toEqual(["second", "first"]);
  expect(migrated.branches.cross_sectional.signals.model_dimension_keys).toEqual(["group_b", "group_a"]);
  writeFramework(blankFramework());
  const original = sessionStorage.getItem(FRAMEWORK_SESSION_KEY);
  sessionStorage.setItem(OWNED_WORKSPACE_KEY, JSON.stringify(migrated));
  await resetFrameworkDraft(true);
  expect(readOwned()).toEqual(blankOwned());
  expect(sessionStorage.getItem(FRAMEWORK_SESSION_KEY)).toBe(original);
});
afterEach(() => {cleanup(); vi.restoreAllMocks(); sessionStorage.clear();});
function harness(children: React.ReactNode) {
  return render(<QueryClientProvider client={new QueryClient({defaultOptions: {queries: {retry: false}}})}><MemoryRouter>{children}</MemoryRouter></QueryClientProvider>);
}
test("bilingual filters and paging retain selections from other scopes", async () => {
  const page = vi.spyOn(api, "ownedFactorPage").mockImplementation(async filters => {
    const query = (filters.search ?? "").toLowerCase().replaceAll("/", "");
    const entries = catalog.entries.filter(e => e.visibility === "selectable"
      && (!filters.scope || e.scope === filters.scope)
      && (!filters.collection || e.collection === filters.collection)
      && (!filters.category || e.category === filters.category)
      && (!query || [e.name.zh, e.name.en, ...e.aliases].some(s => s.toLowerCase().replaceAll("/", "").includes(query))));
    const offset = Number(filters.offset);
    return {items: entries.slice(offset, offset + 40), offset, limit: 40, total_count: entries.length};
  });
  function Picker() {
    const [selected, setSelected] = useState<string[]>([]);
    return <OwnedFactorCatalog catalog={catalog} zh selected={selected} onToggle={e => setSelected(s => s.includes(e.factor_id) ? s.filter(k => k !== e.factor_id) : [...s, e.factor_id])}/>;
  }
  harness(<Picker/>);
  const first = (await screen.findAllByRole("checkbox"))[0];
  fireEvent.click(first);
  fireEvent.click(screen.getByRole("button", {name: "加载更多"}));
  await waitFor(() => expect(page.mock.calls.some(([f]) => f.offset === "40")).toBe(true));
  fireEvent.change(screen.getByRole("searchbox"), {target: {value: "RSP/SPY"}});
  const marketName = catalog.entries.find(e => e.factor_id === "context.RSP_SPY_REL_LOGRET_63")!.name.zh;
  const market = await screen.findByRole("checkbox", {name: marketName});
  fireEvent.click(market);
  expect(screen.getByText(/已选: 2\/256/)).toBeInTheDocument();
  fireEvent.change(screen.getByRole("combobox", {name: "范围"}), {target: {value: "asset_technical"}});
  expect(await screen.findByText("当前筛选没有结果，请调整范围或关键词。")).toBeInTheDocument();
  expect(screen.getByText(/已选: 2\/256/)).toBeInTheDocument();
});

test("owned configuration uses no sources and corrupt drafts stay recoverable", () => {
  const state = blankOwned();
  state.branches.cross_sectional.signals.factors = [{signal_key: "asset", factor_id: "core.total_return.w5", transforms: []}];
  const selection = ownedSelection(state);
  expect(selection.schema_version).toBe("v0.26.framework_experiment.v1");
  expect(selection.branches[0].signals).not.toHaveProperty("sources");
  expect(selection.branches[0].signals.model.ordered_signal_keys).toEqual(["asset"]);
  selection.branches[0].signals.dimension_policy = "v025_snapshot";
  selection.branches[0].signals.model_dimension_keys = ["original_group"];
  expect(applyMigrated(selection).branches.cross_sectional.signals.model_dimension_keys).toEqual(["original_group"]);
  sessionStorage.setItem(OWNED_WORKSPACE_KEY, "broken draft");
  expect(readOwned()).toBeNull();
  expect(sessionStorage.getItem(OWNED_WORKSPACE_KEY)).toBe("broken draft");
});

test("market factors cannot acquire cross-sectional transforms in the editor", async () => {
  const state = blankOwned();
  state.editing = "timing";
  state.branches.timing.enabled = true;
  state.branches.timing.signals.factors = [{signal_key: "market", factor_id: "context.RSP_SPY_REL_LOGRET_63", transforms: []}];
  sessionStorage.setItem(OWNED_WORKSPACE_KEY, JSON.stringify(state));
  vi.spyOn(api, "assetPools").mockResolvedValue({items: [], context: {api_version: "v2", system_version: "0.26.0", read_only: false}, quality: {state: "ok"}});
  vi.spyOn(api, "ownedFactorPage").mockResolvedValue({items: [], offset: 0, limit: 40, total_count: 0});
  harness(<OwnedResearchWorkspacePage view="factors" catalog={catalog}/>);
  const transforms = screen.getByRole("combobox", {name: "context.RSP_SPY_REL_LOGRET_63 transform"});
  expect(transforms.querySelectorAll("option")).toHaveLength(1);
  expect(screen.queryByText("显式信号来源")).not.toBeInTheDocument();
  await waitFor(() => expect(screen.getByText(/当前筛选没有结果/)).toBeInTheDocument());
});
