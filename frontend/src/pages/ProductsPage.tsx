import { ProductFreshness } from "../components/DataFreshness";
import { RollingBacktest } from "../components/RollingBacktest";
import { ExperimentConfigurationSummary } from "../research/ExperimentConfigurationSummary";
import type { FrameworkDraft } from "../api/client";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link, Navigate, useNavigate, useParams, useSearchParams } from "react-router-dom";

import {
  ApiClientError,
  api,
  type CurrentProductDetail,
} from "../api/client";
import { ProductTimingPanel } from "./ProductTimingPanel";

type ProductBacktest = CurrentProductDetail["backtests"][number];

function errorText(error: unknown): string {
  if (error instanceof ApiClientError) return error.code ?? error.message;
  return error instanceof Error ? error.message : String(error);
}

function compactNumber(value: unknown): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  const magnitude = Math.abs(value);
  if (magnitude > 0 && magnitude < 1) return `${(value * 100).toFixed(2)}%`;
  return value.toFixed(3);
}

function dateTime(value: string | null | undefined): string {
  if (!value) return "—";
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: "medium",
    timeStyle: "short",
  }).format(new Date(value));
}

function points(values: number[], width = 720, height = 210): string {
  if (!values.length) return "";
  const minimum = Math.min(...values);
  const maximum = Math.max(...values);
  const span = Math.max(maximum - minimum, Number.EPSILON);
  return values.map((value, index) => {
    const x = values.length === 1 ? 0 : index * width / (values.length - 1);
    const y = height - ((value - minimum) / span) * height;
    return `${x.toFixed(2)},${y.toFixed(2)}`;
  }).join(" ");
}

function metricRows(backtest: ProductBacktest | undefined): Array<Record<string, unknown>> {
  if (!backtest) return [];
  return backtest.metrics.filter((item): item is Record<string, unknown> => Boolean(item));
}

function metricValue(
  backtest: ProductBacktest,
  windowKey: string,
  scope: string,
  metricKey: string,
): Record<string, unknown> | undefined {
  return metricRows(backtest).find((item) =>
    item.window_key === windowKey && item.scope === scope && item.metric_key === metricKey,
  );
}

function metricNumber(metric: Record<string, unknown> | undefined): string {
  const value = metric?.value;
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  if (["cagr", "cagr_spread", "maximum_drawdown"].includes(String(metric?.metric_key))) {
    return `${(value * 100).toFixed(2)}%`;
  }
  return value.toFixed(3);
}

function documentText(value: unknown): string {
  if (typeof value === "string") return value;
  if (value === null || value === undefined) return "";
  return JSON.stringify(value);
}

function ProductChart({ backtest }: { backtest: ProductBacktest }) {
  const width = 720;
  const height = 210;
  return <figure className="product-chart">
    <figcaption>
      <strong>NAV</strong>
      <span>{backtest.coverage_start} — {backtest.coverage_end}</span>
    </figcaption>
    <svg viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Product backtest NAV">
      <polyline points={points(backtest.series.map((item) => item.net_nav), width, height)} />
      <polyline className="benchmark" points={points(backtest.series.map((item) => item.benchmark_nav), width, height)} />
    </svg>
    <footer><span>Product net</span><span>Benchmark</span></footer>
  </figure>;
}

