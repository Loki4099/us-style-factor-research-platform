import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { useTranslation } from "react-i18next";

import { api } from "../api/client";
import { EmptyState, ErrorState, LoadingState, QualityBadge } from "../components/QueryState";
import { useCurrentRuntimeStatus } from "../runtime/useCurrentRuntimeStatus";
import {
  currentGraphDraftKey,
  DEFAULT_WORKSPACE_EPOCH,
} from "../workspace/GraphDraftContext";

const statusLabel = (key: string, chinese: boolean) => {
  if (!chinese) return key;
  return ({
    not_started: "等待运行",
    materializing: "准备数据",
    targeting: "计算目标",
    merging: "合并结果",
    evaluating: "评价中",
    completed: "完成",
    failed: "失败",
    cancelled: "已取消",
  } as Record<string, string>)[key] ?? key;
};

export function RunsPage() {
  const { i18n } = useTranslation();
  const chinese = i18n.resolvedLanguage !== "en";
  const runtime = useCurrentRuntimeStatus();
  const draftKey = currentGraphDraftKey(
    runtime.data?.workspace_compatibility_epoch ?? DEFAULT_WORKSPACE_EPOCH,
  );
  const suites = useQuery({
    queryKey: ["current", "runs", "graph-suites", draftKey],
    queryFn: () => api.graphSuites(draftKey, 100, 0),
    enabled: Boolean(runtime.data),
    refetchInterval: (query) => query.state.data?.items.some((item) => !item.complete)
      ? 3_000
      : false,
  });

  if (suites.isLoading) return <LoadingState />;
  if (suites.error) return <ErrorState error={suites.error} retry={() => void suites.refetch()} />;
  if (!suites.data) return <EmptyState />;

  const active = suites.data.items.filter((item) => !item.complete).length;
  return <div className="page runs-page">
    <header className="page-heading">
      <div><p className="eyebrow">CURRENT GRAPH SUITES / PERSISTENT QUEUE</p><h1>{chinese ? "运行记录" : "Runs"}</h1><p>{chinese ? "查看当前与最近实验的持久运行状态；记录来自同一套 current Graph Suite 队列。" : "Track current and recent experiments from the single persisted current Graph Suite queue."}</p></div>
      <QualityBadge state={active > 0 ? "partial" : "ok"} />
    </header>
    <section className="scope-strip"><div><span>{chinese ? "可见实验" : "Visible Suites"}</span><strong>{suites.data.total_count}</strong></div><div><span>{chinese ? "运行中" : "Active"}</span><strong>{active}</strong></div><div><span>{chinese ? "队列来源" : "Queue source"}</span><strong>Current PostgreSQL</strong></div></section>
    {suites.data.items.length === 0 ? <EmptyState /> : <section className="run-suite-list">{suites.data.items.map((suite) => {
      const progress = suite.total ? Math.min(100, suite.terminal / suite.total * 100) : 0;
      const experimentSearch = new URLSearchParams({
        graph_suite: suite.research_suite_id,
        lang: chinese ? "zh-CN" : "en",
      });
      return <article key={suite.research_suite_id}>
        <div><span>{statusLabel(suite.status, chinese)} · {suite.suite_mode}</span><h2>{new Intl.DateTimeFormat(chinese ? "zh-CN" : "en", { dateStyle: "medium", timeStyle: "short" }).format(new Date(suite.created_at))}</h2><small>Graph Suite ID</small><code>{suite.research_suite_id}</code></div>
        <div className="run-suite-status"><strong>{suite.complete ? (chinese ? "已结束" : "Terminal") : (chinese ? "运行中" : "Active")}</strong><span>{suite.terminal} / {suite.total}</span><div className="experiment-progress-track" role="progressbar" aria-label={chinese ? "实验回测进度" : "Experiment progress"} aria-valuemin={0} aria-valuemax={suite.total} aria-valuenow={suite.terminal}><i style={{ width: `${progress}%` }} /></div><small>{Object.entries(suite.status_counts).map(([key, count]) => `${statusLabel(key, chinese)} ${count}`).join(" · ") || "—"}</small></div>
        <Link className="arrow-link" to={`/experiments?${experimentSearch.toString()}`}>{suite.complete ? (chinese ? "查看结果" : "Open results") : (chinese ? "查看进度" : "Open progress")} →</Link>
      </article>;
    })}</section>}
  </div>;
}
