import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, useParams } from "react-router-dom";

import { api } from "../api/client";
import { EmptyState, ErrorState, LoadingState, QualityBadge } from "../components/QueryState";
import { FrozenBacktestPanel } from "./ExperimentResultPage";

type ProductDisplay = {
  direct_inputs?: Array<{ name?: string; variant_key?: string }>;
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
type ResearchProduct = {
  product_key: string;
  candidate_id: string;
  display_name: string;
  description: string;
  candidate_type: string;
  frequency: "weekly" | "monthly" | "mixed_union";
  target: string;
  top_k: number;
  primary_cost_bps: number;
  factor_ids: string[];
  context_ids?: string[];
  aggregation: { kind?: string };
  p00_policy: string;
  metrics: { cagr: number; sharpe: number; maximum_drawdown: number };
  runtime_state: string;
};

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
  ordered_net_asset_targets?: Array<{
    asset_id?: string;
    asset_key?: string;
    target_weight?: string;
  }>;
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
    retired: ["已退役", "Retired"], invalidated: ["已失效", "Invalidated"],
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
  const [portfolioRisk, setPortfolioRisk] = useState("NONE");
  const [positionExit, setPositionExit] = useState("NONE");
  const catalog = useQuery({ queryKey: ["current", "products"], queryFn: api.currentProducts, refetchInterval: 5000 });
  const researchCatalog = useQuery({
    queryKey: ["current", "research-products"],
    queryFn: api.researchProducts,
    staleTime: Infinity,
  });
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

  if ((catalog.isLoading && researchCatalog.isLoading) || (enrollmentId && detail.isLoading)) return <LoadingState />;
  const error = detail.error ?? (enrollmentId ? catalog.error : null);
  if (error) return <ErrorState error={error} retry={() => void (enrollmentId ? detail.refetch() : catalog.refetch())} />;
  if (enrollmentId && detail.data) return <ProductLabDetail data={detail.data} chinese={chinese} />;
  if (!catalog.data && !researchCatalog.data) return <EmptyState />;

  const researchProducts = (researchCatalog.data?.products ?? []) as ResearchProduct[];
  const defenseAxes = researchCatalog.data?.defense_axes as {
    portfolio_risk?: string[];
    position_exit?: string[];
  } | undefined;
  const enrolledItems = catalog.data?.items ?? [];

  return <div className="page products-page">
    <header className="page-heading"><div><p className="eyebrow">V0.23 PRODUCT / RESEARCH CATALOG</p><h1>{chinese ? "美股研究 Product" : "US Research Products"}</h1><p>{chinese ? "XB06 最终十个候选全部开放研究，不做绩效淘汰；研究回测与前瞻运行状态严格分开。" : "All ten final XB06 candidates are available for research without a performance gate; frozen research evidence remains separate from prospective runtime state."}</p></div><QualityBadge state={researchCatalog.data ? "ok" : "warning"}>{chinese ? "仅研究" : "Research only"}</QualityBadge></header>
    <section className="scope-strip"><div><span>{chinese ? "研究策略" : "Research strategies"}</span><strong>{researchProducts.length}</strong></div><div><span>{chinese ? "已登记运行" : "Enrolled runtime"}</span><strong>{enrolledItems.length}</strong></div><div><span>{chinese ? "选股" : "Selection"}</span><strong>Top 20 · Equal weight</strong></div><div><span>{chinese ? "权限" : "Authorization"}</span><strong>{chinese ? "研究，不授权实盘" : "Research, not live trading"}</strong></div></section>
    {researchCatalog.error ? <section className="workspace-default-card warning-card"><div><h2>{chinese ? "研究目录暂时不可读" : "Research catalog unavailable"}</h2><p>{String(researchCatalog.error)}</p></div></section> : null}
    {researchProducts.length > 0 ? <>
      <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">INDEPENDENT DEFENSE AXES</p><h2>{chinese ? "研究防御组合" : "Research defense combination"}</h2><p>{chinese ? "P00 控制组合风险预算；ATR 止损/止盈控制单个持仓。两者默认关闭并独立选择。" : "P00 controls portfolio risk budget; ATR exits control individual positions. Both are opt-in and independently selected."}</p></div><QualityBadge state="ok">{portfolioRisk} + {positionExit}</QualityBadge></div><div className="product-lab-toolbar"><label><span>{chinese ? "组合风险" : "Portfolio risk"}</span><select aria-label={chinese ? "组合风险" : "Portfolio risk"} value={portfolioRisk} onChange={(event) => setPortfolioRisk(event.target.value)}>{(defenseAxes?.portfolio_risk ?? ["NONE", "P00_RSP_SPY63"]).map((value) => <option key={value} value={value}>{value === "NONE" ? (chinese ? "关闭" : "None") : "P00 · RSP/SPY 63"}</option>)}</select></label><label><span>{chinese ? "持仓退出" : "Position exit"}</span><select aria-label={chinese ? "持仓退出" : "Position exit"} value={positionExit} onChange={(event) => setPositionExit(event.target.value)}>{(defenseAxes?.position_exit ?? ["NONE", "STOP_ATR2", "TAKE_ATR3", "BOTH_ATR2_ATR3"]).map((value) => <option key={value} value={value}>{value}</option>)}</select></label></div><p className="scope-note">{chinese ? "ATR20 使用总回报复权 OHLC；收盘严格触发、下一交易日开盘退出；退出后不补位、不重新归一化，下一基础调仓日才允许重新进入。" : "ATR20 uses total-return-adjusted OHLC. A strict close trigger exits at the next session open; no replacement or renormalization occurs before the next base rebalance."}</p></section>
      <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">XB06 / ALL FINAL CANDIDATES</p><h2>{chinese ? "全部十个研究 Product" : "All ten research Products"}</h2><p>{chinese ? "下列策略全部上线供研究，由你决定最终保留项。" : "Every strategy below is exposed for research; retention remains your decision."}</p></div><strong>{researchProducts.length}/10</strong></div><div className="diagnostic-card-grid">{researchProducts.map((product) => <article key={product.product_key}><span>{product.frequency === "weekly" ? (chinese ? "周频" : "Weekly") : product.frequency === "monthly" ? (chinese ? "月频" : "Monthly") : (chinese ? "周/月联合" : "Mixed union")}</span><h3>{product.display_name}</h3><code>{product.candidate_id}</code><p>{product.description}</p><div className="scope-strip"><div><span>CAGR</span><strong>{(product.metrics.cagr * 100).toFixed(1)}%</strong></div><div><span>Sharpe</span><strong>{product.metrics.sharpe.toFixed(2)}</strong></div><div><span>Max DD</span><strong>{(product.metrics.maximum_drawdown * 100).toFixed(1)}%</strong></div></div><p className="scope-note">{product.factor_ids.concat(product.context_ids ?? []).join(" · ") || product.aggregation.kind} · Top {product.top_k} · {product.primary_cost_bps} bps</p><QualityBadge state="ok">{chinese ? "研究可用" : "Research ready"}</QualityBadge></article>)}</div></section>
    </> : null}
    {catalog.error ? <section className="workspace-default-card warning-card"><div><h2>{chinese ? "前瞻运行目录暂时离线" : "Prospective runtime catalog is offline"}</h2><p>{chinese ? "十个研究 Product 仍可检查；数据库恢复后会继续显示登记版本与当前决策。" : "The ten research Products remain inspectable; enrolled versions and current decisions return when the database is available."}</p></div></section> : null}
    <section className="scope-strip"><div><span>{chinese ? "登记总数" : "Enrolled total"}</span><strong>{enrolledItems.length}</strong></div><div><span>{chinese ? "运行中" : "Active"}</span><strong>{enrolledItems.filter((item) => item.lifecycle === "active").length}</strong></div><div><span>{chinese ? "定义" : "Identity"}</span><strong>Result Evidence → Product</strong></div><div><span>{chinese ? "模式" : "Mode"}</span><strong>{chinese ? "前瞻样本外" : "Prospective OOS"}</strong></div></section>
    <section className="product-lab-toolbar"><div><h2>{chinese ? "策略家族与版本" : "Strategy families and versions"}</h2><p>{chinese ? "同一产品定义的执行版本集中展示；默认隐藏已退役和已失效版本。" : "Execution versions of one Product definition stay together; retired and invalidated versions are hidden by default."}</p></div><label><input type="checkbox" checked={showRetired} onChange={(event) => setShowRetired(event.target.checked)} /> {chinese ? "查看退役版本" : "Show retired versions"}</label></section>
    {enrolledItems.length === 0 ? <section className="workspace-default-card"><div><h2>{chinese ? "尚无前瞻登记版本" : "No prospective enrollment yet"}</h2><p>{chinese ? "这不影响上方十个策略用于研究；登记运行状态会在完成实验身份冻结后出现。" : "This does not block research on the ten strategies above; prospective enrollment appears after an experiment identity is frozen."}</p></div><Link className="arrow-link" to="/experiments">{chinese ? "打开实验排行榜" : "Open experiment leaderboard"} →</Link></section> : families.length ? <section className="product-family-grid">{families.map(({ productKey, versions }) => {
      const current = versions[0];
      const display = current.display as ProductDisplay;
      const ready = current.decision_count > 0 && current.decision_pipeline_state !== "waiting_for_input";
      return <article className="product-family-card" key={productKey}><header><div><p className="eyebrow">PRODUCT FAMILY</p><h2>{current.name}</h2><code>{productKey}</code></div><QualityBadge state={ready ? "ok" : "warning"}>{ready ? (chinese ? "有当前决策" : "Current decision ready") : (chinese ? "等待当前决策" : "Awaiting current decision")}</QualityBadge></header><div className="product-method-strip"><span>{chinese ? "资产域" : "Universe"}<strong>{current.frequency === "weekly" ? (chinese ? "周频" : "Weekly") : (chinese ? "月频" : "Monthly")}</strong></span><b>→</b><span>{chinese ? "聚合" : "Aggregation"}<strong>{display.aggregation?.name ?? "—"}</strong></span><b>→</b><span>{chinese ? "配置" : "Allocation"}<strong>{display.strategy?.name ?? "—"}</strong></span><b>→</b><span>{chinese ? "防守" : "Defense"}<strong>{display.defense?.none ? (chinese ? "无防守" : "None") : display.defense?.name ?? "—"}</strong></span></div><div className="product-version-list">{versions.map((item, index) => <Link to={`/products/${item.product_enrollment_id}`} key={item.product_enrollment_id}><span><strong>v{item.execution_version_number}</strong>{index === 0 ? <em>{chinese ? "当前版本" : "Current"}</em> : null}</span><span>{localizedStatus(item.lifecycle, chinese)} · {localizedStatus(item.health, chinese)}</span><span>{item.next_pending_decision_session ?? item.latest_decision_session ?? "—"}</span><b>→</b></Link>)}</div></article>;
    })}</section> : <section className="workspace-default-card"><div><h2>{chinese ? "没有可见的活跃版本" : "No visible active versions"}</h2><p>{chinese ? "打开“查看退役版本”可以审计历史产品。" : "Enable “Show retired versions” to inspect historical Products."}</p></div></section>}
  </div>;
}

