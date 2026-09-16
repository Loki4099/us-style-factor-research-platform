import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import App, { queryClient } from "../App";
import "../i18n";
import { blankFramework, writeFramework, readFramework, FRAMEWORK_SESSION_KEY, LEGACY_BROWSER_KEY } from "../research/frameworkState";
import { reconcileCurrentBrowserSessionEpoch, storeResearchWorkspaceState } from "../experiment/session";
import { DEFAULT_RESEARCH_WORKSPACE_STATE } from "../research/workspaceState";

const ID = "55555555-5555-4555-8555-555555555555";
const COMPILED = "44444444-4444-4444-8444-444444444444";
const EPOCH = "wp4-ui-test";
const channels = ["research_us_stock_sp500_historical", "research_cn_etf_style9_plus_star1"];
function seed() {
  const state = blankFramework();
  state.investment.activation_channel = channels[0];
  state.branches.cross_sectional.frequencies = ["daily", "weekly", "monthly"];
  for (const key of ["cross_sectional", "timing"] as const) {
    const branch = state.branches[key];
    branch.signals.sources = [{source_key: key, source_kind: "ohlcv", activation_channel: channels[key === "timing" ? 1 : 0], dataset_role: "valuation_market", selection: {mode: "all_pool", subject_keys: []}}];
    branch.signals.factors = [{signal_key: key, source_key: key, definition_id: "core.total_return.w20", transforms: []}];
    branch.signals.model.family_key = "single_signal_identity";
  }
  writeFramework(state);
  return state;
}
function installApi(expired = false) {
  const calls: {url: string; method: string; body: Record<string, unknown> | null}[] = [];
  vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input), body = init?.body ? JSON.parse(String(init.body)) : null;
    calls.push({url, method: init?.method ?? "GET", body});
    if (url === "/api/v2/runtime-status") return Response.json({workspace_compatibility_epoch: EPOCH, maintenance_read_only: false});
    if (url.endsWith("/configuration-check")) return Response.json({status: "valid"});
    if (url.includes("/source-readiness/")) return Response.json({status: "ready"});
    if (url.includes("asset-pools?")) return Response.json({items: channels.map(c => ({activation_channel: c, display_name: c, instrument_families: ["stock"]}))});
    if (url.includes("/information")) return Response.json({name: "Apple Inc.", summary_zh: "只用于资产资料展示", summary_en: "Asset information", research_notes_zh: "资料不改变投资资格", available_from: "2006-01-03", available_to: null});
    if (url.includes("/assets?")) return Response.json({items: [{security_key: "us:xnas:AAPL", security_sid: ID, name: "Apple", symbol: "AAPL", instrument_family: "stock"}]});
    if (url.includes("research-methods")) return Response.json({methods: {models: [{family_key: "single_signal_identity", name: "Single signal identity", execution_mode: "deterministic", minimum_inputs: 1, maximum_inputs: 1, target_keys: [], training_preset_keys: []}, {family_key: "hierarchical_weighted_mean", name: "Hierarchical mean", execution_mode: "deterministic", minimum_inputs: 2, maximum_inputs: 64, target_keys: [], training_preset_keys: []}]}});
    if (url.endsWith("/framework/window")) return Response.json({start: "2025-01-02", end: "2026-08-27", history_start: "2012-05-28"});
    if (url.endsWith("/framework/compilations")) return Response.json({compiled_id: COMPILED, fingerprint: "a".repeat(64), start: "2025-01-02", end: "2026-08-27", history_start: "2012-05-28", branch_count: 6, selection: body.selection}, {status: 201});
    if (url.endsWith("/framework/tasks") && !init?.method) return Response.json([]);
    if (url.endsWith("/framework/tasks")) return Response.json({task_id: ID, compiled_id: COMPILED, status: "queued", stage: "queued", completed_units: 0, total_units: 6, updated_at: "2026-09-14T00:00:00Z"}, {status: 202});
    if (url.endsWith(`/framework/tasks/${ID}`) && !expired) return Response.json({task_id: ID, compiled_id: COMPILED, status: "completed", stage: "completed", completed_units: 6, total_units: 6, updated_at: "2026-09-14T00:00:01Z"});
    if (url.endsWith(`/framework/tasks/${ID}/result`)) return Response.json({task_id: ID, input_fingerprint: "b".repeat(64), paths: []});
    return Response.json({code: "not_found", message: "not found"}, {status: 404});
  }));
  return calls;
}
beforeEach(() => { queryClient.clear(); sessionStorage.clear(); window.history.replaceState({}, "", "/experiment-launch?lang=zh-CN"); seed(); });
afterEach(() => {vi.unstubAllGlobals();});

