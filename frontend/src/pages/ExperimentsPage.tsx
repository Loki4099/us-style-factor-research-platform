import { usePreparation, EXPERIMENT_VIEW_KEY } from "../research/frameworkPreparation";
import { FRAMEWORK_SESSION_KEY, readFramework } from "../research/frameworkState";
import { ResearchWorkspacePage } from "./ResearchWorkspacePage";
import { FrameworkExperimentsPage } from "./FrameworkExperimentsPage";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router-dom";

import {
  api,
  type CurrentExperimentResult,
  type CurrentExperimentTask,
} from "../api/client";
import { ErrorState, LoadingState, QualityBadge } from "../components/QueryState";
import {
  readCurrentExperimentTaskId,
  readCurrentExperimentTasks,
  removeCurrentExperimentTask,
  selectCurrentExperimentTask,
  storeCurrentExperimentTask,
  type CurrentExperimentSessionTask,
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
  const preparation = usePreparation();
  const [params] = useSearchParams();
  useEffect(() => {
    if (params.has("configure")) sessionStorage.setItem(EXPERIMENT_VIEW_KEY, "configure");
    else if (params.has("framework_task")) sessionStorage.setItem(EXPERIMENT_VIEW_KEY, params.get("framework_task")!);
  }, [params]);
  if (!params.has("framework_task") && (params.has("experiment_task") || (!sessionStorage.getItem(FRAMEWORK_SESSION_KEY) && readCurrentExperimentTaskId()))) return <PreviousExperimentResults />;
  const preparing = preparation && preparation.status !== "submitted";
  const rememberedView = sessionStorage.getItem(EXPERIMENT_VIEW_KEY);
  const configure = params.has("configure") || (!params.has("framework_task") && rememberedView === "configure");
  const taskId = params.get("framework_task") ?? (!preparing && rememberedView !== "configure" ? rememberedView : null) ?? preparation?.taskId ?? (!preparing ? readFramework().taskIds.at(-1) : null);
  return taskId && !configure ? <FrameworkExperimentsPage selectedTaskId={taskId} /> : <ResearchWorkspacePage view="launch" />;
}

function PreviousExperimentResults() {
  const [searchParams, setSearchParams] = useSearchParams();
  const [sessionTasks, setSessionTasks] = useState(readCurrentExperimentTasks);
  const taskId = searchParams.get("experiment_task") ?? readCurrentExperimentTaskId();
  const backgroundIds = sessionTasks.filter(item => item.taskId !== taskId
    && (item.status === "queued" || item.status === "running")).map(item => item.taskId).sort();
  useQuery({
    queryKey: ["current", "background-experiment-status", backgroundIds],
    enabled: backgroundIds.length > 0,
    queryFn: async () => {
      const results = await Promise.allSettled(backgroundIds.map(id => api.currentExperimentTask(id)));
      for (const result of results) {
        if (result.status !== "fulfilled" || !result.value.snapshot) continue;
        const snapshot = result.value.snapshot;
        storeCurrentExperimentTask(snapshot.task_id, { status: snapshot.status,
          revision: snapshot.revision, submittedAt: snapshot.submitted_at }, { select: false });
      }
      setSessionTasks(readCurrentExperimentTasks());
      return results.length;
    },
    retry: false,
    refetchInterval: 5000,
  });
  const routeToTask = (nextTaskId: string | null) => {
    const next = new URLSearchParams(searchParams);
    if (nextTaskId) next.set("experiment_task", nextTaskId);
    else next.delete("experiment_task");
    setSearchParams(next, { replace: true });
  };
  const refreshTasks = (seenTaskId?: string) => {
    if (
      seenTaskId
      && new URLSearchParams(window.location.search).get("experiment_task") === seenTaskId
    ) selectCurrentExperimentTask(seenTaskId);
    setSessionTasks(readCurrentExperimentTasks());
  };
  const chooseTask = (nextTaskId: string) => {
    if (selectCurrentExperimentTask(nextTaskId)) {
      refreshTasks();
      routeToTask(nextTaskId);
    }
  };
  const forgetTask = (forgottenTaskId: string) => {
    const nextTaskId = removeCurrentExperimentTask(forgottenTaskId);
    refreshTasks();
    routeToTask(nextTaskId);
  };
  return taskId ? <CurrentExperimentTask
    key={taskId}
    taskId={taskId}
    sessionTasks={sessionTasks}
    onChooseTask={chooseTask}
    onTaskSeen={refreshTasks}
    onForgetTask={forgetTask}
  /> : <EmptyExperimentSession />;
}

