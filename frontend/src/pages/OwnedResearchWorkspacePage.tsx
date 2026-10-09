import { ResetExperiment } from "../research/ResetExperiment";
import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";
import { Navigate, NavLink, useNavigate } from "react-router-dom";
import { api, ApiClientError, type FrameworkDraft } from "../api/client";
import { AssetDirectory } from "../research/AssetDirectory";
import { OwnedFactorCatalog, type OwnedCatalog, type OwnedEntry } from "../research/OwnedFactorCatalog";
import { ExperimentConfigurationSummary } from "../research/ExperimentConfigurationSummary";
import { applyMigrated, blankOwned, OWNED_WORKSPACE_KEY, ownedSelection, readOwned, type OwnedBranch, type OwnedWorkspace } from "../research/ownedFrameworkState";
import { FRAMEWORK_SESSION_KEY, frameworkSelection, readFramework, type FrameworkKey } from "../research/frameworkState";
import { prepareFramework, submitPrepared, usePreparation } from "../research/frameworkPreparation";
import type { ResearchWorkspaceView } from "../research/routes";
import "../research/framework.css";

const steps = [
  ["context", "/research-context", "投资资产", "Investments"],
  ["strategy", "/strategy-configuration", "策略框架", "Frameworks"],
  ["factors", "/factors", "选择因子", "Factors"],
  ["model", "/aggregation", "模型", "Model"],
  ["launch", "/experiments?configure=1", "检查与实验", "Review and run"],
] as const;
function errorReason(e: unknown) {
  if (e instanceof ApiClientError) return String(e.details?.reason ?? e.details?.detail ?? e.message);
  return e instanceof Error ? e.message : String(e);
}