test("earliest window resolves automatically but launch remains explicit", async () => {
  const calls = installApi(); render(<App />);
  await screen.findByText(/当前选择展开为 6/);
  await waitFor(() => expect(screen.getByLabelText("开始日期")).toHaveValue("2025-01-02"));
  expect(calls.some(c => c.url.endsWith("/compilations"))).toBe(false);
  fireEvent.click(screen.getByRole("button", {name: "配置实验"}));
  const run = await screen.findByRole("button", {name: "开始实验"});
  expect(screen.getByText(/2012-05-28/)).toBeInTheDocument();
  expect(calls.some(c => c.url.endsWith("/framework/tasks"))).toBe(false);
  fireEvent.click(run);
  await screen.findByRole("heading", {name: "完整频率比较"});
  expect(calls.filter(c => c.url.endsWith("/framework/tasks") && c.method === "POST")).toHaveLength(1);
  expect(readFramework().taskIds).toEqual([ID]);
});

test("investment changes never overwrite either branch's explicit source selection", async () => {
  installApi(); window.history.replaceState({}, "", "/research-context"); render(<App />);
  const pools = await screen.findByRole("combobox", {name: "数据池"});
  await screen.findByRole("option", {name: channels[1]});
  fireEvent.change(pools, {target: {value: channels[1]}});
  await waitFor(() => expect(readFramework().investment.activation_channel).toBe(channels[1]));
  expect(readFramework().branches.cross_sectional.signals.sources[0].activation_channel).toBe(channels[0]);
});

test("framework enable and edit controls preserve manual parameters across routes", async () => {
  installApi(); window.history.replaceState({}, "", "/strategy-configuration"); render(<App />);
  fireEvent.change(await screen.findByRole("spinbutton", {name: "目标选股数量 K"}), {target: {value: "7"}});
  fireEvent.click(screen.getByRole("checkbox", {name: "启用 择时策略"}));
  fireEvent.click(screen.getByRole("button", {name: "编辑配置"}));
  fireEvent.change(screen.getByRole("spinbutton", {name: "触发后目标总仓位（%）"}), {target: {value: "30"}});
  fireEvent.click(screen.getByRole("checkbox", {name: "启用 横截面策略"}));
  fireEvent.click(screen.getByRole("link", {name: /6 · 实验/}));
  await screen.findByRole("heading", {name: "实验检查与启动"});
  expect(readFramework().branches.cross_sectional.topK).toBe(7);
  expect(readFramework().branches.timing.exposure).toBe(30);
  expect(readFramework().branches.cross_sectional.enabled).toBe(false);
});

test("editing dates invalidates a prepared launch and preserves the typed date", async () => {
  installApi(); render(<App />);
  await waitFor(() => expect(screen.getByRole("button", {name: "配置实验"})).toBeEnabled());
  fireEvent.click(screen.getByRole("button", {name: "配置实验"}));
  await screen.findByRole("button", {name: "开始实验"});
  fireEvent.input(screen.getByLabelText("开始日期"), {target: {value: "2026-01-05"}});
  await waitFor(() => expect(screen.queryByRole("button", {name: "开始实验"})).not.toBeInTheDocument());
  expect(readFramework().start).toBe("2026-01-05");
});

test("old draft is retained until explicit acknowledgement without inferring sources", async () => {
  installApi(); sessionStorage.removeItem(FRAMEWORK_SESSION_KEY);
  reconcileCurrentBrowserSessionEpoch(EPOCH); storeResearchWorkspaceState(DEFAULT_RESEARCH_WORKSPACE_STATE);
  const previous = sessionStorage.getItem(LEGACY_BROWSER_KEY);
  render(<App />);
  await screen.findByRole("heading", {name: "旧会话需要重新配置"});
  expect(sessionStorage.getItem(FRAMEWORK_SESSION_KEY)).toBeNull();
  fireEvent.click(screen.getByRole("button", {name: "开始新框架配置"}));
  await waitFor(() => expect(sessionStorage.getItem(FRAMEWORK_SESSION_KEY)).not.toBeNull());
  expect(sessionStorage.getItem(LEGACY_BROWSER_KEY)).toBe(previous);
  expect(readFramework().branches.cross_sectional.signals.sources).toEqual([]);
});