function EmptyExperimentSession() {
  const { i18n } = useTranslation();
  const chinese = i18n.resolvedLanguage === "zh-CN";
  return <div className="page experiment-page">
    <header className="page-heading"><div>
      <p className="eyebrow">MIGRATORYBIRD / SESSION EXPERIMENT</p>
      <h1>{chinese ? "当前没有实验会话" : "No active experiment session"}</h1>
      <p>{chinese
        ? "实验草稿、运行状态和结果都只属于当前浏览器会话，不会写入长期实验历史。"
        : "Drafts, task state and results belong to this browser session and are not durable experiment history."}</p>
    </div><Link className="primary-button" to="/experiment-launch">
      {chinese ? "配置并运行实验" : "Configure an experiment"}
    </Link></header>
  </div>;
}

function CurrentExperimentTask({
  taskId,
  sessionTasks,
  onChooseTask,
  onTaskSeen,
  onForgetTask,
}: {
  taskId: string;
  sessionTasks: CurrentExperimentSessionTask[];
  onChooseTask: (taskId: string) => void;
  onTaskSeen: (taskId: string) => void;
  onForgetTask: (taskId: string) => void;
}) {
  const { i18n } = useTranslation();
  const chinese = i18n.resolvedLanguage === "zh-CN";
  const queryClient = useQueryClient();
  const [showDiagnostics, setShowDiagnostics] = useState(false);
  const etag = useRef<string | undefined>(undefined);
  const taskKey = ["current", "experiment-task", taskId] as const;
  const task = useQuery({
    queryKey: taskKey,
    queryFn: async () => {
      let poll = await api.currentExperimentTask(taskId, etag.current);
      let snapshot = poll.snapshot;
      if (!snapshot) {
        snapshot = queryClient.getQueryData<CurrentExperimentTask>(taskKey) ?? null;
        if (!snapshot) {
          poll = await api.currentExperimentTask(taskId);
          snapshot = poll.snapshot;
        }
      }
      etag.current = poll.etag ?? undefined;
      if (!snapshot) throw new Error("Experiment task returned no state");
      storeCurrentExperimentTask(snapshot.task_id, {
        status: snapshot.status,
        revision: snapshot.revision,
        submittedAt: snapshot.submitted_at,
      }, { select: false });
      onTaskSeen(snapshot.task_id);
      return snapshot;
    },
    retry: false,
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status === "completed" || status === "incomplete"
        || status === "failed" || status === "cancelled" ? false : 1_000;
    },
  });
  const detail = useQuery({
    queryKey: ["current", "experiment-task", taskId, "detail", task.data?.revision],
    queryFn: () => api.currentExperimentTaskDetail(taskId),
    enabled: showDiagnostics && task.data !== undefined,
    retry: false,
  });
  const result = useQuery({
    queryKey: ["current", "experiment-task", taskId, "result"],
    queryFn: () => api.currentExperimentResult(taskId),
    enabled: (task.data?.status === "completed" || task.data?.status === "incomplete")
      && task.data.result_available,
    retry: false,
  });
  const cancel = useMutation({
    mutationFn: () => api.cancelCurrentExperimentTask(taskId),
    onSuccess: (snapshot) => {
      etag.current = undefined;
      queryClient.setQueryData(taskKey, snapshot);
      storeCurrentExperimentTask(snapshot.task_id, {
        status: snapshot.status,
        revision: snapshot.revision,
        submittedAt: snapshot.submitted_at,
      }, { select: false });
      onTaskSeen(snapshot.task_id);
    },
  });
  const retryTask = useMutation({
    mutationFn: () => api.retryCurrentExperimentTask(taskId),
    onSuccess: (nextSnapshot) => {
      etag.current = undefined;
      queryClient.removeQueries({ queryKey: ["current", "experiment-task", taskId, "result"] });
      queryClient.removeQueries({ queryKey: ["current", "experiment-task", taskId, "detail"] });
      queryClient.setQueryData(taskKey, nextSnapshot);
      storeCurrentExperimentTask(nextSnapshot.task_id, {
        status: nextSnapshot.status,
        revision: nextSnapshot.revision,
        submittedAt: nextSnapshot.submitted_at,
      }, { select: false });
      onTaskSeen(nextSnapshot.task_id);
    },
  });
  const release = useMutation({
    mutationFn: () => api.releaseCurrentExperimentTask(taskId),
    onSuccess: () => {
      queryClient.removeQueries({ queryKey: ["current", "experiment-task", taskId] });
      onForgetTask(taskId);
    },
  });
  const snapshot = task.data;
  const terminal = snapshot?.status === "completed"
    || snapshot?.status === "incomplete"
    || snapshot?.status === "failed" || snapshot?.status === "cancelled";
  const progressState = snapshot?.status === "completed" ? "complete"
    : snapshot?.status === "incomplete" ? "incomplete"
      : snapshot?.status === "failed" || snapshot?.status === "cancelled" ? "stopped"
        : "running";
  const stageDiagnostics = detail.data?.stage_diagnostics ?? [];
  const activeStageFraction = snapshot && snapshot.current_stage_total_units > 0
    ? snapshot.current_stage_completed_units / snapshot.current_stage_total_units : 0;
  const percent = snapshot && snapshot.total_stage_count > 0
    ? Math.min(100, (snapshot.completed_stage_count
      + (snapshot.current_stage && activeStageFraction < 1 ? activeStageFraction : 0))
      / snapshot.total_stage_count * 100) : 0;
  const currentLabel = snapshot?.current_stage
    ? stageLabels[snapshot.current_stage]?.[chinese ? "zh" : "en"] ?? snapshot.current_stage
    : (chinese ? "等待后台调度" : "Waiting for the scheduler");

  return <div className="page experiment-page">
    <header className="page-heading"><div>
      <p className="eyebrow">MIGRATORYBIRD / SESSION EXPERIMENT</p>
      <h1>{chinese ? "当前实验运行" : "Current experiment run"}</h1>
      <p>{chinese
        ? "离开本页不会停止实验；再次进入时会从会话任务标识恢复同一个进度。"
        : "Leaving this page does not stop the run; returning restores the same task progress."}</p>
    </div></header>
    {sessionTasks.length > 1 ? <nav className="experiment-task-switcher"
      aria-label={chinese ? "当前浏览器会话任务" : "Browser session tasks"}>
      {sessionTasks.map((item) => <button
        type="button"
        className={item.taskId === taskId ? "active" : "secondary-button"}
        key={item.taskId}
        onClick={() => onChooseTask(item.taskId)}
      ><strong>{statusLabel(item.status, chinese)}</strong>
        <small>{item.taskId.slice(0, 8)} · r{item.revision}</small></button>)}
    </nav> : null}
    <section className="workspace-release-gate experiment-progress" role="status">
      {task.isLoading ? <LoadingState /> : null}
      {task.error ? <><ErrorState error={task.error} retry={() => void task.refetch()} />
        <button type="button" className="secondary-button" onClick={() => onForgetTask(taskId)}>
          {chinese ? "清除失效会话" : "Forget unavailable session"}
        </button></> : null}
      {snapshot ? <>
        <div className="experiment-progress-heading"><strong>{statusLabel(snapshot.status, chinese)}</strong>
          <span>{snapshot.completed_stage_count} / {snapshot.total_stage_count}</span></div>
        <div className={`experiment-progress-track ${progressState}`}
          role="progressbar" aria-label={chinese ? "实验阶段进度" : "Experiment stage progress"}
          aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(percent)}
          aria-valuetext={`${snapshot.completed_stage_count}/${snapshot.total_stage_count}`}>
          <i style={{ width: `${percent}%` }} />
        </div>
        <p className="experiment-progress-detail">{currentLabel}
          {snapshot.current_stage_total_units > 0
            ? ` · ${snapshot.current_stage_completed_units}/${snapshot.current_stage_total_units}` : ""}
          {snapshot.current_stage_elapsed_seconds == null
            ? "" : ` · ${formatDuration(snapshot.current_stage_elapsed_seconds)}`}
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
        {snapshot.status === "incomplete" ? <div className="graph-message" role="alert">
          <strong>{chinese ? "实验部分完成" : "Experiment partially completed"}</strong>
          <span>{chinese
            ? `${snapshot.successful_branch_count} 个分支成功，${snapshot.failed_branch_count} 个分支失败；成功结果仍可查看，但不能晋升为产品证据。`
            : `${snapshot.successful_branch_count} branches succeeded and ${snapshot.failed_branch_count} failed. Successful results remain visible but cannot be promoted to Product evidence.`}</span>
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
        <details className="experiment-diagnostics" onToggle={(event) => {
          setShowDiagnostics(event.currentTarget.open);
        }}>
          <summary>{chinese ? "阶段诊断" : "Stage diagnostics"}</summary>
          {detail.isLoading ? <LoadingState /> : null}
          {detail.error ? <ErrorState error={detail.error} retry={() => void detail.refetch()} /> : null}
          {stageDiagnostics.length ? <>
          <div className="experiment-diagnostic-grid">{stageDiagnostics.map((stage) =>
            <div key={stage.stage_key}><span>{stageLabels[stage.stage_key]?.[chinese ? "zh" : "en"] ?? stage.stage_key}</span>
              <strong>{formatDuration(stage.elapsed_seconds)}</strong>
              <small>{stage.completed_units}/{stage.total_units} · {stage.status}</small></div>)}</div>
          <p>{chinese ? "输入面板" : "Input bundle"}: {detail.data?.input_bundle_reused == null
            ? "—" : detail.data.input_bundle_reused ? (chinese ? "精确复用" : "exact reuse") : (chinese ? "重新装载" : "cold load")}
            {detail.data?.input_load_elapsed_seconds == null ? "" : ` · ${formatDuration(detail.data.input_load_elapsed_seconds)}`}</p>
          </> : null}
        </details>
        {cancel.error ? <ErrorState error={cancel.error} /> : null}
        {retryTask.error ? <ErrorState error={retryTask.error} /> : null}
        {release.error ? <ErrorState error={release.error} /> : null}
      </> : null}
    </section>
    {(snapshot?.status === "completed" || snapshot?.status === "incomplete")
      && snapshot.result_available ? <>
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
    incomplete: ["实验部分完成", "Experiment incomplete"],
    cancelled: ["实验已取消", "Experiment cancelled"],
  };
  return labels[status]?.[chinese ? 0 : 1] ?? status;
}

