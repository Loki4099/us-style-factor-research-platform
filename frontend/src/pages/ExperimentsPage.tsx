import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router-dom";

import { api, type CurrentExperimentResult } from "../api/client";
import { ErrorState, LoadingState, QualityBadge } from "../components/QueryState";
import {
  clearCurrentExperimentTaskId,
  readCurrentExperimentTaskId,
  storeCurrentExperimentTaskId,
} from "../experiment/session";

const stageLabels: Record<string, { zh: string; en: string }> = {
  resolve_inputs: { zh: "解析输入", en: "Resolve inputs" },
  resolve_window: { zh: "解析回测窗口", en: "Resolve window" },
  resolve_or_materialize_factors: { zh: "复用或计算因子", en: "Resolve or compute factors" },
  materialize_signals: { zh: "生成信号", en: "Materialize signals" },
  assemble_training_context: { zh: "组装训练上下文", en: "Assemble training context" },
  train_and_score_daily_model: { zh: "训练并生成日频分数", en: "Train and score daily model" },
  sample_decision_schedule: { zh: "生成调仓日程", en: "Build decision schedules" },
  build_strategy_targets: { zh: "生成策略目标", en: "Build strategy targets" },
  simulate_backtest: { zh: "模拟回测", en: "Simulate backtest" },
  evaluate_results: { zh: "评价结果", en: "Evaluate results" },
};

const ratio = (value: number | null | undefined) => value == null ? "—" :
  new Intl.NumberFormat(undefined, { style: "percent", maximumFractionDigits: 2 }).format(value);
const decimal = (value: number | null | undefined) => value == null ? "—" :
  new Intl.NumberFormat(undefined, { maximumFractionDigits: 3 }).format(value);

export function ExperimentsPage() {
  const [searchParams] = useSearchParams();
  const taskId = searchParams.get("experiment_task") ?? readCurrentExperimentTaskId();
  return taskId ? <CurrentExperimentTask taskId={taskId} /> : <EmptyExperimentSession />;
}

function EmptyExperimentSession() {
  const { i18n } = useTranslation();
  const chinese = i18n.resolvedLanguage === "zh-CN";
  return <div className="page experiment-page">
    <header className="page-heading"><div>
      <p className="eyebrow">MIGRATORYBIRD V0.24 / SESSION EXPERIMENT</p>
      <h1>{chinese ? "当前没有实验会话" : "No active experiment session"}</h1>
      <p>{chinese
        ? "实验草稿、运行状态和结果都只属于当前浏览器会话，不会写入长期实验历史。"
        : "Drafts, task state and results belong to this browser session and are not durable experiment history."}</p>
    </div><Link className="primary-button" to="/experiment-launch">
      {chinese ? "配置并运行实验" : "Configure an experiment"}
    </Link></header>
  </div>;
}

