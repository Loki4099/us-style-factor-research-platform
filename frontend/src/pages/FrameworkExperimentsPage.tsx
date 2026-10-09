import { ResetExperiment } from "../research/ResetExperiment";
import { FrameworkProductPromotion } from "../product/FrameworkProductPromotion";
import { ExperimentConfigurationSummary } from "../research/ExperimentConfigurationSummary";
import { usePreparation, forgetPreparedTask } from "../research/frameworkPreparation";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { api, ApiClientError, type FrameworkTask, type FrameworkPathDetail } from "../api/client";
import { readFramework, writeFramework } from "../research/frameworkState";
import "../research/framework.css";

import { ResultPerformance } from "../experiment/ResultPerformance";

const names: Record<string, string> = {queued: "排队", resolve_inputs: "解析输入", materialize_signals: "计算因子与信号", model_scores: "模型评分", simulate_backtest: "回测执行", evaluate_results: "评价结果", completed: "已完成", failed: "失败", cancelled: "已取消", incomplete: "部分成功", build_strategy_targets: "生成策略目标", train_and_score_daily_model: "模型评分", running: "运行中"};
const ratio = (n: number | null | undefined) => n == null ? "—" : `${(n * 100).toFixed(2)}%`;
const frequency = (f: string | null) => f ? ({daily: "日", weekly: "周", monthly: "月"}[f] ?? f) : "—";

