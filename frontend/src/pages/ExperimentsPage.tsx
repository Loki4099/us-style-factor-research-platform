import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useSearchParams } from "react-router-dom";

import { api } from "../api/client";
import { ErrorState, LoadingState, QualityBadge } from "../components/QueryState";
import { experimentMethodInputs } from "../methodInputs";

const ratio = (value: number | null | undefined) => value == null ? "—" :
  new Intl.NumberFormat(undefined, { style: "percent", maximumFractionDigits: 2 }).format(value);
const decimal = (value: number | null | undefined) => value == null ? "—" :
  new Intl.NumberFormat(undefined, { maximumFractionDigits: 3 }).format(value);
type GraphSuiteRuntimeReadiness = Awaited<ReturnType<typeof api.graphSuiteRuntimeReadiness>>;
type GraphSuiteLaunchBatch = Awaited<ReturnType<typeof api.graphSuiteLaunchBatchStatus>>;

interface SuiteProgressData {
  status?: string;
  status_counts: Record<string, number>;
  total: number;
  terminal: number;
  complete: boolean;
}

function ExperimentFailure({
  code,
  summary,
  workKind,
  chinese,
}: {
  code?: string | null;
  summary?: string | null;
  workKind?: string | null;
  chinese: boolean;
}) {
  if (!code && !summary && !workKind) return null;
  const normalized = summary?.split("\n", 1)[0].trim();
  const exposesInternalDetail = Boolean(normalized && (
    normalized.includes("Traceback")
    || normalized.includes("File \"")
    || /[A-Za-z]:\\/.test(normalized)
    || normalized.includes("/src/")
  ));
  const safeSummary = normalized && !exposesInternalDetail
    ? normalized.slice(0, 500)
    : (chinese
      ? "运行服务已记录内部错误；请查看失败阶段并在修复后重新提交实验。"
      : "The runtime recorded an internal error. Review the failed stage and resubmit after repair.");
  return <div className="graph-message error experiment-failure" role="alert">
    <strong>{chinese ? "实验未完成" : "Experiment did not complete"}</strong>
    <span>{safeSummary}</span>
    <small>{[
      workKind ? `${chinese ? "失败阶段" : "Failed stage"}: ${workKind}` : null,
      code ? `${chinese ? "错误代码" : "Error code"}: ${code}` : null,
    ].filter(Boolean).join(" · ")}</small>
  </div>;
}

function SuiteProgress({ suite, chinese }: { suite: SuiteProgressData; chinese: boolean }) {
  if (suite.status === "not_started") {
    return <div className="experiment-not-started" role="status">
      <strong>{chinese ? "实验已提交，正在等待运行计划" : "Experiment submitted; waiting for its runtime plan"}</strong>
      <p>{chinese ? "持久运行服务会继续创建计划和工作项；关闭浏览器不会中断处理，本页面会自动刷新。" : "The durable runtime will create the plan and work items. Closing the browser does not interrupt processing, and this page refreshes automatically."}</p>
    </div>;
  }
  const completed = suite.status_counts.completed ?? suite.status_counts.accepted ?? 0;
  const failed = suite.status_counts.failed ?? 0;
  const cancelled = suite.status_counts.cancelled ?? 0;
  const running = suite.status_counts.running ?? 0;
  const queued = suite.status_counts.queued ?? 0;
  const percent = suite.total > 0 ? Math.min(100, suite.terminal / suite.total * 100) : 0;
  const title = suite.status === "materializing"
    ? (chinese ? "正在准备加工结果" : "Materializing processing outputs")
    : suite.complete
    ? failed > 0
      ? (chinese ? "实验运行失败" : "Experiment failed")
      : (chinese ? "实验计算已完成" : "Experiment complete")
    : running > 0
      ? (chinese ? "实验正在计算" : "Experiment running")
      : (chinese ? "实验已排队" : "Experiment queued");
  return <>
    <div className="experiment-progress-heading"><strong>{title}</strong><span>{suite.terminal} / {suite.total}</span></div>
    <div
      className={`experiment-progress-track${suite.complete ? " complete" : " running"}`}
      role="progressbar"
      aria-label={chinese ? "回测进度" : "Backtest progress"}
      aria-valuemin={0}
      aria-valuemax={suite.total}
      aria-valuenow={suite.terminal}
    ><i style={{ width: `${percent}%` }} /></div>
    <p className="experiment-progress-detail">
      {chinese
        ? `完成 ${completed} · 运行中 ${running} · 排队 ${queued} · 失败 ${failed} · 取消 ${cancelled}`
        : `Completed ${completed} · Running ${running} · Queued ${queued} · Failed ${failed} · Cancelled ${cancelled}`}
    </p>
  </>;
}

