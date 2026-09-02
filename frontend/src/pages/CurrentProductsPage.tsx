import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useNavigate, useParams } from "react-router-dom";

import { api } from "../api/client";
import { EmptyState, ErrorState, LoadingState, QualityBadge } from "../components/QueryState";
import { experimentMethodInputs } from "../methodInputs";
import { FrozenBacktestPanel } from "./ExperimentResultPage";

type ProductDisplay = {
  aggregation?: {
    name?: string;
    family_key?: string;
    trainable_ensemble?: {
      member_count?: number;
      target_groups?: Array<{
        target_key?: string;
        target_name?: string;
        members?: Array<{ training_preset_key?: string; training_preset_name?: string }>;
      }>;
    };
  };
  strategy?: { name?: string; variant_key?: string; parameter_preset?: { name?: string } };
  defense?: { name?: string; none?: boolean; variant_key?: string };
};

type ProductMethodInputs = {
  contract_version: string;
  model_features: Array<{
    definition_id?: string;
    display_name?: string;
    kind?: "base" | "interaction";
    operator?: string;
    source_definition_ids?: string[];
  }>;
  signal_views?: Array<{
    source_definition_id?: string;
    transform_document?: Array<{
      transform?: string;
      direction?: number | string;
    }>;
    expression?: {
      params?: { direction?: number | string };
      args?: Array<{ params?: { direction?: number | string } }>;
    };
  }>;
};

const signalViewSummary = (inputs: ProductMethodInputs | undefined, chinese: boolean): string => {
  const views = inputs?.signal_views ?? [];
  return views.map((view) => {
    const transforms = view.transform_document ?? [];
    const scale = transforms.find((item) => ["cs_rank", "cs_zscore"].includes(item.transform ?? ""))?.transform;
    const directionValue = transforms.find((item) => item.transform === "signed_view")?.direction
      ?? view.expression?.params?.direction
      ?? view.expression?.args?.[0]?.params?.direction;
    const direction = Number(directionValue);
    const scaleLabel = scale === "cs_zscore" ? "CSZScore" : scale === "cs_rank" ? "CSRank" : null;
    const directionLabel = Number.isFinite(direction)
      ? direction < 0
        ? (chinese ? "越低越强" : "Lower is stronger")
        : (chinese ? "越高越强" : "Higher is stronger")
      : null;
    return [scaleLabel, directionLabel]
      .filter(Boolean)
      .join(" · ");
  }).filter(Boolean).join(" / ");
};

const signalScaleSummary = (inputs: ProductMethodInputs | undefined): string => {
  const labels = (inputs?.signal_views ?? []).map((view) => {
    const scale = (view.transform_document ?? []).find(
      (item) => ["cs_rank", "cs_zscore"].includes(item.transform ?? ""),
    )?.transform;
    return scale === "cs_zscore" ? "CSZScore" : scale === "cs_rank" ? "CSRank" : null;
  }).filter(Boolean);
  return [...new Set(labels)].join(" / ");
};

type ProductEnsembleState = {
  state_version_number?: number;
  member_count?: number;
  state_fingerprint?: string;
  activated_session?: string;
  state_document?: {
    failure_policy?: string;
    members?: Array<{
      ordinal?: number;
      target_key?: string;
      training_preset_key?: string;
      adapter_key?: string;
      state_fingerprint?: string;
    }>;
  };
};

type ProductCatalogItem = Awaited<ReturnType<typeof api.currentProducts>>["items"][number];

type ProductDecisionDocument = {
  decision_session?: string;
  decision_cutoff_at?: string;
  target_identity?: {
    decision_date?: string;
    input_known_at?: string;
    risk_budget?: string;
    defense_budget?: string;
    reserve_target_weight?: string;
  };
  reserve_target?: { reserve_target_weight?: string };
  execution_timing?: string;
  market_price_basis?: string;
  research_signal_price_basis?: string;
};

type CurrentRecommendationRecord = {
  product_recommendation_id?: string;
  recommendation_fingerprint?: string;
  source_kind?: "bootstrap_research" | "completed_oos_decision";
  decision_session?: string;
  decision_cutoff_at?: string;
  data_known_at?: string;
  oos_eligible?: boolean;
  member_count?: number;
  selected_risk_count?: number;
  recommendation_document?: ProductDecisionDocument;
};

const warningLabels: Record<string, { zh: string; en: string }> = {
  free_data_research_product: { zh: "使用免费数据源的研究型 Product", en: "Research Product using free data sources" },
  historical_membership_retrospective: { zh: "历史成分基于回溯整理，可能存在残余偏差", en: "Historical membership is reconstructed retrospectively" },
  retrospective_price_snapshot: { zh: "价格为冻结的回溯复权快照，并非供应商原生 PIT", en: "Prices are frozen retrospective adjusted snapshots, not provider-native PIT" },
  uniform_provider_exclusions_present: { zh: "存在对所有策略统一生效的数据排除", en: "Uniform provider exclusions apply to every strategy" },
  manual_gap_resolutions_present: { zh: "存在经人工复核并留痕的数据缺口修复", en: "Reviewed and recorded manual gap resolutions are present" },
  free_source_market_gaps: { zh: "免费行情仍存在已记录的数据缺口", en: "Recorded market-data gaps remain in free sources" },
  provider_uniformly_unavailable: { zh: "部分证券在免费供应商中统一不可获得", en: "Some securities are uniformly unavailable from free providers" },
  reviewed_execution_day_market_gap: { zh: "存在经复核的执行日行情缺口", en: "A reviewed execution-day market gap is recorded" },
  frozen_data_repair_uniform_exclusion: { zh: "本轮数据修复已将明确异常证券统一排除", en: "Confirmed anomalous securities were uniformly excluded by the frozen repair" },
  closure_review_weekly_adjusted_return_over_50_percent: { zh: "周频闭包中保留了待复核的单日复权收益超过 50% 记录", en: "Daily adjusted moves above 50% remain recorded for review in the weekly closure" },
  closure_review_monthly_adjusted_return_over_50_percent: { zh: "月频闭包中保留了待复核的单日复权收益超过 50% 记录", en: "Daily adjusted moves above 50% remain recorded for review in the monthly closure" },
  alternate_source_observations_present: { zh: "部分行情使用了经复核并冻结的备用免费数据源", en: "Some observations use reviewed and frozen alternate free sources" },
};