export function OwnedResearchWorkspacePage({view, catalog}: {view: ResearchWorkspaceView; catalog: OwnedCatalog}) {
  const {i18n} = useTranslation();
  const zh = (i18n.resolvedLanguage ?? "zh").startsWith("zh");
  const explain = (e: unknown) => {
    const reason = errorReason(e);
    return reason.includes("factor_input_dataset_unavailable") || reason.includes("factor_native_pool_unavailable")
      ? `${zh ? "所选因子的参考数据尚未接入，请等待数据补齐或移除对应因子。" : "Reference data for a selected factor is unavailable. Wait for data ingestion or remove that factor."} (${reason})`
      : reason;
  };
  const [state, setState] = useState(readOwned);
  const [error, setError] = useState("");
  const [migration, setMigration] = useState<Awaited<ReturnType<typeof api.migrateFactors>> | null>(null);
  const pools = useQuery({queryKey: ["current", "asset-pools", "research_backtest"], queryFn: () => api.assetPools("research_backtest"), retry: false});
  const methods = useQuery({queryKey: ["framework-methods", state?.investment.activation_channel], queryFn: () => api.researchMethods(state!.investment.activation_channel), enabled: !!state?.investment.activation_channel, retry: false});
  const preparation = usePreparation();
  const navigate = useNavigate();
  useEffect(() => {if (state) sessionStorage.setItem(OWNED_WORKSPACE_KEY, JSON.stringify(state));}, [state]);
  const request: FrameworkDraft | null = state ? {selection: ownedSelection(state), start: state.start || null, end: state.end || null, maximum_signal_age_days: state.maximumAge} : null;
  const blockers: string[] = [];
  if (state) {
    if (!state.investment.activation_channel || (state.investment.selection.mode === "subset" && !state.investment.selection.subject_keys.length)) blockers.push(zh ? "请选择投资资产。" : "Select investments.");
    if (!Object.values(state.branches).some(b => b.enabled)) blockers.push(zh ? "至少启用一个策略框架。" : "Enable a framework.");
    for (const [key, b] of Object.entries(state.branches)) {
      if (!b.enabled) continue;
      const selected = b.signals.factors.map(f => catalog.entries.find(e => e.factor_id === f.factor_id));
      if (!selected.length || selected.some(e => !e || e.visibility !== "selectable")) blockers.push(zh ? "请选择有效因子；历史兼容条目不能用于新实验。" : "Choose selectable factors; historical entries cannot enter new experiments.");
      if (key === "cross_sectional" && (!Number.isInteger(b.topK) || b.topK < 1 || (b.bufferEnabled && (!Number.isInteger(b.bufferRank) || (b.bufferRank ?? 0) < b.topK)))) blockers.push(zh ? "Top-K须为正整数，缓冲排名不得小于Top-K。" : "Top-K must be positive; buffer rank must be at least Top-K.");
      if (key === "timing" && !(Number(b.rule.exit_percentile) >= 0 && Number(b.rule.entry_percentile) <= 1 && Number(b.rule.exit_percentile) < Number(b.rule.entry_percentile) && Number.isInteger(b.rule.minimum_reference_observations) && b.rule.minimum_reference_observations > 0 && b.exposure >= 0 && b.exposure <= 100)) blockers.push(zh ? "请检查择时分位、参考观察数和仓位范围。" : "Check timing thresholds, reference observations and exposure.");
      const method = methods.data?.methods.models.find(m => m.family_key === b.signals.model.family_key);
      if (method?.execution_mode === "supervised" && (!b.signals.model.target_key || !b.signals.model.training_preset_key)) blockers.push(zh ? "监督模型需要收益标签与训练预设。" : "Supervised models require a target and training preset.");
      if (!b.frequencies.length) blockers.push(zh ? "请选择运行频率。" : "Select a frequency.");
      if (key === "cross_sectional" && !selected.some(e => e?.output === "analysis_assets")) blockers.push(zh ? "选股至少需要一个随资产变化的因子。" : "Stock selection needs at least one asset-varying factor.");
      if (b.signals.output === "market_scalar" && selected.some(e => e?.output !== "market_series")) blockers.push(zh ? "市场择时输出仅支持市场技术因子；使用资产因子时请选择资产等权平均。" : "Market timing output requires market factors; choose the asset mean for asset factors.");
      if (b.signals.output === "equal_weight_analysis_assets" && !selected.some(e => e?.output === "analysis_assets")) blockers.push(zh ? "资产等权平均需要资产技术因子。" : "Asset mean requires an asset factor.");
      if (b.signals.model.family_key === "single_signal_identity" && selected.length !== 1) blockers.push(zh ? "单因子模型需要恰好一个因子。" : "Single-signal model requires one factor.");
      if (b.signals.factors.some((f, i) => selected[i]?.output === "market_series" && f.transforms.some(t => t.transform === "cs_rank" || t.transform === "cs_zscore"))) blockers.push(zh ? "市场因子不能使用横截面转换。" : "Market factors cannot use cross-sectional transforms.");
    }
  }
  const automatic = useQuery({queryKey: ["owned-framework-window", request], refetchInterval: 60_000, queryFn: () => api.frameworkWindow({...request!, start: null, end: null}), enabled: view === "launch" && !!request && !blockers.length, retry: false});
  const prepared = request && preparation?.signature === JSON.stringify(request) ? preparation : null;
  const patch = (change: Partial<OwnedBranch>) => setState(s => s ? {...s, branches: {...s.branches, [s.editing]: {...s.branches[s.editing], ...change}}} : s);
  if (!state || !request) return <section><p role="alert">{zh ? "草稿格式无法识别，原内容已保留。" : "Unrecognized draft. Original content is retained."}</p><button onClick={() => {sessionStorage.setItem(`${OWNED_WORKSPACE_KEY}:recovery`, sessionStorage.getItem(OWNED_WORKSPACE_KEY) ?? ""); setState(blankOwned());}}>{zh ? "备份并新建草稿" : "Back up and start a new draft"}</button></section>;
  if (view === "sources") return <Navigate to="/factors" replace/>;
  const branch = state.branches[state.editing];
  const name = (entry: OwnedEntry) => zh ? entry.name.zh : entry.name.en;
  const changeFactors = (factors: OwnedBranch["signals"]["factors"]) => {
    const keys = factors.map(f => f.signal_key);
    const order = [...branch.signals.model.ordered_signal_keys.filter(k => keys.includes(k)), ...keys.filter(k => !branch.signals.model.ordered_signal_keys.includes(k))];
    const dimensions = branch.signals.dimension_policy === "v025_snapshot" ? order.map(key => {
      const f = factors.find(f => f.signal_key === key)!;
      const index = branch.signals.model.ordered_signal_keys.indexOf(f.signal_key);
      return branch.signals.model_dimension_keys?.[index] ?? catalog.entries.find(e => e.factor_id === f.factor_id)!.legacy_model_dimension;
    }) : [];
    patch({signals: {...branch.signals, factors, model_dimension_keys: dimensions,
      model: {...branch.signals.model, ordered_signal_keys: order}}});
  };
  const model = branch.signals.model;
  const selectedModel = methods.data?.methods.models.find(m => m.family_key === model.family_key);
  const updateModel = (change: Partial<typeof model>) => patch({signals: {...branch.signals, model: {...model, ...change}, ...(change.family_key && change.family_key !== model.family_key ? {model_dimension_keys: [], dimension_policy: "catalog_v026" as const} : {})}});
  const updateState = (change: Partial<OwnedWorkspace>) => setState({...state, ...change});
  return <div className="page framework-workspace">
    <h1>{zh ? "因子与策略研究" : "Factor and strategy research"}</h1>
    <ResetExperiment zh={zh} owned onReset={() => setState(blankOwned())}/>
    <nav className="framework-steps" aria-label="Research steps">{steps.map((s, i) => <NavLink key={s[0]} to={s[1]}>{i + 1} · {zh ? s[2] : s[3]}</NavLink>)}</nav>
    {sessionStorage.getItem(FRAMEWORK_SESSION_KEY) && <details><summary>{zh ? "恢复旧版本草稿" : "Recover a previous draft"}</summary><p>{zh ? "先预览转换；固定参考对象与原模型分组会保留，无法转换时给出原因。旧草稿不会被覆盖。" : "Preview conversion with original reference subjects and model groups preserved. Unsupported mappings are explained; the original is retained."}</p><button onClick={async () => {try {setMigration(await api.migrateFactors(frameworkSelection(readFramework()))); setError("");} catch(e) {setError(explain(e));}}}>{zh ? "预览转换" : "Preview conversion"}</button>{migration && <><pre>{JSON.stringify(migration.factor_mapping, null, 2)}</pre><button onClick={() => {const next = applyMigrated(migration.selection); const previous = readFramework(); setState({...next, start: previous.start, end: previous.end, maximumAge: previous.maximumAge}); setMigration(null);}}>{zh ? "应用转换结果" : "Apply conversion"}</button></>}</details>}
    {error && <p role="alert">{error}</p>}
    {view !== "context" && view !== "launch" && <div className="framework-cards">{(["cross_sectional", "timing"] as FrameworkKey[]).map(key => <section key={key} className="framework-card"><label><input type="checkbox" checked={state.branches[key].enabled} onChange={e => updateState({branches: {...state.branches, [key]: {...state.branches[key], enabled: e.target.checked}}})}/>{key === "timing" ? (zh ? "择时" : "Timing") : (zh ? "选股" : "Stock selection")}</label><button aria-pressed={state.editing === key} onClick={() => updateState({editing: key})}>{state.editing === key ? (zh ? "正在编辑" : "Editing") : (zh ? "编辑" : "Edit")}</button><small>{state.branches[key].signals.factors.length} {zh ? "个因子" : "factors"}</small></section>)}</div>}
    {view === "context" && <><label>{zh ? "投资资产池" : "Investment pool"}<select value={state.investment.activation_channel} onChange={e => updateState({investment: {activation_channel: e.target.value, selection: {mode: "all_pool", subject_keys: []}}})}><option value="">{zh ? "请选择" : "Choose"}</option>{pools.data?.items.map(p => <option key={p.activation_channel} value={p.activation_channel}>{p.display_name ?? p.universe_key}</option>)}</select></label>{pools.error && <p role="alert">{explain(pools.error)}</p>}<AssetDirectory channel={state.investment.activation_channel} value={state.investment.selection} zh={zh} onChange={selection => updateState({investment: {...state.investment, selection}})}/></>}
    {view === "strategy" && <><h2>{zh ? "策略参数" : "Strategy parameters"}</h2>{(["daily", "weekly", "monthly"] as const).map(f => <label key={f}><input type="checkbox" checked={branch.frequencies.includes(f)} onChange={e => patch({frequencies: e.target.checked ? [...branch.frequencies, f] : branch.frequencies.filter(x => x !== f)})}/>{zh ? ({daily: "日频", weekly: "周频", monthly: "月频"}[f]) : f}</label>)}{state.editing === "cross_sectional" ? <><label>Top K<input type="number" min={1} value={branch.topK} onChange={e => patch({topK: e.target.valueAsNumber})}/></label><label><input type="checkbox" checked={branch.bufferEnabled ?? false} onChange={e => patch({bufferEnabled: e.target.checked, bufferRank: branch.bufferRank ?? branch.topK})}/>{zh ? "启用持仓缓冲" : "Holding buffer"}</label>{branch.bufferEnabled && <label>{zh ? "缓冲排名上限" : "Buffer rank"}<input type="number" min={branch.topK} value={branch.bufferRank} onChange={e => patch({bufferRank: e.target.valueAsNumber})}/></label>}</> : <><label>{zh ? "触发后仓位 (%)" : "Triggered exposure (%)"}<input type="number" min={0} max={100} value={branch.exposure} onChange={e => patch({exposure: e.target.valueAsNumber})}/></label>{(["entry_percentile", "exit_percentile", "minimum_reference_observations"] as const).map((key, i) => <label key={key}>{zh ? ["进入风险分位", "退出风险分位", "历史参考观察数"][i] : key}<input type="number" step={i < 2 ? ".01" : "1"} value={branch.rule[key]} onChange={e => patch({rule: {...branch.rule, [key]: i < 2 ? e.target.value : e.target.valueAsNumber}})}/></label>)}<label>{zh ? "风险方向" : "Risk direction"}<select value={branch.rule.risk_map} onChange={e => patch({rule: {...branch.rule, risk_map: Number(e.target.value)}})}><option value={1}>{zh ? "高信号为高风险" : "High signal means high risk"}</option><option value={-1}>{zh ? "低信号为高风险" : "Low signal means high risk"}</option></select></label></>}</>}
    {view === "factors" && <><section><h2>{zh ? "已选因子" : "Selected factors"}</h2>{branch.signals.factors.map(f => {const entry = catalog.entries.find(e => e.factor_id === f.factor_id); return <div className="framework-factor" key={f.signal_key}><strong>{entry ? name(entry) : f.factor_id}</strong><select aria-label={`${f.factor_id} transform`} value={f.transforms[0]?.transform ?? "raw"} onChange={e => changeFactors(branch.signals.factors.map(x => x.signal_key === f.signal_key ? {...x, transforms: e.target.value === "raw" ? [] : e.target.value === "cs_rank" ? [{transform: "cs_rank", direction: 1}] : [{transform: "cs_zscore"}]} : x))}><option value="raw">{zh ? "原始值" : "Raw"}</option>{entry?.output === "analysis_assets" && <><option value="cs_rank">{zh ? "横截面排名" : "Cross-sectional rank"}</option><option value="cs_zscore">{zh ? "横截面标准分" : "Cross-sectional z-score"}</option></>}</select><button onClick={() => changeFactors(branch.signals.factors.filter(x => x.signal_key !== f.signal_key))}>{zh ? "移除" : "Remove"}</button></div>;})}</section><OwnedFactorCatalog catalog={catalog} zh={zh} selected={branch.signals.factors.map(f => f.factor_id)} onToggle={e => changeFactors(branch.signals.factors.some(f => f.factor_id === e.factor_id) ? branch.signals.factors.filter(f => f.factor_id !== e.factor_id) : [...branch.signals.factors, {signal_key: `signal_${crypto.randomUUID().slice(0, 8)}`, factor_id: e.factor_id, transforms: []}])}/></>}
    {view === "model" && <><h2>{zh ? "模型与输出" : "Model and output"}</h2>{methods.error && <p role="alert">{explain(methods.error)}</p>}<label>{zh ? "模型" : "Model"}<select value={model.family_key} onChange={e => updateModel({family_key: e.target.value, target_key: null, training_preset_key: null})}>{methods.data?.methods.models.filter(m => state.editing !== "timing" || m.execution_mode === "deterministic").map(m => <option key={m.family_key} value={m.family_key}>{m.name}</option>)}</select></label>{selectedModel?.execution_mode === "supervised" && <>{(["target_key", "training_preset_key"] as const).map(key => <label key={key}>{key === "target_key" ? (zh ? "投资收益标签" : "Investment target") : (zh ? "训练参数预设" : "Training preset")}<select value={model[key] ?? ""} onChange={e => updateModel({[key]: e.target.value || null})}><option value="">{zh ? "请选择" : "Choose"}</option>{(key === "target_key" ? selectedModel.target_keys : selectedModel.training_preset_keys).map(k => <option key={k}>{k}</option>)}</select></label>)}</>}{state.editing === "timing" && <label>{zh ? "择时信号" : "Timing signal"}<select value={branch.signals.output} onChange={e => patch({signals: {...branch.signals, output: e.target.value as "market_scalar" | "equal_weight_analysis_assets"}})}><option value="market_scalar">{zh ? "市场技术因子" : "Market factors"}</option><option value="equal_weight_analysis_assets">{zh ? "投资资产信号等权平均" : "Equal-weight investment signals"}</option></select></label>}{model.family_key === "hierarchical_weighted_mean" && <p>{branch.signals.dimension_policy === "v025_snapshot" ? (zh ? "保留旧配置的模型分组与权重；显示分类不改变历史分组。" : "Original model groups and weights are preserved independently of display categories.") : (zh ? "先按因子类型组内等权，再对各类型等权；分组随实验配置固定。" : "Equal-weight within categories, then across categories; groups are fixed with the experiment.")}</p>}</>}
    {view === "launch" && <><ExperimentConfigurationSummary request={request} zh={zh}/><h2>{zh ? "检查与启动" : "Validate and launch"}</h2>{automatic.data && <p>{zh ? "可用区间" : "Available window"}: {automatic.data.start} → {automatic.data.end}</p>}{automatic.isFetching && <p role="status">{zh ? "检查数据与预热…" : "Checking data and warm-up…"}</p>}{automatic.error && <p role="alert">{explain(automatic.error)} <button onClick={() => void automatic.refetch()}>{zh ? "重试" : "Retry"}</button></p>}<p>{zh ? "默认使用最早合法起点到数据允许的最新交易日，包含因子及模型预热要求。日期留空会随数据更新重新解析；已完成实验保留原结果。" : "Defaults to the earliest eligible start through the latest available session, including factor and model warm-up. Blank dates follow data updates; completed experiments remain fixed."}</p><button onClick={() => updateState({start: "", end: ""})}>{zh ? "使用全部可用历史" : "Use all available history"}</button><label>{zh ? "开始日期（空白使用全部历史）" : "Start date (blank for full history)"}<input type="date" value={state.start} onChange={e => updateState({start: e.target.value})}/></label><label>{zh ? "结束日期（空白使用最新可用日期）" : "End date (blank for latest available)"}<input type="date" value={state.end} onChange={e => updateState({end: e.target.value})}/></label><label>{zh ? "信号最大延续天数" : "Maximum signal age (days)"}<input type="number" min={1} max={60} value={state.maximumAge} onChange={e => updateState({maximumAge: e.target.valueAsNumber})}/></label><button disabled={!!blockers.length || automatic.isFetching || !!automatic.error || prepared?.status === "checking"} onClick={() => void prepareFramework(request, explain)}>{zh ? "检查并配置实验" : "Validate experiment"}</button>{prepared?.error && <p role="alert">{prepared.error}</p>}{prepared?.status === "checking" && <p role="status">{zh ? "正在计算并验证所选因子…" : "Computing and validating selected factors…"}</p>}{prepared?.compiled && ["ready", "failed", "interrupted"].includes(prepared.status) && <><p>{prepared.compiled.start} → {prepared.compiled.end} · {prepared.compiled.branch_count} {zh ? "条回测路径" : "backtest paths"}</p><button onClick={async () => {const id = await submitPrepared(explain); if (id) navigate(`/experiments?framework_task=${id}`);}}>{zh ? "开始实验" : "Run experiment"}</button></>}</>}
    {!!blockers.length && <ul role="alert">{[...new Set(blockers)].map(b => <li key={b}>{b}</li>)}</ul>}
  </div>;
}
