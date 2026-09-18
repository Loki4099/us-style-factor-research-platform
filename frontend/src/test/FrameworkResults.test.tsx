import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { FrameworkExperimentsPage } from "../pages/FrameworkExperimentsPage";
import { blankFramework, frameworkSelection } from "../research/frameworkState";
import i18n from "../i18n";

const task = "55555555-5555-4555-8555-555555555555";
const path = "66666666-6666-4666-8666-666666666666";
const endpoint = `/api/v2/current/framework/tasks/${task}/result/${path}`;
afterEach(() => vi.unstubAllGlobals());

test("comparison and deep-linked detail use server metrics and only download full evidence on demand", async () => {
  await i18n.changeLanguage("zh-CN");
  sessionStorage.clear();
  const state = blankFramework();
  const configuration = {selection: frameworkSelection(state), maximum_signal_age_days: 10};
  const fetcher = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    if (url.endsWith(`/tasks/${task}`)) return Response.json({task_id:task,status:"completed",stage:"completed",completed_units:2,total_units:2});
    if (url.endsWith(`/tasks/${task}/result`)) return Response.json({paths:[{result_id:path,cross_frequency:"monthly",timing_frequency:"daily",cost_profile:"standard_10bps_per_side",cagr:.1234,sharpe_ratio:1.234,maximum_drawdown:-.2,total_return:999,sessions:3000,metric_reasons:{}}]});
    if (url === endpoint + "/detail") return Response.json({task_id:task,result_id:path,evaluation_id:"evaluation-1",methodology_key:"shared_method",configuration,provenance:{benchmark_security:"SPY",benchmark_policy:"spy_total_return"},execution_summary:{mean_one_way_turnover:.01,mean_achieved_risk_weight:.8,frozen_sessions:2,shortfall_sessions:3},targets:[],timing_trace:[],recent_trades:[],performance:{quality_status:"passed",total_path_points:3000,returned_path_points:2,execution_stats:{session_count:3000,decision_count:100,trade_count:200,unique_traded_security_count:20,input_panel_reused:false,gross_path_reused:false},series:[{session_date:"2010-01-04",gross_nav:1,net_nav:1,benchmark_nav:1,drawdown:0},{session_date:"2025-01-02",gross_nav:5,net_nav:4,benchmark_nav:3,drawdown:-.2}],windows:[{window_key:"full_history",availability_status:"eligible",requested_start:"2010-01-04",requested_end:"2025-01-02",resolved_start:"2010-01-04",resolved_end:"2025-01-02",observation_count:3000,metrics:[{scope:"strategy",metric_key:"cagr",value:.1234},{scope:"strategy",metric_key:"sharpe_ratio",value:1.234}]},{window_key:"trailing_10_years",availability_status:"excluded",requested_start:"2015-01-02",requested_end:"2025-01-02",metrics:[],exclusion_reason:"insufficient_history",observation_count:0}]}});
    if (url === endpoint) return Response.json({task_id:task,result_id:path,daily_path:[{net_nav:4}],trades:[],holdings:[],metrics:[]});
    return Response.json({}, {status:404});
  });
  vi.stubGlobal("fetch", fetcher);
  const client = new QueryClient({defaultOptions:{queries:{retry:false}}});
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/experiments?framework_task=${task}&framework_result=${path}`]}><FrameworkExperimentsPage/></MemoryRouter></QueryClientProvider>);
  expect(await screen.findByRole("columnheader", {name:"年化收益 CAGR"})).toBeInTheDocument();
  expect(screen.queryByRole("columnheader", {name:"累计收益"})).not.toBeInTheDocument();
  expect(await screen.findByRole("img", {name:"净值、毛值和基准净值曲线"})).toBeInTheDocument();
  expect(screen.getByRole("img", {name:"净值回撤曲线"})).toBeInTheDocument();
  expect(screen.getAllByText("12.34%").length).toBeGreaterThan(1);
  expect(screen.getByText("历史长度不足以覆盖本窗口")).toBeInTheDocument();
  expect(fetcher.mock.calls.some(([u])=>String(u)===endpoint)).toBe(false);
  const create = vi.fn(() => "blob:test");
  vi.stubGlobal("URL", Object.assign(URL, {createObjectURL:create,revokeObjectURL:vi.fn()}));
  const click = vi.spyOn(HTMLAnchorElement.prototype,"click").mockImplementation(() => {});
  fireEvent.click(screen.getByRole("button", {name:"下载完整回测证据"}));
  await waitFor(() => expect(create).toHaveBeenCalledTimes(1));
  expect(fetcher.mock.calls.filter(([u])=>String(u)===endpoint)).toHaveLength(1);
  click.mockRestore();
});


test("switching promotable paths removes previous evidence and resets promotion form", async () => {
  await i18n.changeLanguage("zh-CN");
  sessionStorage.clear();
  vi.stubGlobal("fetch", vi.fn(async () => Response.json({}, {status:404})));
  const client = new QueryClient({defaultOptions:{queries:{retry:false, staleTime:Infinity}}});
  client.setQueryData(["framework-task",task], {task_id:task,status:"completed",stage:"completed",completed_units:2,total_units:2,product_promotion_allowed:true});
  const paths = [path, "77777777-7777-4777-8777-777777777777"];
  client.setQueryData(["framework-result",task], {paths:paths.map((result_id,i)=>({result_id,cross_frequency:i ? "monthly" : "daily",timing_frequency:null,cost_profile:"standard_10bps_per_side",cagr:.1,sharpe_ratio:1,maximum_drawdown:-.1,sessions:10}))});
  for (const result_id of paths) client.setQueryData(["framework-detail",task,result_id], {
    task_id:task,result_id,configuration:{selection:frameworkSelection(blankFramework()),maximum_signal_age_days:10},provenance:{},execution_summary:{},targets:[],timing_trace:[],recent_trades:[],
    performance:{quality_status:"passed",total_path_points:1,returned_path_points:1,series:[{session_date:"2020-01-02",gross_nav:1,net_nav:1,benchmark_nav:1,drawdown:0}],windows:[],execution_stats:{session_count:0,decision_count:0,trade_count:0,unique_traded_security_count:0}},
  });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/experiments?framework_task=${task}&framework_result=${path}`]}><FrameworkExperimentsPage/></MemoryRouter></QueryClientProvider>);
  expect(await screen.findByRole("heading",{name:"晋级为产品"})).toBeInTheDocument();
  fireEvent.change(screen.getByRole("textbox",{name:"产品名称"}), {target:{value:"First result only"}});
  fireEvent.click(screen.getAllByRole("button",{name:"查看完整表现"})[1]);
  await waitFor(()=>expect(screen.getByText("横截面 月 · 择时 — · 10 bps")).toBeInTheDocument());
  expect(screen.queryByText("横截面 日 · 择时 — · 10 bps")).not.toBeInTheDocument();
  expect(screen.getAllByRole("button",{name:"下载完整回测证据"})).toHaveLength(1);
  expect(screen.getAllByRole("heading",{name:"晋级为产品"})).toHaveLength(1);
  expect(screen.getByRole("textbox",{name:"产品名称"})).toHaveValue("");
});