function SuiteRuntimeStatus({
  readiness,
  loading,
  queryError,
  chinese,
}: {
  readiness: GraphSuiteRuntimeReadiness | null;
  loading: boolean;
  queryError: string | null;
  chinese: boolean;
}) {
  if (loading && !readiness) {
    return <div className="graph-message" role="status">
      <strong>{chinese ? "正在检查回测运行服务" : "Checking the backtest runtime"}</strong>
    </div>;
  }
  if (queryError) {
    return <div className="graph-message error" role="alert">
      <strong>{chinese ? "无法确认回测运行服务状态" : "Unable to confirm the backtest runtime status"}</strong>
      <span>{queryError}</span>
    </div>;
  }
  if (!readiness) return null;

  const heartbeat = readiness.heartbeat_at
    ? new Intl.DateTimeFormat(chinese ? "zh-CN" : "en", {
      dateStyle: "medium",
      timeStyle: "medium",
    }).format(new Date(readiness.heartbeat_at))
    : null;
  const title = readiness.state === "working"
    ? (chinese ? "运行服务正在处理实验" : "The runtime is processing the experiment")
    : readiness.state === "ready"
      ? (chinese ? "运行服务在线，正在等待工作" : "The runtime is online and awaiting work")
      : readiness.state === "error"
        ? (chinese ? "回测运行服务异常，实验暂时无法继续" : "The backtest runtime failed; the experiment cannot continue")
        : readiness.state === "stale"
          ? (chinese ? "运行服务心跳已过期，无法确认实验是否仍在处理" : "The runtime heartbeat is stale; processing cannot be confirmed")
          : readiness.state === "stopped"
            ? (chinese ? "回测运行服务已停止" : "The backtest runtime has stopped")
            : (chinese ? "未检测到回测运行服务" : "No backtest runtime was detected");
  const detail = readiness.error_summary
    ?? (readiness.state === "stale" && heartbeat
      ? `${chinese ? "最后心跳" : "Last heartbeat"}: ${heartbeat}`
      : `${chinese ? "当前状态" : "Current state"}: suite_worker.${readiness.state}`);

  return <div
    className={`graph-message ${readiness.ready ? "success" : "error"}`}
    role={readiness.ready ? "status" : "alert"}
  >
    <strong>{title}</strong>
    <span>{detail}</span>
  </div>;
}

export function ExperimentsPage() {
  const [searchParams] = useSearchParams();
  const launchBatchId = searchParams.get("launch_batch") ?? "";
  const graphSuiteId = searchParams.get("graph_suite") ?? "";
  if (launchBatchId) return <CurrentLaunchBatchExperiment batchId={launchBatchId} />;
  if (graphSuiteId) return <CurrentGraphSuiteExperiment suiteId={graphSuiteId} />;
  return <CurrentExperimentIndex />;
}

