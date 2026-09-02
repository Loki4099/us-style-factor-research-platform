import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import {
  api,
  type V023ExpressionNode,
  type V023FactorSummary,
} from "../api/client";
import { factorSearchAliases } from "../factorSearchAliases";
import { useGraphDraft } from "../workspace/GraphDraftContext";

type AssetType = "stock" | "etf";
type SourceFamily = "all" | "core" | "qlib_alpha158_no_vwap_v0_9_7";

interface SavedSelection {
  asset_type: AssetType;
  selected_pack_keys: string[];
  explicit_definition_ids: string[];
  ordered_definition_ids: string[];
  interaction_source_mode?: "append" | "interaction_only";
  model_feature_schema?: {
    interactions?: Array<{
      asset_definition_id: string;
      context_definition_id: string;
    }>;
  };
  selection_fingerprint: string;
  context_broadcast_policy?: unknown;
}

function belongsToSourceFamily(item: V023FactorSummary, sourceFamily: SourceFamily) {
  if (sourceFamily === "all") return true;
  if (sourceFamily === "qlib_alpha158_no_vwap_v0_9_7") {
    return item.namespace === sourceFamily;
  }
  return item.namespace !== "qlib_alpha158_no_vwap_v0_9_7";
}

export function FactorWorkbenchPage() {
  return <FactorWorkbenchPageContent key={window.location.search} />;
}