function safeFailure(summary: string, chinese: boolean) {
  const normalized = summary.split("\n", 1)[0].trim();
  if (normalized === "The experiment runtime recorded an internal error.") {
    return chinese ? "运行服务已记录内部错误，请修复后重新提交。" : normalized;
  }
  return normalized.includes("Traceback") || normalized.includes("File \"")
    || normalized.includes("/src/") || /[A-Za-z]:\\/.test(normalized)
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
  const [selectedRunId, setSelectedRunId] = useState(result.branches[0].experiment_run_id);
  const selectedBranch = result.branches.find(
    (branch) => branch.experiment_run_id === selectedRunId,
  ) ?? result.branches[0];
  const branchFailures = result.branch_failures ?? [];
  const incomplete = result.task_status === "incomplete";
  return <section className="catalog-section current-session-result">
    <div className="section-heading"><div><p className="eyebrow">SESSION RESULT / READ ONLY</p>
      <h2>{chinese ? "本次实验结果" : "Experiment result"}</h2>
      <p>{result.requested_start} → {result.requested_end} · {result.branches.length} {chinese ? "个频率/成本分支" : "schedule/cost branches"}</p>
    </div><QualityBadge state={result.quality.state} /></div>
    <div className={`experiment-result-outcome ${incomplete ? "incomplete" : "completed"}`}
      role={incomplete ? "alert" : "status"}>
      <strong>{incomplete
        ? (chinese ? "实验部分完成：成功结果仍然可读" : "Experiment incomplete: successful results remain readable")
        : (chinese ? "全部分支完成" : "All branches completed")}</strong>
      <span>{chinese
        ? `${result.branches.length} 个成功分支 · ${branchFailures.length} 个失败分支`
        : `${result.branches.length} successful branches · ${branchFailures.length} failed branches`}</span>
    </div>
    <div className="experiment-result-branch-tabs" role="tablist"
      aria-label={chinese ? "成功结果分支" : "Successful result branches"}>
      {result.branches.map((branch) => {
      const full = branch.windows.find((window) => window.window_key === "full_history");
      const selected = branch.experiment_run_id === selectedBranch.experiment_run_id;
      return <button type="button" role="tab" aria-selected={selected}
        className={selected ? "selected" : ""} key={branch.experiment_run_id}
        onClick={() => setSelectedRunId(branch.experiment_run_id)}>
        <span>{branch.schedule_key === "weekly" ? (chinese ? "周频" : "Weekly") : (chinese ? "月频" : "Monthly")}
          {" · "}{branch.cost_profile_key === "standard_10bps_per_side" ? "10 bps/side" : "20 bps/side"}</span>
        <strong>{branch.strategy_variant_key} / {branch.strategy_preset_key}</strong>
        <small>CAGR {ratio(sessionMetric(full, "strategy", "cagr"))}
          {" · "}{chinese ? "回撤" : "drawdown"} {ratio(sessionMetric(full, "strategy", "maximum_drawdown"))}</small>
      </button>;
    })}</div>
    <CurrentResultBranch branch={selectedBranch} chinese={chinese} />
    {branchFailures.length ? <section className="experiment-branch-failures" role="alert">
      <header><strong>{chinese ? "失败分支诊断" : "Failed branch diagnostics"}</strong>
        <span>{chinese ? "以下分支没有结果，不影响上方成功分支的查看。" : "These branches have no result and do not hide the successful branches above."}</span></header>
      {branchFailures.map((failure) => <article key={failure.cell_request_id}>
        <strong>{stageLabels[failure.stage_key]?.[chinese ? "zh" : "en"] ?? failure.stage_key}</strong>
        <span>{safeFailure(failure.summary, chinese)}</span>
        <small>{failure.error_type}{(failure.blocked_stages ?? []).length
          ? ` · ${chinese ? "后续未执行" : "blocked"}: ${(failure.blocked_stages ?? []).map((stage) => stageLabels[stage]?.[chinese ? "zh" : "en"] ?? stage).join(", ")}`
          : ""}</small>
      </article>)}
    </section> : null}
    {result.product_promotion_allowed
      ? <ProductPromotionPanel
        taskId={result.task_id}
        sourceBranch={selectedBranch}
        chinese={chinese}
      />
      : <aside className="experiment-product-gate blocked">
        <strong>{chinese ? "禁止晋升为 Product 证据" : "Product evidence promotion prohibited"}</strong>
        <p>{chinese
          ? "存在失败分支，本次结果不完整，不能作为 Product 晋升证据；释放会删除本次会话结果。"
          : "Failed branches make this result incomplete, so it cannot become Product evidence. Release deletes the session result."}</p>
      </aside>}
  </section>;
}

