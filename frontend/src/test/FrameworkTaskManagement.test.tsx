import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, test, vi } from "vitest";
import { api } from "../api/client";
import type { FrameworkTask } from "../api/client";
import { FrameworkExperimentsPage } from "../pages/FrameworkExperimentsPage";
import { blankFramework, frameworkSelection, writeFramework, readFramework } from "../research/frameworkState";
import { PREPARATION_KEY, FRAMEWORK_EPOCH_KEY, reconcileFrameworkEpoch } from "../research/frameworkPreparation";
import i18n from "../i18n";

const id = "55555555-5555-4555-8555-555555555555";
afterEach(() => {vi.unstubAllGlobals(); sessionStorage.clear();});

test("conditional task polling reuses the same snapshot on304", async () => {
  const previous = {task_id:id,revision:7,status:"running"} as FrameworkTask;
  const fetcher=vi.fn(async()=>new Response(null,{status:304})); vi.stubGlobal("fetch",fetcher);
  expect(await api.frameworkTask(id,previous)).toBe(previous);
  expect(fetcher.mock.calls[0]).toEqual([`/api/v2/current/framework/tasks/${id}`,{headers:{Accept:"application/json","If-None-Match":`"framework-${id}-7"`}}]);
});

test("epoch change invalidates preflight but preserves upstream draft and historical task reference",()=>{
  const state=blankFramework();state.branches.cross_sectional.topK=17;state.taskIds=[id];writeFramework(state);
  sessionStorage.setItem(FRAMEWORK_EPOCH_KEY,"old");
  sessionStorage.setItem(PREPARATION_KEY,JSON.stringify({status:"ready",compiled:{compiled_id:id},request:{selection:frameworkSelection(state)}}));
  reconcileFrameworkEpoch("new");
  expect(readFramework().branches.cross_sectional.topK).toBe(17);
  expect(readFramework().taskIds).toEqual([id]);
  const preparation=JSON.parse(sessionStorage.getItem(PREPARATION_KEY)!);
  expect(preparation.compiled).toBeUndefined();expect(preparation.status).toBe("interrupted");
});

test("incomplete task displays original server snapshot and successful results, never current draft",async()=>{
  await i18n.changeLanguage("zh-CN");sessionStorage.clear();
  const old=blankFramework();old.branches.cross_sectional.topK=3;
  const current=blankFramework();current.branches.cross_sectional.topK=20;writeFramework(current);
  const task={task_id:id,status:"incomplete",stage:"evaluate_results",revision:12,attempt_count:1,maximum_attempts:2,successful_branch_count:1,failed_branch_count:1,completed_units:2,total_units:2,result_available:true,product_promotion_allowed:false,retry_available:false,submitted_at:"2026-09-16T00:00:00Z"};
  vi.stubGlobal("fetch",vi.fn(async(input: RequestInfo | URL)=>{
    const url=String(input);
    if(url.endsWith("/tasks"))return Response.json([task]);
    if(url.endsWith(`/tasks/${id}`))return Response.json(task);
    if(url.endsWith(`/tasks/${id}/detail`))return Response.json({task,configuration:{selection:frameworkSelection(old)},compiled:{start:"2020-01-02",end:"2026-01-02"},attempts:[],stages:[],branch_failures:[{cross_frequency:"weekly",timing_frequency:null,cost_profile:"stress_20bps_per_side",stage:"simulate_backtest",summary:"fixture path failed"}]});
    if(url.endsWith("/result"))return Response.json({paths:[]});
    return Response.json({}, {status:404});
  }));
  render(<QueryClientProvider client={new QueryClient({defaultOptions:{queries:{retry:false}}})}><MemoryRouter initialEntries={[`/experiments?framework_task=${id}`]}><FrameworkExperimentsPage/></MemoryRouter></QueryClientProvider>);
  await screen.findByText(/部分路径失败/);
  expect(await screen.findByRole("heading",{name:"完整频率比较"})).toBeInTheDocument();
  fireEvent.click(await screen.findByText("查看本次实验配置"));
  await waitFor(()=>expect(screen.getByText(/Top-K: 3/)).toBeInTheDocument());
  expect(screen.queryByRole("button",{name:"按原配置重试"})).not.toBeInTheDocument();
  expect(screen.getByText(/fixture path failed/)).toBeInTheDocument();
});

test("expired task hides cached results and actions after a server restart",async()=>{
  await i18n.changeLanguage("zh-CN");sessionStorage.clear();
  const client=new QueryClient({defaultOptions:{queries:{retry:false}}});
  client.setQueryData(["framework-task",id],{task_id:id,status:"completed",revision:8});
  client.setQueryData(["framework-result",id],{paths:[]});
  vi.stubGlobal("fetch",vi.fn(async(input: RequestInfo | URL)=>String(input).endsWith("/tasks") ? Response.json([]) : Response.json({detail:"expired"},{status:404})));
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={[`/experiments?framework_task=${id}`]}><FrameworkExperimentsPage/></MemoryRouter></QueryClientProvider>);
  await screen.findByRole("heading",{name:"实验会话已失效"});
  expect(screen.queryByRole("heading",{name:"完整频率比较"})).not.toBeInTheDocument();
  expect(screen.queryByRole("button",{name:"释放任务及临时证据"})).not.toBeInTheDocument();
});