function FactorWorkbenchPageContent() {
  const { i18n } = useTranslation();
  const chinese = (i18n.resolvedLanguage ?? "zh-CN") === "zh-CN";
  const graph = useGraphDraft();
  const searchParams = new URLSearchParams(window.location.search);
  const assetType = assetTypeFromContext(graph.snapshot?.asset_context);
  const saved = savedSelection(graph.snapshot?.intent);
  const [sourceFamily, setSourceFamily] = useState<SourceFamily>("core");
  const [primaryDimension, setPrimaryDimension] = useState("all");
  const [subdimension, setSubdimension] = useState("all");
  const [family, setFamily] = useState("all");
  const [search, setSearch] = useState("");
  const [packKeys, setPackKeys] = useState<string[]>([]);
  const [explicitIds, setExplicitIds] = useState<string[]>([]);
  const linkedFactorId = searchParams.get("factor");
  const linkedSuiteId = searchParams.get("graph_suite");
  const linkedResultId = searchParams.get("result");
  const linkedElementId = searchParams.get("element");
  const [detailId, setDetailId] = useState<string | null>(linkedFactorId);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const hydratedSelection = useRef<string | null>(null);
  const hydrationKey = graph.snapshot
    ? `${graph.snapshot.graph_draft_id}:${saved?.selection_fingerprint ?? "none"}`
    : null;

  useEffect(() => {
    if (!hydrationKey || hydratedSelection.current === hydrationKey) return;
    hydratedSelection.current = hydrationKey;
    setPackKeys(saved?.selected_pack_keys ?? []);
    setExplicitIds(saved?.explicit_definition_ids ?? []);
    setMessage(null);
  }, [hydrationKey, saved?.explicit_definition_ids, saved?.selected_pack_keys]);

  const library = useQuery({
    queryKey: ["v023", "factor-workbench", "asset", assetType],
    queryFn: () => api.allV023Factors({ assetType: assetType!, scope: "asset" }),
    enabled: Boolean(assetType),
    retry: false,
  });
  const contexts = useQuery({
    queryKey: ["v023", "factor-workbench", "context"],
    queryFn: () => api.allV023Factors({ assetType: assetType!, scope: "context" }),
    enabled: Boolean(assetType),
    retry: false,
  });
  const packs = useQuery({
    queryKey: ["v023", "factor-workbench", "packs", assetType],
    queryFn: () => api.v023FeaturePacks(assetType!),
    enabled: Boolean(assetType),
    retry: false,
  });
  const facets = useQuery({
    queryKey: ["v023", "factor-workbench", "facets", assetType],
    queryFn: () => api.v023FactorFacets(assetType!),
    enabled: Boolean(assetType),
    retry: false,
  });
  const detail = useQuery({
    queryKey: ["v023", "factor-detail", detailId],
    queryFn: () => api.v023FactorDetail(detailId!),
    enabled: Boolean(detailId),
    retry: false,
  });
  const construction = useQuery({
    queryKey: ["v023", "factor-construction", detailId],
    queryFn: () => api.v023FactorConstruction(detailId!),
    enabled: Boolean(detailId),
    retry: false,
  });
  const linkedDiagnostics = useQuery({
    queryKey: ["current", "graph-suite-results", linkedSuiteId],
    queryFn: () => api.graphSuiteResults(linkedSuiteId!),
    enabled: Boolean(detailId && linkedSuiteId && linkedResultId),
    retry: false,
  });
  const processingDiagnostics = useQuery({
    queryKey: ["v023", "processing-diagnostics", linkedResultId, detailId],
    queryFn: () => api.v023ProcessingDiagnostics(linkedResultId!, detailId!),
    enabled: Boolean(detailId && linkedResultId),
    retry: false,
    refetchInterval: (query) => {
      const availability = query.state.data?.availability;
      return availability === "queued" || availability === "running" ? 2000 : false;
    },
  });
  const packMemberIds = useMemo(() => new Set(
    (packs.data?.packs ?? [])
      .filter((pack) => packKeys.includes(pack.pack_key))
      .flatMap((pack) => pack.ordered_definition_ids),
  ), [packKeys, packs.data?.packs]);
  const definitions = useMemo(
    () => [...(library.data?.items ?? []), ...(contexts.data?.items ?? [])],
    [contexts.data?.items, library.data?.items],
  );
  const selectedAssetIds = useMemo(
    () => explicitIds.filter((definitionId) => !definitionId.startsWith("context.")),
    [explicitIds],
  );
  const selectedContextIds = useMemo(
    () => explicitIds.filter((definitionId) => definitionId.startsWith("context.")),
    [explicitIds],
  );
  const selectedPackHasContext = useMemo(() => (packs.data?.packs ?? [])
    .filter((pack) => packKeys.includes(pack.pack_key))
    .some((pack) => pack.ordered_definition_ids.some((definitionId) => definitionId.startsWith("context."))),
  [packKeys, packs.data?.packs]);
  const broadcastContext = selectedContextIds.length > 0 || selectedPackHasContext;
  const closure = useQuery({
    queryKey: ["v023", "factor-closure", assetType, packKeys, explicitIds],
    queryFn: () => api.v023FactorClosurePreview({
      assetType: assetType!,
      packKeys,
      explicitAssetDefinitionIds: selectedAssetIds,
      contextDefinitionIds: selectedContextIds,
      broadcastContext,
    }),
    enabled: Boolean(assetType && (packKeys.length || explicitIds.length)),
    retry: false,
  });
  const families = useMemo(() => [...new Set(definitions
    .filter((item) => belongsToSourceFamily(item, sourceFamily))
    .map((item) => item.family_key))].sort(), [definitions, sourceFamily]);
  const primaryDimensions = useMemo(() => [...new Map(definitions
    .filter((item) => belongsToSourceFamily(item, sourceFamily))
    .map((item) => [item.taxonomy.primary_dimension_key, chinese ? item.taxonomy.primary_dimension_zh : item.taxonomy.primary_dimension_en])).entries()]
    .sort((left, right) => left[1].localeCompare(right[1])), [chinese, definitions, sourceFamily]);
  const subdimensions = useMemo(() => [...new Map(definitions
    .filter((item) => belongsToSourceFamily(item, sourceFamily)
      && (primaryDimension === "all" || item.taxonomy.primary_dimension_key === primaryDimension))
    .map((item) => [item.taxonomy.subdimension_key, chinese ? item.taxonomy.subdimension_zh : item.taxonomy.subdimension_en])).entries()]
    .sort((left, right) => left[1].localeCompare(right[1])), [chinese, definitions, primaryDimension, sourceFamily]);
  const visible = useMemo(() => definitions.filter((item) => {
    if (!belongsToSourceFamily(item, sourceFamily)) return false;
    if (primaryDimension !== "all" && item.taxonomy.primary_dimension_key !== primaryDimension) return false;
    if (subdimension !== "all" && item.taxonomy.subdimension_key !== subdimension) return false;
    if (family !== "all" && item.family_key !== family) return false;
    const needle = search.trim().toLocaleLowerCase();
    return !needle || [item.definition_id, item.display_name, item.family_key,
      item.taxonomy.primary_dimension_zh, item.taxonomy.primary_dimension_en,
      item.taxonomy.subdimension_zh, item.taxonomy.subdimension_en,
      item.taxonomy.research_summary_zh, item.taxonomy.research_summary_en,
      ...factorSearchAliases(item.definition_id),
      ...item.taxonomy.caveats_zh, ...item.taxonomy.caveats_en]
      .some((value) => value.toLocaleLowerCase().includes(needle));
  }), [definitions, family, primaryDimension, search, sourceFamily, subdimension]);
  const disabled = graph.locked || graph.busy || busy || !assetType;
  const closureUnavailable = Boolean(packKeys.length || explicitIds.length) && (
    closure.isFetching || closure.isError || !closure.data
  );
  const changed = JSON.stringify(packKeys) !== JSON.stringify(saved?.selected_pack_keys ?? [])
    || JSON.stringify(explicitIds) !== JSON.stringify(saved?.explicit_definition_ids ?? []);

  const toggleFactor = (definitionId: string) => {
    if (disabled) return;
    setExplicitIds((current) => current.includes(definitionId)
      ? current.filter((key) => key !== definitionId)
      : [...current, definitionId]);
    setMessage(null);
  };
  const save = async () => {
    if (!assetType) return;
    setBusy(true);
    setMessage(null);
    try {
      const savedOk = await graph.setFactorSelection({
        assetType,
        packKeys,
        explicitDefinitionIds: explicitIds,
        broadcastContext,
        interactionPairs: (saved?.model_feature_schema?.interactions ?? []).map(
          (interaction) => [
            interaction.asset_definition_id,
            interaction.context_definition_id,
          ] as [string, string],
        ),
        interactionSourceMode: saved?.interaction_source_mode ?? "append",
      });
      setMessage(savedOk
        ? (chinese ? "因子选择已经保存。" : "Factor selection saved.")
        : (chinese ? "后端没有保存当前选择。" : "The server did not save the selection."));
    } finally {
      setBusy(false);
    }
  };
  const clear = async () => {
    setBusy(true);
    setMessage(null);
    try {
      if (await graph.clearFactorSelection()) {
        setPackKeys([]);
        setExplicitIds([]);
      }
    } finally {
      setBusy(false);
    }
  };

  if (graph.loading) return <div className="page"><section className="graph-message">
    <strong>{chinese ? "正在恢复当前研究" : "Restoring current research"}</strong>
  </section></div>;

  if (!assetType) return <div className="page"><section className="graph-message warning">
    <strong>{chinese ? "请先保存研究资产" : "Save research assets first"}</strong>
    <span>{chinese ? "因子目录可以在资产类型确定后进入当前研究。" : "The Factor catalog joins the research after its asset type is known."}</span>
  </section></div>;

  return <div className="page factor-workbench-page">
    <header className="page-heading factor-workbench-heading"><div>
      <p className="eyebrow">FACTOR RESEARCH WORKBENCH / VARIABLE-DEPTH AST</p>
      <h1>{chinese ? "因子研究工作台" : "Factor Research Workbench"}</h1>
      <p>{chinese
        ? "按真实构造查看、比较并选择终端因子；算子和共享中间量用于解释，不作为可选资产。"
        : "Inspect and select terminal Factors through their real construction. Operators and shared intermediates remain explanatory."}</p>
    </div><div className="factor-workbench-status">
      <span>{chinese ? "已选模型输入" : "Selected model inputs"}</span>
      <strong>{saved?.ordered_definition_ids.length ?? 0}</strong>
      <code>{assetType === "etf" ? "ETF / ETP" : (chinese ? "股票 / ADR" : "Stock / ADR")}</code>
    </div></header>

    <section className="factor-context-strip">
      <span>{chinese ? "资产因子" : "Asset Factors"}<strong>{library.data?.total_count ?? "—"}</strong></span>
      <span>{chinese ? "市场环境" : "Market Context"}<strong>{contexts.data?.total_count ?? "—"}</strong></span>
      <span>{chinese ? "算子词典" : "Operators"}<strong>{facets.data?.operator_count ?? "—"}</strong></span>
      <span>{chinese ? "最大暖机" : "Max warm-up"}<strong>{closure.data?.maximum_required_history_sessions ?? 0}</strong></span>
      <span>{chinese ? "预计起始" : "Effective start"}<strong>{closure.data?.effective_start_estimate ?? "—"}</strong></span>
    </section>

    <section className="factor-pack-browser"><header><div><p className="eyebrow">FEATURE PACKS</p><h2>{chinese ? "研究包" : "Research Packs"}</h2></div><span>{packKeys.length} {chinese ? "个已选" : "selected"}</span></header><div>
      {(packs.data?.packs ?? []).map((pack) => {
        const selected = packKeys.includes(pack.pack_key);
        const contextPack = pack.ordered_definition_ids.some((definitionId) => definitionId.startsWith("context."));
        return <label className={`${selected ? "selected" : ""}${contextPack ? " context" : ""}`} key={pack.pack_key}>
          <input type="checkbox" checked={selected} disabled={disabled} onChange={() => {
            setPackKeys((current) => selected
              ? current.filter((key) => key !== pack.pack_key)
              : [...current, pack.pack_key]);
            setMessage(null);
          }} />
          <span><strong>{pack.name}</strong><small>{pack.ordered_definition_ids.length} Factors</small><code>{pack.pack_key}</code>{contextPack ? <em>{chinese ? "独立时间轴计算后显式广播" : "Separate-axis materialization with explicit broadcast"}</em> : null}</span>
        </label>;
      })}
    </div></section>

    <div className="factor-workbench-layout">
      <aside className="factor-facets"><h2>{chinese ? "筛选目录" : "Filter catalog"}</h2>
        <label><span>{chinese ? "顶层因子族" : "Top-level family"}</span><select value={sourceFamily} onChange={(event) => { setSourceFamily(event.target.value as SourceFamily); setPrimaryDimension("all"); setSubdimension("all"); setFamily("all"); }}><option value="all">All</option><option value="core">Core</option><option value="qlib_alpha158_no_vwap_v0_9_7">Qlib Alpha158（157 {chinese ? "项，无 VWAP0" : "available, no VWAP0"}）</option></select></label>
        <label><span>{chinese ? "研究主维度" : "Research dimension"}</span><select value={primaryDimension} onChange={(event) => { setPrimaryDimension(event.target.value); setSubdimension("all"); }}><option value="all">All</option>{primaryDimensions.map(([key, label]) => <option value={key} key={key}>{label}</option>)}</select></label>
        <label><span>{chinese ? "研究子维度" : "Subdimension"}</span><select value={subdimension} onChange={(event) => setSubdimension(event.target.value)}><option value="all">All</option>{subdimensions.map(([key, label]) => <option value={key} key={key}>{label}</option>)}</select></label>
        <label><span>{chinese ? "因子家族" : "Family"}</span><select value={family} onChange={(event) => setFamily(event.target.value)}><option value="all">All</option>{families.map((key) => <option key={key}>{key}</option>)}</select></label>
        <label><span>{chinese ? "搜索" : "Search"}</span><input type="search" value={search} onChange={(event) => setSearch(event.target.value)} placeholder={chinese ? "名称、ID、家族" : "Name, ID or family"} /></label>
        <div className="factor-context-browser"><h3>Market Context · {contexts.data?.total_count ?? "—"}</h3><p>{chinese ? "Context 保持独立全局轴，但现在可以逐项选择、保存并显式广播到资产面板。" : "Context stays on its global axis and can now be selected, saved, and explicitly broadcast one definition at a time."}</p></div>
      </aside>

      <section className="factor-catalog-table"><header><div><p className="eyebrow">CORE + QLIB FACTORS</p><h2>{chinese ? "可选终端因子" : "Selectable terminal Factors"}</h2></div><span>{visible.length} / {(library.data?.total_count ?? 0) + (contexts.data?.total_count ?? 0)}</span></header>
        {library.isLoading ? <p role="status">{chinese ? "正在载入目录…" : "Loading catalog…"}</p> : null}
        {library.error ? <p role="alert">{String(library.error)}</p> : null}
        <div className="factor-table" role="table"><div className="factor-table-head" role="row"><span /><span>{chinese ? "因子" : "Factor"}</span><span>{chinese ? "研究分类 / 家族" : "Research class / family"}</span><span>{chinese ? "暖机" : "History"}</span><span>{chinese ? "状态" : "Status"}</span><span /></div>
          {visible.map((item) => <FactorRow key={item.definition_id} item={item} explicit={explicitIds.includes(item.definition_id)} fromPack={packMemberIds.has(item.definition_id)} disabled={disabled} chinese={chinese} onToggle={() => toggleFactor(item.definition_id)} onInspect={() => setDetailId(item.definition_id)} />)}
        </div>
      </section>

      <aside className="factor-selection-tray"><h2>{chinese ? "当前研究选择" : "Research selection"}</h2><strong>{closure.data?.ordered_model_definition_ids.length ?? 0}</strong><span>{chinese ? "个有序终端因子" : "ordered terminal Factors"}</span>
        <dl><div><dt>Pack</dt><dd>{packKeys.length}</dd></div><div><dt>{chinese ? "手选" : "Explicit"}</dt><dd>{explicitIds.length}</dd></div><div><dt>{chinese ? "共享节点" : "Shared nodes"}</dt><dd>{closure.data?.shared_expression_fingerprints.length ?? 0}</dd></div><div><dt>{chinese ? "输入字段" : "Inputs"}</dt><dd>{(closure.data?.raw_input_keys.length ?? 0) + (closure.data?.reference_input_keys.length ?? 0)}</dd></div></dl>
        {closure.isFetching ? <p role="status">{chinese ? "正在检查依赖闭包…" : "Checking dependency closure…"}</p> : null}
        {closure.error ? <p role="alert">{closure.error instanceof Error ? closure.error.message : String(closure.error)}</p> : null}
        {(closure.data?.blockers ?? []).map((blocker) => <p role="alert" key={blocker}>{chinese ? `当前选择不能保存：${blocker}` : `Selection cannot be saved: ${blocker}`}</p>)}
        <button type="button" disabled={disabled || !changed || !(packKeys.length || explicitIds.length) || closureUnavailable || Boolean(closure.data?.blockers.length)} onClick={() => void save()}>{busy ? "…" : (chinese ? "保存因子选择" : "Save Factor selection")}</button>
        <button type="button" disabled={disabled || !saved} onClick={() => void clear()}>{chinese ? "清除选择" : "Clear selection"}</button>
        {message ? <p role="status">{message}</p> : null}
        {graph.error ? <p role="alert">{graph.error}</p> : null}
      </aside>
    </div>

    {detailId ? <FactorDetailDrawer loading={detail.isLoading || construction.isLoading} detail={detail.data} construction={construction.data} error={detail.error ?? construction.error} chinese={chinese} linkedDiagnostics={linkedDiagnostics.data} linkedDiagnosticsError={linkedDiagnostics.error} processingDiagnostics={processingDiagnostics.data} processingDiagnosticsError={processingDiagnostics.error} refreshProcessingDiagnostics={() => processingDiagnostics.refetch()} linkedResultId={linkedResultId} linkedElementId={linkedElementId} onClose={() => setDetailId(null)} /> : null}
  </div>;
}