type ResultBranch = CurrentExperimentResult["branches"][number];
type ResultPoint = ResultBranch["series"][number];

function ProductPromotionPanel({
  taskId,
  sourceBranch,
  chinese,
}: {
  taskId: string;
  sourceBranch: ResultBranch;
  chinese: boolean;
}) {
  const [productKey, setProductKey] = useState("");
  const [displayName, setDisplayName] = useState("");
  const [description, setDescription] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const validKey = /^[a-z][a-z0-9_-]{2,95}$/.test(productKey);
  const promotion = useMutation({
    mutationFn: () => api.promoteExperimentToProduct(taskId, {
      source_experiment_run_id: sourceBranch.experiment_run_id,
      product_key: productKey,
      display_name: displayName.trim(),
      description: description.trim() || null,
      user_confirmation: true,
    }),
  });
  return <aside className="experiment-product-gate eligible">
    <strong>{chinese ? "将完整实验晋升为 Product" : "Promote complete experiment to Product"}</strong>
    <p>{chinese
      ? `当前选择：${sourceBranch.schedule_key === "weekly" ? "周频" : "月频"} · ${sourceBranch.strategy_variant_key}/${sourceBranch.strategy_preset_key}。晋升会同时冻结该配置的 10/20 bps 双成本完整证据。`
      : `Selected: ${sourceBranch.schedule_key} · ${sourceBranch.strategy_variant_key}/${sourceBranch.strategy_preset_key}. Promotion freezes the complete 10/20 bps evidence cohort together.`}</p>
    <form className="product-promotion-form" onSubmit={(event) => {
      event.preventDefault();
      if (validKey && displayName.trim() && confirmed) promotion.mutate();
    }}>
      <label><span>{chinese ? "Product 标识" : "Product key"}</span>
        <input
          value={productKey}
          pattern="[a-z][a-z0-9_-]{2,95}"
          maxLength={96}
          required
          placeholder="weekly_momentum"
          onChange={(event) => setProductKey(event.target.value)}
        />
        <small>{chinese ? "稳定且不可变：小写字母开头，仅限字母、数字、_、-。" : "Stable and immutable: lowercase letters, digits, _ and -."}</small>
      </label>
      <label><span>{chinese ? "显示名称" : "Display name"}</span>
        <input
          value={displayName}
          maxLength={240}
          required
          onChange={(event) => setDisplayName(event.target.value)}
        />
      </label>
      <label className="wide"><span>{chinese ? "说明（可选）" : "Description (optional)"}</span>
        <textarea
          value={description}
          maxLength={4000}
          rows={3}
          onChange={(event) => setDescription(event.target.value)}
        />
      </label>
      <label className="product-promotion-confirm wide">
        <input
          type="checkbox"
          checked={confirmed}
          onChange={(event) => setConfirmed(event.target.checked)}
        />
        <span>{chinese
          ? "我确认把所选策略与调仓频率的完整研究证据永久复制到 Product。"
          : "I confirm copying this strategy and schedule's complete research evidence into durable Product ownership."}</span>
      </label>
      <button
        type="submit"
        disabled={!validKey || !displayName.trim() || !confirmed || promotion.isPending}
      >{promotion.isPending
        ? (chinese ? "正在晋升…" : "Promoting…")
        : (chinese ? "晋升为 Product" : "Promote to Product")}</button>
    </form>
    {promotion.error ? <ErrorState error={promotion.error} /> : null}
    {promotion.data ? <div className="product-promotion-success" role="status">
      <strong>{promotion.data.reused
        ? (chinese ? "已复用相同 Product 版本" : "Identical Product version reused")
        : (chinese ? "Product 版本已创建" : "Product version created")}</strong>
      <span>{promotion.data.product_key} · v{promotion.data.version_number}</span>
      <code>{promotion.data.product_version_id}</code>
      {promotion.data.warning_codes?.length ? <small>{chinese ? "永久警告" : "Permanent warnings"}: {promotion.data.warning_codes.join(", ")}</small> : null}
      <p>{chinese
        ? "研究证据现已由 Product 持有，可以安全释放当前实验会话。"
        : "The evidence is now Product-owned; this experiment session can be released safely."}</p>
    </div> : null}
  </aside>;
}

