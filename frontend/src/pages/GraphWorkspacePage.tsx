import { useInfiniteQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";

import {
  api,
  ApiClientError,
  type GraphChangePreviewResponse,
} from "../api/client";
import {
  type GraphDerivedView,
  useGraphDraft,
} from "../workspace/GraphDraftContext";

type StageNo = 0 | 1 | 2 | 3;
type StageTab = StageNo | "aggregation" | "strategy" | "review";
type StageView = GraphDerivedView["stages"][number];
type Family = StageView["families"][number];
type Occurrence = Family["variants"][number];

const stageNames = ["Raw Input", "Processing 1", "Processing 2", "Processing 3"] as const;

export function GraphWorkspacePage() {
  const { i18n } = useTranslation();
  const chinese = (i18n.resolvedLanguage ?? "zh-CN") === "zh-CN";
  const graph = useGraphDraft();
  const [tab, setTab] = useState<StageTab>(3);
  const [inspected, setInspected] = useState<Occurrence | null>(null);
  const [search, setSearch] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [availability, setAvailability] = useState<
    "all" | "ready" | "requires_ancestors" | "hard_incompatible"
  >("all");
  const handledViewConflict = useRef<unknown>(null);
  const data = graph.derived;
  const frequency = graph.snapshot?.intent.frequency as "weekly" | "monthly" | undefined;
  const aggregations = data?.aggregations
    .filter((item) => item.selected)
    .map((item) => item.family_key) ?? [];
  const stageNo = typeof tab === "number" ? tab : 3;
  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedSearch(search), 250);
    return () => window.clearTimeout(timer);
  }, [search]);
  const familyQuery = useInfiniteQuery({
    queryKey: [
      "workspaceGraph",
      "stage",
      graph.snapshot?.graph_draft_id,
      graph.snapshot?.revision,
      stageNo,
      debouncedSearch,
      availability,
    ],
    queryFn: ({ pageParam }) => api.graphStageFamilies(
      String(graph.snapshot?.graph_draft_id),
      {
        stageNo,
        search: debouncedSearch,
        availabilityFilter: availability,
        cursor: pageParam,
        limit: 12,
      },
    ),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (lastPage) => lastPage.next_cursor ?? undefined,
    enabled: typeof tab === "number" && Boolean(graph.snapshot),
    retry: false,
  });
  useEffect(() => {
    if (
      familyQuery.error instanceof ApiClientError
      && familyQuery.error.code === "workspace_view_token_conflict"
      && handledViewConflict.current !== familyQuery.error
    ) {
      handledViewConflict.current = familyQuery.error;
      void graph.reload();
    }
  }, [familyQuery.error, graph]);
  const pinnedFamilies = familyQuery.data?.pages[0]?.pinned_families ?? [];
  const catalogFamilies = familyQuery.data?.pages.flatMap(
    (page) => page.catalog_families,
  ) ?? [];

  const toggle = (item: Occurrence) => {
    if (item.availability === "hard_incompatible" && !item.is_explicit) return;
    void graph.toggleFeature(item.feature_key, item.stage_no, item.is_explicit);
  };
  const changeAggregation = (next: string[]) => {
    const changed = [...new Set([...aggregations, ...next])]
      .find((key) => aggregations.includes(key) !== next.includes(key));
    if (changed) void graph.toggleAggregation(changed, aggregations.includes(changed));
  };
  const changeAggregationPresets = (familyKey: string, next: string[]) => {
    void graph.setAggregationPresets(familyKey, next);
  };

  return <div className="page graph-workspace-page">
    <header className="page-heading graph-workspace-heading">
      <div>
        <p className="eyebrow">WORKSPACE / v0.22 PERSISTENT GRAPH DRAFT</p>
        <h1>{chinese ? "三层加工工作台" : "Three-stage processing workspace"}</h1>
        <p>{chinese
          ? "从上游向下探索，或直接选择最终信号，由后端解析并保存完整人工血缘。"
          : "Explore forward, or select final signals and let the backend resolve and persist their human-designed lineage."}</p>
      </div>
      <span className={`graph-api-state ${graph.loading || graph.busy || graph.pendingCommandCount ? "pending" : "ready"}`}>
        {graph.queuePaused
          ? (chinese ? "队列已暂停" : "Queue paused")
          : graph.pendingCommandCount
          ? `${chinese ? "等待服务器确认" : "Pending commands"}: ${graph.pendingCommandCount}`
          : graph.loading || graph.busy
          ? (chinese ? "保存中" : "Saving")
          : `${chinese ? "已保存" : "Saved"} · revision ${graph.snapshot?.revision ?? "—"}`}
      </span>
    </header>

    <section className="graph-context-strip">
      <button type="button" disabled={graph.busy || graph.pendingCommandCount > 0 || !graph.snapshot} onClick={() => void graph.cloneRevision()}>
        Clone current revision
      </button>
      <button type="button" disabled={graph.busy || graph.pendingCommandCount > 0 || !graph.snapshot} onClick={() => void graph.previewCatalogRebase()}>
        Check Catalog update
      </button>
      <label>{chinese ? "频率" : "Frequency"}
        <select
          value={frequency ?? "weekly"}
          disabled={!frequency || graph.busy}
          onChange={(event) => void graph.setFrequency(
            event.target.value as "weekly" | "monthly",
          )}
        >
          <option value="weekly">Weekly</option>
          <option value="monthly">Monthly</option>
        </select>
      </label>
      <Metric label="Catalog" value={data?.catalog_release.catalog_version ?? "—"} />
      <Metric label={chinese ? "主动选择" : "Explicit"} value={data?.summary.explicit_count ?? 0} />
      <Metric label={chinese ? "自动血缘" : "Required"} value={data?.summary.required_count ?? 0} />
      <Metric label={chinese ? "最终输入" : "Final inputs"} value={data?.summary.stage3_input_count ?? 0} />
      <Metric
        label={chinese ? "资产上下文" : "Asset context"}
        value={String(graph.snapshot?.asset_context.asset_context_key ?? "—")}
      />
      <button
        type="button"
        disabled={graph.busy || graph.pendingCommandCount > 0 || !data}
        onClick={() => { void graph.loadRepresentative(); setTab(3); }}
      >{chinese ? "载入三条代表链" : "Load representative chains"}</button>
    </section>

    <nav className="graph-stage-nav" aria-label={chinese ? "加工层导航" : "Processing stage navigation"}>
      {([0, 1, 2, 3] as const).map((stage) => <StageButton
        key={stage}
        active={tab === stage}
        index={`0${stage}`}
        name={stageNames[stage]}
        count={data ? `${data.stages[stage].explicit_count} + ${data.stages[stage].required_count}` : "—"}
        onClick={() => setTab(stage)}
      />)}
      <StageButton active={tab === "aggregation"} index="04" name={chinese ? "聚合层" : "Aggregation"} count={aggregations.length} onClick={() => setTab("aggregation")} />
      <StageButton active={tab === "strategy"} index="05" name={chinese ? "策略 / 防御" : "Strategy / Defense"} count={data?.summary.strategy_branch_count ?? "—"} onClick={() => setTab("strategy")} />
      <StageButton active={tab === "review"} index="06" name="Review" count={data?.blockers.length ?? "—"} onClick={() => setTab("review")} />
    </nav>

    {graph.error ? <section className="graph-message error">
      <strong>{chinese ? "Graph Draft 命令失败" : "Graph Draft command failed"}</strong>
      <span>{graph.error}</span>
      {graph.queuePaused ? <button type="button" onClick={() => void graph.reload()}>{chinese ? "重新加载并继续队列" : "Reload and resume queue"}</button> : null}
    </section> : null}
    {graph.loading ? <section className="graph-message"><strong>{chinese ? "正在恢复草稿" : "Restoring Graph Draft"}</strong></section> : null}
    {typeof tab === "number" && data ? <StagePanel
      stage={data.stages[tab]}
      pinned={pinnedFamilies}
      catalog={catalogFamilies}
      totalCatalog={familyQuery.data?.pages[0]?.total_catalog_family_count ?? 0}
      search={search}
      availability={availability}
      loading={familyQuery.isLoading}
      loadingMore={familyQuery.isFetchingNextPage}
      hasMore={familyQuery.hasNextPage}
      error={familyQuery.error instanceof Error ? familyQuery.error.message : null}
      pendingLabels={new Set(graph.pendingOccurrences)}
      chinese={chinese}
      onSearch={setSearch}
      onAvailability={setAvailability}
      onLoadMore={() => void familyQuery.fetchNextPage()}
      onRetry={() => void familyQuery.refetch()}
      onToggle={toggle}
      onBatchSelect={(items) => void graph.selectFeatureBatch(items.map((item) => ({ featureKey: item.feature_key, stageNo: item.stage_no })))}
      onInspect={setInspected}
    /> : null}
    {tab === "aggregation" && data ? <AggregationPanel data={data} selected={aggregations} onChange={changeAggregation} onPresetChange={changeAggregationPresets} chinese={chinese} /> : null}
    {tab === "strategy" && data ? <StrategyDefensePanel data={data} chinese={chinese} onStrategy={(key, selected) => void graph.toggleStrategy(key, selected)} onDefense={(key, selected) => void graph.toggleDefense(key, selected)} /> : null}
    {tab === "review" && data ? <ReviewPanel
      data={data}
      chinese={chinese}
      onNavigate={setTab}
      onCompile={() => void graph.compile()}
      busy={graph.busy || graph.pendingCommandCount > 0}
      compiledFingerprint={graph.lastCompile?.graph_fingerprint ?? null}
    /> : null}
    {inspected ? <LineageDrawer item={inspected} chinese={chinese} onClose={() => setInspected(null)} /> : null}
    {graph.pendingImpact ? <CascadeDialog
      preview={graph.pendingImpact}
      chinese={chinese}
      busy={graph.busy}
      onCancel={graph.cancelImpact}
      onConfirm={() => void graph.confirmImpact()}
    /> : null}
  </div>;
}