export function FrameworkExperimentsPage({selectedTaskId}: {selectedTaskId?: string}) {
  const zh = useTranslation().i18n.resolvedLanguage === "zh-CN";
  const [params, setParams] = useSearchParams();
  const preparation = usePreparation();
  const queryClient = useQueryClient();
  const [ids, setIds] = useState(() => readFramework().taskIds);
  const taskId = selectedTaskId ?? params.get("framework_task") ?? preparation?.taskId ?? ids.at(-1) ?? null;
  const selectedResult = params.get("framework_result");
  const setSelectedResult = (id: string | null) => setParams(id && taskId ? {framework_task: taskId, framework_result: id} : taskId ? {framework_task: taskId} : {});
  const [actionError, setActionError] = useState("");
  const task = useQuery({queryKey: ["framework-task", taskId], queryFn: () => api.frameworkTask(taskId!, queryClient.getQueryData<FrameworkTask>(["framework-task", taskId])), enabled: !!taskId, retry: false,
    refetchInterval: query => query.state.error ? false : !query.state.data || ["queued", "running"].includes(query.state.data.status) ? 1500 : false});
  const expired = task.error instanceof ApiClientError && task.error.status === 404;
  const readable = !task.isError && !!task.data && ["completed", "incomplete"].includes(task.data.status);
  const results = useQuery({queryKey: ["framework-result", taskId], queryFn: () => api.frameworkResult(taskId!), enabled: readable, retry: false});
  const snapshot = useQuery({queryKey: ["framework-task-snapshot", taskId, task.data?.revision], queryFn: () => api.frameworkTaskDetail(taskId!), enabled: !!task.data && !expired, retry: false, gcTime: 0});
  const catalog = useQuery({queryKey: ["framework-task-catalog"], queryFn: api.frameworkTasks, retry: false, refetchInterval: query => query.state.data?.some(t => ["queued", "running"].includes(t.status)) ? 1500 : false});
  const allIds = [...new Set([...ids, ...(Array.isArray(catalog.data) ? catalog.data.map(t => t.task_id) : [])])];
  const retry = async () => {
    try { await api.retryFramework(taskId!); queryClient.removeQueries({queryKey:["framework-result",taskId]}); await task.refetch(); }
    catch (e) {setActionError(String(e));}
  };
  const selected = readable ? results.data?.paths.find(p => p.result_id === selectedResult) : undefined;
  const evidence = useQuery({queryKey: ["framework-detail", taskId, selected?.result_id], queryFn: () => api.frameworkDetail(taskId!, selected!.result_id), enabled: !!selected, retry: false});
  useEffect(() => {
    if (evidence.data) document.getElementById("framework-performance")?.scrollIntoView?.({block: "start"});
  }, [evidence.data]);
  const cancel = async () => { try { await api.cancelFramework(taskId!); await task.refetch(); } catch (e) {setActionError(String(e));} };
  const remove = async () => {
    if (!expired && taskId) {
      try { await api.releaseFramework(taskId); } catch (e) {setActionError(String(e)); return;}
    }
    if (taskId) forgetPreparedTask(taskId);
    const state = readFramework(); const next = state.taskIds.filter(id => id !== taskId);
    writeFramework({...state, taskIds: next}); setIds(next); setSelectedResult(null);
    queryClient.removeQueries({queryKey:["framework-task",taskId]});
    queryClient.removeQueries({queryKey:["framework-result",taskId]});
    queryClient.removeQueries({queryKey:["framework-detail",taskId]});
    await catalog.refetch();
    setParams(next.length ? {framework_task: next.at(-1)!} : {});
  };
  const terminal = !!task.data && ["completed", "incomplete", "failed", "cancelled"].includes(task.data.status);
  const title = expired ? (zh ? "实验记录" : "Experiment record") : task.data?.status === "incomplete" ? (zh ? "部分实验结果" : "Partial results") : task.data?.status === "completed" ? (zh ? "实验结果" : "Experiment results") : terminal ? (zh ? names[task.data!.status] : task.data!.status) : (zh ? "实验进度" : "Experiment progress");
  return <div className="page framework-workspace"><h1>{title}</h1><ResetExperiment zh={zh} owned={(snapshot.data?.configuration ?? preparation?.request)?.selection.schema_version === "v0.26.framework_experiment.v1"}/><p>{expired ? (zh ? "临时任务已失效；当前草稿和已经下载的证据仍保留。" : "The temporary task expired; your draft and downloaded evidence remain available.") : terminal ? (zh ? "本次运行已结束。结果、诊断和提交配置对应当前选定的任务。" : "This run has ended. Results and submitted configuration belong to the selected task.") : (zh ? "实验在后台运行，可离开页面；返回后继续查看进度，完成后自动展示结果。" : "The experiment runs in the background; you can leave and return.")}</p><Link to="/experiments?configure=1">{zh ? "返回配置 / 新实验" : "Configure an experiment"}</Link>{allIds.length > 0 && <label>{zh ? "本会话实验" : "Session experiments"}<select value={taskId ?? ""} onChange={e => {setSelectedResult(null); setParams({framework_task: e.target.value});}}>{allIds.map(id => {const t = id === taskId && !expired ? task.data : Array.isArray(catalog.data) ? catalog.data.find(t => t.task_id === id) : undefined; return <option key={id} value={id}>{t ? `${(t.submitted_at ?? "").slice(0,19).replace("T"," ")} · ${zh ? names[t.status] : t.status} · ${id.slice(0,8)}` : id}</option>;})}</select></label>}
    {snapshot.data ? <details><summary>{zh ? "查看本次实验配置" : "View submitted configuration"}</summary><p>{zh ? "实际交易区间" : "Effective trading interval"}: {snapshot.data.compiled.start} → {snapshot.data.compiled.end}</p><ExperimentConfigurationSummary request={snapshot.data.configuration} zh={zh}/></details> : preparation?.taskId === taskId && <details><summary>{zh ? "查看本次实验配置" : "View submitted configuration"}</summary><p>{zh ? "实际交易区间" : "Effective trading interval"}: {preparation.compiled?.start} → {preparation.compiled?.end}</p><ExperimentConfigurationSummary request={preparation.request} zh={zh}/></details>}
    {task.isPending && taskId && <p role="status">{zh ? "正在恢复实验进度…" : "Restoring experiment progress…"}</p>}
    {expired && <section className="framework-notice" role="alert"><h2>{zh ? "实验会话已失效" : "Experiment session expired"}</h2><p>{zh ? "服务重启或会话释放后，临时任务不再存在，已停止轮询。你的配置仍保留，可以返回配置页重新运行。" : "The server no longer has this temporary task. Polling stopped; your draft is retained."}</p><button onClick={remove}>{zh ? "移除失效任务记录" : "Remove expired task reference"}</button></section>}
    {task.isError && !expired && <p role="alert">{String(task.error)} <button onClick={() => task.refetch()}>{zh ? "重试查询" : "Retry status"}</button></p>}
    {!expired && task.data && <section className="framework-notice"><strong>{zh ? names[task.data.status] : task.data.status}</strong><progress aria-label={zh ? "当前阶段进度" : "Stage progress"} value={task.data.completed_units} max={Math.max(1, task.data.total_units)} /><p>{zh ? names[task.data.stage] ?? task.data.stage : task.data.stage} · {task.data.completed_units}/{task.data.total_units}</p>{["queued", "running"].includes(task.data.status) && <button disabled={task.data.cancellation_requested} onClick={cancel}>{task.data.cancellation_requested ? (zh ? "正在取消…" : "Cancelling…") : (zh ? "取消实验" : "Cancel")}</button>}{task.data.error && <p role="alert" className="framework-error">{task.data.error}</p>}{["completed", "incomplete", "failed", "cancelled"].includes(task.data.status) && <button onClick={remove}>{zh ? "释放任务及临时证据" : "Release task and temporary evidence"}</button>}{["failed", "incomplete", "cancelled"].includes(task.data.status) && <Link to="/experiments?configure=1">{zh ? "检查配置后重新运行" : "Review configuration and rerun"}</Link>}</section>}
    {!expired && task.data && <section className="framework-notice">
      <p>{zh ? "运行尝试" : "Attempts"}：{task.data.attempt_count ?? 0} / {task.data.maximum_attempts ?? 2} · {zh ? "成功路径" : "Successful paths"}：{task.data.successful_branch_count ?? 0} · {zh ? "失败路径" : "Failed paths"}：{task.data.failed_branch_count ?? 0}</p>
      {snapshot.data?.prepared_inputs_reused && <p>{zh ? "已复用预检固定的输入和模型评分，无需重复计算。" : "Pinned preflight inputs and model scores were reused."}</p>}
      {task.data.retry_available && <button onClick={retry}>{zh ? "按原配置重试" : "Retry original configuration"}</button>}
      {task.data.cancellation_requested && task.data.status === "running" && <p>{zh ? "已请求取消；将在当前计算的安全边界停止。" : "Cancellation requested; stopping at a safe boundary."}</p>}
      {task.data.status === "incomplete" && <p role="alert">{zh ? "部分路径失败。成功结果保留供检查，本次任务不能晋级产品；请查看诊断并修正配置后重新实验。" : "Some paths failed. Successful results remain available; this incomplete task cannot be promoted."}</p>}
      {task.data.failure && <p role="alert">{task.data.failure.stage_key} · {task.data.failure.summary}</p>}
      {snapshot.data && <details><summary>{zh ? "阶段与尝试记录" : "Stages and attempts"}</summary>
        {snapshot.data.attempts.map(a => <section key={a.attempt_number}><h3>{zh ? "第" : "Attempt"} {a.attempt_number} · {zh ? names[a.status] : a.status}</h3><p>{a.started_at} → {a.finished_at ?? "…"}</p>
          {(a.stages ?? []).map(s => <p key={s.stage_key}>{zh ? names[s.stage_key] ?? s.stage_key : s.stage_key} · {zh ? names[s.status] ?? s.status : s.status} · {s.completed_units}/{s.total_units} · {s.elapsed_seconds.toFixed(1)}s</p>)}{a.failure && <p>{a.failure.summary}</p>}</section>)}
      </details>}
      {!!snapshot.data?.branch_failures.length && <div><h3>{zh ? "失败路径诊断" : "Failed path diagnostics"}</h3>{snapshot.data.branch_failures.map((f,i) => <p key={i}>{String(f.cross_frequency ?? "—")} / {String(f.timing_frequency ?? "—")} · {String(f.cost_profile)} · {String(f.stage)} · {String(f.summary)}</p>)}</div>}
    </section>}
    {actionError && <p role="alert">{actionError}</p>}{readable && results.isError && <p role="alert">{String(results.error)}</p>}
    {readable && results.data && <section className="framework-results"><h2>{zh ? "完整频率比较" : "Frequency comparison"}</h2><table><thead><tr><th>{zh ? "横截面频率" : "Cross-section"}</th><th>{zh ? "择时频率" : "Timing"}</th><th>{zh ? "单边成本" : "Cost per side"}</th><th>{zh ? "年化收益 CAGR" : "CAGR"}</th><th>{zh ? "夏普" : "Sharpe"}</th><th>{zh ? "最大回撤" : "Max drawdown"}</th><th>{zh ? "交易日" : "Sessions"}</th><th>{zh ? "证据" : "Evidence"}</th></tr></thead><tbody>{results.data.paths.map(p => <tr key={p.result_id}><td>{zh ? frequency(p.cross_frequency) : p.cross_frequency ?? "—"}</td><td>{zh ? frequency(p.timing_frequency) : p.timing_frequency ?? "—"}</td><td>{p.cost_profile === "standard_10bps_per_side" ? "10 bps" : "20 bps"}</td><td title={p.metric_reasons?.cagr}>{ratio(p.cagr)}</td><td title={p.metric_reasons?.sharpe_ratio}>{p.sharpe_ratio == null ? "—" : p.sharpe_ratio.toFixed(3)}</td><td>{ratio(p.maximum_drawdown)}</td><td>{p.sessions}</td><td><button onClick={() => setSelectedResult(p.result_id)}>{zh ? "查看完整表现" : "View performance"}</button></td></tr>)}</tbody></table></section>}
    {evidence.isFetching && <p role="status">{zh ? "载入路径证据…" : "Loading evidence…"}</p>}{evidence.isError && <p role="alert">{String(evidence.error)}</p>}{evidence.data && selected && <EvidencePanel key={`evidence:${taskId}:${evidence.data.result_id}`} evidence={evidence.data} zh={zh} label={`${zh ? "横截面" : "Cross-section"} ${frequency(selected.cross_frequency)} · ${zh ? "择时" : "Timing"} ${frequency(selected.timing_frequency)} · ${selected.cost_profile === "standard_10bps_per_side" ? "10" : "20"} bps`}/>}
    {task.data?.product_promotion_allowed && evidence.data && selected && taskId && <FrameworkProductPromotion key={`promotion:${taskId}:${selected.result_id}`} taskId={taskId} resultId={selected.result_id} zh={zh} frequencyLabel={`${frequency(selected.cross_frequency)} / ${frequency(selected.timing_frequency)}`}/>}
  </div>;
}
function EvidencePanel({evidence, zh, label}: {evidence: FrameworkPathDetail; zh: boolean; label: string}) {
  const context = evidence.provenance.investment_context as {security_asset_states?: {security_sid: string; security_key: string}[]} | undefined;
  const assets = new Map((context?.security_asset_states ?? []).map(a => [a.security_sid, a.security_key.split(":").at(-1)!.toUpperCase()]));
  const weights = (value: unknown) => value && typeof value === "object"
    ? Object.entries(value).map(([sid, weight]) => `${assets.get(sid) ?? sid} ${ratio(Number(weight))}`).join(" · ") : "—";
  const [downloading, setDownloading] = useState(false);
  const [downloadError, setDownloadError] = useState("");
  const save = async () => {
    setDownloading(true); setDownloadError("");
    try {
      const full = await api.frameworkEvidence(evidence.task_id, evidence.result_id);
      const url = URL.createObjectURL(new Blob([JSON.stringify(full, null, 2)], {type: "application/json"}));
      const a = document.createElement("a"); a.href = url; a.download = `framework-${evidence.result_id}.json`; a.click(); URL.revokeObjectURL(url);
    } catch (error) {setDownloadError(String(error));} finally {setDownloading(false);}
  };
  return <section id="framework-performance" className="framework-results"><p className="eyebrow">{label}</p><h2>{zh ? "回测表现与决策证据" : "Performance and decisions"}</h2>
    <p>{zh ? "指标计算状态" : "Evaluation status"}：{evidence.performance.quality_status === "passed" ? (zh ? "已完成" : "Passed") : evidence.performance.quality_status}</p>
    <p>{zh ? "计算完成不代表研究具备充分代表性；冻结、执行缺口及评分覆盖记录见下方执行统计和下载证据。" : "Completed evaluation does not imply representative research. Execution limitations and score coverage are recorded in the statistics and full evidence."}</p>
    {!!evidence.execution_summary.unknown_status_sessions && <p role="status">{zh ? `本结果有 ${evidence.execution_summary.unknown_status_sessions} 个交易日的持仓缺少交易状态证据。相关订单被阻止；按有效行情估值，缺报价时保留最后估值。受影响资产和日期保存在完整证据中。` : `Holdings lack trading-status evidence on ${evidence.execution_summary.unknown_status_sessions} sessions. Orders are blocked; quotes value holdings, otherwise the last value is carried. Full evidence records affected assets and dates.`}</p>}
    <ResultPerformance branch={evidence.performance} chinese={zh}/>
    <section className="framework-notice"><h3>{zh ? "评价口径" : "Methodology"}</h3>
      <p>{zh ? "服务端统一计算；CAGR 按 365.2425 日年化，夏普按 252 个交易日年化，无风险收益为 0（与本次零收益现金一致）；分窗口使用上一交易日净值作基线。" : "Server evaluation: CAGR uses 365.2425 calendar days; Sharpe uses 252 sessions and zero risk-free return, consistent with cash. Windows carry in the previous session NAV."}</p>
      <p>{zh ? "基准" : "Benchmark"}：{String(evidence.provenance.benchmark_security)} · {String(evidence.provenance.benchmark_policy)}</p>
      <p>{zh ? "图表已采样并保留首尾与风险极值，指标始终使用完整逐日数据。" : "Charts retain endpoints and risk extrema; metrics use the complete daily path."}</p>
    </section>
    <div className="result-metric-grid">
      <div><span>{zh ? "日均单边换手" : "Mean daily one-way turnover"}</span><strong>{ratio(evidence.execution_summary.mean_one_way_turnover)}</strong></div>
      <div><span>{zh ? "日均实际风险暴露" : "Mean risk exposure"}</span><strong>{ratio(evidence.execution_summary.mean_achieved_risk_weight)}</strong></div>
      <div><span>{zh ? "持仓冻结天数" : "Frozen sessions"}</span><strong>{evidence.execution_summary.frozen_sessions}</strong></div>
      <div><span>{zh ? "执行未达目标天数" : "Shortfall sessions"}</span><strong>{evidence.execution_summary.shortfall_sessions}</strong></div>
    </div>
    <details><summary>{zh ? "本路径配置与数据身份" : "Configuration and provenance"}</summary>
      <ExperimentConfigurationSummary request={evidence.configuration} zh={zh}/>
      <p>{zh ? "评价方法" : "Method"}：{evidence.methodology_key}</p><p>{zh ? "评价身份" : "Evaluation ID"}：{evidence.evaluation_id}</p>
      <pre className="framework-provenance">{JSON.stringify(evidence.provenance, null, 2)}</pre>
    </details>
    <button onClick={save} disabled={downloading}>{downloading ? (zh ? "正在下载…" : "Downloading…") : (zh ? "下载完整回测证据" : "Download complete evidence")}</button>
    {downloadError && <p role="alert">{downloadError}</p>}
    <details><summary>{zh ? "查看近期成交（最多 50 笔）" : "Recent trades (up to 50)"}</summary>
      <table><thead><tr><th>{zh ? "执行日" : "Execution"}</th><th>{zh ? "资产标识" : "Security ID"}</th><th>{zh ? "方向" : "Side"}</th><th>{zh ? "价格" : "Price"}</th><th>{zh ? "权重变化" : "Weight change"}</th></tr></thead><tbody>{evidence.recent_trades.map((t,i) => <tr key={i}><td>{String(t.execution_session).slice(0,10)}</td><td title={String(t.security_sid)}>{assets.get(String(t.security_sid)) ?? String(t.security_sid)}</td><td>{zh ? ({buy:"买入",sell:"卖出"}[String(t.side)] ?? String(t.side)) : String(t.side)}</td><td>{String(t.execution_price)}</td><td>{ratio(Number(t.signed_weight_change))}</td></tr>)}</tbody></table>
    </details>
    <details><summary>{zh ? "目标与资产分配（最近 50 次）" : "Targets and allocations (latest 50)"}</summary><p>{zh ? "展示最近 50 个目标，下载文件含完整记录。" : "Showing the latest 50 targets; the download includes every row."}</p><table><thead><tr><th>{zh ? "信号决策日" : "Decision"}</th><th>{zh ? "执行日" : "Execution"}</th><th>{zh ? "基础目标日" : "Base decision"}</th><th>{zh ? "暴露比例" : "Exposure"}</th><th>{zh ? "现金权重" : "Cash"}</th><th>{zh ? "最终投资权重" : "Final weights"}</th></tr></thead><tbody>{evidence.targets.slice(-50).map((t, i) => <tr key={i}><td>{String(t.decision_session)}</td><td>{String(t.execution_session)}</td><td>{String(t.base_decision_session)}</td><td>{ratio(Number(t.exposure))}</td><td>{ratio(Number(t.cash_weight))}</td><td><span>{weights(t.asset_weights)}</span></td></tr>)}</tbody></table></details><details><summary>{zh ? "基础目标与择时状态（最近 50 日）" : "Base targets and timing state (latest 50 days)"}</summary><table><thead><tr><th>{zh ? "决策日" : "Session"}</th><th>{zh ? "基础投资权重" : "Base weights"}</th><th>{zh ? "择时状态" : "Timing state"}</th><th>{zh ? "风险分位数" : "Risk percentile"}</th><th>{zh ? "历史样本数" : "Reference observations"}</th><th>{zh ? "评分覆盖提示" : "Score coverage"}</th></tr></thead><tbody>{evidence.timing_trace.slice(-50).map((t, i) => <tr key={i}><td>{String(t.session_date).slice(0, 10)}</td><td><span>{weights(t.base_asset_weights)}</span></td><td>{zh ? ({neutral:"正常仓位",defensive:"降低风险暴露"}[String(t.state)] ?? String(t.state ?? "—")) : String(t.state ?? "—")}</td><td>{t.risk_percentile == null ? "—" : ratio(Number(t.risk_percentile))}</td><td>{String(t.reference_count ?? "—")}</td><td>{Array.isArray(t.selection_warnings) && t.selection_warnings.length ? t.selection_warnings.map(w => w === "partial_score_coverage" ? (zh ? "部分资产无有效评分" : "Partial score coverage") : w === "rankable_count_below_requested_k" ? (zh ? "可评分资产少于 K" : "Scored count below K") : String(w)).join(" · ") : "—"}</td></tr>)}</tbody></table></details></section>;
}
