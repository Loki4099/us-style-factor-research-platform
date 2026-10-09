import { ErrorState, LoadingState } from "../components/QueryState";
import { OwnedResearchWorkspacePage } from "./OwnedResearchWorkspacePage";
import { useFactorCapabilities } from "../research/OwnedFactorCatalog";
import { ResetExperiment } from "../research/ResetExperiment";
import { usePreparation, prepareFramework, submitPrepared } from "../research/frameworkPreparation";
import { ExperimentConfigurationSummary } from "../research/ExperimentConfigurationSummary";
import { AssetDirectory as Subjects } from "../research/AssetDirectory";
import { FactorCatalog } from "../research/FactorCatalog";
import { useQueries, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { NavLink, useLocation, useNavigate } from "react-router-dom";
import { api, ApiClientError, type CurrentAssetPoolCatalog } from "../api/client";
import type { components } from "../api/schema.generated";
import { RESEARCH_WORKSPACE_ROUTES, type ResearchWorkspaceView } from "../research/routes";
import { branchCount, frameworkBlockers, frameworkSelection, readFramework, updateBranch, writeFramework, hasPreviousResearch, recoveryContent, type BranchDraft, type Chain, type FrameworkKey } from "../research/frameworkState";
import "../research/framework.css";

type Source = components["schemas"]["SignalSourceSelection"];
const label = (key: FrameworkKey, zh: boolean) => key === "timing" ? (zh ? "择时策略" : "Timing") : (zh ? "横截面策略" : "Cross-sectional");
function failure(error: unknown) {
  if (error instanceof ApiClientError) {
    if (error.code === "framework_data_unavailable") return "系统数据依赖不可用，请修复数据环境后重试；不是策略参数错误。";
    const details = error.details as Record<string, unknown> | undefined;
    if (details?.earliest_start) return `回测区间不合法：请选择 ${details.earliest_start} 至 ${details.latest_end} 范围内的日期。`;
    const reason = String(details?.reason ?? "");
    const labels: Record<string,string> = {framework_history_insufficient: "历史数据不足以完成当前因子和模型的预热，请调整信号来源或模型。", framework_window_needs_two_sessions: "回测区间至少需要两个交易日。", framework_factor_unknown: "有因子不在当前因子库中，请前往因子页重新选择。", framework_source_has_no_available_subjects: "信号来源中没有可用资产，请前往信号来源页检查。"};
    if (reason.startsWith("framework_signal_coverage_incomplete_at_end")) return `回测末段仍有信号覆盖缺口（${reason.split(":")[1]}），请提前结束日期或调整信号来源。`;
    if (labels[reason]) return labels[reason];
    const extra: Record<string,string> = {model_sources_require_explicit_subject_alignment: "模型的多个信号来源资产不一致，请在信号来源页调整，不能隐式拼接不同资产。", mapping_target_outside_investment_selection: "输出映射包含投资池以外的资产，请在聚合模型页修正映射。", selected_subject_unavailable_in_source: "所选信号资产在该来源中不可用，请在信号来源页重新选择。", supervised_portfolio_target_requires_declared_label_adapter: "当前择时框架尚不支持这个监督模型，请在聚合模型页选择可用的聚合方式。", source_factor_requires_explicit_security_panel: "所选因子不支持当前量价来源，请在因子页调整。", asset_subset_is_smaller_than_strategy_population: "投资资产数量少于 Top-K，请降低 K 或增加投资资产。"};
    if (extra[reason]) return extra[reason];
    if (details?.issues) return `请检查输入：${JSON.stringify(details.issues)}`;
    return `配置校验未通过：${reason || error.message}（${error.code}）`;
  }
  return String(error);
}
function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], {type: "application/json"}));
  const a = document.createElement("a"); a.href = url; a.download = name; a.click(); URL.revokeObjectURL(url);
}

export function ResearchWorkspacePage({view}: {view: ResearchWorkspaceView}) {
  const capabilities = useFactorCapabilities();
  if (capabilities.isPending) return <LoadingState/>;
  if (capabilities.error && !(capabilities.error instanceof ApiClientError && capabilities.error.status === 404)) return <ErrorState error={capabilities.error} retry={() => void capabilities.refetch()}/>;
  if (capabilities.data?.enabled && capabilities.data.catalog) return <OwnedResearchWorkspacePage view={view} catalog={capabilities.data.catalog}/>;
  return <LegacyResearchWorkspacePage view={view}/>;
}