function CurrentExperimentTask({ taskId }: { taskId: string }) {
  const { i18n } = useTranslation();
  const chinese = i18n.resolvedLanguage === "zh-CN";
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  useEffect(() => { storeCurrentExperimentTaskId(taskId); }, [taskId]);
  const task = useQuery({
    queryKey: ["current", "experiment-task", taskId],
    queryFn: () => api.currentExperimentTask(taskId),
    retry: false,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === "completed" || status === "failed" || status === "cancelled" ? false : 1_000;
    },
  });
  const result = useQuery({
    queryKey: ["current", "experiment-task", taskId, "result"],
    queryFn: () => api.currentExperimentResult(taskId),
    enabled: task.data?.status === "completed" && task.data.result_available,
    retry: false,
  });
  const cancel = useMutation({
    mutationFn: () => api.cancelCurrentExperimentTask(taskId),
    onSuccess: (snapshot) => queryClient.setQueryData(
      ["current", "experiment-task", taskId], snapshot,
    ),
  });
  const retryTask = useMutation({
    mutationFn: () => api.retryCurrentExperimentTask(taskId),
    onSuccess: (nextSnapshot) => {
      queryClient.removeQueries({ queryKey: ["current", "experiment-task", taskId, "result"] });
      queryClient.setQueryData(["current", "experiment-task", taskId], nextSnapshot);
    },
  });
  const clearRouteTask = () => {
    clearCurrentExperimentTaskId(taskId);
    const next = new URLSearchParams(searchParams);
    next.delete("experiment_task");
    setSearchParams(next, { replace: true });
  };
  const release = useMutation({
    mutationFn: () => api.releaseCurrentExperimentTask(taskId),
    onSuccess: () => {
      queryClient.removeQueries({ queryKey: ["current", "experiment-task", taskId] });
      clearRouteTask();
    },
  });
  const snapshot = task.data;
  const terminal = snapshot?.status === "completed"
    || snapshot?.status === "failed" || snapshot?.status === "cancelled";
  const stageDiagnostics = snapshot?.stage_diagnostics ?? [];
  const activeStage = stageDiagnostics.at(-1);
  const activeStageFraction = activeStage && activeStage.status === "running"
    ? activeStage.completed_units / activeStage.total_units : 0;
  const percent = snapshot && snapshot.total_stage_count > 0
    ? Math.min(100, (snapshot.completed_stage_count + activeStageFraction)
      / snapshot.total_stage_count * 100) : 0;
  const currentLabel = snapshot?.current_stage
    ? stageLabels[snapshot.current_stage]?.[chinese ? "zh" : "en"] ?? snapshot.current_stage
    : (chinese ? "等待后台调度" : "Waiting for the scheduler");

  return <div className="page experiment-page">
    <header className="page-heading"><div>
      <p className="eyebrow">MIGRATORYBIRD V0.24 / SESSION EXPERIMENT</p>
      <h1>{chinese ? "当前实验运行" : "Current experiment run"}</h1>
      <p>{chinese
        ? "离开本页不会停止实验；再次进入时会从会话任务标识恢复同一个进度。"
        : "Leaving this page does not stop the run; returning restores the same task progress."}</p>
    </div></header>
    <section className="workspace-release-gate experiment-progress" role="status">
      {task.isLoading ? <LoadingState /> : null}
      {task.error ? <><ErrorState error={task.error} retry={() => void task.refetch()} />
        <button type="button" className="secondary-button" onClick={clearRouteTask}>
          {chinese ? "清除失效会话" : "Forget unavailable session"}
        </button></> : null}
      {snapshot ? <>
        <div className="experiment-progress-heading"><strong>{statusLabel(snapshot.status, chinese)}</strong>
          <span>{snapshot.completed_stage_count} / {snapshot.total_stage_count}</span></div>
        <div className={`experiment-progress-track${terminal ? " complete" : " running"}`}
          role="progressbar" aria-label={chinese ? "实验阶段进度" : "Experiment stage progress"}
          aria-valuemin={0} aria-valuemax={snapshot.total_stage_count}
          aria-valuenow={snapshot.completed_stage_count}><i style={{ width: `${percent}%` }} /></div>
        <p className="experiment-progress-detail">{currentLabel}
          {activeStage ? ` · ${activeStage.completed_units}/${activeStage.total_units} · ${formatDuration(activeStage.elapsed_seconds)}` : ""}
          {` · ${chinese ? "尝试" : "attempt"} ${snapshot.attempt_count}/${snapshot.maximum_attempts}`}
          {` · revision ${snapshot.revision}`}</p>
        {snapshot.cancellation_requested ? <div className="graph-message" role="status">
          <strong>{chinese ? "正在安全取消" : "Safe cancellation requested"}</strong>
          <span>{chinese
            ? "当前计算单元结束后会在下一安全边界停止。"
            : "The run will stop at the next safe boundary after the current unit finishes."}</span>
        </div> : null}
        {snapshot.error_summary ? <div className="graph-message error" role="alert">
          <strong>{chinese ? "实验未完成" : "Experiment did not complete"}</strong>
          <span>{safeFailure(snapshot.error_summary, chinese)}</span>
          {snapshot.failure ? <small>{failureLabel(snapshot.failure.kind, chinese)}
            {snapshot.failure.stage_key ? ` · ${stageLabels[snapshot.failure.stage_key]?.[chinese ? "zh" : "en"] ?? snapshot.failure.stage_key}` : ""}
            {snapshot.failure.last_completed_stage ? ` · ${chinese ? "上一完成阶段" : "last completed"}: ${stageLabels[snapshot.failure.last_completed_stage]?.[chinese ? "zh" : "en"] ?? snapshot.failure.last_completed_stage}` : ""}</small> : null}
        </div> : null}
        <div className="ranking-actions">
          {!terminal ? <button type="button" disabled={cancel.isPending || snapshot.cancellation_requested}
            onClick={() => cancel.mutate()}>
            {chinese ? "取消实验" : "Cancel experiment"}</button> : null}
          {snapshot.retry_available ? <button type="button" disabled={retryTask.isPending}
            onClick={() => retryTask.mutate()}>{chinese ? "重试同一实验" : "Retry same experiment"}</button> : null}
          {terminal ? <button type="button" className="secondary-button" disabled={release.isPending}
            onClick={() => release.mutate()}>{chinese ? "释放本次会话" : "Release this session"}</button> : null}
        </div>
        {stageDiagnostics.length ? <details className="experiment-diagnostics">
          <summary>{chinese ? "阶段诊断" : "Stage diagnostics"}</summary>
          <div className="experiment-diagnostic-grid">{stageDiagnostics.map((stage) =>
            <div key={stage.stage_key}><span>{stageLabels[stage.stage_key]?.[chinese ? "zh" : "en"] ?? stage.stage_key}</span>
              <strong>{formatDuration(stage.elapsed_seconds)}</strong>
              <small>{stage.completed_units}/{stage.total_units} · {stage.status}</small></div>)}</div>
          <p>{chinese ? "输入面板" : "Input bundle"}: {snapshot.input_bundle_reused == null
            ? "—" : snapshot.input_bundle_reused ? (chinese ? "精确复用" : "exact reuse") : (chinese ? "重新装载" : "cold load")}
            {snapshot.input_load_elapsed_seconds == null ? "" : ` · ${formatDuration(snapshot.input_load_elapsed_seconds)}`}</p>
        </details> : null}
        {cancel.error ? <ErrorState error={cancel.error} /> : null}
        {retryTask.error ? <ErrorState error={retryTask.error} /> : null}
        {release.error ? <ErrorState error={release.error} /> : null}
      </> : null}
    </section>
    {snapshot?.status === "completed" && snapshot.result_available ? <>
      {result.isLoading ? <LoadingState /> : null}
      {result.error ? <ErrorState error={result.error} retry={() => void result.refetch()} /> : null}
      {result.data ? <CurrentSessionResult result={result.data} chinese={chinese} /> : null}
    </> : null}
  </div>;
}