type Detail = Awaited<ReturnType<typeof api.currentProduct>>;

// Retained until WP5 verifies zero runtime references and removes the legacy detail surface.
// eslint-disable-next-line @typescript-eslint/no-unused-vars
function CurrentProductDetail({ data, chinese }: { data: Detail; chinese: boolean }) {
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
    staleTime: Infinity,
  });
  const display = (data.display ?? {}) as ProductDisplay;
  const latest = data.latest_decision as { session_date?: string; decision_status?: string; decision_document?: unknown } | null;
  const lifecycle = data.lifecycle ?? "unknown";
  const health = data.health ?? "unknown";
  const monitoringSnapshots = data.monitoring_snapshots ?? [];
  const warningCodes = data.warning_codes ?? [];
  const dataDisclosure = data.data_disclosure ?? {};
  const ensembleState = data.active_ensemble_state as ProductEnsembleState | null;
  return <div className="page products-page">
    <Link className="arrow-link" to="/products">← {chinese ? "返回 Product 列表" : "Back to Products"}</Link>
    <header className="page-heading"><div><p className="eyebrow">V0.23 PRODUCT / {lifecycle.toUpperCase()}</p><h1>{data.name}</h1><p>{chinese ? "该 Product 冻结自一条具体实验结果；研究回测与激活后的样本外记录严格分离。" : "This Product is frozen from one exact experiment result. Research backtest and post-activation OOS records remain separate."}</p></div><QualityBadge state={health === "healthy" ? "ok" : "partial"}>{localizedStatus(health, chinese)}</QualityBadge></header>
    <section className="scope-strip"><div><span>{chinese ? "生命周期" : "Lifecycle"}</span><strong>{localizedStatus(lifecycle, chinese)}</strong></div><div><span>{chinese ? "状态" : "Health"}</span><strong>{localizedStatus(health, chinese)}</strong></div><div><span>{chinese ? "激活时间" : "Activated"}</span><strong>{data.activation_effective_at ? new Date(data.activation_effective_at).toLocaleString() : "—"}</strong></div><div><span>{chinese ? "监控快照" : "Monitoring snapshots"}</span><strong>{monitoringSnapshots.length}</strong></div></section>
    <section className={`workspace-default-card ${data.product_eligibility === "eligible_with_warnings" ? "warning-card" : ""}`}><div><p className="eyebrow">PRODUCT DATA DISCLOSURE</p><h2>{chinese ? "数据口径与已知限制" : "Data basis and known limitations"}</h2><p>{data.product_data_disclosure_id ? (chinese ? "该 Product 冻结自历史成分 PIT 与回溯价格快照；所有免费数据修复、统一排除和备用源均随版本保留。" : "This Product freezes historical-membership PIT and retrospective prices; free-source repairs, exclusions, and alternates remain versioned.") : (chinese ? "这是在 M107 披露契约之前创建的历史 Product；旧身份保持可读，但未回填新的披露。" : "This legacy Product predates the M107 disclosure contract and remains readable without synthetic backfill.")}</p></div><QualityBadge state={data.product_eligibility === "eligible" ? "ok" : "partial"}>{data.product_eligibility === "eligible" ? (chinese ? "符合资格" : "Eligible") : (chinese ? "带数据警告" : "Data warnings")}</QualityBadge>{warningCodes.length > 0 && <ul>{warningCodes.map((code) => <li key={code}><strong>{warningLabels[code]?.[chinese ? "zh" : "en"] ?? code}</strong><code>{code}</code></li>)}</ul>}</section>
    {Object.keys(dataDisclosure).length > 0 && <details className="catalog-section"><summary>{chinese ? "查看冻结数据身份与未来输入政策" : "View frozen data identities and future-input policy"}</summary><pre>{JSON.stringify(dataDisclosure, null, 2)}</pre></details>}
    {sourceDiagnostic.isLoading || sourceSeries.isLoading
      ? <section className="catalog-section"><LoadingState /></section>
      : sourceDiagnostic.data && sourceSeries.data
        ? <FrozenBacktestPanel diagnostic={sourceDiagnostic.data} selectedWindow={sourceWindowKey} series={sourceSeries.data} chinese={chinese} onSelectWindow={setSourceWindowKey} />
        : <section className="catalog-section warning-card"><div className="section-heading"><div><p className="eyebrow">SOURCE RESULT / RETENTION ERROR</p><h2>{chinese ? "冻结研究回测暂时不可读" : "Frozen research backtest is temporarily unavailable"}</h2><p>{chinese ? "Product 身份仍然有效，但来源 Evidence 或曲线读取失败；系统不会用空值或重新计算的结果替代它。" : "The Product identity remains valid, but its source Evidence or series could not be read. The system will not replace it with empty or recomputed values."}</p></div><Link className="arrow-link" to={`/experiments/results/${sourceEvidenceId}`}>{chinese ? "检查来源证据" : "Inspect source evidence"} →</Link></div></section>}
    <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">SOURCE RESULT / FROZEN CONFIGURATION</p><h2>{chinese ? "来源实验与配置" : "Source experiment and configuration"}</h2></div><Link className="arrow-link" to={`/experiments/results/${sourceEvidenceId}`}>{chinese ? "打开完整证据" : "Open full evidence"} →</Link></div><div className="result-configuration-grid"><article><span>{chinese ? "进入聚合的因子 / 信号" : "Inputs entering aggregation"}</span><ul>{(display.direct_inputs ?? []).map((item) => <li key={item.variant_key}><strong>{item.name ?? item.variant_key}</strong><code>{item.variant_key}</code></li>)}</ul></article><article><span>{chinese ? "聚合器" : "Aggregator"}</span><strong>{display.aggregation?.name ?? "—"}</strong><code>{display.aggregation?.family_key}</code>{display.aggregation?.trainable_ensemble && <div className="ensemble-summary"><p>{chinese ? `${display.aggregation.trainable_ensemble.member_count ?? 0} 个内部成员` : `${display.aggregation.trainable_ensemble.member_count ?? 0} internal members`}</p>{display.aggregation.trainable_ensemble.target_groups?.map((group) => <small key={group.target_key}>{group.target_name ?? group.target_key}: {group.members?.map((member) => member.training_preset_name ?? member.training_preset_key).join(" · ")}</small>)}</div>}</article><article><span>{chinese ? "策略" : "Strategy"}</span><strong>{display.strategy?.name ?? "—"}</strong><p>{display.strategy?.parameter_preset?.name}</p></article><article><span>{chinese ? "防御" : "Defense"}</span><strong>{display.defense?.none ? (chinese ? "无防御" : "No defense") : display.defense?.name ?? "—"}</strong></article></div></section>
    {ensembleState && <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">ACTIVE MODEL STATE / COMPLETE ATOMIC SET</p><h2>{chinese ? "当前生效的模型状态" : "Active model state"}</h2><p>{chinese ? "Product 的每次前瞻决策只使用这组完整、已发布的冻结模型；重训练失败时继续保留上一组完整状态。" : "Every prospective decision uses this complete published frozen model set. A failed retrain retains the previous complete state."}</p></div><QualityBadge state="ok">v{ensembleState.state_version_number ?? 1}</QualityBadge></div><div className="scope-strip"><div><span>{chinese ? "成员数" : "Members"}</span><strong>{ensembleState.member_count ?? ensembleState.state_document?.members?.length ?? 0}</strong></div><div><span>{chinese ? "激活计划日" : "Activated session"}</span><strong>{ensembleState.activated_session ?? "—"}</strong></div><div><span>{chinese ? "失败政策" : "Failure policy"}</span><strong>{ensembleState.state_document?.failure_policy === "retain_previous_complete_state" ? (chinese ? "保留上一完整状态" : "Retain prior complete state") : ensembleState.state_document?.failure_policy ?? "—"}</strong></div><div><span>{chinese ? "状态指纹" : "State fingerprint"}</span><code>{ensembleState.state_fingerprint?.slice(0, 16) ?? "—"}…</code></div></div><div className="diagnostic-card-grid">{ensembleState.state_document?.members?.map((member) => <article key={`${member.ordinal}:${member.target_key}:${member.training_preset_key}`}><span>{chinese ? `成员 ${Number(member.ordinal ?? 0) + 1}` : `Member ${Number(member.ordinal ?? 0) + 1}`}</span><h3>{member.target_key ?? "—"}</h3><p>{member.training_preset_key ?? "—"}</p><code>{member.adapter_key ?? "—"}</code></article>)}</div></section>}
    <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">PROSPECTIVE OOS</p><h2>{chinese ? "样本外决策与监控" : "OOS decisions and monitoring"}</h2></div><QualityBadge state={data.decision_pipeline_state === "waiting_for_input" ? "warning" : "ok"}>{decisionState(data.decision_pipeline_state, chinese)}</QualityBadge></div><article className={`workspace-default-card ${data.decision_pipeline_state === "waiting_for_input" ? "warning-card" : ""}`}><div><h3>{decisionState(data.decision_pipeline_state, chinese)}</h3><p>{decisionStateDescription(data.decision_pipeline_state, chinese)}</p>{data.next_pending_decision_cutoff_at && <p className="scope-note">{chinese ? "下一截止时间" : "Next cutoff"}：{new Date(data.next_pending_decision_cutoff_at).toLocaleString()}</p>}{data.next_product_input_available_at && <p className="scope-note">{chinese ? "输入冻结时间" : "Input frozen at"}：{new Date(data.next_product_input_available_at).toLocaleString()}</p>}</div></article><div className="scope-strip"><div><span>{chinese ? "已发布决策" : "Published decisions"}</span><strong>{data.decision_count}</strong></div><div><span>{chinese ? "已完成" : "Completed"}</span><strong>{data.completed_decision_count}</strong></div><div><span>{chinese ? "缺失" : "Missing"}</span><strong>{data.missing_decision_count}</strong></div><div><span>{chinese ? "下一计划日" : "Next scheduled"}</span><strong>{data.next_pending_decision_session ?? "—"}</strong></div><div><span>{chinese ? "最新决策日" : "Latest decision"}</span><strong>{latest?.session_date ?? data.latest_decision_session ?? "—"}</strong></div><div><span>{chinese ? "频率" : "Frequency"}</span><strong>{data.frequency === "weekly" ? (chinese ? "周频" : "Weekly") : data.frequency === "monthly" ? (chinese ? "月频" : "Monthly") : "—"}</strong></div></div>{latest ? <details><summary>{chinese ? "查看最新不可变决策" : "View latest immutable decision"}</summary><pre>{JSON.stringify(latest.decision_document ?? latest, null, 2)}</pre></details> : <p className="scope-note">{data.first_eligible_decision_session ? (chinese ? `首个可执行决策日为 ${data.first_eligible_decision_session}；到期前 Product 保持观察状态。` : `The first eligible decision session is ${data.first_eligible_decision_session}; the Product remains under observation until then.`) : (chinese ? "尚未发布首个可执行决策日。" : "The first eligible decision session has not been published yet.")}</p>}</section>
  </div>;
}

