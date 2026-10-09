import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

type Lane = { membership_alignment?: { status: string; verified_through?: string; compared_session?: string; unified_count?: number; consumer_count?: number } | null; membership_observed_through?: string; lane: string; expected_session: string; production_through: string; research_through: string; production_current: boolean; research_current: boolean };
type SignalFreshness = { input_readiness?: string; input_wait_reason?: string; product_key: string; expected_signal_session: string; recommendation_session: string | null; recommendation_current: boolean };
type Gap = { subject_key: string; source_key: string; reason_code: string; status: string; symbol: string | null; first_session: string; last_session: string; missing_sessions: number };
type StatusReview = { lane: string; summary: { missing_status_identities: number; priced_without_status: number } };
type MembershipMonitor = { state: string; updated_at: string; result?: { scope_end: string; review_required: number; event_count: number; archive_reaches_window_start: boolean } | null };
type Status = { publication_batches?: { scope_key: string; state: string }[]; input_architecture?: string; membership_monitor?: MembershipMonitor | null; unified_status_reviews?: StatusReview[]; research_gaps?: Gap[]; products: SignalFreshness[]; worker_alive: boolean; lanes: Lane[]; tasks: { kind: string; subject: string; state: string; failure_code: string | null }[] };

export function DataFreshness() {
  const zh = useTranslation().i18n.resolvedLanguage === "zh-CN";
  const query = useQuery<Status | null>({ queryKey: ["data-freshness"], refetchInterval: 60_000,
    queryFn: async () => { const response = await fetch("/api/v2/data-freshness"); if (response.status === 404) return null; if (!response.ok) throw new Error("Data status unavailable"); return response.json(); } });
  if (query.isError) return <p role="status">{zh ? "暂时无法读取数据更新状态" : "Data update status unavailable"}</p>;
  if (!query.data) return null;
  const data = query.data;
  const incompleteStatus = data.unified_status_reviews?.some(review => review.summary.missing_status_identities > 0);
  const membershipMismatch = data.lanes.some(lane => lane.membership_alignment?.status === "consumer_membership_differs");
  const current = !data.publication_batches?.some(batch => batch.state !== "ready") && data.lanes.length > 0 && data.lanes.every(lane => lane.production_current && lane.research_current);
  return <details className="data-freshness"><summary>{zh ? "数据更新" : "Data updates"} · {data.worker_alive ? (zh ? "后台运行中" : "Worker running") : (zh ? "后台未运行" : "Worker offline")} · {current ? (zh ? "已到最新收盘" : "Latest completed close") : (zh ? "部分数据待更新，展开查看" : "Some data pending — details")}{incompleteStatus && (zh ? " · 历史资产状态证据待补齐" : " · Historical asset status evidence incomplete")}{membershipMismatch && (zh ? " · 历史计算成员口径待统一" : " · Historical computation membership needs reconciliation")}</summary>
    {data.publication_batches?.filter(batch => batch.state !== "ready").map(batch => <p role="status" key={batch.scope_key}>{batch.scope_key} · {zh ? "相关输入尚未完成发布，实验与产品等待准备完成；当前保留最近完整结果。" : "Related inputs are not fully published. Experiments and products wait for preparation; the last complete results remain visible."}</p>)}
    {data.input_architecture === "compatibility" && <p role="status">{zh ? "统一输入迁移尚未启用" : "Unified inputs migration is not enabled"}</p>}
    <table><thead><tr><th>{zh ? "资产池" : "Pool"}</th><th>{zh ? "应到日期" : "Expected"}</th><th>{zh ? "行情采集" : "Acquisition"}</th><th>{zh ? "可计算数据" : "Admitted inputs"}</th></tr></thead><tbody>{data.lanes.map(lane => <tr key={lane.lane}><td>{lane.lane}</td><td>{lane.expected_session}</td><td>{lane.production_through}{!lane.production_current && " ⚠"}</td><td>{lane.research_through}{!lane.research_current && " ⚠"}</td></tr>)}</tbody></table>
    {data.lanes.filter(lane => lane.membership_alignment?.status === "consumer_membership_differs").map(lane => <p role="status" key={`members:${lane.lane}`}>{zh ? "历史计算仍使用旧成员名单，需要重建" : "Historical computation still uses old membership and requires rebuilding"} · {lane.membership_alignment?.compared_session} · {zh ? "统一成员表 / 当前计算" : "Unified membership / current computation"}: {lane.membership_alignment?.unified_count} / {lane.membership_alignment?.consumer_count}</p>)}
    {data.lanes.filter(lane => lane.membership_alignment).map(lane => <p role="status" key={`member-coverage:${lane.lane}`}>{zh ? "成员观察 / 已核验至" : "Membership observed / verified through"}: {lane.membership_observed_through ?? "—"} / {lane.membership_alignment?.verified_through ?? "—"}{lane.membership_alignment?.status === "coverage_unverified" && (zh ? " · 最新成员覆盖待核验" : " · Latest membership coverage requires verification")}</p>)}
    {data.membership_monitor?.result && <p role="status">{zh ? "标普成员公告已扫描至" : "S&P membership announcements scanned through"}: {data.membership_monitor.result.scope_end} · {zh ? "待复核公告" : "Articles requiring review"}: {data.membership_monitor.result.review_required}{!data.membership_monitor.result.archive_reaches_window_start && (zh ? " · 归档未覆盖完整检查区间" : " · Archive does not cover the full scan window")} · {zh ? "公告采集完成后，成员变更仍须通过身份和数据校验" : "Membership changes still require identity and data validation after collection"}</p>}
    <p role="note">{zh ? "成员名单、资产身份、上市关联、行情和交易状态缺口分别披露；未知状态不等于退市。已有持仓的未解决执行或估值问题仍限制晋升。" : "Membership, identity, listing, price and trading-status gaps are separate. Unknown status is not delisting. Unresolved holding execution or valuation still limits promotion."}</p>
    {data.unified_status_reviews?.filter(review => review.summary.missing_status_identities > 0).map(review => <p key={review.lane} role="status">{review.lane} · {zh ? "资产状态证据待补齐" : "Asset status evidence incomplete"}: {review.summary.missing_status_identities} · {zh ? "其中已有行情" : "With price data"}: {review.summary.priced_without_status}</p>)}
    {data.research_gaps?.map(gap => <p key={`${gap.subject_key}:${gap.source_key}:${gap.reason_code}:${gap.status}`} role="status">{gap.symbol ?? gap.subject_key} · {zh ? "历史行情缺口" : "Historical price gaps"}: {gap.missing_sessions} · {gap.first_session} — {gap.last_session} · {gap.reason_code} · {gap.status}</p>)}
    {data.tasks.filter(task => task.state === "retry" || task.state === "blocked").slice(0, 6).map(task => <p key={`${task.kind}:${task.subject}`}>{task.subject} · {task.kind} · {task.state === "blocked" ? (zh ? "输入或规则阻塞，等待修复" : "Blocked pending input or rule correction") : (zh ? "等待重试" : "Retry pending")} · {task.failure_code}</p>)}
  </details>;
}