function CurrentResultBranch({ branch, chinese }: { branch: ResultBranch; chinese: boolean }) {
  const full = branch.windows.find((window) => window.window_key === "full_history");
  const finalPoint = branch.series.at(-1);
  const unavailableMetrics = branch.windows.flatMap((window) => (window.metrics ?? [])
    .filter((metric) => metric.value == null && metric.reason_code)
    .map((metric) => ({ windowKey: window.window_key, ...metric })));
  return <article className="experiment-result-detail" role="tabpanel">
    <header><div>
      <p className="eyebrow">{branch.schedule_key.toUpperCase()} / {branch.cost_profile_key}</p>
      <h3>{branch.strategy_variant_key} / {branch.strategy_preset_key}</h3>
      <code>{branch.model_member_id}</code>
    </div><span className="experiment-branch-quality">{branch.quality_status}</span></header>
    {branch.timing && <p>{chinese ? "市场择时" : "Market timing"}: {branch.timing.method_key} · {branch.timing.factor_definition_id} · {branch.timing.anchor_security} · {branch.timing.decision_count} {chinese ? "次目标调整" : "target adjustments"}</p>}
    <div className="result-metric-grid">
      <SessionMetric label="CAGR" value={ratio(sessionMetric(full, "strategy", "cagr"))} />
      <SessionMetric label={chinese ? "基准年化" : "Benchmark CAGR"} value={ratio(sessionMetric(full, "benchmark", "cagr"))} />
      <SessionMetric label={chinese ? "相对年化" : "Relative CAGR"} value={ratio(sessionMetric(full, "relative", "cagr_spread"))} />
      <SessionMetric label="Sharpe" value={decimal(sessionMetric(full, "strategy", "sharpe_ratio"))} />
      <SessionMetric label={chinese ? "最大回撤" : "Maximum drawdown"} value={ratio(sessionMetric(full, "strategy", "maximum_drawdown"))} />
      <SessionMetric label={chinese ? "期末净值" : "Terminal NAV"} value={decimal(finalPoint?.net_nav)} />
    </div>
    <ResultCharts branch={branch} chinese={chinese} />
    <div className="experiment-result-execution">
      <span>{branch.execution_stats.session_count.toLocaleString()} {chinese ? "个交易日" : "sessions"}</span>
      <span>{branch.execution_stats.decision_count.toLocaleString()} {chinese ? "次决策" : "decisions"}</span>
      <span>{branch.execution_stats.trade_count.toLocaleString()} {chinese ? "笔成交" : "trades"}</span>
      <span>{branch.execution_stats.unique_traded_security_count.toLocaleString()} {chinese ? "只成交资产" : "traded securities"}</span>
      <span>{branch.returned_path_points.toLocaleString()} / {branch.total_path_points.toLocaleString()} {chinese ? "个曲线点" : "path points"}</span>
      <span>{chinese ? "输入面板" : "input panel"}: {branch.execution_stats.input_panel_reused ? (chinese ? "复用" : "reused") : (chinese ? "新建" : "fresh")}</span>
      <span>{chinese ? "毛收益路径" : "gross path"}: {branch.execution_stats.gross_path_reused ? (chinese ? "复用" : "reused") : (chinese ? "新建" : "fresh")}</span>
    </div>
    <ResultWindows branch={branch} chinese={chinese} />
    {unavailableMetrics.length ? <details className="experiment-metric-notices">
      <summary>{chinese ? "未定义指标原因" : "Undefined metric reasons"}</summary>
      {unavailableMetrics.map((metric) => <p key={`${metric.windowKey}-${metric.scope}-${metric.metric_key}`}>
        <strong>{metric.windowKey} · {metric.scope}.{metric.metric_key}</strong>
        <code>{metric.reason_code}</code>
      </p>)}
    </details> : null}
  </article>;
}