function CurrentLaunchBatchExperiment({ batchId }: { batchId: string }) {
  const { i18n } = useTranslation();
  const chinese = i18n.resolvedLanguage === "zh-CN";
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const batch = useQuery({
    queryKey: ["current", "graph-suite-launch-batch", batchId],
    queryFn: () => api.graphSuiteLaunchBatchStatus(batchId),
    refetchInterval: (query) => query.state.data?.status === "completed"
      || query.state.data?.status === "failed"
      || query.state.data?.status === "cancelled"
      ? false
      : 2_000,
  });
  const batchTerminal = batch.data?.status === "completed"
    || batch.data?.status === "failed"
    || batch.data?.status === "cancelled";
  const runtimeReadiness = useQuery({
    queryKey: ["current", "graph-suite-runtime", "readiness"],
    queryFn: api.graphSuiteRuntimeReadiness,
    enabled: Boolean(batch.data) && !batchTerminal,
    refetchInterval: !batchTerminal ? 2_000 : false,
    retry: false,
  });
  const rerun = useMutation({
    mutationFn: () => api.rerunGraphSuiteLaunchBatch(batchId),
    onSuccess: async (replacement) => {
      await queryClient.invalidateQueries({ queryKey: ["current-graph-draft"] });
      await queryClient.invalidateQueries({ queryKey: ["current", "graph-suites"] });
      const next = new URLSearchParams(searchParams);
      next.delete("graph_suite");
      next.set("launch_batch", replacement.suite_launch_batch_id);
      next.set("contract", "v0.23");
      setSearchParams(next, { replace: true });
    },
  });
  return <div className="page experiment-page">
    <header className="page-heading"><div>
      <p className="eyebrow">V0.23 CONTROLLED LAUNCH BATCH / FREQUENCY-SPECIFIC SUITES</p>
      <h1>{chinese ? "周频与月频实验批次" : "Weekly and monthly experiment batch"}</h1>
      <p>{chinese
        ? "两个频率使用同一源修订，分别编译为独立研究图、Suite 和排行榜成员。高内存任务由运行服务串行处理。"
        : "Both frequencies share one source revision but compile into independent graphs, Suites, and leaderboard members. The runtime processes memory-intensive work serially."}</p>
    </div><Link className="arrow-link" to="/experiments">{chinese ? "打开实验首页" : "Open experiment home"} →</Link></header>
    {batch.isLoading && <LoadingState />}
    {batch.error && <ErrorState error={batch.error} retry={() => void batch.refetch()} />}
    {batch.data && <>
      <section className="catalog-section launch-batch-summary">
        <div className="section-heading"><div><p className="eyebrow">BATCH / {batch.data.status}</p><h2>{chinese ? "双频运行进度" : "Frequency-specific progress"}</h2></div><QualityBadge state={batch.data.status === "failed" ? "error" : batch.data.quality.state} /></div>
        <ExperimentFailure code={batch.data.failure_code} summary={batch.data.failure_summary} chinese={chinese} />
        {(batch.data.status === "failed" || batch.data.status === "cancelled") && <div className="graph-message error">
          <strong>{chinese ? "修复后按原配置重新运行" : "Rerun the repaired system with the same configuration"}</strong>
          <span>{chinese
            ? "系统会关闭并回收这次未晋升为 Product 的失败实验，保留资产、因子、聚合和策略配置，然后创建一次全新的运行。"
            : "The failed, unpromoted experiment is closed and reclaimed. Its assets, factors, aggregation, and strategy are copied into one fresh run."}</span>
          <button type="button" disabled={rerun.isPending} onClick={() => rerun.mutate()}>
            {rerun.isPending ? (chinese ? "正在重新创建实验…" : "Creating fresh run…") : (chinese ? "按原配置重新运行" : "Rerun same configuration")}
          </button>
        </div>}
        {rerun.error && <ErrorState error={rerun.error} />}
        <div className="launch-batch-children">
          {batch.data.children.map((child) => <LaunchBatchChildCard
            key={child.frequency}
            child={child}
            chinese={chinese}
          />)}
        </div>
      </section>
      {!batchTerminal && <SuiteRuntimeStatus
        readiness={runtimeReadiness.data ?? null}
        loading={runtimeReadiness.isLoading}
        queryError={runtimeReadiness.error instanceof Error
          ? runtimeReadiness.error.message
          : null}
        chinese={chinese}
      />}
      {batch.data.status === "completed" && <LaunchBatchResults children={batch.data.children} chinese={chinese} />}
    </>}
  </div>;
}

function LaunchBatchChildCard({ child, chinese }: {
  child: GraphSuiteLaunchBatch["children"][number];
  chinese: boolean;
}) {
  return <article className="launch-batch-child">
    <header><div><p className="eyebrow">{child.frequency}</p><h3>{child.frequency === "weekly"
      ? (chinese ? "周频实验" : "Weekly experiment")
      : (chinese ? "月频实验" : "Monthly experiment")}</h3></div>
      {child.research_suite_id && <Link className="arrow-link" to={`/experiments?graph_suite=${encodeURIComponent(child.research_suite_id)}&contract=v0.23`}>{chinese ? "查看独立运行" : "Open Suite"} →</Link>}
    </header>
    <SuiteProgress suite={{
      status: child.status,
      status_counts: child.status_counts ?? {},
      total: child.total,
      terminal: child.terminal,
      complete: child.complete,
    }} chinese={chinese} />
    <ExperimentFailure
      code={child.failure_code}
      summary={child.failure_summary}
      workKind={child.stage}
      chinese={chinese}
    />
  </article>;
}