function FactorRow({ item, explicit, fromPack, disabled, chinese, onToggle, onInspect }: { item: V023FactorSummary; explicit: boolean; fromPack: boolean; disabled: boolean; chinese: boolean; onToggle: () => void; onInspect: () => void }) {
  const taxonomy = item.taxonomy;
  return <div className={`factor-table-row${explicit || fromPack ? " selected" : ""}`} role="row"><input aria-label={item.display_name} type="checkbox" checked={explicit} disabled={disabled || fromPack} onChange={onToggle} /><span><strong>{item.display_name}</strong><code>{item.definition_id}</code></span><span><strong>{chinese ? taxonomy.primary_dimension_zh : taxonomy.primary_dimension_en}</strong><small>{chinese ? taxonomy.subdimension_zh : taxonomy.subdimension_en} · {item.family_key} · {item.namespace}</small></span><span>{item.required_history_sessions}</span><span>{fromPack ? (chinese ? "由 Pack 纳入" : "Included by Pack") : explicit ? (chinese ? "手工选择" : "Explicit") : item.research_status}</span><button type="button" onClick={onInspect}>{chinese ? "查看构造" : "Inspect"}</button></div>;
}

function FactorDetailDrawer({ loading, detail, construction, error, chinese, linkedDiagnostics, linkedDiagnosticsError, processingDiagnostics, processingDiagnosticsError, refreshProcessingDiagnostics, linkedResultId, linkedElementId, onClose }: { loading: boolean; detail: Awaited<ReturnType<typeof api.v023FactorDetail>> | undefined; construction: Awaited<ReturnType<typeof api.v023FactorConstruction>> | undefined; error: Error | null; chinese: boolean; linkedDiagnostics: Awaited<ReturnType<typeof api.graphSuiteResults>> | undefined; linkedDiagnosticsError: Error | null; processingDiagnostics: Awaited<ReturnType<typeof api.v023ProcessingDiagnostics>> | undefined; processingDiagnosticsError: Error | null; refreshProcessingDiagnostics: () => Promise<unknown>; linkedResultId: string | null; linkedElementId: string | null; onClose: () => void }) {
  const closeButton = useRef<HTMLButtonElement>(null);
  const priorFocus = useRef<HTMLElement | null>(document.activeElement as HTMLElement | null);
  useEffect(() => {
    const focusBeforeOpen = priorFocus.current;
    closeButton.current?.focus();
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    document.addEventListener("keydown", escape);
    return () => { document.removeEventListener("keydown", escape); focusBeforeOpen?.focus(); };
  }, [onClose]);
  return <div className="factor-detail-backdrop" role="presentation" onMouseDown={(event) => { if (event.target === event.currentTarget) onClose(); }}><aside className="factor-detail-drawer" role="dialog" aria-modal="true" aria-label={chinese ? "因子研究详情" : "Factor research detail"}><header><div><p className="eyebrow">FACTOR RESEARCH / CONSTRUCTION / DIAGNOSTICS</p><h2>{detail?.display_name ?? (chinese ? "正在载入…" : "Loading…")}</h2><code>{detail?.definition_id}</code></div><button ref={closeButton} type="button" onClick={onClose}>{chinese ? "关闭" : "Close"}</button></header>{loading ? <p role="status">Loading…</p> : error ? <p role="alert">{error.message}</p> : detail && construction ? <>
    <nav className="factor-detail-nav" aria-label={chinese ? "因子详情章节" : "Factor detail sections"}><a href="#factor-overview">{chinese ? "因子概览" : "Overview"}</a><a href="#factor-calculation">{chinese ? "计算方法" : "Calculation"}</a><a href="#factor-diagnostics">{chinese ? "实验诊断" : "Diagnostics"}</a><a href="#factor-lineage">{chinese ? "技术与血缘" : "Technical lineage"}</a></nav>
    <section className="factor-detail-summary"><span>{detail.namespace}</span><span>{detail.family_key}</span><span>{detail.entity_axis}</span><span>{detail.numeric_contract}</span><span>{detail.direction}</span></section>
    <section className="factor-research-introduction" id="factor-overview"><p className="eyebrow">01 / OVERVIEW</p><h3>{chinese ? "这个因子在测什么" : "What this Factor measures"}</h3><strong>{chinese ? detail.taxonomy.primary_dimension_zh : detail.taxonomy.primary_dimension_en} · {chinese ? detail.taxonomy.subdimension_zh : detail.taxonomy.subdimension_en}</strong><p>{chinese ? detail.taxonomy.research_summary_zh : detail.taxonomy.research_summary_en}</p><div className="factor-use-boundary"><span>{chinese ? "研究方向" : "Research direction"}<strong>{detail.direction}</strong></span><span>{chinese ? "适用资产" : "Assets"}<strong>{detail.applicable_asset_types.join(" · ")}</strong></span><span>{chinese ? "状态" : "Status"}<strong>{detail.status.research_status}</strong></span></div>{(chinese ? detail.taxonomy.caveats_zh : detail.taxonomy.caveats_en).map((item) => <p className="factor-caveat" key={item}>{chinese ? "常见误解：" : "Common misunderstanding: "}{item}</p>)}</section>
    <section className="factor-calculation" id="factor-calculation"><p className="eyebrow">02 / CALCULATION</p><h3>{chinese ? "从原始数据到终端因子" : "From raw data to terminal Factor"}</h3><p>{chinese ? "下面按照真实依赖边展示计算路径。绿色“落库终端”是实验实际读取的数值；研究视图只解释方向或排序语义，不会冒充原始值。" : "The path below follows real dependency edges. The stored terminal is the value used by experiments; a research view only explains direction or ranking semantics."}</p><div className="factor-terminal-map"><span><small>RAW ROOT</small><code>{construction.raw_root_fingerprint.slice(0, 12)}</code></span><b>→</b><span className="stored"><small>{chinese ? "落库终端" : "STORED TERMINAL"} · {construction.stored_terminal}</small><code>{construction.stored_terminal_fingerprint.slice(0, 12)}</code></span>{construction.research_view_root_fingerprint ? <><b>↗</b><span><small>{chinese ? "研究方向视图" : "RESEARCH VIEW"}</small><code>{construction.research_view_root_fingerprint.slice(0, 12)}</code></span></> : null}</div>
      <div className="factor-readable-formula"><h4>{chinese ? "实际落库公式" : "Stored formula"}</h4><div className="formula-math" aria-label={detail.formula_display.formula_plain}>{detail.formula_display.formula_plain}</div>{detail.formula_display.research_view_formula_plain ? <><h4>{chinese ? "研究方向视图" : "Research direction view"}</h4><div className="formula-math secondary" aria-label={detail.formula_display.research_view_formula_plain}>{detail.formula_display.research_view_formula_plain}</div></> : null}{detail.formula_display.symbol_legend.length ? <dl>{detail.formula_display.symbol_legend.map((item) => <div key={`${item.symbol}-${item.meaning_en}`}><dt>{item.symbol}</dt><dd>{chinese ? item.meaning_zh : item.meaning_en}</dd></div>)}</dl> : null}</div>
      <ConstructionJourney construction={construction} chinese={chinese} />
    </section>
    <FactorDiagnosticsSection data={linkedDiagnostics} error={linkedDiagnosticsError} processing={processingDiagnostics} processingError={processingDiagnosticsError} refreshProcessing={refreshProcessingDiagnostics} construction={construction} definitionId={detail.definition_id} resultId={linkedResultId} elementId={linkedElementId} chinese={chinese} />
    <section className="factor-contract"><h3>{chinese ? "时间、暖机与缺失口径" : "Time, warm-up and missing-data contract"}</h3><dl><div><dt>known-at</dt><dd>{detail.known_at}</dd></div><div><dt>{chinese ? "暖机交易日" : "history sessions"}</dt><dd>{detail.history.required_history_sessions}</dd></div><div><dt>{chinese ? "最早可用" : "earliest"}</dt><dd>{detail.history.earliest_materializable_date}</dd></div><div><dt>{chinese ? "历史不足" : "insufficient history"}</dt><dd>{detail.history.insufficient_history_policy}</dd></div></dl></section>
    <details className="factor-technical-definition" id="factor-lineage"><summary>{chinese ? "技术与血缘（复现 / 开发）" : "Technical lineage (reproduction / development)"}</summary><h3>{chinese ? "来源公式" : "Source formula"}</h3><pre>{detail.source_formula}</pre><p>{detail.source_identity}</p><h3>Raw AST</h3><ExpressionTree node={detail.raw_expression} depth={0} />{detail.score_transform ? <><h3>Research-view AST template</h3><ExpressionTree node={detail.score_transform} depth={0} /></> : null}<h3>Lineage</h3><code>{detail.expression_fingerprint}</code><code>{construction.graph_fingerprint}</code>{detail.evidence_source.map((source) => <p key={source}>{source}</p>)}</details>
  </> : <p role="alert">{chinese ? "无法载入详情。" : "Unable to load detail."}</p>}</aside></div>;
}