function ResultCharts({ branch, chinese }: { branch: ResultBranch; chinese: boolean }) {
  const navValues = branch.series.flatMap((point) => [
    point.net_nav,
    point.gross_nav,
    point.benchmark_nav,
  ]);
  const navRange: [number, number] = [Math.min(...navValues), Math.max(...navValues)];
  const drawdownRange: [number, number] = [
    Math.min(...branch.series.map((point) => point.drawdown)),
    0,
  ];
  return <div className="experiment-chart-grid">
    <figure className="experiment-chart result-nav-chart">
      <figcaption><strong>{chinese ? "净值路径" : "NAV path"}</strong>
        <span>{chinese ? "净值 / 毛值 / 基准" : "net / gross / benchmark"}</span></figcaption>
      <svg viewBox="0 0 100 48" role="img" aria-label={chinese ? "净值、毛值和基准净值曲线" : "Net, gross and benchmark NAV paths"}>
        <polyline points={chartPoints(branch.series, (point) => point.net_nav, navRange)} />
        <polyline className="series-1" points={chartPoints(branch.series, (point) => point.benchmark_nav, navRange)} />
        <polyline className="series-2" points={chartPoints(branch.series, (point) => point.gross_nav, navRange)} />
      </svg>
      <footer><span>{branch.series[0].session_date}</span><span>{branch.series.at(-1)?.session_date}</span></footer>
    </figure>
    <figure className="experiment-chart result-drawdown-chart">
      <figcaption><strong>{chinese ? "净值回撤" : "Net drawdown"}</strong>
        <span>{ratio(drawdownRange[0])}</span></figcaption>
      <svg viewBox="0 0 100 48" role="img" aria-label={chinese ? "净值回撤曲线" : "Net drawdown path"}>
        <polyline points={chartPoints(branch.series, (point) => point.drawdown, drawdownRange)} />
      </svg>
      <footer><span>{branch.series[0].session_date}</span><span>{branch.series.at(-1)?.session_date}</span></footer>
    </figure>
  </div>;
}