function RankingFinalizationEmpty({ outcome, reasonCodes, chinese }: {
  outcome?: "published" | "not_rankable" | "absent" | "not_ready" | "conflict" | null;
  reasonCodes?: string[];
  chinese: boolean;
}) {
  return <div className="factor-empty-note"><strong>{outcome === "not_rankable"
    ? (chinese ? "本次实验没有可排名结果" : "This experiment has no rankable results")
    : outcome === "conflict"
      ? (chinese ? "排行榜作用域冲突" : "Leaderboard scope conflict")
      : outcome === "absent"
        ? (chinese ? "该频率尚无已冻结排行榜" : "No frozen leaderboard exists for this frequency")
        : (chinese ? "实验已结束，但排行榜尚未完成冻结" : "The experiment ended before its leaderboard was finalized")}</strong>{reasonCodes?.length ? <p>{reasonCodes.join(" · ")}</p> : null}</div>;
}

function LaunchBatchResults({ children, chinese }: {
  children: GraphSuiteLaunchBatch["children"];
  chinese: boolean;
}) {
  return <div className="launch-batch-results">{children.map((child) => child.research_suite_id
    ? <div className="launch-batch-frequency-results" key={child.research_suite_id}>
        <h2>{child.frequency === "weekly" ? (chinese ? "本批次周频结果" : "This batch: weekly results") : (chinese ? "本批次月频结果" : "This batch: monthly results")}</h2>
        {child.ranking_publication_outcome === "published" && child.ranking_cohort_release_id
          ? <CurrentLeaderboard chinese={chinese} rankingReleaseId={child.ranking_cohort_release_id} researchSuiteId={child.research_suite_id} frequency={child.frequency} returnScope={{ suite: child.research_suite_id }} />
          : <RankingFinalizationEmpty outcome={child.ranking_publication_outcome} reasonCodes={child.ranking_reason_codes} chinese={chinese} />}
      </div>
    : null)}</div>;
}

function CurrentExperimentIndex() {
  const { i18n } = useTranslation();
  const chinese = i18n.resolvedLanguage === "zh-CN";
  const [searchParams] = useSearchParams();
  const requestedFrequency = searchParams.get("frequency");
  const [frequency, setFrequency] = useState<"weekly" | "monthly">(
    requestedFrequency === "monthly" ? "monthly" : "weekly",
  );
  const scope = useQuery({
    queryKey: ["current", "experiment-ranking-scope"],
    queryFn: api.currentExperimentRankingScope,
    retry: false,
  });
  const selected = scope.data?.[frequency];
  const returnedRelease = searchParams.get("release");
  const returnedSuite = searchParams.get("suite") ?? undefined;
  const returnedScopeActive = Boolean(returnedRelease && requestedFrequency === frequency);
  const rankingReleaseId = returnedScopeActive ? returnedRelease : selected?.ranking_cohort_release_id;
  const researchSuiteId = returnedScopeActive ? returnedSuite : selected?.research_suite_id ?? undefined;

  return <div className="page experiment-page">
    <header className="page-heading"><div><p className="eyebrow">V0.23 RANKING COHORT / PORTFOLIO CELLS</p><h1>{chinese ? "实验排行榜" : "Experiment leaderboard"}</h1><p>{chinese ? "首页只显示当前研究轮次中由服务器冻结的排行榜；运行队列和历史统一在运行页查看。" : "The home page shows only the server-frozen leaderboard for the current research round. Runs and history live on the Runs page."}</p></div></header>
    <nav className="product-tabs" aria-label={chinese ? "实验页面" : "Experiment views"}><span className="active">{chinese ? "当前排行榜" : "Current leaderboard"}</span><Link to="/runs">{chinese ? "运行与历史" : "Runs & history"}</Link></nav>
    <nav className="frequency-tabs" aria-label={chinese ? "实验频率" : "Experiment frequency"}>{(["weekly", "monthly"] as const).map((item) => <button type="button" key={item} className={frequency === item ? "active" : ""} onClick={() => setFrequency(item)}>{item === "weekly" ? (chinese ? "周频" : "Weekly") : (chinese ? "月频" : "Monthly")}</button>)}</nav>
    {scope.isLoading && <LoadingState />}
    {scope.error && <ErrorState error={scope.error} retry={() => void scope.refetch()} />}
    {(returnedScopeActive || selected?.publication_outcome === "published") && rankingReleaseId
      ? <CurrentLeaderboard chinese={chinese} frequency={frequency} rankingReleaseId={rankingReleaseId} researchSuiteId={researchSuiteId} returnScope={{ round: scope.data?.research_round_id ?? undefined, batch: selected?.suite_launch_batch_id ?? undefined, suite: selected?.research_suite_id ?? undefined }} />
      : scope.data && <><RankingFinalizationEmpty outcome={selected?.publication_outcome} reasonCodes={selected?.reason_codes} chinese={chinese} /><Link className="arrow-link" to="/runs">{chinese ? "查看运行与历史" : "Open runs and history"} →</Link></>}
  </div>;
}