test("asset information remains readable without changing investment membership", async () => {
  installApi(); window.history.replaceState({}, "", "/research-context"); render(<App />);
  await screen.findByRole("link", {name: "查看 AAPL 资料"});
  const before = readFramework().investment;
  fireEvent.click(screen.getByRole("link", {name: "查看 AAPL 资料"}));
  await screen.findByText("资料不改变投资资格");
  expect(readFramework().investment).toEqual(before);
});

test("expired task becomes a terminal recovery state and stops polling", async () => {
  const state = readFramework(); state.taskIds = [ID]; writeFramework(state);
  window.history.replaceState({}, "", `/experiments?framework_task=${ID}`);
  const calls = installApi(true); render(<App />);
  await screen.findByRole("heading", {name: "实验会话已失效"});
  await new Promise(resolve => setTimeout(resolve, 1700));
  expect(calls.filter(c => c.url.endsWith(`/framework/tasks/${ID}`))).toHaveLength(1);
  expect(readFramework().branches.cross_sectional.signals.sources.length).toBe(1);
});

 test("unreadable saved framework is preserved until explicit recovery", async () => {
  installApi();
  sessionStorage.setItem(FRAMEWORK_SESSION_KEY, "{broken draft");
  render(<App />);
  expect(await screen.findByRole("button", {name: "下载旧会话"})).toBeInTheDocument();
  expect(sessionStorage.getItem(FRAMEWORK_SESSION_KEY)).toBe("{broken draft");
  fireEvent.click(screen.getByRole("button", {name: "开始新框架配置"}));
  expect(JSON.parse(sessionStorage.getItem(FRAMEWORK_SESSION_KEY)!).branches.cross_sectional.signals.sources).toEqual([]);
});

test("invalid custom dates show the allowed range and all-history restores automatic dates", async () => {
  installApi(); render(<App />);
  await waitFor(() => expect(screen.getByLabelText("开始日期")).toHaveValue("2025-01-02"));
  expect(screen.getByLabelText("开始日期")).toHaveValue("2025-01-02");
  fireEvent.input(screen.getByLabelText("开始日期"), {target: {value: "2007-01-02"}});
  expect(await screen.findByText(/所选日期超出当前配置的可用范围/)).toBeInTheDocument();
  expect(screen.getByRole("button", {name: "配置实验"})).toBeDisabled();
  fireEvent.click(screen.getByRole("button", {name: "使用全部可用历史"}));
  expect(screen.getByLabelText("开始日期")).toHaveValue("2025-01-02");
  expect(readFramework().start).toBe("");
});

test("asset card selection and search survive a profile round trip", async () => {
  installApi(); window.history.replaceState({}, "", "/research-context");
  const scroll = vi.spyOn(window, "scrollTo").mockImplementation(() => {});
  render(<App />);
  await screen.findByRole("link", {name: "查看 AAPL 资料"});
  fireEvent.change(screen.getByRole("combobox", {name: "资产选择"}), {target: {value: "subset"}});
  fireEvent.click(screen.getByRole("checkbox", {name: "选择 AAPL"}));
  fireEvent.change(screen.getByRole("textbox", {name: "搜索资产"}), {target: {value: "AAPL"}});
  fireEvent.click(screen.getByRole("link", {name: "查看 AAPL 资料"}));
  await screen.findByText("资料不改变投资资格");
  fireEvent.click(screen.getByRole("link", {name: "← 返回资产列表"}));
  expect(await screen.findByRole("checkbox", {name: "选择 AAPL"})).toBeChecked();
  expect(screen.getByRole("textbox", {name: "搜索资产"})).toHaveValue("AAPL");
  expect(readFramework().investment.selection.subject_keys).toEqual(["us:xnas:AAPL"]);
  scroll.mockRestore();
});