function statusLabel(status: string, chinese: boolean) {
  const labels: Record<string, [string, string]> = {
    queued: ["实验已排队", "Experiment queued"], running: ["实验正在后台运行", "Experiment running"],
    completed: ["实验已完成", "Experiment complete"], failed: ["实验运行失败", "Experiment failed"],
    cancelled: ["实验已取消", "Experiment cancelled"],
  };
  return labels[status]?.[chinese ? 0 : 1] ?? status;
}

function safeFailure(summary: string, chinese: boolean) {
  const normalized = summary.split("\n", 1)[0].trim();
  return normalized.includes("Traceback") || normalized.includes("File \"") || /[A-Za-z]:\\/.test(normalized)
    ? (chinese ? "运行服务已记录内部错误，请修复后重新提交。" : "The runtime recorded an internal error. Repair it and resubmit.")
    : normalized.slice(0, 500);
}

function formatDuration(seconds: number) {
  if (seconds < 1) return `${Math.round(seconds * 1_000)} ms`;
  if (seconds < 60) return `${seconds.toFixed(1)} s`;
  return `${Math.floor(seconds / 60)}m ${Math.round(seconds % 60)}s`;
}

function failureLabel(kind: string, chinese: boolean) {
  const labels: Record<string, [string, string]> = {
    contract_validation: ["数据或契约校验失败（不可重试）", "Data or contract validation failure (not retryable)"],
    infrastructure: ["基础设施故障（可有限重试）", "Infrastructure failure (bounded retry available)"],
    runtime: ["运行逻辑失败（不可重试）", "Runtime logic failure (not retryable)"],
    internal: ["内部错误（不可重试）", "Internal failure (not retryable)"],
  };
  return labels[kind]?.[chinese ? 0 : 1] ?? kind;
}

