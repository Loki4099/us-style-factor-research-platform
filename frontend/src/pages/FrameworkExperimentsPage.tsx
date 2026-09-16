import { ExperimentConfigurationSummary } from "../research/ExperimentConfigurationSummary";
import { usePreparation, forgetPreparedTask } from "../research/frameworkPreparation";
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { api, ApiClientError, type FrameworkEvidence } from "../api/client";
import { readFramework, writeFramework } from "../research/frameworkState";
import "../research/framework.css";

const names: Record<string, string> = {queued: "排队", resolve_inputs: "解析输入", materialize_signals: "计算因子与信号", model_scores: "模型评分", simulate_backtest: "回测执行", completed: "已完成", failed: "失败", cancelled: "已取消", running: "运行中"};
const ratio = (n: number) => `${(n * 100).toFixed(2)}%`;
const frequency = (f: string | null) => f ? ({daily: "日", weekly: "周", monthly: "月"}[f] ?? f) : "—";

export function FrameworkExperimentsPage({selectedTaskId}: {selectedTaskId?: string}) {
  const zh = useTranslation().i18n.resolvedLanguage === "zh-CN";
  const [params, setParams] = useSearchParams();
  const preparation = usePreparation();
  const [ids, setIds] = useState(() => readFramework().taskIds);
  const taskId = selectedTaskId ?? params.get("framework_task") ?? preparation?.taskId ?? ids.at(-1) ?? null;
  const [selectedResult, setSelectedResult] = useState<string | null>(null);
  const [actionError, setActionError] = useState("");
  const task = useQuery({queryKey: ["framework-task", taskId], queryFn: () => api.frameworkTask(taskId!), enabled: !!taskId, retry: false,
    refetchInterval: query => query.state.error ? false : !query.state.data || ["queued", "running"].includes(query.state.data.status) ? 1500 : false});
  const results = useQuery({queryKey: ["framework-result", taskId], queryFn: () => api.frameworkResult(taskId!), enabled: task.data?.status === "completed", retry: false});
  const selected = results.data?.paths.find(p => p.result_id === selectedResult);
  const evidence = useQuery({queryKey: ["framework-evidence", taskId, selected?.result_id], queryFn: () => api.frameworkEvidence(taskId!, selected!.result_id), enabled: !!selected, retry: false});
  const expired = task.error instanceof ApiClientError && task.error.status === 404;
  const cancel = async () => { try { await api.cancelFramework(taskId!); await task.refetch(); } catch (e) {setActionError(String(e));} };
  const remove = async () => {
    if (!expired && taskId) {
      try { await api.releaseFramework(taskId); } catch (e) {setActionError(String(e)); return;}
    }
    if (taskId) forgetPreparedTask(taskId);
    const state = readFramework(); const next = state.taskIds.filter(id => id !== taskId);
    writeFramework({...state, taskIds: next}); setIds(next); setSelectedResult(null);
    setParams(next.length ? {framework_task: next.at(-1)!} : {});
  };
  return <div className="page framework-workspace"><h1>{task.data?.status === "completed" ? (zh ? "实验结果" : "Experiment results") : (zh ? "实验进度" : "Experiment progress")}</h1><p>{task.data?.status === "completed" ? (zh ? "每行是一组策略频率与成本配置。" : "Each row represents a frequency pair and cost profile.") : (zh ? "实验在后台运行，可离开页面；返回后继续查看进度，完成后自动展示结果。" : "The experiment runs in the background. You can leave and return; results appear when complete.")}</p><Link to="/experiments?configure=1">{zh ? "返回配置 / 新实验" : "Configure an experiment"}</Link>{ids.length > 0 && <label>{zh ? "本会话实验" : "Session experiments"}<select value={taskId ?? ""} onChange={e => {setSelectedResult(null); setParams({framework_task: e.target.value});}}>{ids.map(id => <option key={id} value={id}>{id}</option>)}</select></label>}
    {preparation?.taskId === taskId && <details><summary>{zh ? "查看本次实验配置" : "View submitted configuration"}</summary><p>{preparation.compiled?.start} → {preparation.compiled?.end}</p><ExperimentConfigurationSummary request={preparation.request} zh={zh}/></details>}
    {task.isPending && taskId && <p role="status">{zh ? "正在恢复实验进度…" : "Restoring experiment progress…"}</p>}
    {expired && <section className="framework-notice" role="alert"><h2>{zh ? "实验会话已失效" : "Experiment session expired"}</h2><p>{zh ? "服务重启或会话释放后，临时任务不再存在，已停止轮询。你的配置仍保留，可以返回配置页重新运行。" : "The server no longer has this temporary task. Polling stopped; your draft is retained."}</p><button onClick={remove}>{zh ? "移除失效任务记录" : "Remove expired task reference"}</button></section>}
    {task.isError && !expired && <p role="alert">{String(task.error)} <button onClick={() => task.refetch()}>{zh ? "重试查询" : "Retry status"}</button></p>}
    {task.data && <section className="framework-notice"><strong>{zh ? names[task.data.status] : task.data.status}</strong><progress aria-label={zh ? "当前阶段进度" : "Stage progress"} value={task.data.completed_units} max={Math.max(1, task.data.total_units)} /><p>{zh ? names[task.data.stage] ?? task.data.stage : task.data.stage} · {task.data.completed_units}/{task.data.total_units}</p>{["queued", "running"].includes(task.data.status) && <button disabled={task.data.cancellation_requested} onClick={cancel}>{task.data.cancellation_requested ? (zh ? "正在取消…" : "Cancelling…") : (zh ? "取消实验" : "Cancel")}</button>}{task.data.error && <p role="alert" className="framework-error">{task.data.error}</p>}{["completed", "failed", "cancelled"].includes(task.data.status) && <button onClick={remove}>{zh ? "释放任务及临时证据" : "Release task and temporary evidence"}</button>}{task.data.status === "failed" && <Link to="/experiments?configure=1">{zh ? "检查配置后重新运行" : "Review configuration and rerun"}</Link>}</section>}
    {actionError && <p role="alert">{actionError}</p>}{results.isError && <p role="alert">{String(results.error)}</p>}
    {results.data && <section className="framework-results"><h2>{zh ? "完整频率比较" : "Frequency comparison"}</h2><table><thead><tr><th>{zh ? "横截面频率" : "Cross-section"}</th><th>{zh ? "择时频率" : "Timing"}</th><th>{zh ? "单边成本" : "Cost per side"}</th><th>{zh ? "累计收益" : "Total return"}</th><th>{zh ? "最大回撤" : "Max drawdown"}</th><th>{zh ? "交易日" : "Sessions"}</th><th>{zh ? "证据" : "Evidence"}</th></tr></thead><tbody>{results.data.paths.map(p => <tr key={p.result_id}><td>{zh ? frequency(p.cross_frequency) : p.cross_frequency ?? "—"}</td><td>{zh ? frequency(p.timing_frequency) : p.timing_frequency ?? "—"}</td><td>{p.cost_profile === "standard_10bps_per_side" ? "10 bps" : "20 bps"}</td><td>{ratio(p.total_return)}</td><td>{ratio(p.maximum_drawdown)}</td><td>{p.sessions}</td><td><button onClick={() => setSelectedResult(p.result_id)}>{zh ? "查看净值与目标" : "Inspect NAV and targets"}</button></td></tr>)}</tbody></table></section>}
    {evidence.isFetching && <p role="status">{zh ? "载入路径证据…" : "Loading evidence…"}</p>}{evidence.isError && <p role="alert">{String(evidence.error)}</p>}{evidence.data && selected && <EvidencePanel evidence={evidence.data} zh={zh}/>}
  </div>;
}
function EvidencePanel({evidence, zh}: {evidence: FrameworkEvidence; zh: boolean}) {
  const nav = evidence.daily_path.map(p => Number(p.net_nav));
  const min = Math.min(...nav), max = Math.max(...nav);
  const points = nav.map((n, i) => `${20 + i / Math.max(1, nav.length - 1) * 860},${190 - (n - min) / Math.max(1e-8, max - min) * 160}`).join(" ");
  const save = () => {
    const url = URL.createObjectURL(new Blob([JSON.stringify(evidence, null, 2)], {type: "application/json"}));
    const a = document.createElement("a"); a.href = url; a.download = `framework-${evidence.result_id}.json`; a.click(); URL.revokeObjectURL(url);
  };
  return <section className="framework-results"><h2>{zh ? "净值与决策证据" : "NAV and decisions"}</h2><button onClick={save}>{zh ? "下载完整路径、目标与择时记录" : "Download full path, targets and timing trace"}</button><svg viewBox="0 0 900 220" role="img" aria-label={zh ? "净值曲线" : "NAV curve"}><polyline points={points} fill="none" stroke="#247061" strokeWidth="2"/><text x="20" y="215">{min.toFixed(3)} – {max.toFixed(3)}</text></svg><p>{zh ? "展示最近 50 个目标，下载文件含完整记录。" : "Showing the latest 50 targets; the download includes every row."}</p><table><thead><tr><th>{zh ? "信号决策日" : "Decision"}</th><th>{zh ? "执行日" : "Execution"}</th><th>{zh ? "基础目标日" : "Base decision"}</th><th>{zh ? "暴露比例" : "Exposure"}</th><th>{zh ? "现金权重" : "Cash"}</th><th>{zh ? "最终投资权重" : "Final weights"}</th></tr></thead><tbody>{evidence.targets.slice(-50).map((t, i) => <tr key={i}><td>{String(t.decision_session)}</td><td>{String(t.execution_session)}</td><td>{String(t.base_decision_session)}</td><td>{ratio(Number(t.exposure))}</td><td>{ratio(Number(t.cash_weight))}</td><td><code>{JSON.stringify(t.asset_weights)}</code></td></tr>)}</tbody></table><h3>{zh ? "基础目标与择时状态（最近 50 日）" : "Base targets and timing state (latest 50 days)"}</h3><table><thead><tr><th>{zh ? "决策日" : "Session"}</th><th>{zh ? "基础投资权重" : "Base weights"}</th><th>{zh ? "择时状态" : "Timing state"}</th><th>{zh ? "风险分位数" : "Risk percentile"}</th><th>{zh ? "历史样本数" : "Reference observations"}</th></tr></thead><tbody>{evidence.timing_trace.slice(-50).map((t, i) => <tr key={i}><td>{String(t.session_date).slice(0, 10)}</td><td><code>{JSON.stringify(t.base_asset_weights)}</code></td><td>{String(t.state ?? "—")}</td><td>{t.risk_percentile == null ? "—" : ratio(Number(t.risk_percentile))}</td><td>{String(t.reference_count ?? "—")}</td></tr>)}</tbody></table></section>;
}