const localizedStatus = (value: string, chinese: boolean) => {
  const labels: Record<string, [string, string]> = {
    active: ["运行中", "Active"], observing: ["观察中", "Observing"],
    healthy: ["正常", "Healthy"], suspended: ["已暂停", "Suspended"],
    retired: ["已退役", "Retired"], superseded: ["已被后继版本替代", "Superseded"],
    invalidated: ["已失效", "Invalidated"],
    research_candidate: ["研究候选", "Research candidate"],
  };
  return labels[value]?.[chinese ? 0 : 1] ?? value;
};

const decisionState = (value: string, chinese: boolean) => {
  const labels: Record<string, [string, string]> = {
    inactive: ["当前不运行", "Inactive"],
    scheduled: ["等待计划日", "Scheduled"],
    waiting_for_input: ["等待合格数据", "Waiting for eligible data"],
    input_prepared: ["输入已冻结", "Input frozen"],
    runtime_published: ["运行产物已发布", "Runtime published"],
    schedule_complete: ["计划已完成", "Schedule complete"],
  };
  return labels[value]?.[chinese ? 0 : 1] ?? value;
};

const decisionStateDescription = (value: string, chinese: boolean) => {
  const labels: Record<string, [string, string]> = {
    inactive: ["该 Product 已暂停、退役或失效，不会继续发布新决策。", "This Product is suspended, retired, or invalidated and will not publish new decisions."],
    scheduled: ["尚未到达下一个冻结计划日；现在无需操作。", "The next frozen decision cutoff has not arrived; no action is required."],
    waiting_for_input: ["计划日已到，正在等待同一方法、覆盖完整且通过 Product Gate 的新数据发布。", "The cutoff has arrived and the Product is waiting for a same-methodology, fully covered Dataset Gate."],
    input_prepared: ["该计划日的数据、成员和 Gate 已冻结，Product Worker 将执行决策。", "Data, membership, and Gate are frozen for this session; the Product Worker will execute it."],
    runtime_published: ["加工、聚合、策略和合并产物已持久化，正等待不可变决策发布完成。", "Processing, aggregation, strategy, and merge outputs are persisted; immutable decision publication is pending."],
    schedule_complete: ["冻结调度中已无待处理计划日。", "No pending session remains in the frozen schedule."],
  };
  return labels[value]?.[chinese ? 0 : 1] ?? value;
};