function chartPoints(
  series: ResultPoint[],
  value: (point: ResultPoint) => number,
  [minimum, maximum]: [number, number],
) {
  const span = maximum - minimum || 1;
  const firstTime = Date.parse(series[0].session_date);
  const horizontal = Math.max(1, Date.parse(series.at(-1)?.session_date ?? "") - firstTime);
  return series.map((point) => {
    const x = (Date.parse(point.session_date) - firstTime) / horizontal * 100;
    const y = 4 + (maximum - value(point)) / span * 40;
    return `${x.toFixed(3)},${y.toFixed(3)}`;
  }).join(" ");
}

function ResultWindows({ branch, chinese }: { branch: ResultBranch; chinese: boolean }) {
  const labels: Record<string, [string, string]> = {
    full_history: ["全区间", "Full history"],
    trailing_10_years: ["近 10 年", "Trailing 10 years"],
    trailing_4_years: ["近 4 年", "Trailing 4 years"],
    trailing_1_year: ["近 1 年", "Trailing 1 year"],
  };
  return <section className="experiment-result-windows">
    <h4>{chinese ? "评价窗口" : "Evaluation windows"}</h4>
    <div>{branch.windows.map((window) => <article key={window.window_key}
      className={window.availability_status}>
      <header><strong>{labels[window.window_key]?.[chinese ? 0 : 1] ?? window.window_key}</strong>
        <span>{window.availability_status === "eligible"
          ? `${window.observation_count.toLocaleString()} ${chinese ? "个观测" : "observations"}`
          : (chinese ? "不可评价" : "excluded")}</span></header>
      {window.availability_status === "eligible" ? <div className="result-window-metrics">
        <SessionMetric label="CAGR" value={ratio(sessionMetric(window, "strategy", "cagr"))} />
        <SessionMetric label="Benchmark CAGR" value={ratio(sessionMetric(window, "benchmark", "cagr"))} />
        <SessionMetric label="Sharpe" value={decimal(sessionMetric(window, "strategy", "sharpe_ratio"))} />
        <SessionMetric label={chinese ? "最大回撤" : "Max drawdown"} value={ratio(sessionMetric(window, "strategy", "maximum_drawdown"))} />
      </div> : <p>{window.exclusion_reason ?? (chinese ? "观测不足" : "Insufficient observations")}</p>}
    </article>)}</div>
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