function FactorDiagnosticsSection({ data, error, processing, processingError, refreshProcessing, construction, definitionId, resultId, elementId, chinese }: {
  data: Awaited<ReturnType<typeof api.graphSuiteResults>> | undefined;
  error: Error | null;
  processing: Awaited<ReturnType<typeof api.v023ProcessingDiagnostics>> | undefined;
  processingError: Error | null;
  refreshProcessing: () => Promise<unknown>;
  construction: Awaited<ReturnType<typeof api.v023FactorConstruction>>;
  definitionId: string;
  resultId: string | null;
  elementId: string | null;
  chinese: boolean;
}) {
  const [requesting, setRequesting] = useState(false);
  const result = data?.results.find((item) => item.result_artifact_id === resultId);
  const element = result?.diagnostic.elements.find((item) => item.result_element_diagnostic_id === elementId);
  const document = element?.diagnostic_document;
  if (!resultId) return <section className="factor-experiment-diagnostics" id="factor-diagnostics"><p className="eyebrow">03 / EXPERIMENT DIAGNOSTICS</p><h3>{chinese ? "这条计算路径在实验中提供了什么信息" : "What information this path supplied in an experiment"}</h3><div className="diagnostic-context-empty"><strong>{chinese ? "尚未选择实验结果" : "No experiment result selected"}</strong><p>{chinese ? "静态因子目录不会展示伪“永久 IC”。请从一份已完成实验的结果页打开此因子；系统会绑定同一资产池、Target、频率、cutoff 和评价区间。" : "The static catalog never shows a fake permanent IC. Open this Factor from a completed result to bind the exact universe, Target, frequency, cutoff and interval."}</p><small>{chinese ? "节点间 ΔIC 只用于描述路径变化，不代表因果贡献。" : "Node-to-node ΔIC describes path changes and is not causal attribution."}</small></div></section>;
  if (processingError) return <section className="factor-experiment-diagnostics" id="factor-diagnostics"><p className="eyebrow">03 / PROCESSING DIAGNOSTICS</p><p role="alert">{processingError.message}</p></section>;
  if (processing?.availability === "available" || processing?.availability === "partial") {
    return <section className="factor-experiment-diagnostics" id="factor-diagnostics"><p className="eyebrow">03 / PROCESSING DIAGNOSTICS / EXACT RESULT</p><h3>{chinese ? "完整算子路径诊断" : "Full operator-path diagnostics"}</h3><div className="factor-diagnostic-context"><span><small>{chinese ? "评价区间" : "Interval"}</small><strong>{processing.diagnostic?.coverage_start} → {processing.diagnostic?.coverage_end}</strong></span><span><small>{chinese ? "状态" : "Availability"}</small><strong>{processing.availability}</strong></span><span><small>{chinese ? "指标引擎" : "Metric engine"}</small><strong>{processing.diagnostic?.metric_engine_version}</strong></span></div><div className="factor-diagnostic-metrics">{(processing.diagnostic?.node_summaries ?? []).map((node) => { const summary = node.summary_document; return <article key={node.semantic_node_fingerprint}><span>{construction.nodes.find((item) => item.node_fingerprint === node.semantic_node_fingerprint)?.operator_key ?? node.semantic_node_fingerprint.slice(0, 10)}</span><strong>{typeof summary.mean_rank_ic === "number" ? `IC ${summary.mean_rank_ic.toFixed(4)}` : "N/A"}</strong><small>{`coverage ${(node.coverage_ratio * 100).toFixed(1)}%`}</small>{node.reason_code ? <small>{node.reason_code}</small> : null}</article>; })}</div>{processing.diagnostic?.processing_diagnostic_set_id ? <a className="arrow-link" href={`/api/v2/current/processing-diagnostic-sets/${processing.diagnostic.processing_diagnostic_set_id}/export.zip`}>{chinese ? "导出诊断 ZIP" : "Export diagnostics ZIP"} →</a> : null}<p className="scope-note">{chinese ? "边指标描述输入到输出的变化，不是因果贡献。导出包包含校验清单、节点/边摘要与逐期 Parquet。" : "Edge metrics describe input/output changes; they are not causal attribution. The export contains a checksum manifest, node/edge summaries and period-level Parquet."}</p></section>;
  }
  if (processing?.availability === "queued" || processing?.availability === "running") {
    const jobId = typeof processing.job?.job_id === "string" ? processing.job.job_id : null;
    return <section className="factor-experiment-diagnostics" id="factor-diagnostics"><p className="eyebrow">03 / PROCESSING DIAGNOSTICS</p><p role="status">{chinese ? "完整路径诊断正在独立队列中计算，主实验结果不受影响。" : "Full-path diagnostics are running in the sidecar queue; the main result is unchanged."}</p>{jobId ? <button type="button" disabled={requesting} onClick={() => { setRequesting(true); void api.cancelV023ProcessingDiagnostics(jobId).then(() => refreshProcessing()).finally(() => setRequesting(false)); }}>{chinese ? "取消诊断" : "Cancel diagnostics"}</button> : null}</section>;
  }
  if (processing?.availability === "not_requested" || processing?.availability === "failed" || processing?.availability === "cancelled") {
    const jobId = typeof processing.job?.job_id === "string" ? processing.job.job_id : null;
    const canRetry = processing.availability !== "not_requested" && jobId !== null;
    const request = canRetry
      ? () => api.retryV023ProcessingDiagnostics(jobId!)
      : () => api.requestV023FullPathDiagnostics(resultId, definitionId, construction.graph_fingerprint);
    return <section className="factor-experiment-diagnostics" id="factor-diagnostics"><p className="eyebrow">03 / PROCESSING DIAGNOSTICS</p><h3>{chinese ? "尚未生成完整算子诊断" : "Full operator diagnostics not generated"}</h3><p>{chinese ? "可以按需计算这一个因子的合法完整路径。任务在独立队列中运行，不会改变实验 accepted 状态。" : "Compute the legal full path for this Factor on demand. The independent job cannot change the experiment's accepted status."}</p><button type="button" disabled={requesting} onClick={() => { setRequesting(true); void request().then(() => refreshProcessing()).finally(() => setRequesting(false)); }}>{requesting ? "…" : (canRetry ? (chinese ? "重试诊断" : "Retry diagnostics") : (chinese ? "计算完整路径诊断" : "Compute full-path diagnostics"))}</button></section>;
  }
  if (error) return <section className="factor-experiment-diagnostics" id="factor-diagnostics"><p className="eyebrow">03 / EXPERIMENT DIAGNOSTICS</p><h3>{chinese ? "实验诊断暂不可读" : "Experiment diagnostics unavailable"}</h3><p role="alert">{error.message}</p></section>;
  if (!data) return <section className="factor-experiment-diagnostics" id="factor-diagnostics"><p className="eyebrow">03 / EXPERIMENT DIAGNOSTICS</p><p role="status">{chinese ? "正在绑定冻结实验上下文…" : "Binding frozen experiment context…"}</p></section>;
  if (!result || !document) return <section className="factor-experiment-diagnostics" id="factor-diagnostics"><p className="eyebrow">03 / EXPERIMENT DIAGNOSTICS</p><h3>{chinese ? "找不到精确诊断身份" : "Exact diagnostic identity not found"}</h3><p>{chinese ? "系统不会退回到所谓“最新实验”。请从结果页重新打开该元素。" : "The system will not fall back to a so-called latest experiment. Reopen the element from its result."}</p></section>;
  return <section className="factor-experiment-diagnostics" id="factor-diagnostics"><p className="eyebrow">03 / EXPERIMENT DIAGNOSTICS / EXACT CONTEXT</p><h3>{chinese ? "已绑定本次实验的终端输出" : "Terminal output bound to this experiment"}</h3><div className="factor-diagnostic-context"><span><small>{chinese ? "评价区间" : "Interval"}</small><strong>{result.effective_start} → {result.effective_end}</strong></span><span><small>{chinese ? "频率 / 目标" : "Frequency / target"}</small><strong>{document.frequency} · {document.target_key}</strong></span><span><small>{chinese ? "输入截止" : "Input cutoff"}</small><strong>{result.diagnostic.execution.evaluation_input_cutoff_at ?? "—"}</strong></span><span><small>{chinese ? "冻结清单" : "Frozen manifest"}</small><code>{document.manifest_hash.slice(0, 14)}…</code></span></div><div className="factor-diagnostic-metrics">{document.metrics.map((metric) => <article key={metric.metric_key}><span>{metric.metric_key}</span><strong>{metric.value ?? "N/A"}</strong>{metric.reason_code ? <small>{metric.reason_code}</small> : null}</article>)}</div><p className="scope-note">{chinese ? "这是已发布的终端元素诊断。未发布 semantic-node sidecar 的节点明确保持 N/A；相邻节点差异只作描述，不作因果归因。" : "This is the published terminal-element diagnostic. Nodes without a semantic-node sidecar remain explicitly N/A; adjacent-node differences are descriptive, not causal."}</p></section>;
}