export function CurrentProductsPage() {
  const { enrollmentId } = useParams();
  const { i18n } = useTranslation();
  const chinese = i18n.resolvedLanguage !== "en";
  const [showRetired, setShowRetired] = useState(false);
  const catalog = useQuery({ queryKey: ["current", "products"], queryFn: api.currentProducts, refetchInterval: 5000 });
  const detail = useQuery({
    queryKey: ["current", "products", enrollmentId],
    queryFn: () => api.currentProduct(enrollmentId!),
    enabled: Boolean(enrollmentId),
    refetchInterval: 5000,
  });
  const families = useMemo(() => {
    const groups = new Map<string, ProductCatalogItem[]>();
    for (const item of catalog.data?.items ?? []) {
      if (!showRetired && ["retired", "invalidated"].includes(item.lifecycle)) continue;
      const values = groups.get(item.product_key) ?? [];
      values.push(item);
      groups.set(item.product_key, values);
    }
    return [...groups.entries()].map(([productKey, versions]) => ({
      productKey,
      versions: versions.sort((left, right) => right.execution_version_number - left.execution_version_number),
    }));
  }, [catalog.data?.items, showRetired]);

  if (enrollmentId) {
    if (detail.isLoading) return <LoadingState />;
    if (detail.error) return <ErrorState error={detail.error} retry={() => void detail.refetch()} />;
    if (detail.data) return <ProductLabDetail data={detail.data} chinese={chinese} />;
    return <EmptyState />;
  }
  if (catalog.isLoading) return <LoadingState />;
  if (catalog.error) return <ErrorState error={catalog.error} retry={() => void catalog.refetch()} />;
  if (!catalog.data) return <EmptyState />;

  return <div className="page products-page">
    <header className="page-heading"><div><p className="eyebrow">V0.23 PRODUCT / PROSPECTIVE OOS</p><h1>{chinese ? "研究候选 Product" : "Research candidate Products"}</h1><p>{chinese ? "每个 Product 只来自一条冻结实验结果，并从激活后开始独立记录样本外决策与监控。" : "Every Product originates from one frozen experiment result and records prospective OOS decisions and monitoring after activation."}</p></div><QualityBadge state={catalog.data.quality.state} /></header>
    <section className="scope-strip"><div><span>{chinese ? "总数" : "Total"}</span><strong>{catalog.data.items.length}</strong></div><div><span>{chinese ? "运行中" : "Active"}</span><strong>{catalog.data.items.filter((item) => item.lifecycle === "active").length}</strong></div><div><span>{chinese ? "定义" : "Identity"}</span><strong>Result Evidence → Product</strong></div><div><span>{chinese ? "模式" : "Mode"}</span><strong>{chinese ? "前瞻样本外" : "Prospective OOS"}</strong></div></section>
    <section className="product-lab-toolbar"><div><h2>{chinese ? "策略家族与版本" : "Strategy families and versions"}</h2><p>{chinese ? "同一产品定义的执行版本集中展示；默认隐藏已退役和已失效版本。" : "Execution versions of one Product definition stay together; retired and invalidated versions are hidden by default."}</p></div><label><input type="checkbox" checked={showRetired} onChange={(event) => setShowRetired(event.target.checked)} /> {chinese ? "查看退役版本" : "Show retired versions"}</label></section>
    {catalog.data.items.length === 0 ? <section className="workspace-default-card"><div><h2>{chinese ? "还没有 Product" : "No Product yet"}</h2><p>{chinese ? "请在实验排行榜或结果详情中升级一条通过质量门禁的配置。" : "Promote one quality-passed configuration from the experiment leaderboard or result detail."}</p></div><Link className="arrow-link" to="/experiments">{chinese ? "打开实验排行榜" : "Open experiment leaderboard"} →</Link></section> : families.length ? <section className="product-family-grid">{families.map(({ productKey, versions }) => {
      const current = versions[0];
      const display = current.display as ProductDisplay;
      const configuration = current.configuration as { signal_views?: ProductMethodInputs["signal_views"] };
      const factors = experimentMethodInputs(
        current.configuration as Record<string, unknown>,
        current.display as Record<string, unknown>,
      ).map((item) => item.displayName).join(" · ");
      const signalScale = signalScaleSummary({
        contract_version: "product_catalog_projection",
        model_features: [],
        signal_views: configuration.signal_views,
      });
      const ready = current.current_recommendation_available;
      const factorAndModel = [factors, display.aggregation?.name, signalScale].filter(Boolean).join(" · ");
      return <article className="product-family-card" key={productKey}><header><div><p className="eyebrow">PRODUCT FAMILY</p><h2>{current.name}</h2><code>{productKey}</code></div><QualityBadge state={ready ? "ok" : "warning"}>{ready ? (chinese ? "有当前决策" : "Current decision ready") : (chinese ? "等待当前决策" : "Awaiting current decision")}</QualityBadge></header><div className="product-method-strip"><span>{chinese ? "资产域" : "Universe"}<strong>{current.frequency === "weekly" ? (chinese ? "周频" : "Weekly") : (chinese ? "月频" : "Monthly")}</strong></span><b>→</b><span>{chinese ? "因子 / 聚合" : "Factors / Aggregation"}<strong>{factorAndModel || "—"}</strong></span><b>→</b><span>{chinese ? "配置" : "Allocation"}<strong>{display.strategy?.name ?? "—"}</strong></span><b>→</b><span>{chinese ? "防守" : "Defense"}<strong>{display.defense?.none ? (chinese ? "无防守" : "None") : display.defense?.name ?? "—"}</strong></span></div><div className="product-version-list">{versions.map((item, index) => <Link to={`/products/${item.product_enrollment_id}`} key={item.product_enrollment_id}><span><strong>v{item.execution_version_number}</strong>{index === 0 ? <em>{chinese ? "当前版本" : "Current"}</em> : null}</span><span>{localizedStatus(item.lifecycle, chinese)} · {localizedStatus(item.health, chinese)}</span><span>{item.next_pending_decision_session ?? item.latest_decision_session ?? "—"}</span><b>→</b></Link>)}</div></article>;
    })}</section> : <section className="workspace-default-card"><div><h2>{chinese ? "没有可见的活跃版本" : "No visible active versions"}</h2><p>{chinese ? "打开“查看退役版本”可以审计历史产品。" : "Enable “Show retired versions” to inspect historical Products."}</p></div></section>}
  </div>;
}

type Detail = Awaited<ReturnType<typeof api.currentProduct>>;

type ProductLabTab = "overview" | "performance" | "risk" | "method";
type LifecycleTarget = "active" | "suspended" | "retired" | "invalidated";