test("stale end date cannot block discovering the automatic window", async () => {
  const state = readFramework(); state.end = "2099-01-01"; writeFramework(state);
  installApi();
  const original = globalThis.fetch;
  vi.stubGlobal("fetch", vi.fn(async (input, init) => {
    const body = init?.body ? JSON.parse(String(init.body)) : {};
    if (String(input).endsWith("/framework/compilations") && body.end === "2099-01-01") {
      return Response.json({code: "framework_configuration_invalid", message: "invalid", details: {reason: "framework_window_outside_ready_coverage:2025-01-02:2026-08-27"}}, {status: 422});
    }
    return original(input, init);
  }));
  render(<App />);
  await waitFor(() => expect(screen.getByLabelText("开始日期")).toHaveValue("2025-01-02"));
  expect(screen.getByLabelText("结束日期")).toHaveValue("2099-01-01");
  expect(screen.getByText(/所选日期超出当前配置的可用范围/)).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", {name: "使用全部可用历史"}));
  await waitFor(() => expect(screen.getByLabelText("结束日期")).toHaveValue("2026-08-27"));
});


test("missing source dependency is reported before leaving investments", async () => {
  installApi(); const original = globalThis.fetch;
  vi.stubGlobal("fetch", vi.fn(async (input, init) => String(input).includes("/source-readiness/")
    ? Response.json({code: "framework_data_unavailable", message: "unavailable", details: {reason: "dataset_manifest_missing"}}, {status: 503})
    : original(input, init)));
  window.history.replaceState({}, "", "/research-context"); render(<App />);
  await screen.findByText(/系统数据依赖不可用/);
  fireEvent.click(screen.getByRole("link", {name: "下一步 →"}));
  expect(screen.getByRole("heading", {name: "投资资产池"})).toBeInTheDocument();
});

test("invalid timing percentiles block strategy step immediately", async () => {
  installApi(); const s=readFramework(); s.branches.timing.enabled=true;
  s.branches.timing.rule.entry_percentile="0.2"; s.branches.timing.rule.exit_percentile="0.8"; writeFramework(s);
  window.history.replaceState({}, "", "/strategy-configuration"); render(<App />);
  await screen.findByText(/风险分位必须满足/);
  fireEvent.click(screen.getByRole("link", {name: "下一步 →"}));
  expect(screen.getByRole("heading", {name: "策略参数与频率"})).toBeInTheDocument();
});


test("pending compilation survives visiting experiment results and returning", async () => {
  installApi(); const original = globalThis.fetch;
  let finish!: (response: Response) => void;
  let requestBody: Record<string, unknown> = {};
  vi.stubGlobal("fetch", vi.fn(async (input, init) => {
    if (String(input).endsWith("/framework/compilations")) {
      requestBody = JSON.parse(String(init?.body));
      return new Promise<Response>(resolve => {finish = resolve;});
    }
    return original(input, init);
  }));
  render(<App />);
  await waitFor(() => expect(screen.getByRole("button", {name: "配置实验"})).toBeEnabled());
  fireEvent.click(screen.getByRole("button", {name: "配置实验"}));
  await screen.findByText("配置校验进行中（尚未启动回测）");
  fireEvent.click(screen.getByRole("link", {name: /2 · 策略框架/}));
  fireEvent.click(screen.getByRole("link", {name: /^实验$/}));
  await screen.findByText("配置校验进行中（尚未启动回测）");
  finish(Response.json({compiled_id: COMPILED, fingerprint: "a".repeat(64), start: "2025-01-02", end: "2026-08-27", history_start: "2012-05-28", branch_count: 6, selection: requestBody.selection}));
  await screen.findByText("配置校验完成（尚未启动回测）");
  await screen.findByRole("button", {name: "开始实验"});
  expect(readFramework().investment.activation_channel).toBe(channels[0]);
});

test("completed compilation survives remount without compiling again", async () => {
  const calls=installApi(); const mounted=render(<App />);
  await waitFor(() => expect(screen.getByRole("button", {name: "配置实验"})).toBeEnabled());
  fireEvent.click(screen.getByRole("button", {name: "配置实验"}));
  await screen.findByRole("button", {name: "开始实验"});
  mounted.unmount(); queryClient.clear(); render(<App />);
  await screen.findByRole("button", {name: "开始实验"});
  expect(calls.filter(c => c.url.endsWith("/compilations"))).toHaveLength(1);
});