function Metric({ label, value }: { label: string; value: string | number }) {
  return <div><span>{label}</span><strong>{value}</strong></div>;
}

function StageButton({ active, index, name, count, onClick }: { active: boolean; index: string; name: string; count: string | number; onClick: () => void }) {
  return <button type="button" className={active ? "active" : ""} aria-pressed={active} onClick={onClick}><span>{index}</span><strong>{name}</strong><small>{count}</small></button>;
}

function StagePanel({ stage, pinned, catalog, totalCatalog, search, availability, loading, loadingMore, hasMore, error, pendingLabels, chinese, onSearch, onAvailability, onLoadMore, onRetry, onToggle, onBatchSelect, onInspect }: { stage: StageView; pinned: Family[]; catalog: Family[]; totalCatalog: number; search: string; availability: "all" | "ready" | "requires_ancestors" | "hard_incompatible"; loading: boolean; loadingMore: boolean; hasMore: boolean; error: string | null; pendingLabels: Set<string>; chinese: boolean; onSearch: (value: string) => void; onAvailability: (value: "all" | "ready" | "requires_ancestors" | "hard_incompatible") => void; onLoadMore: () => void; onRetry: () => void; onToggle: (item: Occurrence) => void; onBatchSelect: (items: Occurrence[]) => void; onInspect: (item: Occurrence) => void }) {
  return <section className="graph-stage-panel"><header><div><p className="eyebrow">STAGE {stage.stage_no} / CONSISTENT CATALOG VIEW</p><h2>{stageNames[stage.stage_no]}</h2></div><button type="button" onClick={() => downloadStageManifest({ ...stage, families: pinned })}>{chinese ? "导出本层血缘清单" : "Export lineage manifest"}</button></header>{pinned.length ? <FamilySection title={chinese ? "已选择与自动需要" : "Selected and required"} families={pinned} pendingLabels={pendingLabels} chinese={chinese} onToggle={onToggle} onBatchSelect={onBatchSelect} onInspect={onInspect} /> : null}<div className="graph-catalog-toolbar"><label><span>{chinese ? "搜索目录" : "Search catalog"}</span><input type="search" value={search} placeholder={chinese ? "名称、Key 或经济含义" : "Name, key or research meaning"} onChange={(event) => onSearch(event.target.value)} /></label><label><span>{chinese ? "合法性" : "Availability"}</span><select value={availability} onChange={(event) => onAvailability(event.target.value as typeof availability)}><option value="all">{chinese ? "全部" : "All"}</option><option value="ready">Ready</option><option value="requires_ancestors">{chinese ? "需补齐祖先" : "Requires ancestors"}</option><option value="hard_incompatible">{chinese ? "不兼容" : "Incompatible"}</option></select></label><output aria-live="polite">{loading ? (chinese ? "正在加载…" : "Loading…") : `${catalog.length} / ${totalCatalog}`}</output></div>{error ? <div className="graph-message error" role="alert"><span>{error}</span><button type="button" onClick={onRetry}>{chinese ? "重新载入" : "Retry"}</button></div> : null}{!loading && !error ? <FamilySection title={chinese ? "可选目录" : "Available catalog"} families={catalog} pendingLabels={pendingLabels} chinese={chinese} onToggle={onToggle} onBatchSelect={onBatchSelect} onInspect={onInspect} /> : null}{hasMore ? <button type="button" className="graph-load-more" disabled={loadingMore} onClick={onLoadMore}>{loadingMore ? (chinese ? "加载中…" : "Loading…") : (chinese ? "加载更多 Family" : "Load more families")}</button> : null}</section>;
}