function ProductLabDetail({ data, chinese }: { data: Detail; chinese: boolean }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [tab, setTab] = useState<ProductLabTab>("overview");
  const [lifecycleTarget, setLifecycleTarget] = useState<LifecycleTarget | null>(null);
  const [lifecycleReason, setLifecycleReason] = useState("");
  const sourceEvidenceId = data.source_result_evidence_snapshot_id;
  const [sourceWindowKey, setSourceWindowKey] = useState<"full_history" | "trailing_10_years" | "trailing_4_years" | "trailing_1_year">("full_history");
  const sourceDiagnostic = useQuery({
    queryKey: ["current", "experiment-result", sourceEvidenceId, "interval-diagnostics"],
    queryFn: () => api.currentResultIntervalDiagnostic(sourceEvidenceId),
    staleTime: Infinity,
  });
  const sourceSeries = useQuery({
    queryKey: ["current", "experiment-result", sourceEvidenceId, "interval-series", sourceWindowKey],
    queryFn: () => api.currentResultIntervalSeries(sourceEvidenceId, sourceWindowKey),
    enabled: tab === "performance" && Boolean(sourceDiagnostic.data),
    staleTime: Infinity,
  });
  const dataFreshness = useQuery({
    queryKey: ["v023", "data-refresh", "status"],
    queryFn: api.v023DataRefreshStatus,
    refetchInterval: 10_000,
  });
  const productRuntime = useQuery({
    queryKey: ["current", "products", "runtime-readiness"],
    queryFn: api.currentProductRuntimeReadiness,
    refetchInterval: 5000,
  });
  const recommendationQuery = useQuery({
    queryKey: ["current", "products", data.product_enrollment_id, "recommendation"],
    queryFn: () => api.currentProductRecommendation(data.product_enrollment_id),
    refetchInterval: 5000,
  });
  const lifecycleMutation = useMutation({
    mutationFn: async ({ target, reason }: { target: LifecycleTarget; reason: string }) => {
      if (target === "retired") {
        await api.deleteCurrentProduct(data.product_enrollment_id, {
          idempotencyKey: crypto.randomUUID(),
          expectedSequence: data.next_lifecycle_sequence,
          reason,
        });
        return;
      }
      await api.changeCurrentProductLifecycle(data.product_enrollment_id, {
        idempotencyKey: crypto.randomUUID(),
        expectedSequence: data.next_lifecycle_sequence,
        target,
        reasonCode: `manual_${target}`,
        reason,
      });
    },
    onSuccess: async (_response, variables) => {
      setLifecycleTarget(null);
      setLifecycleReason("");
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["current", "products"] }),
        queryClient.invalidateQueries({ queryKey: ["current", "products", data.product_enrollment_id] }),
      ]);
      if (variables.target === "retired") navigate("/products", { replace: true });
    },
  });
  const display = (data.display ?? {}) as ProductDisplay;
  const methodInputs = data.method_inputs as ProductMethodInputs;
  const signalView = signalViewSummary(methodInputs, chinese);
  const latest = data.latest_decision as { session_date?: string; decision_status?: string; decision_document?: ProductDecisionDocument } | null;
  const recommendation = recommendationQuery.data;
  const currentRecommendation = recommendation?.current_recommendation as CurrentRecommendationRecord | null | undefined;
  const recommendationDocument = currentRecommendation?.recommendation_document;
  const recommendationMembers = recommendation?.target_members ?? [];
  const reserveMember = recommendationMembers.find((item) => item.member_role === "reserve");
  const decision: ProductDecisionDocument | undefined = currentRecommendation ? {
    ...recommendationDocument,
    decision_session: currentRecommendation.decision_session,
    decision_cutoff_at: currentRecommendation.decision_cutoff_at,
    reserve_target: reserveMember
      ? { reserve_target_weight: reserveMember.target_weight }
      : recommendationDocument?.reserve_target,
  } : undefined;
  const warningCodes = data.warning_codes ?? [];
  const tabs: Array<{ key: ProductLabTab; zh: string; en: string }> = [
    { key: "overview", zh: "概览", en: "Overview" },
    { key: "performance", zh: "业绩", en: "Performance" },
    { key: "risk", zh: "风险与暴露", en: "Risk & Exposure" },
    { key: "method", zh: "方法与假设", en: "Method & Assumptions" },
  ];
  const allowedTargets = (data.allowed_lifecycle_targets ?? []) as LifecycleTarget[];
  const decisionReady = Boolean(recommendation?.available && decision);
  const recommendationState = recommendation?.recommendation_state ?? "unavailable";
  const pipelineStatus = String(recommendation?.successor?.status ?? data.decision_pipeline_state);
  const pipelineCode = String(recommendation?.successor?.root_cause_code ?? "no_failure");
  const pipelineRetryable = recommendation?.successor?.retryable === true;
  const pipelineDescription = pipelineStatus === "failed"
    ? (pipelineRetryable
      ? (chinese
          ? `当前建议生成失败（${pipelineCode}）；Worker 会在退避结束后按同一冻结输入自动重试。`
          : `The current recommendation failed (${pipelineCode}); the worker will retry the same frozen input after backoff.`)
      : (chinese
          ? `当前建议生成失败（${pipelineCode}），该错误不可自动重试；本轮已停止，需要完成新的修复与验证。`
          : `The current recommendation failed (${pipelineCode}) and is not retryable. This acceptance round is stopped pending a new repair and validation cycle.`))
    : decisionStateDescription(data.decision_pipeline_state, chinese);
  const productHeads = dataFreshness.data?.channels.filter(
    (channel) => channel.channel_key === "product_consumable"
      && channel.dataset_key === data.baseline_dataset_key,
  ) ?? [];

  return <div className="page products-page product-lab-detail">
    <Link className="arrow-link" to="/products">← {chinese ? "返回产品池" : "Back to Product pool"}</Link>
    <header className="page-heading product-lab-heading"><div><p className="eyebrow">MIGRATORY BIRD PRODUCT LAB / V{data.execution_version_number}</p><h1>{data.name}</h1><p>{chinese ? "一个页面同时给出冻结研究证据、本周期选股排名与激活后的前瞻记录；当前版本只提供排名建议，不提供买卖数量或仓位管理。" : "One page presents frozen research evidence, the current selection ranking and prospective records. This version provides rankings, not trade sizing or position management."}</p></div><div className="product-lab-status"><QualityBadge state={data.health === "healthy" ? "ok" : "partial"}>{localizedStatus(data.health, chinese)}</QualityBadge><strong>{localizedStatus(data.lifecycle, chinese)}</strong><small>{pipelineStatus === "failed" ? (chinese ? "建议生成失败" : "Recommendation failed") : decisionState(data.decision_pipeline_state, chinese)} · {productRuntime.data?.ready ? (chinese ? "持续服务在线" : "Continuous worker online") : (chinese ? "持续服务不可用" : "Continuous worker unavailable")}</small></div></header>
    <section className="product-identity-strip"><span><small>UNIVERSE / FREQUENCY</small><strong>{data.frequency === "weekly" ? (chinese ? "周频" : "Weekly") : (chinese ? "月频" : "Monthly")}</strong></span><span><small>FACTOR / MODEL</small><strong>{display.aggregation?.name ?? "—"}</strong></span><span><small>ALLOCATION / POLICY</small><strong>{display.strategy?.name ?? "—"} · {display.defense?.none ? (chinese ? "无防守" : "No defense") : display.defense?.name ?? "—"}</strong></span><span><small>DATA / NEXT DECISION</small><strong>{recommendation?.successor?.decision_session ?? data.next_pending_decision_session ?? currentRecommendation?.decision_session ?? latest?.session_date ?? "—"}</strong></span></section>
    <section className="product-lifecycle-bar"><div><span>{chinese ? "生命周期" : "Lifecycle"}</span><strong>{localizedStatus(data.lifecycle, chinese)}</strong><code>sequence {data.next_lifecycle_sequence}</code></div><div className="product-lifecycle-actions">{allowedTargets.map((target) => <button className={target === "retired" || target === "invalidated" ? "danger" : ""} type="button" key={target} onClick={() => setLifecycleTarget(target)}>{lifecycleActionLabel(target, chinese)}</button>)}</div></section>
    <nav className="product-lab-tabs" aria-label={chinese ? "产品详情" : "Product details"}>{tabs.map((item) => <button type="button" className={tab === item.key ? "active" : ""} aria-current={tab === item.key ? "page" : undefined} onClick={() => setTab(item.key)} key={item.key}>{chinese ? item.zh : item.en}</button>)}</nav>

    {tab === "overview" ? <div className="product-tab-panel">
      <section className={`catalog-section ${recommendationState === "carried_forward_degraded" ? "warning-card" : ""}`}><div className="section-heading"><div><p className="eyebrow">CURRENT RANKING / DATA / PIPELINE</p><h2>{chinese ? "当前选股建议与数据更新" : "Current selection recommendation and data update"}</h2><p>{chinese ? "新一期等待或失败不会清空上一份成功排名；页面始终显示最近一次已成功发布的建议。" : "A pending or failed successor never clears the last successful ranking; the page always keeps the latest successfully published recommendation."}</p></div><QualityBadge state={decisionReady ? (recommendationState === "carried_forward_degraded" ? "warning" : "ok") : "warning"}>{recommendationState}</QualityBadge></div><div className="scope-strip"><div><span>{chinese ? "排名数据日" : "Ranking data date"}</span><strong>{currentRecommendation?.decision_session ?? "—"}</strong><code>{currentRecommendation?.source_kind === "bootstrap_research" ? "bootstrap_research" : "completed_oos"}</code></div><div><span>{chinese ? "本期流水线" : "Latest pipeline"}</span><strong>{pipelineStatus}</strong><code>{pipelineCode}</code></div><div><span>{chinese ? "本期入选" : "Selected this period"}</span><strong>{currentRecommendation?.selected_risk_count ?? 0}</strong><code>{chinese ? "完整排名见下方；不计算买卖数量" : "full ranking below; no trade sizing"}</code></div></div></section>
      <section className={`catalog-section ${dataFreshness.data?.first_root_cause ? "warning-card" : ""}`}><div className="section-heading"><div><p className="eyebrow">DATA FRESHNESS / PRODUCT-CONSUMABLE</p><h2>{chinese ? "当前可消费数据" : "Current consumable data"}</h2><p>{chinese ? "Product 只会固定到明确激活且通过 Gate 的不可变版本，不会读取尚未物化的逻辑最新数据。" : "Products pin only explicitly activated immutable revisions with a passing Gate; they never consume an unmaterialized logical-current revision."}</p></div><QualityBadge state={dataFreshness.data?.first_root_cause ? "warning" : productHeads.length ? "ok" : "partial"}>{productHeads.length ? (chinese ? "已有可用头" : "Head available") : (chinese ? "等待首次激活" : "Awaiting activation")}</QualityBadge></div>{dataFreshness.error ? <p role="alert">{String(dataFreshness.error)}</p> : productHeads.length ? <div className="scope-strip">{productHeads.slice(0, 4).map((head) => <div key={`${head.dataset_key}:${head.sequence_number}`}><span>{head.dataset_key}</span><strong>{new Date(head.activated_at).toLocaleString()}</strong><code>{head.dataset_revision_manifest_id.slice(0, 16)}</code></div>)}</div> : <p className="scope-note">{chinese ? "当前继续保留上一份 Product 输入；数据流水线完成首次正式激活后会在这里显示 revision 与时间。" : "The prior Product input remains retained until the data pipeline completes its first formal activation."}</p>}</section>
      {recommendationQuery.isLoading ? <LoadingState /> : recommendationQuery.error ? <ErrorState error={recommendationQuery.error} retry={() => void recommendationQuery.refetch()} /> : recommendation?.available && currentRecommendation ? <><CurrentTargetHoldingsPanel members={recommendationMembers} chinese={chinese} /><CurrentRecommendationRankingPanel enrollmentId={data.product_enrollment_id} recommendationFingerprint={currentRecommendation.recommendation_fingerprint!} chinese={chinese} /></> : <section className="product-current-target"><div className="section-heading"><div><p className="eyebrow">CURRENT SELECTION RANKING</p><h2>{chinese ? "尚无已发布排名" : "No published ranking yet"}</h2><p>{pipelineDescription}</p></div><QualityBadge state="warning">{recommendationState}</QualityBadge></div></section>}
      <section className={`workspace-default-card ${data.product_eligibility === "eligible_with_warnings" ? "warning-card" : ""}`}><div><p className="eyebrow">PRODUCT READINESS / DATA DISCLOSURE</p><h2>{chinese ? "产品状态与数据边界" : "Product readiness and data boundary"}</h2><p>{decisionStateDescription(data.decision_pipeline_state, chinese)}</p><p>{chinese ? "冻结回测使用后复权研究价格；当前建议使用独立 raw-price 快照；激活后的 OOS 指标只从激活日累计。" : "Frozen backtests use adjusted research prices; current suggestions use a separate raw-price snapshot; OOS metrics start at activation."}</p></div><QualityBadge state={data.product_eligibility === "eligible" ? "ok" : "partial"}>{data.product_eligibility === "eligible" ? (chinese ? "符合资格" : "Eligible") : (chinese ? "带披露" : "Disclosed warnings")}</QualityBadge>{warningCodes.length ? <ul>{warningCodes.map((code) => <li key={code}><strong>{warningLabels[code]?.[chinese ? "zh" : "en"] ?? code}</strong><code>{code}</code></li>)}</ul> : null}</section>
      <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">LIFECYCLE / APPEND-ONLY AUDIT</p><h2>{chinese ? "产品事件时间线" : "Product event timeline"}</h2></div><strong>{data.lifecycle_events.length}</strong></div>{data.lifecycle_events.length ? <div className="product-event-timeline">{data.lifecycle_events.map((event, index) => <article key={`${String(event.sequence_number)}-${index}`}><span>{String(event.sequence_number)}</span><div><strong>{localizedStatus(String(event.from_lifecycle), chinese)} → {localizedStatus(String(event.to_lifecycle), chinese)}</strong><p>{String(event.reason ?? "—")}</p><small>{event.effective_at ? new Date(String(event.effective_at)).toLocaleString() : "—"} · {String(event.requested_by ?? "—")}</small></div></article>)}</div> : <p className="scope-note">{chinese ? "尚无变更事件；初始状态为 Active。" : "No lifecycle change yet; the initial state is Active."}</p>}</section>
    </div> : null}

    {tab === "performance" ? <div className="product-tab-panel">
      {sourceDiagnostic.isLoading || sourceSeries.isLoading ? <LoadingState /> : sourceDiagnostic.data && sourceSeries.data ? <FrozenBacktestPanel diagnostic={sourceDiagnostic.data} selectedWindow={sourceWindowKey} series={sourceSeries.data} chinese={chinese} onSelectWindow={setSourceWindowKey} /> : <section className="catalog-section warning-card"><h2>{chinese ? "冻结回测不可读" : "Frozen backtest unavailable"}</h2><p>{chinese ? "不会用重算结果替代来源 Evidence。" : "The source Evidence will not be replaced by a recomputation."}</p></section>}
      <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">PROSPECTIVE OOS / ACTIVATION-BOUND</p><h2>{chinese ? "激活后样本外表现" : "Post-activation OOS performance"}</h2><p>{chinese ? "这一块只消费激活后发布的 Product accounting，不与上方冻结回测拼接。" : "This section consumes only post-activation Product accounting and is never spliced onto the frozen backtest."}</p></div><QualityBadge state={data.monitoring_snapshots.length ? "ok" : "warning"}>{data.monitoring_snapshots.length ? (chinese ? "已有监控" : "Monitoring available") : (chinese ? "等待首个快照" : "Awaiting first snapshot")}</QualityBadge></div>{data.monitoring_snapshots.length ? <div className="product-monitoring-grid">{data.monitoring_snapshots.slice(0, 6).map((snapshot, index) => <article key={`${String(snapshot.oos_monitoring_snapshot_id)}-${index}`}><strong>{snapshot.known_at ? new Date(String(snapshot.known_at)).toLocaleString() : "—"}</strong><span>{localizedStatus(String(snapshot.health ?? "unknown"), chinese)}</span><dl><div><dt>{chinese ? "合格决策" : "Eligible"}</dt><dd>{String(snapshot.eligible_decision_count ?? 0)}</dd></div><div><dt>{chinese ? "完成" : "Completed"}</dt><dd>{String(snapshot.completed_decision_count ?? 0)}</dd></div><div><dt>{chinese ? "缺失" : "Missing"}</dt><dd>{String(snapshot.missing_decision_count ?? 0)}</dd></div></dl></article>)}</div> : <div className="product-oos-empty"><strong>{chinese ? "尚无可计算的 OOS NAV" : "No OOS NAV is available yet"}</strong><p>{chinese ? `产品从 ${new Date(data.activation_effective_at).toLocaleString()} 起进入前瞻区；系统会在真实决策和定价快照发布后开始累计。` : `The prospective plane starts at ${new Date(data.activation_effective_at).toLocaleString()} and accumulates only after real decisions and pricing snapshots are published.`}</p></div>}</section>
    </div> : null}

    {tab === "risk" ? <div className="product-tab-panel"><section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">RISK BUDGET / DEFENSE STATE</p><h2>{chinese ? "当前风险暴露" : "Current risk exposure"}</h2></div></div><div className="product-risk-grid"><article><span>{chinese ? "风险预算" : "Risk budget"}</span><strong>{formatPercent(decision?.target_identity?.risk_budget)}</strong></article><article><span>{chinese ? "防守预算" : "Defense budget"}</span><strong>{formatPercent(decision?.target_identity?.defense_budget)}</strong></article><article><span>{chinese ? "现金 / 储备" : "Cash / reserve"}</span><strong>{formatPercent(decision?.reserve_target?.reserve_target_weight ?? decision?.target_identity?.reserve_target_weight)}</strong></article><article><span>{chinese ? "防守系统" : "Defense system"}</span><strong>{display.defense?.none ? (chinese ? "无防守" : "None") : display.defense?.name ?? "—"}</strong></article></div></section><ActiveEnsemblePanel state={data.active_ensemble_state as ProductEnsembleState | null} chinese={chinese} /></div> : null}

    {tab === "method" ? <div className="product-tab-panel"><section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">METHOD / HUMAN-READABLE CONTRACT</p><h2>{chinese ? "从研究定义到产品决策" : "From research definition to Product decision"}</h2></div><Link className="arrow-link" to={`/experiments/results/${sourceEvidenceId}`}>{chinese ? "打开完整来源证据" : "Open source evidence"} →</Link></div><div className="product-method-flow"><article><span>01</span><strong>Universe</strong><p>{data.frequency === "weekly" ? (chinese ? "冻结资产池 · 周频" : "Frozen universe · weekly") : (chinese ? "冻结资产池 · 月频" : "Frozen universe · monthly")}</p></article><b>→</b><article><span>02</span><strong>{chinese ? "模型实际输入" : "Exact model inputs"}</strong><p>{methodInputs.model_features.map((item) => item.display_name ?? item.definition_id).join(" · ") || "—"}</p></article><b>→</b><article><span>03</span><strong>Aggregation</strong><p>{display.aggregation?.name ?? "—"}{signalView ? ` · ${signalView}` : ""}</p></article><b>→</b><article><span>04</span><strong>Allocate / Defend</strong><p>{display.strategy?.name ?? "—"} · {display.defense?.name ?? (chinese ? "无防守" : "No defense")}</p></article></div></section><details className="catalog-section"><summary>{chinese ? "查看配置、披露与完整身份" : "View configuration, disclosure and exact identity"}</summary><pre>{JSON.stringify({ configuration: data.configuration, qualification: data.qualification, monitoring_policy: data.monitoring_policy, data_disclosure: data.data_disclosure }, null, 2)}</pre><div className="product-fingerprint-list"><code>execution · {data.execution_fingerprint}</code><code>configuration · {data.configuration_fingerprint}</code><code>source evidence · {data.source_result_evidence_snapshot_id}</code></div></details></div> : null}

    {lifecycleTarget ? <div className="dialog-backdrop" role="presentation"><section className="modal" role="dialog" aria-modal="true" aria-labelledby="product-lifecycle-title"><p className="eyebrow">{lifecycleTarget === "retired" ? "PHYSICAL PRODUCT DELETION" : "LIFECYCLE EVENT"}</p><h2 id="product-lifecycle-title">{lifecycleActionLabel(lifecycleTarget, chinese)} · {data.name}</h2><p>{lifecycleTarget === "retired" ? (chinese ? "此操作不可恢复：该 Product、版本、建议、运行状态和 Product 专属历史将被物理删除；上游 Graph、Suite 与 Result Evidence 保留，可供重新升级。" : "This cannot be undone. The Product, version, recommendations, runtime state and Product-owned history will be physically deleted; upstream Graph, Suite and Result Evidence remain available for promotion.") : lifecycleTarget === "invalidated" ? (chinese ? "这是不可逆终态，但会保留 Product 历史供审计。" : "This is an irreversible terminal state and retains Product history for audit.") : (chinese ? "该操作会追加生命周期事件，不覆盖历史记录。" : "This appends a lifecycle event and never overwrites history.")}</p><label><span>{chinese ? "原因（必填）" : "Reason (required)"}</span><textarea autoFocus value={lifecycleReason} onChange={(event) => setLifecycleReason(event.target.value)} rows={4} /></label>{lifecycleMutation.error ? <p role="alert">{lifecycleMutation.error instanceof Error ? lifecycleMutation.error.message : String(lifecycleMutation.error)}</p> : null}<footer><button type="button" onClick={() => { setLifecycleTarget(null); setLifecycleReason(""); }}>{chinese ? "取消" : "Cancel"}</button><button className={lifecycleTarget === "retired" || lifecycleTarget === "invalidated" ? "danger" : ""} type="button" disabled={!lifecycleReason.trim() || lifecycleMutation.isPending} onClick={() => lifecycleMutation.mutate({ target: lifecycleTarget, reason: lifecycleReason.trim() })}>{lifecycleMutation.isPending ? "…" : lifecycleTarget === "retired" ? (chinese ? "确认物理删除" : "Confirm physical deletion") : (chinese ? "确认并记录事件" : "Confirm and record event")}</button></footer></section></div> : null}
  </div>;
}

type RecommendationMember = Awaited<ReturnType<typeof api.currentProductRecommendation>>["target_members"][number];

function CurrentTargetHoldingsPanel({ members, chinese }: { members: RecommendationMember[]; chinese: boolean }) {
  const targets = members.filter((item) => item.selected && Number(item.target_weight) > 0);
  return <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">RECOMMENDED TARGET HOLDINGS / SAME RECOMMENDATION</p><h2>{chinese ? "建议目标持仓" : "Recommended target holdings"}</h2><p>{chinese ? "完整展示本期目标权重大于零的风险、防御与储备仓位；搜索或翻页不会改变持仓。" : "All positive-weight risk, defense and reserve targets are shown; ranking search and pagination never change holdings."}</p></div><strong>{targets.length}</strong></div><div className="product-target-table product-ranking-table"><div className="head"><span>{chinese ? "角色 / 资产" : "Role / asset"}</span><span>{chinese ? "名次 / 分数" : "Rank / score"}</span><span>{chinese ? "目标权重" : "Target weight"}</span></div>{targets.map((item) => <div key={`target:${item.security_id ?? item.asset_key}`}><span><strong>{item.member_role.toUpperCase()} · {item.symbol ?? item.asset_key}</strong><code>{item.name ?? item.asset_key}</code></span><span>{item.model_rank ? `#${item.model_rank}` : "—"} · {item.model_score ?? "—"}</span><span><strong>{formatPercent(item.target_weight)}</strong></span></div>)}</div></section>;
}

function CurrentRecommendationRankingPanel({ enrollmentId, recommendationFingerprint, chinese }: { enrollmentId: string; recommendationFingerprint: string; chinese: boolean }) {
  const [search, setSearch] = useState("");
  const ranking = useInfiniteQuery({
    queryKey: ["current", "products", enrollmentId, "recommendation", recommendationFingerprint, "ranking", search.trim()],
    initialPageParam: null as string | null,
    queryFn: async ({ pageParam }) => {
      const page = await api.currentProductRecommendationRanking(enrollmentId, { limit: 50, cursor: pageParam, search, recommendationFingerprint });
      if (page.recommendation_fingerprint !== recommendationFingerprint) throw new Error("Recommendation ranking identity changed; reload the Product");
      return page;
    },
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const items = ranking.data?.pages.flatMap((page) => page.items) ?? [];
  const exportBase = `/api/v2/current/products/${encodeURIComponent(enrollmentId)}/recommendation/ranking`;
  const exportIdentity = `?recommendation_fingerprint=${encodeURIComponent(recommendationFingerprint)}`;
  return ranking.isLoading ? <LoadingState /> : ranking.error ? <ErrorState error={ranking.error} retry={() => void ranking.refetch()} /> : <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">IMMUTABLE CANDIDATE RANKING / SAME RECOMMENDATION</p><h2>{chinese ? "完整候选排名与替代选择" : "Full candidate ranking and alternatives"}</h2><p>{chinese ? "排名、入选状态和目标权重来自同一份冻结建议；可以搜索候选替代品或导出完整排名。" : "Ranks, selection states and target weights come from one frozen Recommendation; search alternatives or export the full ranking."}</p></div><strong>{items.length}/{ranking.data?.pages[0]?.total ?? 0}</strong></div><div className="product-lab-toolbar"><label><span>{chinese ? "搜索完整冻结排名" : "Search full frozen ranking"}</span><input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder={chinese ? "代码、名称或资产 key" : "Symbol, name, or asset key"} /></label><div><a className="button-link" href={`${exportBase}.csv${exportIdentity}`}>CSV</a> <a className="button-link" href={`${exportBase}.json${exportIdentity}`}>JSON</a></div></div><div className="product-target-table product-ranking-table"><div className="head"><span>{chinese ? "名次 / 资产" : "Rank / asset"}</span><span>{chinese ? "模型分数" : "Model score"}</span><span>{chinese ? "状态 / 权重" : "State / weight"}</span></div>{items.map((item) => <div key={item.security_id ?? item.asset_key}><span><strong>{item.model_rank ? `#${item.model_rank}` : "—"} · {item.symbol ?? item.asset_key}</strong><code>{item.name ?? item.asset_key}</code></span><span>{item.model_score ?? "—"}</span><span>{item.selected ? `${item.retained_by_buffer ? (chinese ? "缓冲保留" : "Retained") : (chinese ? "本期入选" : "Selected")} · ${formatPercent(item.target_weight)}` : item.rankable ? (chinese ? "候选" : "Candidate") : (item.missing_reason ?? (chinese ? "不可排名" : "Unrankable"))}</span></div>)}</div>{ranking.hasNextPage ? <button type="button" disabled={ranking.isFetchingNextPage} onClick={() => void ranking.fetchNextPage()}>{ranking.isFetchingNextPage ? "…" : (chinese ? "继续载入排名" : "Load more ranking")}</button> : null}</section>;
}

function ActiveEnsemblePanel({ state, chinese }: { state: ProductEnsembleState | null; chinese: boolean }) {
  if (!state) return <section className="catalog-section"><h2>{chinese ? "尚无生效模型状态" : "No active model state"}</h2><p>{chinese ? "确定性产品或尚未完成首次训练时，这里保持为空。" : "This remains empty for deterministic Products or before the first completed training state."}</p></section>;
  return <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">ACTIVE MODEL STATE / ATOMIC SET</p><h2>{chinese ? "当前生效模型" : "Active model state"}</h2></div><QualityBadge state="ok">v{state.state_version_number ?? 1}</QualityBadge></div><div className="scope-strip"><div><span>{chinese ? "成员" : "Members"}</span><strong>{state.member_count ?? state.state_document?.members?.length ?? 0}</strong></div><div><span>{chinese ? "激活日" : "Activated"}</span><strong>{state.activated_session ?? "—"}</strong></div><div><span>{chinese ? "失败政策" : "Failure policy"}</span><strong>{state.state_document?.failure_policy ?? "—"}</strong></div><div><span>{chinese ? "指纹" : "Fingerprint"}</span><code>{state.state_fingerprint?.slice(0, 16) ?? "—"}</code></div></div></section>;
}

function lifecycleActionLabel(target: LifecycleTarget, chinese: boolean) {
  const labels: Record<LifecycleTarget, [string, string]> = {
    active: ["恢复运行", "Resume"],
    suspended: ["暂停", "Suspend"],
    retired: ["退役", "Retire"],
    invalidated: ["标记失效", "Invalidate"],
  };
  return labels[target][chinese ? 0 : 1];
}

function formatPercent(value: string | undefined) {
  if (value === undefined) return "—";
  const numeric = Number(value);
  return Number.isFinite(numeric) ? `${(numeric * 100).toFixed(2)}%` : "—";
}