test("late compilation result never replaces edits made in another layer", async () => {
  installApi(); const original=globalThis.fetch;
  let finish!: (response: Response) => void;
  vi.stubGlobal("fetch", vi.fn(async (input, init) => String(input).endsWith("/framework/compilations")
    ? new Promise<Response>(resolve => {finish=resolve;}) : original(input, init)));
  render(<App />);
  await waitFor(() => expect(screen.getByRole("button", {name: "配置实验"})).toBeEnabled());
  fireEvent.click(screen.getByRole("button", {name: "配置实验"}));
  await screen.findByText("配置校验进行中（尚未启动回测）");
  fireEvent.click(screen.getByRole("link", {name: /2 · 策略框架/}));
  fireEvent.change(await screen.findByRole("spinbutton", {name: "目标选股数量 K"}), {target: {value: "7"}});
  finish(Response.json({compiled_id: COMPILED, fingerprint: "a".repeat(64), start: "2025-01-02", end: "2026-08-27", history_start: "2012-05-28", branch_count: 6, selection: {}}));
  await screen.findByText("配置校验完成（尚未启动回测）");
  fireEvent.click(screen.getByRole("link", {name: /6 · 实验/}));
  expect(await screen.findByText("当前草稿已修改，上次校验结果不适用于当前配置。")).toBeInTheDocument();
  expect(screen.queryByRole("button", {name: "开始实验"})).not.toBeInTheDocument();
  expect(readFramework().branches.cross_sectional.topK).toBe(7);
});


test("late task submission preserves the latest draft and task link", async () => {
  installApi(); const original=globalThis.fetch;
  let finish!: (response: Response) => void;
  vi.stubGlobal("fetch", vi.fn(async (input, init) => String(input).endsWith("/framework/tasks")
    ? new Promise<Response>(resolve => {finish=resolve;}) : original(input, init)));
  render(<App />);
  await waitFor(() => expect(screen.getByRole("button", {name: "配置实验"})).toBeEnabled());
  fireEvent.click(screen.getByRole("button", {name: "配置实验"}));
  fireEvent.click(await screen.findByRole("button", {name: "开始实验"}));
  await screen.findByText("正在提交回测");
  fireEvent.click(screen.getByRole("link", {name: /2 · 策略框架/}));
  fireEvent.change(await screen.findByRole("spinbutton", {name: "目标选股数量 K"}), {target: {value: "9"}});
  finish(Response.json({task_id: ID, compiled_id: COMPILED, status: "queued", stage: "queued", completed_units: 0, total_units: 6, updated_at: "2026-09-14T00:00:00Z"}, {status: 202}));
  await waitFor(() => expect(readFramework().taskIds).toContain(ID));
  expect(readFramework().branches.cross_sectional.topK).toBe(9);
});


test("sidebar and former launch URL open the same configuration workspace", async () => {
  installApi(); render(<App />);
  await screen.findByRole("heading", {name: "上游配置总览"});
  expect(window.location.pathname).toBe("/experiments");
  expect(screen.getByRole("link", {name: /6 · 实验/})).toHaveAttribute("href", "/experiments?configure=1");
  fireEvent.click(screen.getByRole("link", {name: /5 · 聚合模型/}));
  fireEvent.click(screen.getByRole("link", {name: /^实验$/}));
  expect(await screen.findByRole("heading", {name: "上游配置总览"})).toBeInTheDocument();
  expect(screen.getByText(/Top-K: 3/)).toBeInTheDocument();
  expect(screen.getByText(/core.total_return.w20/, {selector: "li"})).toBeInTheDocument();
});

test("submitted experiment switches configuration to progress then results and survives navigation", async () => {
  const calls=installApi(); const original=globalThis.fetch;
  let completed=false;
  vi.stubGlobal("fetch", vi.fn(async (input, init) => {
    if (String(input).endsWith(`/framework/tasks/${ID}`) && !completed) return Response.json({task_id: ID, status: "running", stage: "simulate_backtest", completed_units: 2, total_units: 6});
    return original(input, init);
  }));
  render(<App />);
  await waitFor(() => expect(screen.getByRole("button", {name: "配置实验"})).toBeEnabled());
  fireEvent.click(screen.getByRole("button", {name: "配置实验"}));
  fireEvent.click(await screen.findByRole("button", {name: "开始实验"}));
  await screen.findByRole("heading", {name: "实验进度"});
  expect(screen.queryByRole("button", {name: "配置实验"})).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", {name: "聚合层"}));
  fireEvent.click(screen.getByRole("link", {name: /^实验$/}));
  await screen.findByRole("heading", {name: "实验进度"});
  completed=true;
  await screen.findByRole("heading", {name: "实验结果"}, {timeout: 3500});
  expect(calls.filter(c => c.url.endsWith("/framework/tasks") && c.method === "POST")).toHaveLength(1);
  fireEvent.click(screen.getByRole("link", {name: "返回配置 / 新实验"}));
  await screen.findByRole("heading", {name: "上游配置总览"});
  expect(screen.queryByRole("button", {name: "开始实验"})).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("link", {name: "聚合层"}));
  fireEvent.click(screen.getByRole("link", {name: /^实验$/}));
  await screen.findByRole("heading", {name: "上游配置总览"});
});