function CurrentSessionResult({ result, chinese }: { result: CurrentExperimentResult; chinese: boolean }) {
  return <section className="catalog-section current-session-result">
    <div className="section-heading"><div><p className="eyebrow">V0.24 SESSION RESULT / READ ONLY</p>
      <h2>{chinese ? "本次实验结果" : "Experiment result"}</h2>
      <p>{result.requested_start} → {result.requested_end} · {result.branches.length} {chinese ? "个频率/成本分支" : "schedule/cost branches"}</p>
    </div><QualityBadge state={result.quality.state} /></div>
    <div className="review-grid">{result.branches.map((branch) => {
      const full = branch.windows.find((window) => window.window_key === "full_history");
      const finalPoint = branch.series.at(-1);
      return <article key={branch.experiment_run_id} className="current-session-result-card">
        <span>{branch.schedule_key === "weekly" ? (chinese ? "周频" : "Weekly") : (chinese ? "月频" : "Monthly")}
          {" · "}{branch.cost_profile_key === "standard_10bps_per_side" ? "10 bps/side" : "20 bps/side"}</span>
        <strong>{branch.strategy_variant_key} / {branch.strategy_preset_key}</strong>
        <code>{branch.model_member_id}</code>
        <div className="result-metric-grid">
          <SessionMetric label="CAGR" value={ratio(sessionMetric(full, "strategy", "cagr"))} />
          <SessionMetric label={chinese ? "SPY 年化" : "SPY CAGR"} value={ratio(sessionMetric(full, "benchmark", "cagr"))} />
          <SessionMetric label="Sharpe" value={decimal(sessionMetric(full, "strategy", "sharpe_ratio"))} />
          <SessionMetric label={chinese ? "最大回撤" : "Maximum drawdown"} value={ratio(sessionMetric(full, "strategy", "maximum_drawdown"))} />
          <SessionMetric label={chinese ? "期末净值" : "Terminal NAV"} value={decimal(finalPoint?.net_nav)} />
        </div>
        <small>{branch.execution_stats.session_count.toLocaleString()} {chinese ? "个交易日" : "sessions"}
          {" · "}{branch.execution_stats.decision_count.toLocaleString()} {chinese ? "次决策" : "decisions"}
          {" · "}{branch.execution_stats.trade_count.toLocaleString()} {chinese ? "笔成交" : "trades"}</small>
      </article>;
    })}</div>
    <p className="scope-note">{chinese
      ? "结果只属于当前会话；释放后从后端内存删除。产品晋升将在后续阶段单独实现。"
      : "Results belong only to this session and are removed from backend memory on release. Product promotion is deferred."}</p>
  </section>;
}

function sessionMetric(
  window: CurrentExperimentResult["branches"][number]["windows"][number] | undefined,
  scope: "strategy" | "benchmark" | "relative",
  metricKey: "cagr" | "cagr_spread" | "sharpe_ratio" | "maximum_drawdown",
) {
  return window?.metrics?.find((metric) => metric.scope === scope && metric.metric_key === metricKey)?.value ?? null;
}

function SessionMetric({ label, value }: { label: string; value: string }) {
  return <div><span>{label}</span><strong>{value}</strong></div>;
}