function LegacyResearchWorkspacePage({view}: {view: ResearchWorkspaceView}) {
  const zh = useTranslation().i18n.resolvedLanguage === "zh-CN";
  const navigate = useNavigate();
  const location = useLocation();
  useEffect(() => { if (location.state?.restoreScroll != null) requestAnimationFrame(() => window.scrollTo(0, location.state.restoreScroll)); }, [location.state]);
  const [state, setState] = useState(readFramework);
  const [legacy, setLegacy] = useState(hasPreviousResearch);
  const preparation = usePreparation();
  const busy = view === "launch" && !!preparation && ["checking", "submitting"].includes(preparation.status);
  const error = view === "launch" ? preparation?.error ?? "" : "";
  const mounted = useRef(true);
  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const pools = useQuery({queryKey: ["current", "asset-pools", "research_backtest"], queryFn: () => api.assetPools("research_backtest"), retry: false});
  useEffect(() => { if (!legacy) writeFramework({...state, taskIds: readFramework().taskIds}); }, [state, legacy]);
  const branch = state.branches[state.editing];
  const patch = (value: Partial<BranchDraft>) => setState(s => updateBranch(s, s.editing, value));
  const request = {selection: frameworkSelection(state), start: state.start || null, end: state.end || null, maximum_signal_age_days: state.maximumAge};
  const signature = JSON.stringify(request);

  const blockers = frameworkBlockers(state);
  const channels = [...new Set([state.investment.activation_channel, ...Object.values(state.branches).filter(b => b.enabled).flatMap(b => b.signals.sources.map(s => s.activation_channel))])].filter(Boolean);
  const dependencies = useQueries({queries: channels.map(channel => ({queryKey: ["framework-source-readiness", channel], queryFn: () => api.sourceReadiness(channel), enabled: !legacy, retry: false, staleTime: 30000}))});
  const dependencyBlocked = dependencies.some(q => q.isError || q.isPending);
  const stepErrors = blockers.filter(b => view === "context" ? b.includes("投资资产") : view === "strategy" ? /频率|K 必须|缓冲|仓位|风险分位|历史参考/.test(b) : view === "sources" ? b.includes("信号来源") : view === "factors" ? b.includes("因子") : view === "model" ? /模型|映射/.test(b) : false);

  const contractCheck = useQuery({queryKey: ["framework-contract-check", JSON.stringify(request.selection)], queryFn: () => api.checkFramework({...request, start: null, end: null}), enabled: view === "model" && !legacy && !blockers.length && !dependencyBlocked, retry: false});
  const contractBlocked = view === "model" && !blockers.length && (contractCheck.isPending || contractCheck.isError);
  const automatic = useQuery({refetchInterval: 60_000, queryKey: ["framework-automatic-window", JSON.stringify({...request, start: null, end: null})], queryFn: () => api.frameworkWindow({...request, start: null, end: null}), enabled: view === "launch" && !legacy && !blockers.length && !dependencyBlocked, retry: false});
  const validPrepared = preparation?.signature === signature && preparation.compiled && !["checking", "submitted"].includes(preparation.status) ? {...preparation, compiled: preparation.compiled} : null;
  const dateError = automatic.data && ((state.start && (state.start < automatic.data.start || state.start > automatic.data.end)) || (state.end && (state.end < automatic.data.start || state.end > automatic.data.end))) ? `${zh ? "所选日期超出当前配置的可用范围：" : "Available window: "}${automatic.data.start} → ${automatic.data.end}` : state.start && state.end && state.start >= state.end ? (zh ? "开始日期必须早于结束日期。" : "Start must precede end.") : "";

  const prepare = () => prepareFramework(request, failure);
  const launch = async () => {
    if (!validPrepared) return;
    const taskId = await submitPrepared(failure);
    if (taskId && mounted.current) navigate(`/experiments?framework_task=${taskId}`);
  };
  return <div className="page framework-workspace">
    <p className="eyebrow">MIGRATORYBIRD / SESSION RESEARCH</p>
    <h1>{view === "launch" ? (zh ? "策略实验" : "Strategy experiments") : (zh ? "独立策略研究" : "Strategy research")}</h1>
    <p>{zh ? "先确定投资资产，再为每个启用的策略配置独立信号来源、因子与模型。" : "Choose investments, then configure independent sources, factors and models for each framework."}</p>
    {!legacy && <ResetExperiment zh={zh} onReset={setState}/>}
    {preparation && <section className="framework-notice" role="status">
      <strong>{({checking: "配置校验进行中（尚未启动回测）", ready: "配置校验完成（尚未启动回测）", submitting: "正在提交回测", submitted: "回测已提交", failed: "校验或提交失败", interrupted: "页面刷新中断了状态跟踪"})[preparation.status]}</strong>
      <p>{preparation.startedAt} · {preparation.request.selection.branches.map(b => b.framework === "timing" ? "择时" : "横截面").join(" + ")}</p>
      {preparation.status === "checking" && <p>可以浏览其他层，返回后会继续显示校验状态；请勿重复提交。</p>}
      {preparation.status === "interrupted" && <p>无法确认先前请求的最终状态，请重新校验；若在提交回测时刷新，请使用原提交键重试以避免重复任务。</p>}
      {preparation.signature !== signature && <p>当前草稿已修改，上次校验结果不适用于当前配置。</p>}
      {view !== "launch" && !preparation.taskId && <NavLink to="/experiments">返回实验配置与校验状态</NavLink>}
      {preparation.taskId && <NavLink to={`/experiments?framework_task=${preparation.taskId}`}>查看实验进度与结果</NavLink>}
    </section>}
    {view === "launch" && readFramework().taskIds.length > 0 && <details><summary>{zh ? "本会话已有实验" : "Session experiments"}</summary><ul>{readFramework().taskIds.map(id => <li key={id}><NavLink to={`/experiments?framework_task=${id}`}>{id}</NavLink></li>)}</ul></details>}
    {legacy && <section role="alert" className="framework-notice"><h2>{zh ? "旧会话需要重新配置" : "Previous session needs reconfiguration"}</h2><p>{zh ? "会话结构已变化或无法解析，不能自动转换。先下载原配置；只有点击下方按钮才开始保存新草稿。" : "This session is incompatible or unreadable. Export it before starting a new draft."}</p><button onClick={() => download("previous-research-session.json", recoveryContent())}>{zh ? "下载旧会话" : "Export previous session"}</button><button onClick={() => setLegacy(false)}>{zh ? "开始新框架配置" : "Start framework configuration"}</button></section>}
    <nav className="framework-steps" aria-label="Research steps">{RESEARCH_WORKSPACE_ROUTES.map(r => <NavLink key={r.path} to={r.view === "launch" ? "/experiments?configure=1" : r.path}>{zh ? r.label.split(" / ")[0] : `${r.label.split(" · ")[0]} · ${r.label.split(" / ")[1]}`}</NavLink>)}</nav>
    {pools.isError && <p role="alert">{failure(pools.error)}</p>}
    {view === "model" && contractCheck.isError && <p role="alert">{failure(contractCheck.error)}</p>}
    {view === "model" && contractCheck.isFetching && <p role="status">正在核对模型与来源、输出映射契约…</p>}
    {dependencies.map((q,i) => q.isError ? <p role="alert" key={channels[i]}>{channels[i]}：{failure(q.error)}<button onClick={() => q.refetch()}>重试数据检查</button></p> : null)}
    {dependencies.some(q => q.isPending) && <p role="status">正在检查所选数据源依赖…</p>}
    {view !== "launch" && stepErrors.length > 0 && <ul role="alert">{stepErrors.map(e => <li key={e}>{e}</li>)}</ul>}
    <fieldset disabled={legacy || busy} className="framework-content">
      {view === "context" && <><h2>{zh ? "投资资产池" : "Investment assets"}</h2><p>{zh ? "用于持仓、收益计算与成交。信号来源在后续步骤独立选择。" : "Used for holdings, valuation and execution."}</p><PoolSelect pools={pools.data} value={state.investment.activation_channel} zh={zh} onChange={channel => setState(s => ({...s, investment: {activation_channel: channel, selection: {mode: "all_pool", subject_keys: []}}}))}/><Subjects key={state.investment.activation_channel} channel={state.investment.activation_channel} value={state.investment.selection} zh={zh} onChange={selection => setState(s => ({...s, investment: {...s.investment, selection}}))}/></>}
      {view !== "context" && view !== "launch" && <div className="framework-cards">{(["cross_sectional", "timing"] as const).map(key => <section key={key} className={`framework-card ${state.branches[key].enabled ? "enabled" : ""} ${state.editing === key ? "editing" : ""}`}><label><input type="checkbox" checked={state.branches[key].enabled} onChange={e => setState(s => updateBranch(s, key, {enabled: e.target.checked}))}/>{zh ? "启用" : "Enable"} {label(key, zh)}</label><button type="button" aria-pressed={state.editing === key} onClick={() => setState(s => ({...s, editing: key}))}>{state.editing === key ? (zh ? "正在编辑" : "Editing") : (zh ? "编辑配置" : "Edit configuration")}</button><small>{state.branches[key].signals.sources.length} {zh ? "个来源" : "sources"} · {state.branches[key].signals.factors.length} {zh ? "个因子" : "factors"}</small></section>)}</div>}
      {view !== "context" && view !== "launch" && <p className="framework-editing">{zh ? "当前编辑：" : "Editing: "}{label(state.editing, zh)} {!branch.enabled && (zh ? "（已停用，配置保留）" : "(disabled, configuration retained)")}</p>}
      {view === "strategy" && <><h2>{zh ? "策略参数与频率" : "Parameters and frequencies"}</h2><fieldset><legend>{zh ? "分别运行所选频率" : "Run selected frequencies separately"}</legend>{(["daily", "weekly", "monthly"] as const).map((f, i) => <label key={f}><input type="checkbox" checked={branch.frequencies.includes(f)} onChange={e => patch({frequencies: e.target.checked ? [...branch.frequencies, f] : branch.frequencies.filter(x => x !== f)})}/>{zh ? ["日频", "周频", "月频"][i] : f}</label>)}</fieldset>{state.editing === "cross_sectional" ? <section className="framework-buffer">
        <label htmlFor="cross-top-k">{zh ? "目标选股数量 K" : "Target holdings K"}</label>
        <input id="cross-top-k" type="number" min={1} step={1} value={Number.isNaN(branch.topK) ? "" : branch.topK} onChange={e => patch({topK: e.target.valueAsNumber})}/>
        <label className="framework-buffer-toggle"><input type="checkbox" checked={!!branch.bufferEnabled} onChange={e => patch({bufferEnabled: e.target.checked})}/>{zh ? "启用持仓缓冲" : "Enable holding buffer"}</label>
        <p>{zh ? "减少因排名小幅变化产生的换股；择时仍独立控制总仓位。" : "Reduce turnover from small rank changes. Timing controls total exposure independently."}</p>
        {branch.bufferEnabled && <>
          <label htmlFor="cross-buffer-rank">{zh ? "原入选资产保留排名上限 B" : "Retention rank limit B"}</label>
          <input id="cross-buffer-rank" type="number" min={branch.topK} step={1} placeholder={zh ? "输入排名上限，例如 30" : "Enter rank limit, e.g. 30"} value={Number.isFinite(branch.bufferRank) ? branch.bufferRank : ""} aria-describedby="cross-buffer-help" aria-invalid={!Number.isInteger(branch.bufferRank) || (branch.bufferRank ?? 0) < branch.topK} onChange={e => patch({bufferRank: e.target.valueAsNumber})}/>
          <p id="cross-buffer-help" role={!Number.isInteger(branch.bufferRank) || (branch.bufferRank ?? 0) < branch.topK ? "alert" : undefined}>{!Number.isInteger(branch.bufferRank) || (branch.bufferRank ?? 0) < branch.topK ? (zh ? "请输入不小于 K 的整数；修改 K 后请检查此上限。" : "Enter an integer ≥ K; check this limit after changing K.") : (zh ? `原入选资产仍在前 ${branch.bufferRank} 名时优先保留，超过后在横截面调仓时替换；目标名额为 ${branch.topK}。` : `Retain previous selections within rank ${branch.bufferRank}; target ${branch.topK} slots.`)}</p>
        </>}
        <small>{zh ? "边界分数并列时平分剩余名额，实际持仓数可能超过 K。" : "Boundary ties share remaining slots; holdings may exceed K."}</small>
      </section> : <><label>{zh ? "触发后目标总仓位（%）" : "Triggered target exposure (%)"}<input type="number" min={0} max={100} step="any" value={Number.isNaN(branch.exposure) ? "" : branch.exposure} onChange={e => patch({exposure: e.target.valueAsNumber})}/></label><p>{zh ? "解除后恢复 100%；独立择时对投资池等权配置。" : "Returns to 100% when released. Independent timing equally weights investments."}</p><div className="framework-grid"><label>{zh ? "进入风险分位" : "Entry percentile"}<input type="number" min={0} max={1} step="0.01" value={String(branch.rule.entry_percentile)} onChange={e => patch({rule: {...branch.rule, entry_percentile: e.target.value}})}/></label><label>{zh ? "退出风险分位" : "Exit percentile"}<input type="number" min={0} max={1} step="0.01" value={String(branch.rule.exit_percentile)} onChange={e => patch({rule: {...branch.rule, exit_percentile: e.target.value}})}/></label><label>{zh ? "历史参考观察数" : "Reference observations"}<input type="number" min={1} value={branch.rule.minimum_reference_observations} onChange={e => patch({rule: {...branch.rule, minimum_reference_observations: e.target.valueAsNumber}})}/></label><label>{zh ? "风险方向" : "Risk direction"}<select value={branch.rule.risk_map} onChange={e => patch({rule: {...branch.rule, risk_map: Number(e.target.value)}})}><option value={1}>{zh ? "高信号为高风险" : "Higher signal, higher risk"}</option><option value={-1}>{zh ? "低信号为高风险" : "Lower signal, higher risk"}</option></select></label></div></>}</>}
      {view === "sources" && <><h2>{zh ? "显式信号来源" : "Explicit signal sources"}</h2><p>{zh ? "来源仅用于计算信号，可以与投资资产完全不同。每个来源都需配置因子。" : "Sources provide signals and can differ from investments. Configure factors for every source."}</p>{branch.signals.sources.map(source => <section className="framework-source" key={source.source_key}><h3>{source.source_key}</h3><PoolSelect pools={pools.data} value={source.activation_channel} zh={zh} onChange={channel => patch({signals: {...branch.signals, sources: branch.signals.sources.map(s => s.source_key === source.source_key ? {...s, activation_channel: channel, selection: {mode: "all_pool", subject_keys: []}} : s)}})}/><Subjects key={source.activation_channel} channel={source.activation_channel} value={source.selection} zh={zh} onChange={selection => patch({signals: {...branch.signals, sources: branch.signals.sources.map(s => s.source_key === source.source_key ? {...s, selection} : s)}})}/><button onClick={() => patch({signals: {...branch.signals, sources: branch.signals.sources.filter(s => s.source_key !== source.source_key), factors: branch.signals.factors.filter(f => f.source_key !== source.source_key)}})}>{zh ? "移除此来源及关联因子" : "Remove source and its factors"}</button></section>)}<button onClick={() => patch({signals: {...branch.signals, sources: [...branch.signals.sources, {source_key: `source_${crypto.randomUUID().slice(0, 8)}`, source_kind: "ohlcv", activation_channel: "", dataset_role: "valuation_market", selection: {mode: "all_pool", subject_keys: []}}]}})}>{zh ? "添加信号来源" : "Add signal source"}</button></>}
      {view === "factors" && <><h2>{zh ? "来源因子与信号转换" : "Source factors and transforms"}</h2>{!branch.signals.sources.length && <p>{zh ? "请先添加信号来源。" : "Add a signal source first."}</p>}{branch.signals.sources.map(source => <FactorSource key={`${state.editing}:${source.source_key}`} source={source} signals={branch.signals} onChange={signals => patch({signals})} zh={zh}/>)}</>}
      {view === "model" && <ModelEditor branch={branch} framework={state.editing} onChange={patch} zh={zh}/ >}
      {view === "launch" && <><ExperimentConfigurationSummary request={request} zh={zh} /><h2>{zh ? "实验检查与启动" : "Review and launch"}</h2><p>{zh ? `当前选择展开为 ${branchCount(state)} 条回测路径（含 10/20bps 两档成本）。` : `${branchCount(state)} paths, including 10/20bps costs.`}</p><section className="window-summary"><strong>{zh ? "回测区间" : "Backtest window"}</strong><p>{automatic.isFetching ? (zh ? "正在根据资产、因子和模型解析最早合法起点…" : "Resolving earliest eligible start…") : automatic.data ? `${zh ? "按数据覆盖与预热可用：" : "Available: "}${automatic.data.start} → ${automatic.data.end}` : automatic.isError ? (zh ? "日期解析失败，请查看下方原因并重试。" : "Window resolution failed. See the reason below and retry.") : (zh ? "完善上游配置后自动解析。" : "Complete the configuration to resolve the window.")}</p><button onClick={() => {setState(s => ({...s, start: "", end: ""})); }}>{zh ? "使用全部可用历史" : "Use all available history"}</button><small>{zh ? "日期自动填入，无需手动选择。完整信号校验若发现历史缺口，将说明调整后的区间。" : "Defaults to all available history. Edit dates for a custom window."}</small>{automatic.isError && <p role="alert">{failure(automatic.error)}<button onClick={() => automatic.refetch()}>{zh ? "重新解析日期" : "Retry window resolution"}</button></p>}</section><div className="framework-grid"><label>{zh ? "开始日期" : "Start date"}<input type="date" min={automatic.data?.start} max={automatic.data?.end} aria-invalid={!!dateError} value={state.start || validPrepared?.compiled.start || automatic.data?.start || ""} onInput={e => {const value = e.currentTarget.value; setState(s => ({...s, start: value}));}}/></label><label>{zh ? "结束日期" : "End date"}<input type="date" min={automatic.data?.start} max={automatic.data?.end} aria-invalid={!!dateError} value={state.end || validPrepared?.compiled.end || automatic.data?.end || ""} onInput={e => {const value = e.currentTarget.value; setState(s => ({...s, end: value}));}}/></label><label>{zh ? "信号最长延续天数" : "Maximum signal age in days"}<input type="number" min={1} max={60} value={state.maximumAge} onChange={e => setState(s => ({...s, maximumAge: e.target.valueAsNumber}))}/></label></div>{dateError && <p role="alert" className="field-error">{dateError}</p>}{blockers.length > 0 && <ul role="alert">{blockers.map(b => <li key={b}>{b} <NavLink to={b.includes("因子") ? "/factors" : b.includes("来源") ? "/signal-sources" : b.includes("资产池") || b.includes("投资资产") ? "/research-context" : "/strategy-configuration"}>{zh ? "前往修改 →" : "Edit →"}</NavLink></li>)}</ul>}<button disabled={!!blockers.length || !!dateError || automatic.isFetching || dependencyBlocked} onClick={prepare}>{zh ? "配置实验" : "Validate and resolve window"}</button>{validPrepared && <section className="framework-notice"><strong>{validPrepared.compiled.start} → {validPrepared.compiled.end}</strong>{validPrepared.compiled.window_notes?.map(note => <p key={note} className="scope-note">{note}</p>)}<p>{zh ? "历史输入始于" : "History begins"} {validPrepared.compiled.history_start} · {validPrepared.compiled.branch_count} {zh ? "条路径" : "paths"}</p>{request.selection.branches.map(b => <p key={b.framework}>{label(b.framework, zh)} · {b.frequencies.join(" / ")} · {b.signals.sources.map(s => s.activation_channel).join(", ")} · {b.signals.factors.length} {zh ? "因子" : "factors"} · {b.signals.model.family_key}</p>)}<button disabled={dependencyBlocked || !!blockers.length || !!dateError} onClick={launch}>{zh ? "开始实验" : "Run experiment"}</button></section>}</>}
    </fieldset>
    {busy && <p role="status">{zh ? "正在校验完整信号或提交实验；较大的资产池可能需要数分钟，请勿重复提交。" : "Processing…"}</p>}{error && <p role="alert" className="framework-error">{error}</p>}
    <div className="framework-actions"><button onClick={() => download("framework-draft.json", JSON.stringify(state, null, 2))}>{zh ? "导出当前配置" : "Export draft"}</button>{RESEARCH_WORKSPACE_ROUTES.findIndex(r => r.view === view) < RESEARCH_WORKSPACE_ROUTES.length - 1 && <NavLink aria-disabled={dependencyBlocked || contractBlocked || !!stepErrors.length} onClick={e => {if (dependencyBlocked || contractBlocked || stepErrors.length) e.preventDefault();}} to={view === "model" ? "/experiments?configure=1" : RESEARCH_WORKSPACE_ROUTES[RESEARCH_WORKSPACE_ROUTES.findIndex(r => r.view === view) + 1].path}>{zh ? "下一步 →" : "Next →"}</NavLink>}</div>
  </div>;
}