function ConstructionJourney({ construction, chinese }: { construction: Awaited<ReturnType<typeof api.v023FactorConstruction>>; chinese: boolean }) {
  const nodes = new Map(construction.nodes.map((node) => [node.node_fingerprint, node]));
  const visible = construction.nodes.filter((node) => (
    node.meaningful || node.role === "input" || node.root_roles.length > 0
  )).sort((left, right) => right.depth - left.depth || left.node_fingerprint.localeCompare(right.node_fingerprint));
  const hidden = construction.nodes.filter((node) => !visible.includes(node));
  const inputs = new Map<string, typeof construction.edges>();
  for (const edge of construction.edges) {
    inputs.set(edge.parent_fingerprint, [...(inputs.get(edge.parent_fingerprint) ?? []), edge]);
  }
  return <div className="construction-journey"><ol>{visible.map((node, index) => {
    const inputNodes = (inputs.get(node.node_fingerprint) ?? [])
      .sort((left, right) => left.ordinal - right.ordinal)
      .map((edge) => nodes.get(edge.child_fingerprint))
      .filter((item) => item !== undefined);
    return <li className={node.root_roles.includes("stored_terminal") ? "stored" : ""} key={node.node_fingerprint}><span className="construction-step-number">{index + 1}</span><article><header><div><strong>{node.operator_key}</strong>{node.root_roles.map((role) => <em key={role}>{rootRoleLabel(role, chinese)}</em>)}</div><code>v{node.operator_semantic_version} · {node.node_fingerprint.slice(0, 10)}</code></header><p>{chinese ? node.explanation_zh : node.explanation_en}</p><div className="construction-node-formula">{node.formula_plain}</div>{inputNodes.length ? <div className="construction-node-inputs"><span>{chinese ? "输入" : "Inputs"}</span>{inputNodes.map((item, ordinal) => <code key={`${item.node_fingerprint}-${ordinal}`}>{ordinal + 1}. {item.operator_key} · {item.node_fingerprint.slice(0, 8)}</code>)}</div> : null}<dl><div><dt>{chinese ? "输出" : "Output"}</dt><dd>{node.axis} · {node.dtype} · {node.unit}</dd></div><div><dt>known-at</dt><dd>{node.known_at}</dd></div>{Object.entries(node.parameters).map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{String(value)}</dd></div>)}</dl><footer>{node.diagnostic_eligible ? <span>{chinese ? "实验后可诊断" : "Diagnostic after experiment"} · {node.diagnostic_types.join(" / ")}</span> : <span>{chinese ? "不适用截面 IC" : "Cross-sectional IC not applicable"}</span>}</footer></article></li>;
  })}</ol>{hidden.length ? <details className="construction-mechanical-nodes"><summary>{chinese ? `查看 ${hidden.length} 个机械运算节点` : `View ${hidden.length} mechanical nodes`}</summary>{hidden.map((node) => <div key={node.node_fingerprint}><strong>{node.operator_key}</strong><code>{node.formula_plain}</code><span>{node.axis} · {node.unit}</span></div>)}</details> : null}</div>;
}