function FamilySection({ title, families, pendingLabels, chinese, onToggle, onBatchSelect, onInspect }: { title: string; families: Family[]; pendingLabels: Set<string>; chinese: boolean; onToggle: (item: Occurrence) => void; onBatchSelect: (items: Occurrence[]) => void; onInspect: (item: Occurrence) => void }) {
  return <div className="graph-family-section"><h3>{title}<span>{families.length}</span></h3><div className="graph-family-grid">{families.map((family) => { const selectable = family.variants.filter((item) => !item.is_explicit && item.availability !== "hard_incompatible"); return <details className={`graph-family-card${family.pinned ? " pinned" : ""}`} key={family.family_key} open={family.pinned}><summary><div><small>FEATURE FAMILY</small><strong>{family.name}</strong><code>{family.family_key}</code></div><span>{family.explicit_count ? `${family.explicit_count} ${chinese ? "已选" : "selected"}` : family.required_count ? `${family.required_count} ${chinese ? "需要" : "required"}` : `${family.available_count} ${chinese ? "可用" : "available"}`}</span></summary><div className="graph-variant-list">{selectable.length > 1 ? <button type="button" className="graph-family-batch" onClick={() => onBatchSelect(selectable)}>{chinese ? `原子选择 ${selectable.length} 个 Variant` : `Select ${selectable.length} variants atomically`}</button> : null}{family.variants.map((item) => <VariantRow key={`${item.feature_key}@${item.stage_no}`} item={item} pending={pendingLabels.has(`${item.feature_key}@${item.stage_no}`)} chinese={chinese} onToggle={onToggle} onInspect={onInspect} />)}</div></details>; })}</div></div>;
}