function PoolSelect({pools, value, onChange, zh}: {pools?: CurrentAssetPoolCatalog; value: string; onChange: (s: string) => void; zh: boolean}) {
  return <label>{zh ? "数据池" : "Data pool"}<select value={value} onChange={e => onChange(e.target.value)}><option value="">{zh ? "请选择…" : "Choose…"}</option>{pools?.items.map(p => <option key={p.activation_channel} value={p.activation_channel}>{p.display_name ?? p.universe_key ?? p.activation_channel}</option>)}</select></label>;
}
function FactorSource({source, signals, onChange, zh}: {source: Source; signals: Chain; onChange: (s: Chain) => void; zh: boolean}) {
  const assets = useQuery({queryKey: ["framework-assets", source.activation_channel], queryFn: () => api.assetPoolAssets(source.activation_channel), enabled: !!source.activation_channel, retry: false});
  const family = assets.data?.items[0]?.instrument_family;
  const assetType = family === "stock" || family === "etf" ? family : undefined;
  const selectedIds = signals.factors.filter(f => f.source_key === source.source_key).map(f => f.definition_id);
  const selected = useQuery({queryKey: ["framework-factor-selection", assetType, selectedIds], queryFn: () => api.resolveFactorSelection(assetType!, selectedIds), enabled: !!assetType && !!selectedIds.length, retry: false});
  const chosen = signals.factors.filter(f => f.source_key === source.source_key);
  return <section className="framework-source"><h3>{source.activation_channel || source.source_key}</h3>{chosen.map(f => <div className="framework-factor" key={f.signal_key}><code>{f.definition_id}</code><select aria-label={`${f.definition_id} transform`} value={f.transforms[0]?.transform ?? "raw"} onChange={e => onChange({...signals, factors: signals.factors.map(x => x.signal_key === f.signal_key ? {...x, transforms: e.target.value === "raw" ? [] : e.target.value === "cs_rank" ? [{transform: "cs_rank", direction: 1}] : [{transform: "cs_zscore"}]} : x)})}><option value="raw">{zh ? "原始因子" : "Raw factor"}</option><option value="cs_rank">{zh ? "横截面排名" : "Cross-sectional rank"}</option><option value="cs_zscore">Z-score</option></select><button onClick={() => onChange({...signals, factors: signals.factors.filter(x => x.signal_key !== f.signal_key)})}>{zh ? "移除" : "Remove"}</button></div>)}<FactorCatalog chinese={zh} assetType={assetType} selectedFactorIds={selectedIds} selectedFactors={selected.data?.items ?? []} onToggleFactor={factor => onChange({...signals, factors: selectedIds.includes(factor.definition_id) ? signals.factors.filter(f => f.source_key !== source.source_key || f.definition_id !== factor.definition_id) : [...signals.factors, {signal_key: `signal_${crypto.randomUUID().slice(0, 8)}`, source_key: source.source_key, definition_id: factor.definition_id, transforms: []}]})}/>
</section>;
}
function ModelEditor({branch, framework, onChange, zh}: {branch: BranchDraft; framework: FrameworkKey; onChange: (p: Partial<BranchDraft>) => void; zh: boolean}) {
  const channel = branch.signals.sources[0]?.activation_channel ?? "";
  const methods = useQuery({queryKey: ["framework-methods", channel], queryFn: () => api.researchMethods(channel), enabled: !!channel, retry: false});
  const model = branch.signals.model;
  const selected = methods.data?.methods.models.find(m => m.family_key === model.family_key);
  const update = (patch: Partial<Chain["model"]>) => onChange({signals: {...branch.signals, model: {...model, ...patch}}});
  const output = branch.signals.output;
  return <><h2>{zh ? "聚合模型与信号输出" : "Model and signal output"}</h2>{methods.isError && <p role="alert">{failure(methods.error)}</p>}<label>{zh ? "模型" : "Model"}<select value={model.family_key} onChange={e => update({family_key: e.target.value, target_key: null, training_preset_key: null})}>{methods.data?.methods.models.filter(m => framework !== "timing" || m.execution_mode === "deterministic").map(m => <option key={m.family_key} value={m.family_key} disabled={branch.signals.factors.length < m.minimum_inputs || branch.signals.factors.length > m.maximum_inputs}>{m.name}</option>)}</select></label>{selected?.execution_mode === "supervised" && <><label>{zh ? "投资收益标签" : "Investment return target"}<select value={model.target_key ?? ""} onChange={e => update({target_key: e.target.value || null})}><option value="">{zh ? "请选择" : "Choose"}</option>{selected.target_keys.map(k => <option key={k}>{k}</option>)}</select></label><label>{zh ? "训练参数预设" : "Training preset"}<select value={model.training_preset_key ?? ""} onChange={e => update({training_preset_key: e.target.value || null})}><option value="">{zh ? "请选择" : "Choose"}</option>{selected.training_preset_keys.map(k => <option key={k}>{k}</option>)}</select></label></>}
    {selected && <p>{zh ? `当前选择 ${branch.signals.factors.length} 个因子；此模型接受 ${selected.minimum_inputs}–${selected.maximum_inputs} 个输入。` : `${branch.signals.factors.length} factors selected; this model accepts ${selected.minimum_inputs}–${selected.maximum_inputs} inputs.`}</p>}
    {model.family_key === "hierarchical_weighted_mean" && <p role="note">{zh ? "按因子库的研究维度分组：先在每个维度内等权平均，再对各维度等权平均。因子数量较多的维度不会因此获得更高权重；聚合前仍需选择合适的信号变换。" : "Group by the factor catalog's research dimensions: average within each dimension, then average across dimensions. More factors do not give a dimension more weight. Choose appropriate signal transforms before aggregation."}</p>}
    <label>{zh ? "输出对应关系" : "Output binding"}<select value={output.method} onChange={e => onChange({signals: {...branch.signals, output: framework === "timing" ? {axis: "portfolio_scalar", method: e.target.value as "single_subject" | "equal_weight_subject_mean"} : e.target.value === "same_security_identity" ? {axis: "investment_security", method: "same_security_identity"} : {axis: "investment_security", method: "explicit_security_mapping", mappings: []}}})}>{framework === "timing" ? <><option value="single_subject">{zh ? "单一来源资产信号" : "Single subject"}</option><option value="equal_weight_subject_mean">{zh ? "来源资产信号等权平均" : "Equal-weight subject mean"}</option></> : <><option value="same_security_identity">{zh ? "按相同资产身份评分" : "Same security identity"}</option><option value="explicit_security_mapping">{zh ? "明确映射到投资资产" : "Explicit investment mapping"}</option></>}</select></label>
    {output.method === "explicit_security_mapping" && <section>{output.mappings.map((m, i) => <div className="framework-grid" key={i}><label>{zh ? "来源资产 ID" : "Source subject ID"}<input value={m.source_subject_key} onChange={e => onChange({signals: {...branch.signals, output: {...output, mappings: output.mappings.map((x, j) => j === i ? {...x, source_subject_key: e.target.value} : x)}}})}/></label><label>{zh ? "投资资产 ID" : "Investment ID"}<input value={m.investment_security_key} onChange={e => onChange({signals: {...branch.signals, output: {...output, mappings: output.mappings.map((x, j) => j === i ? {...x, investment_security_key: e.target.value} : x)}}})}/></label><button onClick={() => onChange({signals: {...branch.signals, output: {...output, mappings: output.mappings.filter((_, j) => j !== i)}}})}>{zh ? "移除映射" : "Remove mapping"}</button></div>)}<button onClick={() => onChange({signals: {...branch.signals, output: {...output, mappings: [...output.mappings, {source_subject_key: "", investment_security_key: ""}]}}})}>{zh ? "添加映射" : "Add mapping"}</button></section>}
    <p>{zh ? "择时输出一条组合级信号，仅控制总风险暴露；监督模型的标签始终对应投资资产。" : "Timing emits one portfolio signal. Supervised outcomes always belong to investments."}</p></>;
}