export function ProductFreshness({ productKey }: { productKey: string }) {
  const zh = useTranslation().i18n.resolvedLanguage === "zh-CN";
  const query = useQuery<Status | null>({ queryKey: ["data-freshness"], refetchInterval: 60_000,
    queryFn: async () => { const r = await fetch("/api/v2/data-freshness"); if (r.status === 404) return null; if (!r.ok) throw new Error("Data status unavailable"); return r.json(); } });
  if (query.isError) return <p role="status">{zh ? "推荐时效读取失败" : "Recommendation freshness unavailable"}</p>;
  if (query.isPending) return <p role="status">{zh ? "正在核对推荐时效" : "Checking recommendation freshness"}</p>;
  const data = query.data?.products?.find(product => product.product_key === productKey);
  if (!data) return <p role="status">{zh ? "推荐时效未知" : "Recommendation freshness unknown"}</p>;
  return <p role="status">{zh ? "最新应计算信号点" : "Latest due signal"}: {data.expected_signal_session} · {zh ? "推荐对应信号点" : "Recommendation signal"}: {data.recommendation_session ?? "—"} · {data.input_readiness === "waiting" ? (zh ? "输入正在准备，保留上一版推荐" : "Inputs are preparing; previous recommendation retained") : data.recommendation_current === true ? (zh ? "已完成" : "Current") : (zh ? "等待更新" : "Update pending")}</p>;
}