function VariantRow({ item, pending, chinese, onToggle, onInspect }: { item: Occurrence; pending: boolean; chinese: boolean; onToggle: (item: Occurrence) => void; onInspect: (item: Occurrence) => void }) {
  const state = item.is_explicit && item.is_required ? "explicit-required" : item.is_explicit ? "explicit" : item.is_required ? "required" : item.availability;
  const status = item.is_explicit && item.is_required ? (chinese ? "已选择 · 被下游锁定" : "Selected · locked") : item.is_explicit ? (chinese ? "已选择" : "Selected") : item.is_required ? (chinese ? "下游需要" : "Required") : item.availability === "ready" ? (chinese ? "可直接选择" : "Ready") : item.availability === "requires_ancestors" ? (chinese ? `选择后补齐 ${item.select_effect.ancestor_count} 项` : `Adds ${item.select_effect.ancestor_count} ancestors`) : (chinese ? "当前聚合器不接受" : "Rejected by aggregator");
  const action = item.is_explicit ? (chinese ? "取消选择" : "Deselect") : item.is_required ? (chinese ? "保留为主动选择" : "Keep explicit") : item.stage_no === 3 ? (chinese ? "加入聚合输入" : "Add to aggregation") : (chinese ? "选择" : "Select");
  return <article className={`graph-variant-row ${state}${pending ? " pending" : ""}`} aria-busy={pending}><div className="graph-variant-main"><span className="graph-state-badge">{pending ? (chinese ? "等待服务器确认" : "Pending") : status}</span><strong>{item.name}</strong><code>{item.feature_key}</code><p>{item.research_hypothesis}</p><small>{item.payload_contract_key} · {item.direction}</small>{item.locked_by.length ? <small className="lock-note">🔒 {chinese ? "依赖于" : "Required by"}: {item.locked_by.join(" · ")}</small> : null}</div><div className="graph-variant-actions"><button type="button" className="lineage-action" onClick={() => onInspect(item)}>{chinese ? "查看血缘" : "Lineage"}</button><button type="button" aria-pressed={item.is_explicit} disabled={pending || (item.availability === "hard_incompatible" && !item.is_explicit)} onClick={() => onToggle(item)}>{pending ? "…" : action}</button></div></article>;
}