test("hierarchical aggregation is selectable and persists separately for each branch", async () => {
  const state = seed();
  for (const key of ["cross_sectional", "timing"] as const) {
    state.branches[key].signals.factors.push({
      signal_key: key + "_risk", source_key: key,
      definition_id: "core.realized_volatility.w60", transforms: [],
    });
  }
  state.branches.timing.enabled = true;
  state.branches.timing.signals.model.family_key = "flat_equal_weight_mean";
  writeFramework(state);
  const calls = installApi();
  window.history.replaceState({}, "", "/aggregation?lang=zh-CN");
  render(<App />);
  const choice = await screen.findByRole("option", {name: "Hierarchical mean"});
  expect(choice).toBeEnabled();
  fireEvent.change(screen.getByLabelText("模型"), {target: {value: "hierarchical_weighted_mean"}});
  await screen.findByRole("note");
  await waitFor(() => expect(readFramework().branches.cross_sectional.signals.model.family_key).toBe("hierarchical_weighted_mean"));
  expect(readFramework().branches.timing.signals.model.family_key).toBe("flat_equal_weight_mean");
  await waitFor(() => expect(calls.some(c => c.url.endsWith("/configuration-check") &&
    JSON.stringify(c.body).includes("hierarchical_weighted_mean"))).toBe(true));
});

test("model options reject insufficient factor counts before launch", async () => {
  installApi();
  window.history.replaceState({}, "", "/aggregation?lang=zh-CN");
  render(<App />);
  expect(await screen.findByRole("option", {name: "Hierarchical mean"})).toBeDisabled();
  expect(screen.getByText(/当前选择 1 个因子/)).toBeInTheDocument();
});


test.each(["下一步 →", "6 · 实验"])(
  "configuration navigation %s opens the new draft even when an earlier task exists",
  async (linkName) => {
    const state = seed();
    state.taskIds = [ID];
    writeFramework(state);
    installApi(true);
    window.history.replaceState({}, "", "/aggregation?lang=zh-CN");
    render(<App />);
    await screen.findByRole("option", {name: "Single signal identity"});
    const link = screen.getByRole("link", {name: linkName});
    await waitFor(() => expect(link).not.toHaveAttribute("aria-disabled", "true"));
    fireEvent.click(link);
    await screen.findByRole("heading", {name: "实验检查与启动"});
    expect(window.location.search).toContain("configure=1");
    expect(screen.queryByRole("heading", {name: "实验会话已失效"})).not.toBeInTheDocument();
  },
);


test("buffer errors stay beside the field and prevent advancing after K changes", async () => {
  installApi(); render(<App />);
  fireEvent.click(await screen.findByRole("link", {name: /2 · 策略框架/}));
  fireEvent.click(await screen.findByRole("checkbox", {name: "启用持仓缓冲"}));
  const limit = screen.getByRole("spinbutton", {name: "原入选资产保留排名上限 B"});
  expect(limit).toHaveAttribute("aria-invalid", "true");
  expect(screen.getByRole("link", {name: "下一步 →"})).toHaveAttribute("aria-disabled", "true");
  fireEvent.change(limit, {target: {value: "30"}});
  expect(limit).toHaveAttribute("aria-invalid", "false");
  fireEvent.change(screen.getByRole("spinbutton", {name: "目标选股数量 K"}), {target: {value: "40"}});
  expect(limit).toHaveAttribute("aria-invalid", "true");
  fireEvent.click(screen.getByRole("link", {name: "下一步 →"}));
  expect(screen.getByRole("spinbutton", {name: "目标选股数量 K"})).toBeInTheDocument();
  fireEvent.click(screen.getByRole("checkbox", {name: "启用持仓缓冲"}));
  expect(screen.queryByRole("spinbutton", {name: "原入选资产保留排名上限 B"})).not.toBeInTheDocument();
  expect(readFramework().branches.cross_sectional.bufferRank).toBe(30);
});