function CurrentLeaderboard({ chinese, rankingReleaseId, frequency, researchSuiteId, returnScope }: {
  chinese: boolean;
  rankingReleaseId: string;
  frequency: "weekly" | "monthly";
  researchSuiteId?: string;
  returnScope?: { round?: string; batch?: string; suite?: string };
}) {
  const [sort, setSort] = useState<"sharpe_ratio" | "cagr" | "cagr_spread" | "maximum_drawdown">("sharpe_ratio");
  const leaderboard = useQuery({
    queryKey: ["current", "experiment-leaderboard", rankingReleaseId, researchSuiteId, frequency, sort],
    queryFn: () => api.currentExperimentLeaderboard({ rankingCohortReleaseId: rankingReleaseId, researchSuiteId, frequency, sort }),
    retry: false,
  });
  return <section className="catalog-section current-leaderboard">
    <div className="section-heading"><div><p className="eyebrow">STRICT COMPARISON / ONE CELL PER ROW</p><h2>{chinese ? "统一实验环境排行榜" : "Frozen-environment leaderboard"}</h2><p>{chinese ? "周频与月频永不混排；年化超额严格等于策略 CAGR 减 SPY CAGR。" : "Weekly and monthly results never mix. Annualized excess is strategy CAGR minus SPY CAGR."}</p></div><div className="experiment-filters"><label className="experiment-filter">{chinese ? "排序" : "Sort"}<select value={sort} onChange={(event) => setSort(event.target.value as typeof sort)}><option value="sharpe_ratio">Sharpe</option><option value="cagr">CAGR</option><option value="cagr_spread">{chinese ? "年化超额" : "Annualized excess"}</option><option value="maximum_drawdown">{chinese ? "最大回撤" : "Maximum drawdown"}</option></select></label></div></div>
    {leaderboard.isLoading && <LoadingState />}
    {leaderboard.error && <ErrorState error={leaderboard.error} retry={() => void leaderboard.refetch()} />}
    {leaderboard.data && <>
      {leaderboard.data.comparison_context && <div className="scope-strip experiment-scope-strip"><div><span>{chinese ? "评价区间" : "Evaluation"}</span><strong>{leaderboard.data.comparison_context.evaluation_start} → {leaderboard.data.comparison_context.evaluation_end}</strong></div><div><span>{chinese ? "暖机起点" : "Warm-up start"}</span><strong>{leaderboard.data.comparison_context.warmup_start}</strong></div><div><span>{chinese ? "基准" : "Benchmark"}</span><strong>SPY</strong></div><div><span>{chinese ? "成本" : "Cost"}</span><strong>{leaderboard.data.comparison_context.cost_bps_per_side} bps/side</strong></div></div>}
      <div className="experiment-table current-ranking-table">
        <div className="experiment-table-head"><span># / {chinese ? "配置" : "Configuration"}</span><span>{chinese ? "输入摘要" : "Inputs"}</span><span>CAGR</span><span>{chinese ? "年化超额" : "Excess CAGR"}</span><span>Sharpe</span><span>{chinese ? "最大回撤" : "Max drawdown"}</span><span>{chinese ? "操作" : "Actions"}</span></div>
        {(leaderboard.data.rows ?? []).map((row) => {
          const display = row.display as { aggregation?: { name?: string }; strategy?: { name?: string }; defense?: { name?: string; none?: boolean } };
          const methodInputs = experimentMethodInputs(row.configuration, row.display);
          const resultParams = new URLSearchParams({ return_frequency: frequency, return_release: rankingReleaseId });
          if (returnScope?.round) resultParams.set("return_round", returnScope.round);
          if (returnScope?.batch) resultParams.set("return_batch", returnScope.batch);
          if (returnScope?.suite) resultParams.set("return_suite", returnScope.suite);
          const resultPath = "/experiments/results/" + row.result_evidence_snapshot_id + "?" + resultParams.toString();
          return <div className="current-ranking-row" key={row.result_evidence_snapshot_id}>
            <Link className="ranking-result-link" to={resultPath} aria-label={chinese ? "查看第 " + row.rank + " 名实验的详细回测" : "Open detailed backtest for rank " + row.rank}><strong><b>{row.rank}</b> · {display.aggregation?.name ?? "—"}<small>{display.strategy?.name ?? "—"} · {display.defense?.none ? (chinese ? "无防御" : "No defense") : display.defense?.name ?? "—"}</small></strong><span>{chinese ? "查看指标与回撤图表" : "Open metrics and drawdown charts"} →</span></Link>
            <span>{methodInputs.map((item) => item.displayName).join(" · ") || "—"}</span><code>{ratio(Number(row.cagr))}</code><code>{ratio(Number(row.cagr_spread))}</code><code>{decimal(Number(row.sharpe_ratio))}</code><code>{ratio(Number(row.maximum_drawdown))}</code>
            <span className="ranking-actions"><Link className="secondary-button" to={resultPath}>{chinese ? "查看详细回测" : "Full backtest"}</Link>{row.product_candidate && row.product_enrollment_id ? <Link to={"/products/" + row.product_enrollment_id}>Product</Link> : null}</span>
          </div>;
        })}
      </div>
    </>}
  </section>;
}