function AggregationPanel({ data, selected, onChange, onPresetChange, chinese }: { data: GraphDerivedView; selected: string[]; onChange: (next: string[]) => void; onPresetChange: (familyKey: string, presets: string[]) => void; chinese: boolean }) {
  return <section className="graph-stage-panel"><header><div><p className="eyebrow">AGGREGATION / ALL INPUTS CONSUMED</p><h2>{chinese ? "一个最终聚合层" : "One final aggregation layer"}</h2></div></header><div className="aggregation-input-bar"><span>{chinese ? "加工层 3 显式输入" : "Explicit Stage 3 inputs"}</span>{data.aggregation_inputs.length ? data.aggregation_inputs.map((key) => <code key={key}>{key}</code>) : <strong>{chinese ? "尚未选择" : "None selected"}</strong>}</div><div className="graph-family-grid">{data.aggregations.map((item) => <article className={`aggregation-card${item.selected ? " selected" : ""}`} key={item.family_key}><small>AGGREGATION FAMILY</small><h3>{item.name}</h3><code>{item.family_key}</code><p>{item.accepted_input_count} / {data.aggregation_inputs.length} {chinese ? "输入可接受" : "inputs accepted"}</p><button type="button" aria-pressed={item.selected} onClick={() => onChange(selected.includes(item.family_key) ? selected.filter((key) => key !== item.family_key) : [...selected, item.family_key])}>{item.selected ? (chinese ? "取消聚合器" : "Deselect") : (chinese ? "选择聚合器" : "Select")}</button>{item.selected && item.parameter_presets.length ? <fieldset><legend>{chinese ? "显式参数 Preset" : "Explicit parameter presets"}</legend>{item.parameter_presets.map((preset) => <label key={preset}><input type="checkbox" checked={item.selected_parameter_presets.includes(preset)} onChange={() => onPresetChange(item.family_key, item.selected_parameter_presets.includes(preset) ? item.selected_parameter_presets.filter((key) => key !== preset) : [...item.selected_parameter_presets, preset])} />{preset}</label>)}</fieldset> : <p>{chinese ? "无参数轴" : "No parameter axis"}</p>}</article>)}</div></section>;
}

function StrategyDefensePanel({ data, chinese, onStrategy, onDefense }: { data: GraphDerivedView; chinese: boolean; onStrategy: (key: string, selected: boolean) => void; onDefense: (key: string, selected: boolean) => void }) {
  return <section className="graph-stage-panel"><header><div><p className="eyebrow">STRATEGY / DEFENSE BRANCH AXES</p><h2>{chinese ? "横截面策略与防御配置" : "Cross-sectional strategy and defense"}</h2></div><strong>{data.summary.strategy_branch_count} {chinese ? "个分支" : "branches"}</strong></header><div className="strategy-defense-grid"><div><h3>Strategy</h3>{data.strategies.map((item) => <article className={`aggregation-card${item.selected ? " selected" : ""}`} key={item.variant_key}><small>{item.family_key}</small><h3>{item.name}</h3><code>{item.variant_key}</code><p>{item.supported_frequencies.join(" · ")}</p><pre>{JSON.stringify(item.parameters, null, 2)}</pre><button type="button" disabled={!item.compatible && !item.selected} aria-pressed={item.selected} onClick={() => onStrategy(item.variant_key, item.selected)}>{item.selected ? (chinese ? "取消策略" : "Deselect strategy") : (chinese ? "选择策略" : "Select strategy")}</button>{item.reason_codes.map((reason) => <small key={reason}>{reason}</small>)}</article>)}</div><div><h3>Defense</h3>{data.defenses.map((item) => <article className={`aggregation-card${item.selected ? " selected" : ""}`} key={item.variant_key}><small>{item.family_key}</small><h3>{item.name}</h3><code>{item.variant_key}</code><pre>{JSON.stringify(item.parameters, null, 2)}</pre><button type="button" aria-pressed={item.selected} onClick={() => onDefense(item.variant_key, item.selected)}>{item.selected ? (chinese ? "取消防御分支" : "Deselect defense") : (chinese ? "加入防御分支" : "Select defense")}</button></article>)}</div></div></section>;
}

