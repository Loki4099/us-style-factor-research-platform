import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

import { api } from "../api/client";
import { EmptyState, ErrorState, LoadingState, QualityBadge } from "../components/QueryState";

export function DataOpsPage() {
  const { i18n } = useTranslation();
  const chinese = i18n.resolvedLanguage !== "en";
  const status = useQuery({
    queryKey: ["v023", "data-refresh", "status"],
    queryFn: api.v023DataRefreshStatus,
    refetchInterval: 10_000,
  });
  if (status.isLoading) return <LoadingState />;
  if (status.error) return <ErrorState error={status.error} retry={() => void status.refetch()} />;
  if (!status.data) return <EmptyState />;
  const data = status.data;
  return <div className="page runs-page">
    <header className="page-heading"><div><p className="eyebrow">V0.23 DATAOPS / IMMUTABLE REVISIONS</p><h1>{chinese ? "每日数据发布" : "Daily data publication"}</h1><p>{chinese ? "逻辑数据修订与研究、产品、导出消费头相互独立；失败时继续保留上一份可用版本。" : "Logical revisions and research, Product and export consumer heads remain separate. Failures retain the last-known-good version."}</p></div><QualityBadge state={data.first_root_cause ? "warning" : "ok"}>{data.enabled ? (chinese ? "已启用" : "Enabled") : (chinese ? "已停用" : "Disabled")}</QualityBadge></header>
    <section className="scope-strip"><div><span>{chinese ? "最近运行" : "Recent runs"}</span><strong>{data.latest_runs.length}</strong></div><div><span>{chinese ? "已激活通道" : "Active channels"}</span><strong>{data.channels.length}</strong></div><div><span>{chinese ? "最新独立定价" : "Latest raw pricing"}</span><strong>{data.current_pricing?.pricing_session ?? "—"}</strong><small>{data.current_pricing ? `${data.current_pricing.freshness_status} · ${data.current_pricing.observation_count}` : (chinese ? "等待首次发布" : "Awaiting publication")}</small></div><div><span>{chinese ? "首个故障" : "First failure"}</span><strong>{data.first_root_cause ? String(data.first_root_cause.code ?? "unknown") : "—"}</strong></div></section>
    <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">CONSUMER HEADS</p><h2>{chinese ? "精确可消费版本" : "Exact consumable revisions"}</h2></div></div>{data.channels.length ? <div className="run-suite-list">{data.channels.map((channel) => <article key={`${channel.dataset_key}:${channel.channel_key}`}><div><span>{channel.channel_key}</span><h2>{channel.dataset_key}</h2><p>{channel.coverage_start} → {channel.coverage_end} · {channel.quality_status}</p><small>REVISION</small><code>{channel.dataset_revision_manifest_id}</code></div><div className="run-suite-status"><strong>#{channel.sequence_number}</strong><span>{new Date(channel.activated_at).toLocaleString()}</span><small>Gate: {channel.gate_assessment_id ?? "—"} · {channel.blocker_count ?? 0} blockers / {channel.warning_count ?? 0} warnings</small></div></article>)}</div> : <EmptyState />}</section>
    <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">REFRESH RUNS</p><h2>{chinese ? "增量刷新记录" : "Incremental refresh runs"}</h2></div></div>{data.latest_runs.length ? <div className="run-suite-list">{data.latest_runs.map((run) => <article key={run.data_refresh_run_id}><div><span>{run.refresh_mode} · generation {run.generation_ordinal}</span><h2>{run.dataset_key}</h2><p>{run.target_session}</p><code>{run.data_refresh_run_id}</code></div><div className="run-suite-status"><strong>{run.status}</strong><span>{new Date(run.requested_at).toLocaleString()}</span><small>{run.first_root_cause_message ?? (chinese ? "没有故障" : "No failure")}</small></div></article>)}</div> : <EmptyState />}</section>
  </div>;
}