function CurrentGraphSuiteExperiment({ suiteId }: { suiteId: string }) {
  const { i18n } = useTranslation();
  const chinese = i18n.resolvedLanguage === "zh-CN";
  const suite = useQuery({
    queryKey: ["current", "graph-suite", suiteId],
    queryFn: () => api.graphSuiteStatus(suiteId),
    refetchInterval: (query) => query.state.data?.complete ? false : 2_000,
  });
  const runtimeReadiness = useQuery({
    queryKey: ["current", "graph-suite-runtime", "readiness"],
    queryFn: api.graphSuiteRuntimeReadiness,
    enabled: suite.data?.complete === false,
    refetchInterval: suite.data?.complete === false ? 2_000 : false,
    retry: false,
  });
  const waitingRuntimeBlocked = suite.data?.status === "not_started"
    && (Boolean(runtimeReadiness.error) || runtimeReadiness.data?.ready === false);
  return <div className="page experiment-page">
    <header className="page-heading"><div><p className="eyebrow">V0.23 GRAPH SUITE / IMMUTABLE RANKING</p><h1>{chinese ? "当前策略实验" : "Current strategy experiment"}</h1><p>{chinese ? "运行中查看真实进度；完成后只显示本次 Suite 的精确排行榜。" : "Track live progress while running; after completion, only this exact Suite leaderboard is shown."}</p></div><Link className="arrow-link" to="/experiments">{chinese ? "打开实验首页" : "Open experiment home"} →</Link></header>
    <section className="workspace-release-gate experiment-progress" role="status">
      {suite.isLoading && <><strong>{chinese ? "正在读取实验队列" : "Loading experiment queue"}</strong><span>{suiteId}</span></>}
      {suite.error && <ErrorState error={suite.error} retry={() => void suite.refetch()} />}
      {suite.data && !waitingRuntimeBlocked && <SuiteProgress suite={suite.data} chinese={chinese} />}
      {suite.data?.status === "failed" && <ExperimentFailure code="suite_runtime.failed" summary={typeof suite.data.failure_details?.message === "string" ? suite.data.failure_details.message : null} workKind={suite.data.failure_work_kind} chinese={chinese} />}
      {suite.data && !suite.data.complete && <SuiteRuntimeStatus readiness={runtimeReadiness.data ?? null} loading={runtimeReadiness.isLoading} queryError={runtimeReadiness.error instanceof Error ? runtimeReadiness.error.message : null} chinese={chinese} />}
    </section>
    {suite.data?.complete && suite.data.ranking_publication_outcome === "published" && suite.data.ranking_cohort_release_id && suite.data.ranking_frequency
      ? <CurrentLeaderboard chinese={chinese} rankingReleaseId={suite.data.ranking_cohort_release_id} researchSuiteId={suiteId} frequency={suite.data.ranking_frequency} returnScope={{ suite: suiteId }} />
      : suite.data?.complete && <RankingFinalizationEmpty outcome={suite.data.ranking_publication_outcome} reasonCodes={suite.data.ranking_reason_codes} chinese={chinese} />}
  </div>;
}