function ReviewPanel({ data, chinese, onNavigate, onCompile, busy, compiledFingerprint }: { data: GraphDerivedView; chinese: boolean; onNavigate: (tab: StageTab) => void; onCompile: () => void; busy: boolean; compiledFingerprint: string | null }) {
  return <section className="graph-stage-panel graph-review"><header><div><p className="eyebrow">REVIEW / EXACT DERIVED STATE</p><h2>{chinese ? "实验前汇总" : "Pre-experiment review"}</h2></div><code>{data.derived_state_fingerprint.slice(0, 16)}</code></header><div className="review-grid"><article><span>{chinese ? "最终信号" : "Final signals"}</span><strong>{data.aggregation_inputs.length}</strong>{data.aggregation_inputs.map((key) => <code key={key}>{key}</code>)}<button type="button" onClick={() => onNavigate(3)}>{chinese ? "返回加工层 3" : "Back to Stage 3"}</button></article><article><span>{chinese ? "聚合器 / Preset" : "Aggregators / presets"}</span><strong>{data.aggregations.filter((item) => item.selected).length}</strong>{data.aggregations.filter((item) => item.selected).map((item) => <code key={item.family_key}>{item.family_key}: {item.selected_parameter_presets.join(", ") || "no-axis"}</code>)}<button type="button" onClick={() => onNavigate("aggregation")}>{chinese ? "调整聚合层" : "Edit aggregation"}</button></article><article><span>Strategy / Defense</span>{data.strategies.filter((item) => item.selected).map((item) => <code key={item.variant_key}>{item.variant_key}</code>)}{data.defenses.filter((item) => item.selected).map((item) => <code key={item.variant_key}>{item.variant_key}</code>)}<button type="button" onClick={() => onNavigate("strategy")}>{chinese ? "调整策略与防御" : "Edit strategy and defense"}</button></article><article><span>{chinese ? "预计实验分支 / Cell" : "Expected branches / cells"}</span><strong>{data.summary.strategy_branch_count} / {data.summary.backtest_cell_count}</strong><small>{data.frequency} · {data.catalog_release.catalog_version}</small></article><article><span>{chinese ? "资源准入" : "Resource admission"}</span><strong>{data.resources.state}</strong><small>{data.resources.policy_id}</small><code>{data.resources.estimates.feature_occurrences} occurrences · {data.resources.estimates.graph_edges} edges · {data.resources.estimates.work_items} work items</code></article></div>{data.blockers.length ? <div className="graph-blockers"><strong>{chinese ? "尚不能编译" : "Not ready to compile"}</strong>{data.blockers.map((item) => <p key={`${item.layer}-${item.object_key}`}>{item.layer} · {item.object_key}: {item.reason_codes.join(" · ")}</p>)}</div> : <div className="graph-ready"><strong>{chinese ? "派生状态与资源准入合法" : "Derived state and resource admission are valid"}</strong><button type="button" disabled={busy} onClick={onCompile}>{chinese ? "编译精确研究图" : "Compile exact research graph"}</button>{compiledFingerprint ? <code>{compiledFingerprint}</code> : null}</div>}</section>;
}