function rootRoleLabel(role: "raw" | "research_view" | "stored_terminal", chinese: boolean) {
  const labels = {
    raw: chinese ? "原始因子" : "Raw Factor",
    research_view: chinese ? "研究视图" : "Research view",
    stored_terminal: chinese ? "落库终端" : "Stored terminal",
  };
  return labels[role];
}

function ExpressionTree({ node, depth }: { node: V023ExpressionNode; depth: number }) {
  return <div className="expression-node" style={{ marginInlineStart: `${depth * 18}px` }}><div><strong>{node.op}</strong><span>{node.axis}</span><span>{node.dtype}</span><span>{node.unit}</span></div>{Object.keys(node.params).length ? <code>{JSON.stringify(node.params)}</code> : null}{node.args.map((child, index) => <ExpressionTree node={child} depth={depth + 1} key={`${child.op}-${index}`} />)}</div>;
}

function assetTypeFromContext(context: Record<string, unknown> | undefined): AssetType | null {
  if (context?.selection_group === "stock") return "stock";
  if (context?.selection_group === "fund") return "etf";
  return null;
}

function savedSelection(intent: Record<string, unknown> | undefined): SavedSelection | null {
  const value = intent?.factor_selection;
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const candidate = value as Partial<SavedSelection>;
  if ((candidate.asset_type !== "stock" && candidate.asset_type !== "etf")
    || !Array.isArray(candidate.selected_pack_keys)
    || !Array.isArray(candidate.explicit_definition_ids)
    || !Array.isArray(candidate.ordered_definition_ids)
    || typeof candidate.selection_fingerprint !== "string") return null;
  return candidate as SavedSelection;
}