type ProductLabTab = "overview" | "performance" | "risk" | "method";
type LifecycleTarget = "active" | "suspended" | "retired" | "invalidated";

function ProductLabDetail({ data, chinese }: { data: Detail; chinese: boolean }) {
  const queryClient = useQueryClient();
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
    mutationFn: ({ target, reason }: { target: LifecycleTarget; reason: string }) => api.changeCurrentProductLifecycle(
      data.product_enrollment_id,
      {
        idempotencyKey: crypto.randomUUID(),
        expectedSequence: data.next_lifecycle_sequence,
        target,
        reasonCode: `manual_${target}`,
        reason,
        effectiveAt: new Date().toISOString(),
      },
    ),
    onSuccess: async () => {
      setLifecycleTarget(null);
      setLifecycleReason("");
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: ["current", "products"] }),
        queryClient.invalidateQueries({ queryKey: ["current", "products", data.product_enrollment_id] }),
      ]);
    },
  });
  const display = (data.display ?? {}) as ProductDisplay;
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
    ordered_net_asset_targets: recommendationMembers
      .filter((item) => item.member_role !== "reserve")
      .map((item) => ({
        asset_id: item.security_id ?? undefined,
        asset_key: item.asset_key,
        target_weight: item.target_weight,
      })),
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
  const pipelineStatus = String(recommendation?.next_pipeline?.status ?? data.decision_pipeline_state);
  const pipelineCode = pipelineStatus === "succeeded"
    ? "no_failure"
    : String(recommendation?.latest_attempt?.root_cause_code ?? recommendation?.next_pipeline?.first_root_cause_code ?? "no_failure");
  const productHeads = dataFreshness.data?.channels.filter(
    (channel) => channel.channel_key === "product_consumable"
      && channel.dataset_key === data.baseline_dataset_key,
  ) ?? [];

  return <div className="page products-page product-lab-detail">
    <Link className="arrow-link" to="/products">← {chinese ? "返回产品池" : "Back to Product pool"}</Link>
    <header className="page-heading product-lab-heading"><div><p className="eyebrow">MIGRATORY BIRD PRODUCT LAB / V{data.execution_version_number}</p><h1>{data.name}</h1><p>{chinese ? "一个页面同时给出冻结研究证据、本周期选股排名与激活后的前瞻记录；当前版本只提供排名建议，不提供买卖数量或仓位管理。" : "One page presents frozen research evidence, the current selection ranking and prospective records. This version provides rankings, not trade sizing or position management."}</p></div><div className="product-lab-status"><QualityBadge state={data.health === "healthy" ? "ok" : "partial"}>{localizedStatus(data.health, chinese)}</QualityBadge><strong>{localizedStatus(data.lifecycle, chinese)}</strong><small>{decisionState(data.decision_pipeline_state, chinese)} · {productRuntime.data?.ready ? (chinese ? "持续服务在线" : "Continuous worker online") : (chinese ? "持续服务不可用" : "Continuous worker unavailable")}</small></div></header>
    <section className="product-identity-strip"><span><small>UNIVERSE / FREQUENCY</small><strong>{data.frequency === "weekly" ? (chinese ? "周频" : "Weekly") : (chinese ? "月频" : "Monthly")}</strong></span><span><small>FACTOR / MODEL</small><strong>{display.aggregation?.name ?? "—"}</strong></span><span><small>ALLOCATION / POLICY</small><strong>{display.strategy?.name ?? "—"} · {display.defense?.none ? (chinese ? "无防守" : "No defense") : display.defense?.name ?? "—"}</strong></span><span><small>DATA / NEXT DECISION</small><strong>{data.next_pending_decision_session ?? currentRecommendation?.decision_session ?? latest?.session_date ?? "—"}</strong></span></section>
    <section className="product-lifecycle-bar"><div><span>{chinese ? "生命周期" : "Lifecycle"}</span><strong>{localizedStatus(data.lifecycle, chinese)}</strong><code>sequence {data.next_lifecycle_sequence}</code></div><div className="product-lifecycle-actions">{allowedTargets.map((target) => <button className={target === "retired" || target === "invalidated" ? "danger" : ""} type="button" key={target} onClick={() => setLifecycleTarget(target)}>{lifecycleActionLabel(target, chinese)}</button>)}</div></section>
    <nav className="product-lab-tabs" aria-label={chinese ? "产品详情" : "Product details"}>{tabs.map((item) => <button type="button" className={tab === item.key ? "active" : ""} aria-current={tab === item.key ? "page" : undefined} onClick={() => setTab(item.key)} key={item.key}>{chinese ? item.zh : item.en}</button>)}</nav>

    {tab === "overview" ? <div className="product-tab-panel">
      <section className={`catalog-section ${recommendationState === "carried_forward_degraded" ? "warning-card" : ""}`}><div className="section-heading"><div><p className="eyebrow">CURRENT RANKING / DATA / PIPELINE</p><h2>{chinese ? "当前选股建议与数据更新" : "Current selection recommendation and data update"}</h2><p>{chinese ? "新一期等待或失败不会清空上一份成功排名；页面始终显示最近一次已成功发布的建议。" : "A pending or failed successor never clears the last successful ranking; the page always keeps the latest successfully published recommendation."}</p></div><QualityBadge state={decisionReady ? (recommendationState === "carried_forward_degraded" ? "warning" : "ok") : "warning"}>{recommendationState}</QualityBadge></div><div className="scope-strip"><div><span>{chinese ? "排名数据日" : "Ranking data date"}</span><strong>{currentRecommendation?.decision_session ?? "—"}</strong><code>{currentRecommendation?.source_kind === "bootstrap_research" ? "bootstrap_research" : "completed_oos"}</code></div><div><span>{chinese ? "本期流水线" : "Latest pipeline"}</span><strong>{pipelineStatus}</strong><code>{pipelineCode}</code></div><div><span>{chinese ? "本期入选" : "Selected this period"}</span><strong>{currentRecommendation?.selected_risk_count ?? 0}</strong><code>{chinese ? "完整排名见下方；不计算买卖数量" : "full ranking below; no trade sizing"}</code></div></div></section>
      <section className={`catalog-section ${dataFreshness.data?.first_root_cause ? "warning-card" : ""}`}><div className="section-heading"><div><p className="eyebrow">DATA FRESHNESS / PRODUCT-CONSUMABLE</p><h2>{chinese ? "当前可消费数据" : "Current consumable data"}</h2><p>{chinese ? "Product 只会固定到明确激活且通过 Gate 的不可变版本，不会读取尚未物化的逻辑最新数据。" : "Products pin only explicitly activated immutable revisions with a passing Gate; they never consume an unmaterialized logical-current revision."}</p></div><QualityBadge state={dataFreshness.data?.first_root_cause ? "warning" : productHeads.length ? "ok" : "partial"}>{productHeads.length ? (chinese ? "已有可用头" : "Head available") : (chinese ? "等待首次激活" : "Awaiting activation")}</QualityBadge></div>{dataFreshness.error ? <p role="alert">{String(dataFreshness.error)}</p> : productHeads.length ? <div className="scope-strip">{productHeads.slice(0, 4).map((head) => <div key={`${head.dataset_key}:${head.sequence_number}`}><span>{head.dataset_key}</span><strong>{new Date(head.activated_at).toLocaleString()}</strong><code>{head.dataset_revision_manifest_id.slice(0, 16)}</code></div>)}</div> : <p className="scope-note">{chinese ? "当前继续保留上一份 Product 输入；数据流水线完成首次正式激活后会在这里显示 revision 与时间。" : "The prior Product input remains retained until the data pipeline completes its first formal activation."}</p>}</section>
      {currentRecommendation ? <CurrentRecommendationRankingPanel enrollmentId={data.product_enrollment_id} chinese={chinese} /> : <section className="product-current-target"><div className="section-heading"><div><p className="eyebrow">CURRENT SELECTION RANKING</p><h2>{chinese ? "尚无已发布排名" : "No published ranking yet"}</h2><p>{decisionStateDescription(data.decision_pipeline_state, chinese)}</p></div><QualityBadge state="warning">{recommendationState}</QualityBadge></div></section>}
      <section className={`workspace-default-card ${data.product_eligibility === "eligible_with_warnings" ? "warning-card" : ""}`}><div><p className="eyebrow">PRODUCT READINESS / DATA DISCLOSURE</p><h2>{chinese ? "产品状态与数据边界" : "Product readiness and data boundary"}</h2><p>{decisionStateDescription(data.decision_pipeline_state, chinese)}</p><p>{chinese ? "冻结回测使用后复权研究价格；当前建议使用独立 raw-price 快照；激活后的 OOS 指标只从激活日累计。" : "Frozen backtests use adjusted research prices; current suggestions use a separate raw-price snapshot; OOS metrics start at activation."}</p></div><QualityBadge state={data.product_eligibility === "eligible" ? "ok" : "partial"}>{data.product_eligibility === "eligible" ? (chinese ? "符合资格" : "Eligible") : (chinese ? "带披露" : "Disclosed warnings")}</QualityBadge>{warningCodes.length ? <ul>{warningCodes.map((code) => <li key={code}><strong>{warningLabels[code]?.[chinese ? "zh" : "en"] ?? code}</strong><code>{code}</code></li>)}</ul> : null}</section>
      <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">LIFECYCLE / APPEND-ONLY AUDIT</p><h2>{chinese ? "产品事件时间线" : "Product event timeline"}</h2></div><strong>{data.lifecycle_events.length}</strong></div>{data.lifecycle_events.length ? <div className="product-event-timeline">{data.lifecycle_events.map((event, index) => <article key={`${String(event.sequence_number)}-${index}`}><span>{String(event.sequence_number)}</span><div><strong>{localizedStatus(String(event.from_lifecycle), chinese)} → {localizedStatus(String(event.to_lifecycle), chinese)}</strong><p>{String(event.reason ?? "—")}</p><small>{event.effective_at ? new Date(String(event.effective_at)).toLocaleString() : "—"} · {String(event.requested_by ?? "—")}</small></div></article>)}</div> : <p className="scope-note">{chinese ? "尚无变更事件；初始状态为 Active。" : "No lifecycle change yet; the initial state is Active."}</p>}</section>
    </div> : null}

    {tab === "performance" ? <div className="product-tab-panel">
      {sourceDiagnostic.isLoading || sourceSeries.isLoading ? <LoadingState /> : sourceDiagnostic.data && sourceSeries.data ? <FrozenBacktestPanel diagnostic={sourceDiagnostic.data} selectedWindow={sourceWindowKey} series={sourceSeries.data} chinese={chinese} onSelectWindow={setSourceWindowKey} /> : <section className="catalog-section warning-card"><h2>{chinese ? "冻结回测不可读" : "Frozen backtest unavailable"}</h2><p>{chinese ? "不会用重算结果替代来源 Evidence。" : "The source Evidence will not be replaced by a recomputation."}</p></section>}
      <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">PROSPECTIVE OOS / ACTIVATION-BOUND</p><h2>{chinese ? "激活后样本外表现" : "Post-activation OOS performance"}</h2><p>{chinese ? "这一块只消费激活后发布的 Product accounting，不与上方冻结回测拼接。" : "This section consumes only post-activation Product accounting and is never spliced onto the frozen backtest."}</p></div><QualityBadge state={data.monitoring_snapshots.length ? "ok" : "warning"}>{data.monitoring_snapshots.length ? (chinese ? "已有监控" : "Monitoring available") : (chinese ? "等待首个快照" : "Awaiting first snapshot")}</QualityBadge></div>{data.monitoring_snapshots.length ? <div className="product-monitoring-grid">{data.monitoring_snapshots.slice(0, 6).map((snapshot, index) => <article key={`${String(snapshot.oos_monitoring_snapshot_id)}-${index}`}><strong>{snapshot.known_at ? new Date(String(snapshot.known_at)).toLocaleString() : "—"}</strong><span>{localizedStatus(String(snapshot.health ?? "unknown"), chinese)}</span><dl><div><dt>{chinese ? "合格决策" : "Eligible"}</dt><dd>{String(snapshot.eligible_decision_count ?? 0)}</dd></div><div><dt>{chinese ? "完成" : "Completed"}</dt><dd>{String(snapshot.completed_decision_count ?? 0)}</dd></div><div><dt>{chinese ? "缺失" : "Missing"}</dt><dd>{String(snapshot.missing_decision_count ?? 0)}</dd></div></dl></article>)}</div> : <div className="product-oos-empty"><strong>{chinese ? "尚无可计算的 OOS NAV" : "No OOS NAV is available yet"}</strong><p>{chinese ? `产品从 ${new Date(data.activation_effective_at).toLocaleString()} 起进入前瞻区；系统会在真实决策和定价快照发布后开始累计。` : `The prospective plane starts at ${new Date(data.activation_effective_at).toLocaleString()} and accumulates only after real decisions and pricing snapshots are published.`}</p></div>}</section>
    </div> : null}

    {tab === "risk" ? <div className="product-tab-panel"><section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">RISK BUDGET / DEFENSE STATE</p><h2>{chinese ? "当前风险暴露" : "Current risk exposure"}</h2></div></div><div className="product-risk-grid"><article><span>{chinese ? "风险预算" : "Risk budget"}</span><strong>{formatPercent(decision?.target_identity?.risk_budget)}</strong></article><article><span>{chinese ? "防守预算" : "Defense budget"}</span><strong>{formatPercent(decision?.target_identity?.defense_budget)}</strong></article><article><span>{chinese ? "现金 / 储备" : "Cash / reserve"}</span><strong>{formatPercent(decision?.reserve_target?.reserve_target_weight ?? decision?.target_identity?.reserve_target_weight)}</strong></article><article><span>{chinese ? "防守系统" : "Defense system"}</span><strong>{display.defense?.none ? (chinese ? "无防守" : "None") : display.defense?.name ?? "—"}</strong></article></div></section><ActiveEnsemblePanel state={data.active_ensemble_state as ProductEnsembleState | null} chinese={chinese} /></div> : null}

    {tab === "method" ? <div className="product-tab-panel"><section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">METHOD / HUMAN-READABLE CONTRACT</p><h2>{chinese ? "从研究定义到产品决策" : "From research definition to Product decision"}</h2></div><Link className="arrow-link" to={`/experiments/results/${sourceEvidenceId}`}>{chinese ? "打开完整来源证据" : "Open source evidence"} →</Link></div><div className="product-method-flow"><article><span>01</span><strong>Universe</strong><p>{data.frequency === "weekly" ? (chinese ? "冻结资产池 · 周频" : "Frozen universe · weekly") : (chinese ? "冻结资产池 · 月频" : "Frozen universe · monthly")}</p></article><b>→</b><article><span>02</span><strong>Evidence / Factor</strong><p>{(display.direct_inputs ?? []).map((item) => item.name ?? item.variant_key).join(" · ") || "—"}</p></article><b>→</b><article><span>03</span><strong>Aggregation</strong><p>{display.aggregation?.name ?? "—"}</p></article><b>→</b><article><span>04</span><strong>Allocate / Defend</strong><p>{display.strategy?.name ?? "—"} · {display.defense?.name ?? (chinese ? "无防守" : "No defense")}</p></article></div><dl className="product-assumption-grid"><div><dt>{chinese ? "研究价格" : "Research prices"}</dt><dd>back-adjusted</dd></div><div><dt>{chinese ? "目标执行" : "Target execution"}</dt><dd>{decision?.execution_timing ?? "next_scheduled_open"}</dd></div><div><dt>{chinese ? "执行报价" : "Execution price"}</dt><dd>{decision?.market_price_basis ?? "raw_open_at_execution"}</dd></div><div><dt>Benchmark</dt><dd>SPY / frozen evidence</dd></div></dl></section><details className="catalog-section"><summary>{chinese ? "查看配置、披露与完整身份" : "View configuration, disclosure and exact identity"}</summary><pre>{JSON.stringify({ configuration: data.configuration, qualification: data.qualification, monitoring_policy: data.monitoring_policy, data_disclosure: data.data_disclosure }, null, 2)}</pre><div className="product-fingerprint-list"><code>execution · {data.execution_fingerprint}</code><code>configuration · {data.configuration_fingerprint}</code><code>source evidence · {data.source_result_evidence_snapshot_id}</code></div></details></div> : null}

    {lifecycleTarget ? <div className="dialog-backdrop" role="presentation"><section className="modal" role="dialog" aria-modal="true" aria-labelledby="product-lifecycle-title"><p className="eyebrow">APPEND-ONLY LIFECYCLE EVENT</p><h2 id="product-lifecycle-title">{lifecycleActionLabel(lifecycleTarget, chinese)} · {data.name}</h2><p>{lifecycleTarget === "retired" || lifecycleTarget === "invalidated" ? (chinese ? "这是不可逆终态。产品不会再发布新决策，但历史证据、回测和事件会永久保留。" : "This is an irreversible terminal state. No new decisions will be published, while all evidence and history remain auditable.") : (chinese ? "该操作会追加一个新的生命周期事件，不覆盖历史记录。" : "This appends a lifecycle event and never overwrites history.")}</p><label><span>{chinese ? "原因（必填）" : "Reason (required)"}</span><textarea autoFocus value={lifecycleReason} onChange={(event) => setLifecycleReason(event.target.value)} rows={4} /></label>{lifecycleMutation.error ? <p role="alert">{lifecycleMutation.error instanceof Error ? lifecycleMutation.error.message : String(lifecycleMutation.error)}</p> : null}<footer><button type="button" onClick={() => { setLifecycleTarget(null); setLifecycleReason(""); }}>{chinese ? "取消" : "Cancel"}</button><button className={lifecycleTarget === "retired" || lifecycleTarget === "invalidated" ? "danger" : ""} type="button" disabled={!lifecycleReason.trim() || lifecycleMutation.isPending} onClick={() => lifecycleMutation.mutate({ target: lifecycleTarget, reason: lifecycleReason.trim() })}>{lifecycleMutation.isPending ? "…" : (chinese ? "确认并记录事件" : "Confirm and record event")}</button></footer></section></div> : null}
  </div>;
}

function CurrentRecommendationRankingPanel({ enrollmentId, chinese }: { enrollmentId: string; chinese: boolean }) {
  const [search, setSearch] = useState("");
  const ranking = useInfiniteQuery({
    queryKey: ["current", "products", enrollmentId, "recommendation", "ranking", search.trim()],
    initialPageParam: null as string | null,
    queryFn: ({ pageParam }) => api.currentProductRecommendationRanking(enrollmentId, { limit: 50, cursor: pageParam, search }),
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const items = ranking.data?.pages.flatMap((page) => page.items) ?? [];
  const exportBase = `/api/v2/current/products/${encodeURIComponent(enrollmentId)}/recommendation/ranking`;
  return <section className="catalog-section"><div className="section-heading"><div><p className="eyebrow">IMMUTABLE CANDIDATE RANKING / SAME RECOMMENDATION</p><h2>{chinese ? "候选排名与替代选择" : "Candidate ranking and alternatives"}</h2><p>{chinese ? "排名和入选状态来自同一份冻结建议。当前版本不计算具体买卖数量；你可以向下查看候选替代品，或导出完整排名。" : "Ranks and selection states come from one frozen Recommendation. This version does not size trades; inspect lower-ranked alternatives or export the complete ranking."}</p></div><strong>{items.length}/{ranking.data?.pages[0]?.total ?? 0}</strong></div><div className="product-lab-toolbar"><label><span>{chinese ? "搜索完整冻结排名" : "Search full frozen ranking"}</span><input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder={chinese ? "代码、名称或资产 key" : "Symbol, name, or asset key"} /></label><div><a className="button-link" href={`${exportBase}.csv`}>CSV</a> <a className="button-link" href={`${exportBase}.json`}>JSON</a></div></div>{ranking.isLoading ? <LoadingState /> : ranking.error ? <ErrorState error={ranking.error} retry={() => void ranking.refetch()} /> : <div className="product-target-table product-ranking-table"><div className="head"><span>{chinese ? "名次 / 资产" : "Rank / asset"}</span><span>{chinese ? "模型分数" : "Model score"}</span><span>{chinese ? "选择状态" : "Selection"}</span></div>{items.map((item) => <div key={item.security_id ?? item.asset_key}><span><strong>#{item.model_rank} · {item.symbol ?? item.asset_key}</strong><code>{item.name ?? item.asset_key}</code></span><span>{item.model_score ?? "—"}</span><span>{item.selected ? (item.retained_by_buffer ? (chinese ? "缓冲规则保留" : "Retained by buffer") : (chinese ? "本期入选" : "Selected")) : item.rankable ? (chinese ? "候选" : "Candidate") : (item.missing_reason ?? (chinese ? "不可排名" : "Unrankable"))}</span></div>)}</div>}{ranking.hasNextPage ? <button type="button" disabled={ranking.isFetchingNextPage} onClick={() => void ranking.fetchNextPage()}>{ranking.isFetchingNextPage ? "…" : (chinese ? "继续载入排名" : "Load more ranking")}</button> : null}</section>;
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