function CascadeDialog({ preview, chinese, busy, onCancel, onConfirm }: { preview: GraphChangePreviewResponse; chinese: boolean; busy: boolean; onCancel: () => void; onConfirm: () => void }) {
  const dialogRef = useDialogFocus(() => { if (!busy) onCancel(); });
  const removed = preview.impact.removed_explicit_occurrences as string[] | undefined;
  if (preview.impact.change_type === "rebase_catalog") {
    return <div className="graph-drawer-backdrop"><aside ref={dialogRef} className="graph-lineage-drawer" role="dialog" aria-modal="true" aria-label="Confirm Catalog rebase"><header><div><p className="eyebrow">CATALOG REBASE PREVIEW</p><h2>Catalog rebase preview</h2></div></header><p><code>{String(preview.impact.from_catalog_release_id)}</code> → <code>{String(preview.impact.to_catalog_release_id)}</code></p>{removed?.map((item) => <code key={item}>{item}</code>)}<div className="graph-variant-actions"><button type="button" disabled={busy} onClick={onCancel}>Keep current Catalog</button><button type="button" disabled={busy} onClick={onConfirm}>Confirm rebase</button></div></aside></div>;
  }
  return <div className="graph-drawer-backdrop"><aside ref={dialogRef} className="graph-lineage-drawer" role="dialog" aria-modal="true" aria-label={chinese ? "级联取消确认" : "Confirm cascade deselection"}><header><div><p className="eyebrow">CASCADE CHANGE PREVIEW</p><h2>{chinese ? "该上游仍被下游使用" : "This ancestor is still in use"}</h2></div></header><p>{chinese ? "确认后，下列显式下游选择也会一并取消：" : "Confirming also removes these explicit downstream selections:"}</p>{removed?.map((item) => <code key={item}>{item}</code>)}<div className="graph-variant-actions"><button type="button" disabled={busy} onClick={onCancel}>{chinese ? "保留当前血缘" : "Keep current lineage"}</button><button type="button" disabled={busy} onClick={onConfirm}>{chinese ? "确认级联取消" : "Confirm cascade"}</button></div></aside></div>;
}

function LineageDrawer({ item, chinese, onClose }: { item: Occurrence; chinese: boolean; onClose: () => void }) {
  const dialogRef = useDialogFocus(onClose);
  return <div className="graph-drawer-backdrop" role="presentation" onMouseDown={(event) => { if (event.currentTarget === event.target) onClose(); }}><aside ref={dialogRef} className="graph-lineage-drawer" role="dialog" aria-modal="true" aria-label={chinese ? "血缘检查器" : "Lineage inspector"}><header><div><p className="eyebrow">BLOODLINE INSPECTOR</p><h2>{item.name}</h2><code>{item.feature_key}@{item.stage_no}</code></div><button type="button" aria-label={chinese ? "关闭血缘" : "Close lineage"} onClick={onClose}>×</button></header><dl><Fact term={chinese ? "产生方式" : "Producer"} value={item.producer.kind} /><Fact term={chinese ? "节点" : "Node"} value={item.producer.node_variant_key ?? "—"} /><Fact term={chinese ? "输出端口" : "Output port"} value={item.producer.output_port_key ?? "—"} /><Fact term={chinese ? "起源层" : "Origin stage"} value={item.origin_stage} /><Fact term={chinese ? "下游锁定" : "Locked by"} value={item.locked_by.join(" · ") || "—"} /><Fact term={chinese ? "选择影响" : "Selection effect"} value={`${item.select_effect.ancestor_count} ancestors · ${item.select_effect.projection_count} projections`} /></dl><p>{chinese ? "连线和计算节点均来自已发布的人工 Catalog。" : "Edges and nodes come only from the published human-designed Catalog."}</p></aside></div>;
}

function useDialogFocus(onClose: () => void) {
  const dialogRef = useRef<HTMLElement>(null);
  const closeRef = useRef(onClose);
  useEffect(() => {
    closeRef.current = onClose;
  }, [onClose]);
  useEffect(() => {
    const dialog = dialogRef.current;
    const previousFocus = document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null;
    if (!dialog) return;
    const focusable = () => Array.from(dialog.querySelectorAll<HTMLElement>(
      'button:not(:disabled), [href], input:not(:disabled), select:not(:disabled), [tabindex]:not([tabindex="-1"])',
    ));
    focusable()[0]?.focus();
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeRef.current();
        return;
      }
      if (event.key !== "Tab") return;
      const items = focusable();
      if (!items.length) return;
      const first = items[0];
      const last = items.at(-1)!;
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    dialog.addEventListener("keydown", handleKeyDown);
    return () => {
      dialog.removeEventListener("keydown", handleKeyDown);
      previousFocus?.focus();
    };
  }, []);
  return dialogRef;
}

function Fact({ term, value }: { term: string; value: string | number }) {
  return <div><dt>{term}</dt><dd>{value}</dd></div>;
}

function downloadStageManifest(stage: StageView) {
  const occurrences = stage.families.flatMap((family) => family.variants).filter((item) => item.is_present);
  const blob = new Blob([JSON.stringify({ stage_no: stage.stage_no, occurrences }, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = `v022-stage-${stage.stage_no}-lineage-manifest.json`;
  anchor.click();
  URL.revokeObjectURL(url);
}