export function ProductsPage() {
  const { t, i18n } = useTranslation();
  const zh = i18n.resolvedLanguage === "zh-CN";
  const client = useQueryClient();
  const [search, setSearch] = useSearchParams();
  const navigate = useNavigate();
  const { productKey } = useParams<{ productKey: string }>();
  const catalog = useQuery({ queryKey: ["products"], queryFn: api.products, refetchInterval: 60_000 });
  const catalogItems = catalog.data?.items ?? [];
  const marketFilter = search.get("market") ?? "";
  const assetFilter = search.get("asset") ?? "";
  const lifecycleFilter = search.get("lifecycle") ?? "active";
  const marketOptions = [...new Set(catalogItems.map(item => item.market_key ?? "unknown"))].sort();
  const assetOptions = [...new Set(catalogItems.map(item => item.instrument_family ?? "unknown"))].sort();
  const filteredItems = catalogItems.filter(item =>
    (lifecycleFilter === "all" || item.lifecycle_state === lifecycleFilter) &&
    (!marketFilter || (item.market_key ?? "unknown") === marketFilter) &&
    (!assetFilter || (item.instrument_family ?? "unknown") === assetFilter),
  );
  const marketLabel = (key: string) => key === "CN" ? t("product.marketCN")
    : key === "US" ? t("product.marketUS") : key === "unknown" ? t("product.unclassified") : key;
  const assetLabel = (key: string) => key === "stock" ? t("product.assetStock")
    : key === "etf" ? "ETF" : key === "unknown" ? t("product.unclassified") : key;
  const updateFilter = (key: "market" | "asset" | "lifecycle", value: string) => {
    const next = new URLSearchParams(search);
    if (value) next.set(key, value); else next.delete(key);
    setSearch(next);
  };
  const clearFilters = () => {
    const next = new URLSearchParams(search);
    next.delete("market"); next.delete("asset"); next.delete("lifecycle"); setSearch(next);
  };
  const legacyKey = search.get("product");
  const selectedKey = productKey ?? null;
  const selectedVersion = search.get("version") ?? undefined;
  const catalogParams = new URLSearchParams();
  for (const key of ["lang", "market", "asset", "lifecycle"]) {
    if (search.get(key)) catalogParams.set(key, search.get(key)!);
  }
  const languageSearch = catalogParams.size ? `?${catalogParams.toString()}` : "";
  const detail = useQuery({
    queryKey: ["product", selectedKey, selectedVersion],
    queryFn: () => api.product(selectedKey!, selectedVersion),
    enabled: Boolean(selectedKey),
    refetchInterval: 60_000,
  });
  const isFrameworkProduct = Boolean(detail.data?.method.strategy.framework_configuration);
  const timingAvailability = useQuery({
    queryKey: ["product-timing-availability"], queryFn: api.productTimingAvailability,
    enabled: Boolean(detail.data) && !isFrameworkProduct,
    staleTime: 0, retry: false,
  });
  // New framework versions use the unified recommendation path, even when
  // an older version of the same product has a legacy timing binding.
  const timingBinding = detail.data?.method.strategy.framework_configuration ? undefined
    : timingAvailability.data?.find(item => item.product_key === selectedKey);
  const [costProfile, setCostProfile] = useState("standard_10bps_per_side");
  const [retirement, setRetirement] = useState("");
  const archive = useMutation({mutationFn: api.archiveProducts, onSuccess: receipt => sessionStorage.setItem("product-retirement-archive", receipt.archive_id)});

  const refresh = async () => {
    await Promise.all([
      client.invalidateQueries({ queryKey: ["products"] }),
      client.invalidateQueries({ queryKey: ["product", selectedKey] }),
    ]);
  };
  const metadata = useMutation({
    mutationFn: (input: { display_name: string; description: string | null }) =>
      api.updateProduct(selectedKey!, input),
    onSuccess: refresh,
  });
  const lifecycle = useMutation({
    mutationFn: async (action: "activate" | "suspend") => {
      const product = detail.data!;
      if (action === "suspend") {
        return api.suspendProduct(selectedKey!, product.summary.deployment_generation);
      }
      return api.activateProduct(
        selectedKey!,
        product.selected_version_id,
        product.summary.deployment_generation,
      );
    },
    onSuccess: refresh,
  });
  const run = useMutation({
    mutationFn: () => api.runProduct(selectedKey!),
    onSuccess: refresh,
  });
  const retire = useMutation({
    mutationFn: () => api.retireProduct(selectedKey!, retirement, archive.data!.archive_id),
    onSuccess: async () => {
      const retiredKey = selectedKey;
      setRetirement("");
      navigate(`/products${languageSearch}`, { replace: true });
      await client.invalidateQueries({ queryKey: ["products"] });
      if (retiredKey) {
        client.removeQueries({ queryKey: ["product", retiredKey] });
      }
    },
  });

  const currentBacktest = useMemo(
    () => detail.data?.backtests.find((item) => item.cost_profile_key === costProfile),
    [costProfile, detail.data],
  );
  const selectedMembers = detail.data?.current_recommendation?.members
    .filter((item) => item.selected || item.member_role === "reserve")
    .sort((left, right) => right.target_weight - left.target_weight) ?? [];
  const candidates = detail.data?.current_recommendation?.members
    .filter((item) => item.member_role === "risk")
    .sort((left, right) => (left.rank ?? Number.MAX_SAFE_INTEGER) - (right.rank ?? Number.MAX_SAFE_INTEGER)) ?? [];
  const mutationError = metadata.error ?? lifecycle.error ?? run.error ?? retire.error;
  const warningCodes = detail.data?.summary.warning_codes ?? [];

  if (!productKey && legacyKey) {
    const version = search.get("version");
    const next = new URLSearchParams();
    if (search.get("lang")) next.set("lang", search.get("lang")!);
    if (version) next.set("version", version);
    const suffix = next.size ? `?${next.toString()}` : "";
    return <Navigate replace to={`/products/${encodeURIComponent(legacyKey)}${suffix}`} />;
  }

  if (!productKey) {
    return <div className="page products-page">
      <header className="product-page-heading">
        <div>
          <p className="eyebrow">PRODUCT / {catalog.data?.context?.system_version ? `v${catalog.data.context.system_version}` : "—"}</p>
          <h1>{t("product.title")}</h1>
          <p>{t("product.catalogSubtitle")}</p>
        </div>
        <aside><strong>{filteredItems.length} / {catalogItems.length}</strong><span>{t("product.persisted")}</span></aside>
      </header>
      {catalog.data && catalogItems.length > 0 && <section className="product-filters" aria-label={t("product.filters")}>
        <label>{zh ? "产品状态" : "Product status"}<select value={lifecycleFilter} onChange={event => updateFilter("lifecycle", event.target.value)}>
          <option value="active">{zh ? "当前运行产品" : "Active products"}</option>
          <option value="all">{zh ? "全部（含历史产品）" : "All, including historical products"}</option>
          <option value="not_activated">{zh ? "尚未激活" : "Not activated"}</option>
          <option value="suspended">{zh ? "已停用" : "Suspended"}</option>
          <option value="invalidated">{zh ? "已失效（成员终止交易）" : "Invalidated"}</option>
        </select></label>
        <label>{t("product.market")}<select value={marketFilter} onChange={event => updateFilter("market", event.target.value)}>
          <option value="">{t("product.allMarkets")}</option>
          {marketOptions.map(key => <option key={key} value={key}>{marketLabel(key)}</option>)}
        </select></label>
        <label>{t("product.assetClass")}<select value={assetFilter} onChange={event => updateFilter("asset", event.target.value)}>
          <option value="">{t("product.allAssets")}</option>
          {assetOptions.map(key => <option key={key} value={key}>{assetLabel(key)}</option>)}
        </select></label>
        <button onClick={clearFilters} disabled={!marketFilter && !assetFilter && lifecycleFilter === "active"}>{t("product.clearFilters")}</button>
      </section>}
      {catalogItems.length > 0 && filteredItems.length === 0 && <section className="product-empty">
        <h2>{t("product.noFilterMatches")}</h2><button onClick={clearFilters}>{t("product.clearFilters")}</button>
      </section>}
      {catalog.isLoading && <div className="graph-message" role="status">{t("common.loading")}</div>}
      {catalog.error && <div className="graph-message error" role="alert">
        <strong>{t("product.loadFailed")}</strong><span>{errorText(catalog.error)}</span>
        <button onClick={() => void catalog.refetch()}>{t("common.retry")}</button>
      </div>}
      {catalog.data && catalogItems.length === 0 && <section className="product-empty">
        <p className="eyebrow">EMPTY</p><h2>{t("product.emptyTitle")}</h2>
        <p>{t("product.emptyBody")}</p><a href="/experiments">{t("product.goExperiment")}</a>
      </section>}
      {filteredItems.length > 0 && <section className="product-catalog-grid" aria-label={t("product.catalog")}>
        {filteredItems.map((item) => <Link
          key={item.product_key}
          to={`/products/${encodeURIComponent(item.product_key)}${languageSearch}`}
        >
          <header><span>{marketLabel(item.market_key ?? "unknown")} · {assetLabel(item.instrument_family ?? "unknown")} · {item.lifecycle_state} · {item.decision_schedule_key}</span>
            <ProductFreshness productKey={item.product_key} />
          </header>
          <strong>{item.display_name}</strong><code>{item.product_key}</code>
          <dl>
            <div><dt>{t("product.frequency")}</dt><dd>{item.decision_schedule_key}</dd></div>
            <div><dt>{t("product.nextEffective")}</dt><dd>{item.recommendation_effective_session ?? "—"}</dd></div>
          </dl>
          <b>{t("product.openDetails")} →</b>
        </Link>)}
      </section>}
    </div>;
  }

  return <div className="page products-page">
    <Link className="product-back-link" to={`/products${languageSearch}`}>← {t("product.backToCatalog")}</Link>
    <div className="product-detail">
        {detail.isLoading && <div className="graph-message" role="status">{t("common.loading")}</div>}
        {detail.error && <div className="graph-message error" role="alert">
          <strong>{t("product.loadFailed")}</strong><span>{errorText(detail.error)}</span>
          <button onClick={() => void detail.refetch()}>{t("common.retry")}</button>
        </div>}
        {detail.data && <>
          <ProductFreshness productKey={detail.data.summary.product_key} />
          <RollingBacktest productKey={detail.data.summary.product_key} />
          <section className="product-overview">
            <header>
              <div>
                <p className="eyebrow">{detail.data.summary.product_key}</p>
                <h2>{detail.data.summary.display_name}</h2>
                <p>{detail.data.summary.description || t("product.noDescription")}</p>
              </div>
              <div className="product-actions">
                <span className={`lifecycle ${detail.data.summary.lifecycle_state}`}>
                  {detail.data.summary.lifecycle_state === "invalidated"
                    ? (zh ? "已失效：手选成员已确认终止交易，历史证据保留" : "Invalidated: selected member terminated trading; history retained")
                    : detail.data.summary.lifecycle_state}
                </span>
                {detail.data.summary.lifecycle_state === "active" &&
                  <button disabled={lifecycle.isPending} onClick={() => lifecycle.mutate("suspend")}>{t("product.suspend")}</button>}
                {(detail.data.summary.lifecycle_state !== "active" || detail.data.selected_version_id !== detail.data.summary.active_product_version_id) &&
                  <button disabled={lifecycle.isPending} onClick={() => lifecycle.mutate("activate")}>{t("product.activate")} · v{detail.data.versions.find(item => item.product_version_id === detail.data.selected_version_id)?.version_number}</button>}
                {!timingBinding && <button
                  className="primary"
                  disabled={run.isPending || (!isFrameworkProduct && (timingAvailability.isPending || timingAvailability.isError))
                    || detail.data.summary.lifecycle_state !== "active"
                    || detail.data.selected_version_id !== detail.data.summary.active_product_version_id}
                  onClick={() => run.mutate()}
                >{run.isPending ? t("product.running") : t("product.runNow")}</button>}
              </div>
            </header>
            <div className="product-facts">
              <div><span>{t("product.version")}</span><strong>v{detail.data.versions.find((item) => item.product_version_id === detail.data.selected_version_id)?.version_number}</strong></div>
              <div><span>{t(timingBinding ? "timing.parentFrequency" : "product.frequency")}</span><strong>{detail.data.summary.decision_schedule_key}</strong></div>
              <div><span>{t("product.productionLane")}</span><code>{detail.data.summary.production_activation_channel}</code><small>{t("product.savedLaneExplanation")}</small></div>
              {!timingBinding && <div><span>{t("product.nextEffective")}</span><strong>{detail.data.summary.recommendation_effective_session ?? "—"}</strong></div>}
            </div>
          </section>

          {warningCodes.length > 0 && <section className="product-warning">
            <strong>{t("product.warningTitle")}</strong>
            <p>{t("product.warningBody")}</p>
            <div>{warningCodes.map((code) => <code key={code}>{code}</code>)}</div>
          </section>}
          {run.data?.status === "failed" && <section className="product-warning error" role="alert">
            <strong>{t("product.runFailed")}</strong><code>{run.data.failure_code}</code>
          </section>}
          {mutationError && <section className="product-warning error" role="alert">
            <strong>{t("product.operationFailed")}</strong>
            {mutationError instanceof ApiClientError && mutationError.code?.startsWith("production_refresh_") && <p>{t("product.refreshFailed")}</p>}
            <code>{errorText(mutationError)}</code>
          </section>}

          {!isFrameworkProduct && timingAvailability.isError && <p role="alert">{t("timing.availabilityFailed")}</p>}
          {timingBinding && timingBinding.product_version_id !== detail.data.selected_version_id
            && <p role="status">{t("timing.versionChanged")}</p>}
          {timingBinding?.product_version_id === detail.data.selected_version_id &&
            <ProductTimingPanel key={`${selectedKey}:${detail.data.selected_version_id}`}
              productKey={selectedKey!} versionId={detail.data.selected_version_id}
              activationChannel={detail.data.summary.production_activation_channel}
              canRun={timingBinding.can_run && detail.data.summary.lifecycle_state === "active"}
              labels={Object.fromEntries((detail.data.current_recommendation?.members ?? [])
                .filter(item => item.security_sid)
                .map(item => [item.security_sid!, item.symbol ?? item.security_key ?? t("timing.unresolvedAsset")]))}
            />}
          {!timingBinding && <section className="product-section recommendation-panel">
            <header>
              <div><p className="eyebrow">TARGET ALLOCATION</p><h2>{t("product.recommendation")}</h2></div>
              {detail.data.current_recommendation && <span>
                {detail.data.current_recommendation.decision_session} → {detail.data.current_recommendation.effective_session}
              </span>}
            </header>
            {!detail.data.current_recommendation && <div className="product-unavailable">
              <strong>{t("product.noRecommendation")}</strong>
              <p>{t("product.noRecommendationBody")}</p>
            </div>}
            {detail.data.current_recommendation && <>
              {detail.data.summary.recommendation_state === "degraded" && <div className="product-carried">
                {t("product.carriedForward")}
              </div>}
              <div className="allocation-grid">
                {selectedMembers.map((item) => <article key={`${item.member_role}:${item.member_key}`}>
                  <span>{item.member_role}</span>
                  <strong>{item.symbol ?? item.member_key}</strong>
                  <b>{(item.target_weight * 100).toFixed(2)}%</b>
                  <small>{item.name ?? (item.rank ? `rank ${item.rank}` : "")}</small>
                </article>)}
              </div>
              <details className="product-candidates">
                <summary>{t("product.fullCandidates")} ({candidates.length})</summary>
                <div className="product-table">
                  <div className="head"><span>#</span><span>{t("product.asset")}</span><span>{t("product.score")}</span><span>{t("product.weight")}</span><span>{t("product.status")}</span></div>
                  {candidates.map((item) => <div key={item.member_key}>
                    <span>{item.rank ?? "—"}</span><span><strong>{item.symbol ?? item.security_key}</strong><small>{item.name}</small></span>
                    <span>{compactNumber(item.score)}</span><span>{(item.target_weight * 100).toFixed(2)}%</span>
                    <span>{item.selected ? t("product.selected") : (item.missing_reason === "factor_history_not_ready" ? t("product.factorHistoryNotReady") : item.missing_reason === "score_unavailable" ? t("product.scoreUnavailable") : item.missing_reason === "not_selected_by_rank_or_buffer" ? t("product.notSelectedByRankOrBuffer") : (item.missing_reason ?? "—"))}</span>
                  </div>)}
                </div>
              </details>
              <p className="product-publication-meta">
                {t("product.publishedAt")}: {dateTime(detail.data.current_recommendation.published_at)} · {t("product.knownAt")}: {dateTime(detail.data.current_recommendation.data_known_at)}
              </p>
              <details className="product-lineage">
                <summary>{t("product.recommendationLineage")}</summary>
                <dl>
                  <div><dt>Asset Pool revision</dt><dd><code>{detail.data.current_recommendation.asset_pool_revision_id}</code></dd></div>
                  <div><dt>Quality gate</dt><dd><code>{detail.data.current_recommendation.quality_gate_id}</code></dd></div>
                  <div><dt>Schedule</dt><dd><code>{detail.data.current_recommendation.schedule_id}</code></dd></div>
                  <div><dt>Model state</dt><dd><code>{detail.data.current_recommendation.product_model_state_id ?? "deterministic"}</code></dd></div>
                  <div><dt>Decision cutoff</dt><dd>{dateTime(detail.data.current_recommendation.decision_cutoff_at)}</dd></div>
                </dl>
              </details>
            </>}
          </section>}

          <section className="product-section">
            <header><div><p className="eyebrow">RESEARCH EVIDENCE</p><h2>{t("product.backtest")}</h2></div></header>
            <div className="product-facts evidence-facts">
              <div><span>{t("product.evidenceCoverage")}</span><strong>{detail.data.evidence.coverage_start} — {detail.data.evidence.coverage_end}</strong></div>
              <div><span>{t("product.benchmark")}</span><code>{detail.data.evidence.benchmark_subject_security_key}</code></div>
              <div><span>{t("product.sourceExperiment")}</span><code>{detail.data.evidence.source_experiment_identity}</code></div>
            </div>
            <div className="cost-tabs">{detail.data.backtests.map((item) => <button
              className={item.cost_profile_key === costProfile ? "selected" : ""}
              key={item.cost_profile_key}
              onClick={() => setCostProfile(item.cost_profile_key)}
            >{item.cost_profile_key === "standard_10bps_per_side" ? "10 bps / side" : "20 bps / side"}</button>)}</div>
            {currentBacktest && <>
               <p role="note">{zh
                 ? `固定晋升证据截至 ${currentBacktest.coverage_end}，此记录不会随数据更新改写。持续回测与推荐的实际覆盖及状态见上方独立区域。`
                 : `Fixed promotion evidence ends on ${currentBacktest.coverage_end} and is not rewritten by updates. See the separate rolling backtest and recommendation sections above for current coverage and status.`}</p>
               <div className="product-evaluation-grid">{currentBacktest.windows.map((window, index) => {
                 const windowKey = String(window.window_key ?? index);
                 const status = String(window.availability_status ?? "eligible");
                 const values = [
                   [t("product.cagr"), metricValue(currentBacktest, windowKey, "strategy", "cagr")],
                   [t("product.benchmarkCagr"), metricValue(currentBacktest, windowKey, "benchmark", "cagr")],
                   [t("product.relativeCagr"), metricValue(currentBacktest, windowKey, "relative", "cagr_spread")],
                   [t("product.sharpe"), metricValue(currentBacktest, windowKey, "strategy", "sharpe_ratio")],
                   [t("product.maximumDrawdown"), metricValue(currentBacktest, windowKey, "strategy", "maximum_drawdown")],
                 ] as const;
                 return <article key={windowKey}>
                   <header><div><span>{t(`product.window.${windowKey}`)}</span><small>{String(window.resolved_start ?? "—")} — {String(window.resolved_end ?? "—")}</small></div><b>{status}</b></header>
                   {status !== "eligible" ? <p>{String(window.reason_code ?? status)}</p> : <dl>
                     {values.map(([label, metric]) => <div key={label}><dt>{label}</dt><dd>{metricNumber(metric)}</dd></div>)}
                     <div><dt>{t("product.observations")}</dt><dd>{String(window.observation_count ?? values[0][1]?.observation_count ?? "—")}</dd></div>
                   </dl>}
                 </article>;
               })}</div>
               <ProductChart backtest={currentBacktest} />
              <details className="product-lineage"><summary>{t("product.evidenceLineage")}</summary><dl>
                <div><dt>Evidence</dt><dd><code>{detail.data.evidence.product_research_evidence_id}</code></dd></div>
                <div><dt>Source plan</dt><dd><code>{detail.data.evidence.source_plan_fingerprint}</code></dd></div>
                <div><dt>Benchmark revision</dt><dd><code>{detail.data.evidence.benchmark_dataset_revision_id}</code></dd></div>
                <div><dt>Manifest</dt><dd><code>{detail.data.evidence.manifest_hash}</code></dd></div>
              </dl></details>
            </>}
          </section>

          <section className="product-section methodology">
            <header><div><p className="eyebrow">METHODOLOGY</p><h2>{t("product.method")}</h2></div></header>
            {detail.data.method.strategy.framework_configuration ? <>
              <ExperimentConfigurationSummary request={detail.data.method.strategy.framework_configuration as unknown as FrameworkDraft} zh={zh}/>
              {!!detail.data.method.strategy.substitution_note && <p role="note">{zh ? "因子替代说明：" : "Factor substitution: "}{String(detail.data.method.strategy.substitution_note)}</p>}
              <details><summary>{zh ? "归档前驱与版本血缘" : "Archived predecessor and lineage"}</summary><pre>{JSON.stringify(detail.data.method.strategy.predecessor, null, 2)}</pre></details>
            </> : <div className="method-grid">
              <article><span>FACTORS</span>{detail.data.method.factors.map((factor) => <div key={String(factor.definition_id)}><strong>{String(factor.display_name ?? factor.definition_id)}</strong><code>{String(factor.source_formula ?? "")}</code></div>)}</article>
               <article><span>MODEL</span><strong>{String(detail.data.method.model.name ?? detail.data.method.model.family_key ?? "—")}</strong><p>{documentText(detail.data.method.model.objective_semantics)}</p><code>{String(detail.data.method.model.training_preset_key ?? "deterministic")}</code></article>
              <article><span>STRATEGY</span><strong>{String(detail.data.method.strategy.name ?? detail.data.method.strategy.variant_key ?? "—")}</strong><p>{String(detail.data.method.strategy.research_hypothesis ?? "")}</p><code>{JSON.stringify(detail.data.method.strategy.parameters ?? {})}</code></article>
              <article><span>DEFENSE</span><strong>{detail.data.method.defense ? String(detail.data.method.defense.name) : t("product.none")}</strong><p>{detail.data.method.defense ? String(detail.data.method.defense.research_hypothesis ?? "") : ""}</p></article>
            </div>}
            <details><summary>{t("product.signalTransforms")}</summary><pre>{JSON.stringify(detail.data.method.signals, null, 2)}</pre></details>
          </section>

          <section className="product-section product-history">
            <header><div><p className="eyebrow">HISTORY</p><h2>{t("product.history")}</h2></div></header>
            <div className="history-grid">
              <article><h3>{t("product.versions")}</h3>{detail.data.versions.map((version) => <button
                className={version.product_version_id === detail.data.selected_version_id ? "selected" : ""}
                key={version.product_version_id}
                onClick={() => setSearch((previous) => {
                  const next = new URLSearchParams(previous);
                  next.delete("product");
                  next.set("version", version.product_version_id);
                  return next;
                })}
              ><strong>v{version.version_number}</strong><span>{version.created_at.slice(0, 10)}</span><code>{version.semantic_fingerprint.slice(0, 12)}</code></button>)}</article>
              <article><h3>{t("product.runs")}</h3>{detail.data.runs.length === 0 && <p>{timingBinding ? t("timing.persistedDaily") : t("product.noRuns")}</p>}{detail.data.runs.map((item) => <div key={item.product_run_id}><strong>{item.decision_session}</strong><span>{item.status} · #{item.attempt_count}</span><code>{item.failure_code ?? item.product_run_id.slice(0, 12)}</code></div>)}</article>
              <article><h3>{t("product.recommendations")}</h3>{detail.data.recommendation_history.length === 0 && <p>{timingBinding ? t("timing.persistedDaily") : t("product.noRecommendation")}</p>}{detail.data.recommendation_history.map((item) => <div key={item.product_recommendation_id}><strong>{item.decision_session}</strong><span>effective {item.effective_session}</span><code>{item.product_recommendation_id.slice(0, 12)}</code></div>)}</article>
            </div>
          </section>

          <section className="product-section product-settings">
            <header><div><p className="eyebrow">MANAGEMENT</p><h2>{t("product.settings")}</h2></div></header>
            <div className="settings-grid">
              <form key={detail.data.selected_version_id} onSubmit={(event) => {
                event.preventDefault();
                const form = new FormData(event.currentTarget);
                const name = String(form.get("display_name") ?? "").trim();
                const body = String(form.get("description") ?? "").trim();
                if (name) metadata.mutate({ display_name: name, description: body || null });
              }}>
                <label><span>{t("product.displayName")}</span><input name="display_name" defaultValue={detail.data.summary.display_name} required /></label>
                <label><span>{t("product.description")}</span><textarea name="description" rows={5} defaultValue={detail.data.summary.description ?? ""} /></label>
                <button className="primary" disabled={metadata.isPending}>{t("product.save")}</button>
              </form>
              <div className="danger-zone">
                <button disabled={archive.isPending} onClick={() => archive.mutate()}>{archive.isPending ? (zh ? "正在归档并核验…" : "Archiving…") : (zh ? "归档并核验全部产品" : "Archive and verify all products")}</button>
                {archive.error && <p role="alert">{archive.error instanceof ApiClientError ? `${archive.error.code}: ${archive.error.message}` : String(archive.error)}</p>}
                {archive.data && <p role="status">{archive.data.product_keys.length} products · {archive.data.file_count} files · SHA256 <code>{archive.data.archive_sha256}</code> <a href={`/api/v2/current/product-archives/${archive.data.archive_id}/download`} download>下载归档 / Download archive</a></p>}
                <strong>{t("product.retireTitle")}</strong><p>{t("product.retireBody")}</p>
                <label><span>{t("product.typeKey")}: <code>{selectedKey}</code></span><input value={retirement} onChange={(event) => setRetirement(event.target.value)} /></label>
                <button disabled={retire.isPending || retirement !== selectedKey || !archive.data?.verified || !archive.data.product_keys.includes(selectedKey!)} onClick={() => retire.mutate()}>{t("product.retire")}</button>
              </div>
            </div>
          </section>
        </>}
    </div>
  </div>;
}
