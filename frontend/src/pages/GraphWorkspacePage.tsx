import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation, useNavigate } from "react-router-dom";

import {
  api,
  type GraphChangePreviewResponse,
  type GraphSuiteRuntimeReadinessResponse,
} from "../api/client";
import {
  FormulaDisplay,
  researchLabel,
  researchDescription,
  researchRationale,
} from "../components/ResearchText";
import type { SavedV023FeatureSelection } from "../components/V023SelectionTypes";
import {
  type SavedV023SignalView,
  V023SignalViewPanel,
} from "../components/V023SignalViewPanel";
import {
  type GraphDerivedView,
  type PositionDefenseKey,
  useGraphDraft,
} from "../workspace/GraphDraftContext";

type StageTab = "context" | "factors" | "aggregation" | "strategy";
export type GraphWorkspaceView = "context" | "aggregation" | "strategy" | "launch";
type GraphStrategyOption = GraphDerivedView["strategies"][number];
type GraphAggregationOption = GraphDerivedView["aggregations"][number];
type GraphBlocker = GraphDerivedView["blockers"][number];

interface AggregationPresetDefinition {
  preset_key: string;
  name: string;
  description: string;
  version_number: number;
  semantics: Record<string, unknown>;
  selected: boolean;
  selectable: boolean;
  reason_codes: string[];
}

interface AggregationAxisDefinition {
  key: string;
  name: string;
  description: string;
  version_number: number;
  semantics: Record<string, unknown>;
  selected: boolean;
}

type ExplainedAggregationOption = GraphAggregationOption & {
  algorithm_identity?: string;
  objective_semantics?: Record<string, unknown>;
  output_semantics?: Record<string, unknown>;
  execution_mode?: string;
  input_payload_contract_key?: string;
  output_payload_contract_key?: string;
  ordering_policy?: string;
  input_policy?: Record<string, unknown>;
  compatibility_policy?: Record<string, unknown>;
  missing_policy?: Record<string, unknown>;
  tie_policy?: Record<string, unknown>;
  parameter_preset_definitions?: AggregationPresetDefinition[];
  targets?: AggregationAxisDefinition[];
  selected_targets?: string[];
  training_presets?: AggregationAxisDefinition[];
  selected_training_presets?: string[];
  internal_member_count?: number;
};

interface StrategyParameterPresetOption {
  preset_key: string;
  name: string;
  description: string;
  version_number: number;
  parameters: Record<string, unknown>;
  selected: boolean;
  selectable: boolean;
  reason_codes: string[];
}

type TransitionalStrategyOption = GraphStrategyOption & {
  parameter_presets?: StrategyParameterPresetOption[];
  selection_semantics?: Record<string, unknown>;
  research_hypothesis?: string;
  input_payload_contract_key?: string;
  schedule_policy?: Record<string, unknown>;
  execution_policy?: Record<string, unknown>;
};
type StrategyOption = Omit<TransitionalStrategyOption, "parameter_presets"> & {
  parameter_presets: StrategyParameterPresetOption[];
};

interface StrategyFamily {
  familyKey: string;
  name: string;
  selected: boolean;
  variants: StrategyOption[];
}

type ExplainedDefenseOption = GraphDerivedView["defenses"][number] & {
  allocation_semantics?: Record<string, unknown>;
  research_hypothesis?: string;
  input_policy?: Record<string, unknown>;
  allocation_policy_document?: Record<string, unknown>;
  timing_policy?: (NonNullable<GraphDerivedView["defenses"][number]["timing_policy"]> & {
    formula_identity?: string;
    research_hypothesis?: string;
  }) | null;
  allocation_policy?: (NonNullable<GraphDerivedView["defenses"][number]["allocation_policy"]> & {
    formula_identity?: string;
    research_hypothesis?: string;
  }) | null;
};

export function GraphWorkspacePage({ view }: { view: GraphWorkspaceView }) {
  const { i18n } = useTranslation();
  const chinese = (i18n.resolvedLanguage ?? "zh-CN") === "zh-CN";
  const location = useLocation();
  const navigate = useNavigate();
  const graph = useGraphDraft();
  const [resetOpen, setResetOpen] = useState(false);
  const [resetFailed, setResetFailed] = useState(false);
  // The backend projection is already pinned to one Catalog Release. Render it
  // verbatim so adding or retiring a defense never requires a frontend list.
  const data = graph.derived;
  const v023Selection = savedV023FeatureSelection(graph.snapshot?.intent);
  const v023Signals = savedV023SignalViews(graph.snapshot?.intent);
  const v023FactorIds = v023Selection?.ordered_definition_ids ?? [];
  const v023SignalIds = v023Signals.map((item) => item.signal_view_id);
  const frequencyValue = graph.snapshot?.intent?.frequency;
  const frequency = frequencyValue === "weekly" || frequencyValue === "monthly"
    ? frequencyValue
    : undefined;
  const aggregations = data?.aggregations
    .filter((item) => item.selected)
    .map((item) => item.family_key) ?? [];
  const selectedComposedDefenseCount = data?.defenses.filter((item) => (
    item.selected && item.variant_key !== "none" && item.composed
  )).length ?? 0;
  const currentCompileFingerprint = graph.lastCompile
    && graph.lastCompile.graph_draft_id === graph.snapshot?.graph_draft_id
    && graph.lastCompile.graph_draft_revision === graph.snapshot?.revision
    && graph.lastCompile.compiled_execution_data_context_id
    && graph.lastCompile.execution_data_context_artifact_id
    && /^[0-9a-f]{64}$/.test(graph.lastCompile.execution_data_context_fingerprint ?? "")
    && typeof graph.lastCompile.execution_data_context_reused === "boolean"
    && graph.lastCompile.selection_fingerprint === data?.selection_fingerprint
    && (graph.lastCompile.defense_execution_contexts ?? []).length
      === selectedComposedDefenseCount
    ? graph.lastCompile.graph_fingerprint
    : null;
  const mutationDisabled = graph.locked
    || graph.busy
    || graph.pendingCommandCount > 0
    || graph.queuePaused
    || Boolean(graph.pendingImpact);
  const runtimeReadiness = useQuery({
    queryKey: ["current", "graph-suite-runtime", "readiness"],
    queryFn: api.graphSuiteRuntimeReadiness,
    enabled: view === "launch",
    refetchInterval: view === "launch" ? 3_000 : false,
    retry: false,
  });
  const pageCopy = graphPageCopy(view, chinese);
  const navigateToView = (target: StageTab) => {
    const path = target === "context" ? "research-context"
      : target === "factors" ? "factors"
      : target === "strategy" ? "strategy-configuration"
      : "aggregation";
    navigate(`/${path}${location.search}`);
  };
  const changeAggregation = (next: string[]) => {
    if (mutationDisabled) return;
    const changed = [...new Set([...aggregations, ...next])]
      .find((key) => aggregations.includes(key) !== next.includes(key));
    if (changed) void graph.toggleAggregation(changed, aggregations.includes(changed));
  };
  const changeAggregationPresets = (familyKey: string, next: string[]) => {
    if (mutationDisabled) return;
    void graph.setAggregationPresets(familyKey, next);
  };
  const changeAggregationTargets = (familyKey: string, next: string[]) => {
    if (mutationDisabled) return;
    void graph.setAggregationTargets(familyKey, next);
  };
  const changeAggregationTrainingPresets = (familyKey: string, next: string[]) => {
    if (mutationDisabled) return;
    void graph.setAggregationTrainingPresets(familyKey, next);
  };

  return <div className="page graph-workspace-page">
    <header className="page-heading graph-workspace-heading">
      <div>
        <p className="eyebrow">{chinese ? "当前研究 / 配置工作流" : "CURRENT RESEARCH / CONFIGURATION WORKFLOW"}</p>
        <h1>{pageCopy.title}</h1>
        <p>{pageCopy.subtitle}</p>
      </div>
      <span className={`graph-api-state ${graph.loading || graph.busy || graph.pendingCommandCount ? "pending" : "ready"}`}>
        {graph.queuePaused
          ? (chinese ? "队列已暂停" : "Queue paused")
          : graph.pendingCommandCount
          ? `${chinese ? "等待服务器确认" : "Pending commands"}: ${graph.pendingCommandCount}`
          : graph.loading || graph.busy
          ? (chinese ? "保存中" : "Saving")
          : `${chinese ? "已保存" : "Saved"} · ${chinese ? "版本" : "revision"} ${graph.snapshot?.revision ?? "—"}`}
      </span>
    </header>

    <section className="graph-context-strip">
      <button
        type="button"
        className="danger"
        disabled={graph.busy || graph.pendingCommandCount > 0 || !graph.snapshot}
        onClick={() => { setResetFailed(false); setResetOpen(true); }}
      >{chinese ? "重置当前研究" : "Reset current research"}</button>
      <label>{chinese ? "频率" : "Frequency"}
        <select
          value={frequency ?? "weekly"}
          disabled={!frequency || mutationDisabled}
          onChange={(event) => void graph.setFrequency(
            event.target.value as "weekly" | "monthly",
          )}
        >
          <option value="weekly">{chinese ? "每周" : "Weekly"}</option>
          <option value="monthly">{chinese ? "每月" : "Monthly"}</option>
        </select>
      </label>
      <Metric label={chinese ? "候选资产" : "Candidate assets"} value={assetContextMemberIds(graph.snapshot?.asset_context).length} />
      <Metric
        label={v023Selection ? (chinese ? "因子 / 确定性聚合视图" : "Factors / Deterministic Views") : (chinese ? "最终信号" : "Final signals")}
        value={v023Selection ? `${v023FactorIds.length} / ${v023SignalIds.length}` : data?.summary.stage3_input_count ?? 0}
      />
      <Metric label={chinese ? "实验分支" : "Experiment branches"} value={data?.summary.strategy_branch_count ?? 0} />
    </section>

    {graph.locked ? <section className="graph-message">
      <strong>{chinese ? "当前研究已由实验冻结" : "Current research locked by an experiment"}</strong>
      <span>{chinese
        ? "资产、加工层、聚合与策略设置现在只读。需要更换配置时，请重置当前研究。"
        : "Assets, processing, aggregation, and strategy settings are read-only. Reset the current research to change them."}</span>
    </section> : null}

    {graph.error && !resetOpen ? <section className="graph-message error">
      <strong>{view === "launch"
        ? (chinese ? "实验启动失败" : "Experiment launch failed")
        : (chinese ? "研究配置保存失败" : "Research configuration failed")}</strong>
      <span>{graph.error}</span>
      {graph.queuePaused ? <button type="button" onClick={() => void graph.reload()}>{chinese ? "重新加载并继续队列" : "Reload and resume queue"}</button> : null}
    </section> : null}
    {graph.loading ? <section className="graph-message"><strong>{chinese ? "正在恢复当前研究" : "Restoring current research"}</strong></section> : null}
    {view === "context" ? <UniverseBuilder chinese={chinese} /> : null}
    {view === "aggregation" && data ? <AggregationPanel data={data} selected={aggregations} factorIds={v023FactorIds} signalIds={v023SignalIds} featureSelection={v023Selection} savedSignals={v023Signals} disabled={mutationDisabled} onChange={changeAggregation} onPresetChange={changeAggregationPresets} onTargetChange={changeAggregationTargets} onTrainingChange={changeAggregationTrainingPresets} onSaveSignalViews={graph.setSignalViews} onClearSignalViews={graph.clearSignalViews} chinese={chinese} /> : null}
    {view === "strategy" && data ? <div className="graph-strategy-flow">
      <ReviewPanel
        data={data}
        chinese={chinese}
        onNavigate={navigateToView}
        onCompile={() => void graph.compile().then((compiled) => {
          if (!compiled) return;
          navigate(`/experiment-launch${location.search}`);
        })}
        onProceed={() => navigate(`/experiment-launch${location.search}`)}
        disabled={mutationDisabled}
        compiledFingerprint={currentCompileFingerprint}
        factorIds={v023FactorIds}
        signalIds={v023SignalIds}
        positionDefenseKey={graph.snapshot?.intent.defense_configuration.position_defense_key ?? null}
      />
      <StrategyDefensePanel
        data={data}
        chinese={chinese}
        pendingLabels={new Set(graph.pendingOccurrences)}
        disabled={mutationDisabled}
        onStrategyPresets={(key, presetKeys) => void graph.setStrategyPresets(key, presetKeys)}
        onSelectAllStrategies={() => void graph.selectAllStrategies()}
        onClearStrategies={() => void graph.clearStrategies()}
        onPortfolioDefense={(key) => void graph.setPortfolioDefense(key)}
        onClearPortfolioDefense={() => void graph.setPortfolioDefense(null)}
        positionDefenseKey={graph.snapshot?.intent.defense_configuration.position_defense_key ?? null}
        onPositionDefense={(policy) => {
          const portfolioKey = graph.snapshot?.intent.defense_configuration.portfolio_defense_key;
          if (
            policy !== "NONE"
            && portfolioKey?.startsWith("rsp_spy63_p00")
            && !window.confirm(chinese
              ? "你正在同时启用 P00 组合防御与个股止盈止损。两者性质不同，并会共同改变持仓路径。确认继续？"
              : "You are enabling P00 portfolio defense together with position defense. They are independent and jointly change the holdings path. Continue?")
          ) return;
          void graph.setPositionDefense(policy);
        }}
      />
    </div> : null}
    {view === "launch" && data ? <ExperimentLaunchPanel
      data={data}
      chinese={chinese}
      compiledFingerprint={currentCompileFingerprint}
      busy={graph.busy}
      factorIds={v023FactorIds}
      signalIds={v023SignalIds}
      positionDefenseKey={graph.snapshot?.intent.defense_configuration.position_defense_key ?? null}
      runtimeReadiness={runtimeReadiness.data ?? null}
      runtimeReadinessLoading={runtimeReadiness.isLoading}
      runtimeReadinessError={runtimeReadiness.error instanceof Error
        ? runtimeReadiness.error.message
        : null}
      onBack={() => navigate(`/strategy-configuration${location.search}`)}
      onStart={(frequencies) => void graph.submitLaunchBatch(frequencies).then((batch) => {
        if (!batch) return;
        const params = new URLSearchParams(location.search);
        params.delete("graph_suite");
        params.set("launch_batch", batch.suite_launch_batch_id);
        params.set("contract", "v0.23");
        navigate(`/experiments?${params.toString()}`);
      })}
    /> : null}
    {graph.pendingImpact ? <CatalogRebaseDialog
      preview={graph.pendingImpact}
      busy={graph.busy}
      onCancel={graph.cancelImpact}
      onConfirm={() => void graph.confirmImpact()}
    /> : null}
    {resetOpen ? <ResetResearchDialog
      chinese={chinese}
      busy={graph.busy}
      error={resetFailed ? graph.error : null}
      onCancel={() => setResetOpen(false)}
      onConfirm={() => void graph.resetCurrentResearch().then((reset) => {
        if (!reset) {
          setResetFailed(true);
          return;
        }
        setResetOpen(false);
        const params = new URLSearchParams(location.search);
        params.set("frequency", "weekly");
        params.set("contract", "v0.23");
        navigate(`/research-context?${params.toString()}`, { replace: true });
      })}
    /> : null}
  </div>;
}

function Metric({ label, value }: { label: string; value: string | number }) {
  return <div><span>{label}</span><strong>{value}</strong></div>;
}

function formatBytes(value: number) {
  if (value < 1024) return `${value} B`;
  if (value < 1024 ** 2) return `${(value / 1024).toFixed(1)} KiB`;
  if (value < 1024 ** 3) return `${(value / 1024 ** 2).toFixed(1)} MiB`;
  return `${(value / 1024 ** 3).toFixed(2)} GiB`;
}

type AssetCatalogItem = Awaited<ReturnType<typeof api.allAssets>>["items"][number];
type CandidateGroup = "stock" | "fund";
type AssetFilter = "eligible" | CandidateGroup | "other";

function UniverseBuilder({ chinese }: { chinese: boolean }) {
  const graph = useGraphDraft();
  const [search, setSearch] = useState("");
  const [filter, setFilter] = useState<AssetFilter | null>(null);
  const [savingSelection, setSavingSelection] = useState(false);
  const [saveResult, setSaveResult] = useState<"idle" | "saved" | "failed">("idle");
  const [exportFormat, setExportFormat] = useState<"parquet" | "csv">("parquet");
  const [exportStart, setExportStart] = useState("");
  const [exportEnd, setExportEnd] = useState("");
  const [exportPreview, setExportPreview] = useState<Awaited<
    ReturnType<typeof api.previewAssetDataExport>
  > | null>(null);
  const [previewedExportInput, setPreviewedExportInput] = useState<Parameters<
    typeof api.previewAssetDataExport
  >[0] | null>(null);
  const [exportJobId, setExportJobId] = useState<string | null>(null);
  const [exportBusy, setExportBusy] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const currentIds = useMemo(() => assetContextMemberIds(graph.snapshot?.asset_context), [
    graph.snapshot?.asset_context,
  ]);
  const currentKey = `${graph.snapshot?.graph_draft_id ?? ""}:${graph.snapshot?.revision ?? 0}`;
  const [selectionDraft, setSelectionDraft] = useState<{ key: string; ids: string[] }>({
    key: currentKey,
    ids: currentIds,
  });
  const selectedIds = graph.locked
    ? currentIds
    : selectionDraft.key === currentKey ? selectionDraft.ids : currentIds;
  const setSelectedIds = (next: string[] | ((current: string[]) => string[])) => {
    if (graph.locked) return;
    setSaveResult("idle");
    setExportPreview(null);
    setPreviewedExportInput(null);
    setExportError(null);
    setSelectionDraft({
      key: currentKey,
      ids: typeof next === "function" ? next(selectedIds) : next,
    });
  };
  const assets = useQuery({
    queryKey: ["catalog", "assets", "current-universe-builder"],
    queryFn: () => api.allAssets(),
    retry: false,
  });
  const exportStatus = useQuery({
    queryKey: ["asset-data-export", exportJobId],
    queryFn: () => api.assetDataExportStatus(exportJobId!),
    enabled: Boolean(exportJobId),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status && ["completed", "failed", "cancelled"].includes(status) ? false : 2_000;
    },
    retry: false,
  });
  const exportInProgress = ["queued", "running"].includes(exportStatus.data?.status ?? "");
  const activeExportPreview = previewedExportInput && graph.snapshot
    && previewedExportInput.graphDraftId === graph.snapshot.graph_draft_id
    && previewedExportInput.graphDraftRevision === graph.snapshot.revision
    ? exportPreview
    : null;
  const items = useMemo(() => assets.data?.items ?? [], [assets.data?.items]);
  const byId = useMemo(() => new Map(items.map((item) => [item.security_id, item])), [items]);
  const selectedGroup = selectedIds
    .map((id) => byId.get(id))
    .map((item) => item && candidateGroup(item))
    .find((group): group is CandidateGroup => Boolean(group));
  const currentGroup = currentIds
    .map((id) => byId.get(id))
    .map((item) => item && candidateGroup(item))
    .find((group): group is CandidateGroup => Boolean(group));
  const activeFilter = filter ?? selectedGroup ?? "eligible";
  const activeCandidateGroup = activeFilter === "stock" || activeFilter === "fund"
    ? activeFilter
    : selectedGroup;
  const visible = items.filter((item) => {
    const group = candidateGroup(item);
    const eligible = isCurrentCandidate(item);
    if (activeFilter === "eligible" && !eligible) return false;
    if ((activeFilter === "stock" || activeFilter === "fund") && group !== activeFilter) return false;
    if (activeFilter === "other" && group) return false;
    const needle = search.trim().toLocaleLowerCase();
    return !needle || [item.symbol, item.name, item.asset_key, ...item.aliases]
      .some((value) => value.toLocaleLowerCase().includes(needle));
  });
  const changed = [...selectedIds].sort().join("|") !== [...currentIds].sort().join("|");
  const activeEligibleIds = activeCandidateGroup
    ? items
      .filter((item) => isCurrentCandidate(item) && candidateGroup(item) === activeCandidateGroup)
      .map((item) => item.security_id)
    : [];
  const replacingSavedGroup = Boolean(
    changed && currentGroup && selectedGroup && currentGroup !== selectedGroup,
  );
  const saveDisabledReason = !changed
    ? (chinese ? "当前选择没有变化。" : "The selection has not changed.")
    : selectedIds.length < 2
      ? (chinese ? "至少选择两个同类资产后才能保存。" : "Select at least two assets of one type before saving.")
      : graph.locked
        ? (chinese ? "当前研究已锁定，请先重置当前研究。" : "This research is locked. Reset it before saving.")
        : savingSelection || graph.busy
          ? (chinese ? "正在处理当前修改。" : "The current change is being processed.")
          : null;
  const saveSelection = async () => {
    setSavingSelection(true);
    setSaveResult("idle");
    try {
      const saved = await graph.setAssetSelection(selectedIds);
      setSaveResult(saved ? "saved" : "failed");
    } finally {
      setSavingSelection(false);
    }
  };
  const exportInput = (
    format: "parquet" | "csv" = exportFormat,
    startDate = exportStart,
    endDate = exportEnd,
    exportScope: "saved_universe" | "full_experiment_dataset" = "saved_universe",
  ) => ({
    graphDraftId: graph.snapshot!.graph_draft_id,
    graphDraftRevision: graph.snapshot!.revision,
    exportFormat: format,
    exportScope,
    startDate: startDate || undefined,
    endDate: endDate || undefined,
  });
  const previewExport = async (input = exportInput()) => {
    if (!graph.snapshot) return;
    setExportBusy(true);
    setExportError(null);
    try {
      const preview = await api.previewAssetDataExport(input);
      setPreviewedExportInput(input);
      setExportPreview(preview);
    } catch (error) {
      setExportPreview(null);
      setPreviewedExportInput(null);
      setExportError(error instanceof Error ? error.message : String(error));
    } finally {
      setExportBusy(false);
    }
  };
  const previewFullExport = async () => {
    if (!graph.snapshot) return;
    setExportFormat("parquet");
    setExportStart("");
    setExportEnd("");
    await previewExport(exportInput("parquet", "", "", "full_experiment_dataset"));
    window.requestAnimationFrame(() => document.getElementById("asset-data-export")
      ?.scrollIntoView?.({ behavior: "smooth", block: "start" }));
  };
  const startExport = async () => {
    if (!graph.snapshot || !activeExportPreview || !previewedExportInput) return;
    setExportBusy(true);
    setExportError(null);
    try {
      const job = await api.createAssetDataExport(previewedExportInput);
      setExportJobId(job.export_job_id);
    } catch (error) {
      setExportError(error instanceof Error ? error.message : String(error));
    } finally {
      setExportBusy(false);
    }
  };
  const selectedLabel = selectedGroup === "stock"
    ? (chinese ? "股票 / ADR" : "Stocks / ADRs")
    : selectedGroup === "fund"
      ? (chinese ? "ETF / ETP" : "ETFs / ETPs")
      : (chinese ? "尚未确定" : "Not selected");
  const toggle = (item: AssetCatalogItem) => {
    const checked = selectedIds.includes(item.security_id);
    if (checked) {
      setSelectedIds((ids) => ids.filter((id) => id !== item.security_id));
      return;
    }
    if (!isCurrentCandidate(item)) return;
    const group = candidateGroup(item);
    if (selectedGroup && group !== selectedGroup) return;
    setSelectedIds((ids) => [...ids, item.security_id]);
  };

  return <section className="universe-builder" aria-label={chinese ? "研究资产选择" : "Research asset selection"}>
    <header className="universe-builder-heading">
      <div>
        <p className="eyebrow">ASSET UNIVERSE / CANDIDATE SELECTION</p>
        <h2>{chinese ? "选择参与信号排名与持仓构建的资产" : "Choose assets used for signal ranking and portfolio construction"}</h2>
        <p>{chinese
          ? "当前版本支持同一实验内选择股票/ADR，或选择 ETF/ETP。标普 500 基准、利率和防御资产由各自契约独立冻结，不会占用候选资产名额。"
          : "This version supports either stocks/ADRs or ETFs/ETPs within one experiment. The S&P 500 benchmark, rates and defensive assets are frozen independently."}</p>
      </div>
      <div className="universe-selection-summary">
        <span>{chinese ? "当前候选类型" : "Candidate type"}</span>
        <strong>{selectedLabel}</strong>
        <code>{selectedIds.length} {chinese ? "项" : "assets"}</code>
        <button
          type="button"
          className="asset-export-primary-action"
          disabled={changed || !currentIds.length || exportBusy || exportInProgress}
          onClick={() => void previewFullExport()}
        >{exportInProgress
            ? (chinese ? "导出任务进行中" : "Export in progress")
            : exportBusy
              ? (chinese ? "正在检查导出范围…" : "Checking export scope…")
              : (chinese ? "导出完整实验日线数据集" : "Export complete experiment daily dataset")}</button>
        <small>{changed
          ? (chinese ? "请先保存资产选择" : "Save the asset selection first")
          : (chinese
              ? "完整实验资产池 · 2007–2026 · Parquet ZIP"
              : "Full experiment universe · 2007–2026 · Parquet ZIP")}</small>
      </div>
    </header>

    <div className="universe-controls">
      <label>
        <span>{chinese ? "搜索资产" : "Search assets"}</span>
        <input
          type="search"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder={chinese ? "代码、名称或资产 key" : "Symbol, name or asset key"}
        />
      </label>
      <nav aria-label={chinese ? "资产类型" : "Asset type"}>
        {([
          ["eligible", chinese ? "当前共同数据集可选" : "Selectable in the shared dataset"],
          ["stock", chinese ? "查看股票 / ADR" : "View stocks / ADRs"],
          ["fund", chinese ? "查看 ETF / ETP" : "View ETFs / ETPs"],
          ["other", chinese ? "参考与后续资产" : "Reference / future"],
        ] as Array<[AssetFilter, string]>).map(([key, label]) => <button
          type="button"
          className={activeFilter === key ? "active" : ""}
          key={key}
          onClick={() => setFilter(key)}
        >{label}</button>)}
      </nav>
      <div className="universe-actions">
        <button
          type="button"
          disabled={!activeCandidateGroup || !activeEligibleIds.length || graph.busy || graph.locked}
          onClick={() => setSelectedIds(activeEligibleIds)}
        >{activeCandidateGroup
            ? (chinese
              ? `选择全部 ${activeEligibleIds.length} 只合法${activeCandidateGroup === "fund" ? " ETF / ETP" : "股票 / ADR"}`
              : `Select all ${activeEligibleIds.length} eligible ${activeCandidateGroup === "fund" ? "ETFs / ETPs" : "stocks / ADRs"}`)
            : (chinese ? "请先查看一种资产" : "Choose one asset type first")}</button>
        <button
          type="button"
          disabled={!selectedIds.length || graph.busy || graph.locked}
          onClick={() => setSelectedIds([])}
        >{chinese ? "清空候选" : "Clear candidates"}</button>
        <button type="button" disabled={!changed || graph.busy} onClick={() => setSelectedIds(currentIds)}>
          {chinese ? "恢复当前修订" : "Reset revision"}
        </button>
        <button
          type="button"
          disabled={Boolean(saveDisabledReason)}
          title={saveDisabledReason ?? undefined}
          onClick={() => void saveSelection()}
        >{savingSelection || graph.busy
            ? (chinese ? "正在保存…" : "Saving…")
            : (chinese ? "保存资产选择" : "Save asset selection")}</button>
      </div>
      <p className="universe-save-note" role="status" aria-live="polite">{savingSelection || graph.busy
        ? (chinese ? "正在保存资产选择…" : "Saving asset selection…")
        : saveResult === "failed"
          ? (chinese
            ? `资产选择未保存：${graph.error ?? "后端拒绝了当前选择，请重试。"}`
            : `Asset selection was not saved: ${graph.error ?? "The server rejected this selection. Try again."}`)
          : saveResult === "saved" || !changed
            ? (chinese
              ? `已保存 ${currentIds.length} 项${currentGroup === "fund" ? " ETF / ETP" : currentGroup === "stock" ? "股票 / ADR" : "资产"} · 版本 ${graph.snapshot?.revision ?? "—"}`
              : `Asset selection saved in revision ${graph.snapshot?.revision ?? "—"}`)
            : replacingSavedGroup
              ? (chinese
                ? `保存后将用 ${selectedIds.length} 项${selectedGroup === "fund" ? " ETF / ETP" : "股票 / ADR"}替换当前 ${currentIds.length} 项${currentGroup === "fund" ? " ETF / ETP" : "股票 / ADR"}；不会混合两个类别。`
                : `Saving will replace the current ${currentIds.length}-asset ${currentGroup} universe with ${selectedIds.length} ${selectedGroup} assets; the categories will not be mixed.`)
              : saveDisabledReason
                ? saveDisabledReason
            : (chinese
              ? "当前选择尚未保存；确认后请点击“保存资产选择”。"
              : "Current selection is not saved. Confirm it, then choose Save asset selection.")}</p>
    </div>

    <section id="asset-data-export" className="asset-export-panel" aria-label={chinese ? "资产数据导出" : "Asset data export"}>
      <header>
        <div>
          <p className="eyebrow">SAVED UNIVERSE / DATA PACKAGE</p>
          <h3>{chinese ? "自定义导出当前已保存资产" : "Custom export for the saved asset universe"}</h3>
          <p>{chinese
            ? "顶部主按钮导出实验使用的完整资产池和 2007–2026 评价日线；这里用于只导出当前修订已保存的资产或自定义日期。大型 Parquet 包按年份分区。"
            : "The primary action exports the complete experiment universe and 2007–2026 evaluation history. Use this panel for the saved revision only or a custom date range. Large Parquet packages are partitioned by year."}</p>
        </div>
      </header>
      <div className="asset-export-controls">
        <label><span>{chinese ? "格式" : "Format"}</span><select value={exportFormat} onChange={(event) => {
          setExportFormat(event.target.value as "parquet" | "csv");
          setExportPreview(null);
          setPreviewedExportInput(null);
        }}><option value="parquet">Parquet ZIP</option><option value="csv">CSV ZIP</option></select></label>
        <label><span>{chinese ? "开始日期（可选）" : "Start date (optional)"}</span><input type="date" value={exportStart} onChange={(event) => {
          setExportStart(event.target.value);
          setExportPreview(null);
          setPreviewedExportInput(null);
        }} /></label>
        <label><span>{chinese ? "结束日期（可选）" : "End date (optional)"}</span><input type="date" value={exportEnd} onChange={(event) => {
          setExportEnd(event.target.value);
          setExportPreview(null);
          setPreviewedExportInput(null);
        }} /></label>
        <button type="button" disabled={changed || !currentIds.length || exportBusy} onClick={() => void previewExport()}>
          {exportBusy ? (chinese ? "检查中…" : "Checking…") : (chinese ? "检查导出范围" : "Preview export")}
        </button>
      </div>
      {changed ? <div className="graph-message"><span>{chinese
        ? "请先保存资产选择，再导出该不可变修订。"
        : "Save the asset selection before exporting this immutable revision."}</span></div> : null}
      {activeExportPreview ? <div className="asset-export-preview">
        <Metric label={chinese ? "资产" : "Assets"} value={activeExportPreview.asset_count} />
        <Metric label={chinese ? "记录" : "Rows"} value={activeExportPreview.row_count.toLocaleString()} />
        <Metric label={chinese ? "日期" : "Dates"} value={`${activeExportPreview.start_date} → ${activeExportPreview.end_date}`} />
        <Metric label={chinese ? "估计大小" : "Estimated size"} value={formatBytes(activeExportPreview.estimated_bytes)} />
        <button type="button" disabled={exportBusy} onClick={() => void startExport()}>{chinese ? "开始后台导出" : "Start background export"}</button>
      </div> : null}
      {activeExportPreview?.warning_codes.length ? <div className="graph-message warning">
        <span>{chinese ? "数据提示" : "Data notices"}: {activeExportPreview.warning_codes.join(" · ")}</span>
      </div> : null}
      {exportJobId && exportStatus.data ? <div className="asset-export-status" role="status" aria-live="polite">
        <strong>{chinese ? `导出状态：${exportStatus.data.status}` : `Export status: ${exportStatus.data.status}`}</strong>
        <span>{exportStatus.data.processed_rows.toLocaleString()} / {exportStatus.data.total_rows.toLocaleString()} {chinese ? "行" : "rows"}</span>
        {exportStatus.data.local_delivery_path ? <code>{exportStatus.data.local_delivery_path}</code> : null}
        {exportStatus.data.download_url ? <a href={exportStatus.data.download_url}>{chinese ? "下载校验后的 ZIP" : "Download verified ZIP"}</a> : null}
        {["queued", "running"].includes(exportStatus.data.status) ? <button type="button" onClick={() => void api.cancelAssetDataExport(exportJobId).then(() => exportStatus.refetch())}>{chinese ? "取消导出" : "Cancel export"}</button> : null}
      </div> : null}
      {exportError || exportStatus.error ? <div className="graph-message error" role="alert"><span>{exportError ?? (exportStatus.error instanceof Error ? exportStatus.error.message : String(exportStatus.error))}</span></div> : null}
    </section>

    {selectedIds.length < 2 ? <div className="graph-message error" role="alert">
      <span>{chinese ? "至少选择两个同类资产，才能形成横截面研究 Universe。" : "Select at least two assets of one type to form a cross-sectional universe."}</span>
    </div> : null}
    {assets.isLoading ? <div className="graph-message"><span>{chinese ? "正在载入资产目录…" : "Loading asset catalog…"}</span></div> : null}
    {assets.error ? <div className="graph-message error"><span>{assets.error instanceof Error ? assets.error.message : String(assets.error)}</span><button type="button" onClick={() => void assets.refetch()}>{chinese ? "重试" : "Retry"}</button></div> : null}
    {!assets.isLoading && !assets.error ? <div className="universe-asset-grid">
      {visible.map((item) => {
        const group = candidateGroup(item);
        const eligible = isCurrentCandidate(item);
        const selected = selectedIds.includes(item.security_id);
        const incompatible = Boolean(selectedGroup && group && group !== selectedGroup);
        const disabled = graph.locked || (!selected && (!eligible || incompatible));
        return <article className={`universe-asset-card${selected ? " selected" : ""}${disabled ? " disabled" : ""}`} key={item.security_id}>
          <label>
            <input type="checkbox" checked={selected} disabled={disabled} onChange={() => toggle(item)} />
            <span><strong>{item.symbol}</strong><small>{item.name}</small></span>
          </label>
          <div><code>{item.asset_key}</code><span>{item.instrument_type}</span></div>
          <p>{selected ? (chinese ? "已纳入当前候选集" : "Included in candidate universe")
            : incompatible ? (chinese ? `先清空当前${selectedLabel}候选集` : `Clear the current ${selectedLabel} universe first`)
            : eligible ? (chinese ? "属于当前共同实验数据集" : "Included in the shared experiment dataset")
            : item.selectable && item.canonical_data_available
              ? (chinese
                ? "存在独立行情，但不属于当前冻结的共同实验数据集"
                : "Individual history exists, but this asset is outside the frozen shared experiment dataset")
            : item.canonical_data_available ? (chinese ? "仅作参考或暂不支持该工具类型" : "Reference-only or unsupported instrument type")
            : (chinese ? "缺少已发布的规范行情" : "Published canonical market data unavailable")}</p>
        </article>;
      })}
      {!visible.length ? <div className="graph-message"><span>{chinese ? "没有符合当前筛选的资产。" : "No assets match the current filter."}</span></div> : null}
    </div> : null}
  </section>;
}

function assetContextMemberIds(context: Record<string, unknown> | undefined): string[] {
  if (!context || !Array.isArray(context.members)) return [];
  return context.members.flatMap((member) => {
    if (!member || typeof member !== "object") return [];
    const securityId = (member as Record<string, unknown>).security_id;
    return typeof securityId === "string" ? [securityId] : [];
  });
}

function savedV023FeatureSelection(
  intent: Record<string, unknown> | undefined,
): SavedV023FeatureSelection | null {
  const value = intent?.factor_selection;
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const candidate = value as Partial<SavedV023FeatureSelection>;
  if (
    (candidate.asset_type !== "stock" && candidate.asset_type !== "etf")
    || !Array.isArray(candidate.selected_pack_keys)
    || !Array.isArray(candidate.explicit_definition_ids)
    || !Array.isArray(candidate.ordered_definition_ids)
    || typeof candidate.selection_fingerprint !== "string"
  ) return null;
  return candidate as SavedV023FeatureSelection;
}

function savedV023SignalViews(
  intent: Record<string, unknown> | undefined,
): SavedV023SignalView[] {
  const value = intent?.signal_views;
  if (!Array.isArray(value)) return [];
  return value.flatMap((item) => {
    if (!item || typeof item !== "object" || Array.isArray(item)) return [];
    const candidate = item as Partial<SavedV023SignalView>;
    if (
      typeof candidate.signal_view_id !== "string"
      || typeof candidate.source_definition_id !== "string"
      || !Array.isArray(candidate.transform_document)
      || typeof candidate.signal_fingerprint !== "string"
    ) return [];
    return [candidate as SavedV023SignalView];
  });
}

function candidateGroup(item: AssetCatalogItem): CandidateGroup | null {
  const instrument = item.instrument_type.toLocaleLowerCase().replaceAll("-", " ");
  if (instrument === "common stock" || instrument === "adr") return "stock";
  if (instrument.includes("etf") || instrument.includes("etp")) return "fund";
  return null;
}

function isCurrentCandidate(item: AssetCatalogItem): boolean {
  return Boolean(candidateGroup(item) && item.research_candidate_selectable);
}

function graphPageCopy(view: GraphWorkspaceView, chinese: boolean) {
  if (chinese) {
    if (view === "context") return { title: "研究资产", subtitle: "选择参与最终信号排名和持仓构建的候选资产；基准、参考序列与防御资产保持独立。" };
    if (view === "aggregation") return { title: "聚合层", subtitle: "选择一个能够完整接受全部最终信号的聚合器，并明确选择其参数预设。" };
    if (view === "launch") return { title: "启动实验", subtitle: "使用当前已编译配置启动候鸟原生实验，不复刻外部实验区间或结果。" };
    return { title: "策略与防御", subtitle: "先选择横截面策略、组合级防御与个股级防御，再在下方检查并编译完整配置；编译不会自动启动实验。" };
  }
  if (view === "context") return { title: "Research assets", subtitle: "Choose candidate assets used for final-signal ranking and portfolio construction. Benchmarks, reference series and defensive assets remain independent." };
  if (view === "aggregation") return { title: "Aggregation", subtitle: "Choose one aggregator that accepts the complete final-signal set and select its explicit parameter presets." };
  if (view === "launch") return { title: "Launch experiment", subtitle: "Run the compiled configuration through the native Bird experiment pipeline without reproducing external experiment windows or results." };
  return { title: "Strategy and defense", subtitle: "Choose the cross-sectional, portfolio-defense, and position-defense policies first, then review and compile the complete configuration below. Compilation does not start an experiment." };
}

const reasonCopy: Record<string, { zh: string; en: string }> = {
  portfolio_defense_required: { zh: "组合级防御尚未选择", en: "Portfolio defense is not selected" },
  position_defense_required: { zh: "个股级防御尚未选择", en: "Position defense is not selected" },
  position_exit_runtime_unavailable: { zh: "该个股级防御当前可保存，但尚不可运行", en: "This position defense can be saved but is not executable yet" },
  frequency_unsupported: { zh: "当前研究频率不受支持", en: "The current research frequency is unsupported" },
  asset_context_required: { zh: "需要先冻结研究资产范围", en: "Freeze a research universe first" },
  asset_context_unsupported: { zh: "当前资产范围不适用于该防御方案", en: "The current universe is incompatible with this defense" },
  asset_registry_version_mismatch: { zh: "资产目录版本与防御篮子不一致", en: "The asset registry version differs from the defensive basket" },
  asset_context_instrument_type_unsupported: { zh: "当前资产类型不适用于该策略", en: "The current instrument type is unsupported by this strategy" },
  insufficient_eligible_assets: { zh: "符合条件的资产数量不足以构建该持仓数", en: "Too few eligible assets for this portfolio size" },
  aggregation_recipe_unavailable: { zh: "当前信号组合没有对应的已发布聚合方案", en: "No published aggregation recipe matches this signal set" },
  aggregation_recipe_ambiguous: { zh: "当前信号组合匹配到多个聚合方案，无法唯一冻结", en: "More than one aggregation recipe matches this signal set" },
  aggregation_native_requires_multiple_inputs: { zh: "原生分层等权至少需要两个信号", en: "Native hierarchical weighting requires at least two signals" },
  aggregation_taxonomy_entry_missing: { zh: "信号尚未发布研究维度分类", en: "The signal has no published research dimension" },
  aggregation_native_calibration_required: { zh: "事件或状态信号需先发布可比尺度转换", en: "Event or state scores require a published comparable-scale transform" },
  aggregation_native_scale_incompatible: { zh: "信号不是可直接等权的中心化排名尺度", en: "The signal is not on the comparable centered-rank scale" },
  aggregation_native_direction_incompatible: { zh: "信号方向尚未统一为数值越高越强", en: "The signal direction is not normalized to higher-is-better" },
};

function explainReason(reason: string, chinese: boolean): string {
  const copy = reasonCopy[reason];
  return copy ? copy[chinese ? "zh" : "en"] : researchLabel(reason, chinese ? "zh-CN" : "en");
}

function DefinitionValues({ values, empty }: { values: Record<string, unknown> | undefined; empty: string }) {
  const { i18n } = useTranslation();
  const entries = flattenDefinition(values ?? {});
  const localize = (value: string) => value
    .split(" · ")
    .map((part) => researchLabel(part, i18n.resolvedLanguage))
    .join(" · ");
  return <div>{entries.length
    ? entries.map(([key, value]) => <code key={key}>{key.split(".").map(localize).join(".")}={localize(value)}</code>)
    : <code>{empty}</code>}</div>;
}

function flattenDefinition(
  values: Record<string, unknown>,
  prefix = "",
): Array<[string, string]> {
  return Object.entries(values).flatMap(([key, value]) => {
    const path = prefix ? `${prefix}.${key}` : key;
    if (value && typeof value === "object" && !Array.isArray(value)) {
      return flattenDefinition(value as Record<string, unknown>, path);
    }
    const display = Array.isArray(value)
      ? value.map(String).join(" · ")
      : typeof value === "boolean"
        ? (value ? "yes" : "no")
        : String(value);
    return [[path, display]];
  });
}

function percentage(value: unknown): string {
  const numeric = Number(value);
  return Number.isFinite(numeric) ? `${(numeric * 100).toFixed(0)}%` : String(value);
}

interface BlockerExplanation {
  title: string;
  detail: string;
  impact: string;
  action: string;
  target: StageTab;
}

const blockerCopy: Record<string, { zh: [string, string, string]; en: [string, string, string] }> = {
  stage3_input_required: {
    zh: ["还没有最终信号", "请在加工层 3 至少主动选择一个可进入聚合器的最终信号。", "没有最终信号时，聚合器和策略无法产生资产排名。"],
    en: ["No final signal selected", "Select at least one aggregation-ready final signal in Processing 3.", "Without a final signal, aggregation and strategy cannot produce an asset ranking."],
  },
  aggregation_required: {
    zh: ["还没有选择聚合方式", "请选择如何把全部最终信号合成为一个排序分数。", "研究图缺少从信号到策略输入的必要计算步骤。"],
    en: ["No aggregation method selected", "Choose how all final signals become one ranking score.", "The graph is missing the required signal-to-strategy calculation."],
  },
  input_count_rejected: {
    zh: ["信号数量不符合聚合器要求", "当前聚合器接受的输入数量范围与已选最终信号不一致。", "继续编译会产生定义不完整或不可执行的聚合实例。"],
    en: ["Signal count is outside the aggregator range", "The selected final-signal count does not meet this aggregator's bounds.", "Compiling would create an incomplete or non-executable aggregation instance."],
  },
  deterministic_signal_view_required: {
    zh: ["还没有保存单信号输入视图", "系统已按当前唯一因子预填 CSRank 与“越高越强”；请检查方向并保存后再编译。", "确定性聚合必须冻结尺度和经济方向，不能直接猜测 Factor 的聚合语义。"],
    en: ["No deterministic input view saved", "The sole Factor is prefilled with CSRank and higher-is-stronger; review its direction and save the view.", "A deterministic aggregation must freeze scale and economic direction instead of inferring Factor semantics."],
  },
  payload_contract_incompatible: {
    zh: ["部分输入不是可聚合的最终信号", "受影响项目的输出契约与当前聚合器不一致，请更换最终信号或聚合器。", "不兼容的数据不能被静默转换，否则会改变研究含义。"],
    en: ["Some inputs are not aggregation-ready signals", "Affected outputs do not match this aggregator's input contract; change the signals or aggregator.", "Incompatible data cannot be silently converted without changing research meaning."],
  },
  aggregation_parameter_preset_required: {
    zh: ["还需选择聚合方案", "请为该聚合器明确选择至少一个可用于当前信号集合的已发布方案。", "系统不会猜测维度、权重或投票规则；方案必须在编译前明确冻结。"],
    en: ["Choose an aggregation recipe", "Select at least one published recipe compatible with the current signal set.", "The system will not infer dimensions, weights, or voting rules; the recipe must be frozen before compile."],
  },
  aggregation_recipe_unavailable: {
    zh: ["聚合方案不适用于当前信号", "旧版分层与方向方案只支持精确迁移并冻结的信号集合，请更换方案或调整加工层 3 输入。", "继续运行会在工作进程中找不到唯一 Recipe，因此系统在编译前阻断。"],
    en: ["Aggregation recipe is unavailable for these signals", "Legacy hierarchical and directional recipes only accept exact migrated signal sets; choose another recipe or change Stage 3 inputs.", "The worker could not resolve a unique recipe, so the configuration is blocked before compile."],
  },
  aggregation_recipe_ambiguous: {
    zh: ["聚合方案身份不唯一", "当前信号集合匹配到多个冻结 Recipe，需要先修复 Catalog 身份。", "不唯一的权重定义无法可靠回放。"],
    en: ["Aggregation recipe identity is ambiguous", "The current signal set matches multiple frozen recipes; repair the Catalog identity first.", "Ambiguous weights cannot be replayed reliably."],
  },
  aggregation_native_requires_multiple_inputs: {
    zh: ["原生分层等权至少需要两个信号", "请在加工层 3 选择至少两个可比的最终信号。", "单信号无需分层，使用单信号直通即可。"],
    en: ["Native hierarchy needs at least two signals", "Select at least two comparable Stage 3 signals.", "Use single-signal identity when only one signal is selected."],
  },
  aggregation_taxonomy_entry_missing: {
    zh: ["信号缺少研究维度分类", "该信号还没有发布可审计的研究维度，不能由运行时按名称猜测。", "请改选已有 taxonomy 的信号或先更新 Catalog。"],
    en: ["Signal taxonomy is missing", "This signal has no published research dimension and runtime inference is forbidden.", "Choose a classified signal or publish a new Catalog taxonomy."],
  },
  aggregation_native_calibration_required: {
    zh: ["信号尺度尚不可直接等权", "事件分数或状态分数必须先经过已发布的排名/校准变换。", "直接与中心化排名平均会改变金融含义。"],
    en: ["Signal scale needs calibration", "Event and state scores require a published ranking or calibration transform.", "A raw average with centered ranks would change the research meaning."],
  },
  aggregation_native_scale_incompatible: {
    zh: ["信号尺度不兼容", "原生分层等权首版仅接受 centered_rank 输出。", "系统不会静默标准化或转换。"],
    en: ["Signal scale is incompatible", "The first native hierarchical release accepts centered_rank outputs only.", "The system will not standardize or transform silently."],
  },
  aggregation_native_direction_incompatible: {
    zh: ["信号方向不兼容", "原生分层等权要求所有输入已统一为数值越高、信号越强。", "方向变换必须先作为 Feature Version 发布。"],
    en: ["Signal direction is incompatible", "Native hierarchical weighting requires every input to use higher-is-better semantics.", "Direction transforms must be published as Feature Versions first."],
  },
  strategy_required: {
    zh: ["还没有选择策略", "请选择一个把资产排序转换为持仓目标的横截面策略。", "缺少策略时，最终信号不能形成组合。"],
    en: ["No strategy selected", "Choose a cross-sectional strategy that converts ranks into portfolio targets.", "Without a strategy, final signals cannot form a portfolio."],
  },
  strategy_parameter_preset_required: {
    zh: ["策略缺少持仓参数方案", "请明确选择 Top-K 持仓数量等已发布策略参数。", "没有明确持仓规则时，实验分支身份不完整。"],
    en: ["Strategy preset required", "Select published strategy parameters such as the Top-K portfolio size.", "Without an exact holding rule, the experiment branch identity is incomplete."],
  },
  portfolio_defense_required: {
    zh: ["组合级防御尚未选择", "请选择“不启用组合防御”或一个明确的 P00 防御方案。", "组合风险预算必须明确冻结，Top-K 策略本身仍然存在。"],
    en: ["Portfolio defense is not selected", "Choose No portfolio defense or an explicit P00 package.", "Portfolio risk budget must be explicit; the selected Top-K strategy is still intact."],
  },
  position_defense_required: {
    zh: ["个股级防御尚未选择", "请选择 NONE 或一个止盈止损配置。", "个股退出规则是独立身份，不能依赖缺省值。"],
    en: ["Position defense is not selected", "Choose NONE or a take-profit/stop-loss configuration.", "Position exits are an independent identity and cannot rely on a default."],
  },
  position_exit_runtime_unavailable: {
    zh: ["止盈止损运行时尚未发布", "当前选择已保存并进入配置身份，但阶段 A 不允许编译或启动。", "这能避免系统把止盈止损静默当成 NONE 并生成错误结果。"],
    en: ["Position-defense runtime is not published", "The choice is saved in configuration identity, but Stage A blocks compile and launch.", "This prevents the system from silently running it as NONE and producing invalid results."],
  },
  frequency_unsupported: {
    zh: ["当前频率不受支持", "所选策略或防御方案不支持当前周频/月频设置。", "按不支持的频率运行会改变调仓与输入时间语义。"],
    en: ["Current frequency is unsupported", "The selected strategy or defense does not support the current weekly/monthly setting.", "Running at an unsupported frequency would change schedule and input-time semantics."],
  },
  asset_context_required: {
    zh: ["需要先冻结研究资产", "策略需要明确的资产成员、类型和数据覆盖范围。", "没有冻结资产范围就无法验证持仓数量和数据完整性。"],
    en: ["A frozen research universe is required", "The strategy needs exact members, instrument types and data coverage.", "Portfolio size and data completeness cannot be validated without a frozen universe."],
  },
  asset_context_instrument_type_unsupported: {
    zh: ["资产类型与策略不匹配", "当前资产范围包含该策略不接受的工具类型。", "继续运行可能产生没有定义的排名或持仓行为。"],
    en: ["Universe instruments do not match the strategy", "The current universe contains instrument types unsupported by this strategy.", "Continuing could create undefined ranking or holding behavior."],
  },
  insufficient_eligible_assets: {
    zh: ["可用资产数量不足", "当前可执行资产少于所选 Top-K 持仓数量，请缩小 K 或扩大资产范围。", "策略无法构建要求数量的合法持仓。"],
    en: ["Too few eligible assets", "There are fewer executable assets than the selected Top-K; reduce K or expand the universe.", "The strategy cannot construct the required number of valid positions."],
  },
  asset_context_unsupported: {
    zh: ["防御方案不支持当前资产范围", "请选择兼容的防御方案，或暂时使用“不启用防御”。", "防御篮子与风险资产上下文的兼容性尚未得到证明。"],
    en: ["Defense does not support this universe", "Choose a compatible defense or use No defense for now.", "Compatibility between the defensive basket and risk universe is not proven."],
  },
  asset_registry_version_mismatch: {
    zh: ["防御篮子与资产目录版本不一致", "请更新资产范围或选择匹配当前目录版本的防御方案。", "版本漂移会破坏防御资产身份与回放一致性。"],
    en: ["Defensive basket uses a different asset registry", "Update the universe or choose a defense pinned to the current registry.", "Registry drift would break defensive identity and replay consistency."],
  },
};

function blockerTarget(blocker: GraphBlocker): StageTab {
  if (blocker.reason_codes.some((reason) => reason.startsWith("asset_"))) return "context";
  if (blocker.layer === "stage3") return "factors";
  if (blocker.layer === "aggregation") return "aggregation";
  return "strategy";
}

function blockerAction(target: StageTab, chinese: boolean, v023: boolean): string {
  if (target === "context") return chinese ? "检查资产范围" : "Review universe";
  if (target === "factors") return v023
    ? (chinese ? "前往信号工作台" : "Go to Signal Workbench")
    : (chinese ? "前往加工层 3" : "Go to Processing 3");
  if (target === "aggregation") return chinese ? "调整聚合方式" : "Edit aggregation";
  return chinese ? "调整策略与防御" : "Edit strategy and defense";
}

function explainBlocker(blocker: GraphBlocker, chinese: boolean, v023 = false): BlockerExplanation {
  const target = blockerTarget(blocker);
  const reason = blocker.reason_codes[0] ?? "configuration_invalid";
  const copy = v023 && reason === "stage3_input_required"
    ? (chinese
      ? ["还没有确定性聚合视图", "请在聚合方式中为确定性分支至少配置一个 Rank/ZScore 视图。", "监督聚合可直接使用有序 Factor Schema，不受此项影响。"]
      : ["No signal view selected", "Save at least one aggregation-ready view in the Signal Workbench.", "Without a signal view, aggregation and strategy cannot produce an asset ranking."])
    : blockerCopy[reason]?.[chinese ? "zh" : "en"];
  return {
    title: copy?.[0] ?? (chinese ? "配置仍需调整" : "Configuration needs attention"),
    detail: copy?.[1] ?? blocker.reason_codes.map((item) => explainReason(item, chinese)).join(" · "),
    impact: copy?.[2] ?? (chinese ? "为保证研究身份可重放，系统不会猜测或自动修正该配置。" : "To preserve replayable research identity, the system will not guess or silently repair this configuration."),
    action: blockerAction(target, chinese, v023),
    target,
  };
}

function aggregationSummary(key: string, chinese: boolean): string {
  const summaries: Record<string, { zh: string; en: string }> = {
    single_signal_identity: { zh: "保留单个最终信号，不改变其数值或方向。", en: "Pass one final signal through without changing its value or direction." },
    flat_equal_weight_mean: { zh: "将全部显式信号按相同权重求平均，得到一个综合排序分数。", en: "Average every explicit signal with equal weight into one composite ranking score." },
    hierarchical_weighted_mean: { zh: "先在研究维度内聚合，再按已发布的维度权重合并，避免信号数量多的维度天然占优。", en: "Aggregate within research dimensions, then combine published dimension weights so large dimensions do not dominate." },
    directional_weighted_vote: { zh: "把信号转换为方向投票，再按已发布权重合并，强调方向一致性。", en: "Convert signals into directional votes and combine them with published weights." },
    ols_cross_sectional_regression: { zh: "用扩展窗口 OLS 学习全部已选信号与未来横截面排名的线性关系，并只发布严格样本外预测。", en: "Fit expanding-window OLS on every selected signal and publish strict out-of-sample cross-sectional predictions." },
    ridge_cross_sectional_regression: { zh: "用 L2 收缩稳定相关信号的线性系数，并只发布严格样本外预测。", en: "Use L2 shrinkage to stabilize correlated signal coefficients and publish strict out-of-sample predictions." },
    random_forest_cross_sectional_regression: { zh: "用多棵受控回归树学习非线性关系与信号交互，再平均严格样本外预测。", en: "Use bounded regression trees to learn nonlinearities and interactions, then average strict out-of-sample predictions." },
    lightgbm_cross_sectional_regression: { zh: "用受控的 LightGBM 提升树学习非线性横截面关系，训练与预测严格按时间走步。", en: "Learn nonlinear cross-sectional relationships with bounded LightGBM under strict walk-forward training." },
    xgboost_cross_sectional_regression: { zh: "用带正则化的 XGBoost 提升树学习非线性横截面关系，训练与预测严格按时间走步。", en: "Learn regularized nonlinear cross-sectional relationships with XGBoost under strict walk-forward training." },
  };
  const copy = summaries[key];
  return copy ? copy[chinese ? "zh" : "en"] : key;
}

function AggregationPanel({ data, selected, factorIds, signalIds, featureSelection, savedSignals, disabled, onChange, onPresetChange, onTargetChange, onTrainingChange, onSaveSignalViews, onClearSignalViews, chinese }: { data: GraphDerivedView; selected: string[]; factorIds: string[]; signalIds: string[]; featureSelection: SavedV023FeatureSelection | null; savedSignals: SavedV023SignalView[]; disabled: boolean; onChange: (next: string[]) => void; onPresetChange: (familyKey: string, presets: string[]) => void; onTargetChange: (familyKey: string, targets: string[]) => void; onTrainingChange: (familyKey: string, presets: string[]) => void; onSaveSignalViews: (items: Array<{ definitionId: string; transforms: Array<Record<string, unknown>> }>) => Promise<boolean>; onClearSignalViews: () => Promise<boolean>; chinese: boolean }) {
  const aggregations = data.aggregations as ExplainedAggregationOption[];
  const v023 = factorIds.length > 0;
  const selectedDeterministic = aggregations.some((item) => item.selected && item.execution_mode !== "supervised");
  const selectedSupervised = aggregations.some((item) => item.selected && item.execution_mode === "supervised");
  return <section className="graph-stage-panel">
    <header><div><p className="eyebrow">AGGREGATION / EXPLICIT CONSUMER CONTRACT</p><h2>{chinese ? "一个最终聚合层" : "One final aggregation layer"}</h2><p>{v023 ? (chinese ? "监督模型消费有序 Factor Schema；确定性聚合消费已保存的 Signal Views。两条输入轴不会互相冒充。" : "Supervised models consume the ordered Factor Schema; deterministic aggregators consume saved Signal Views.") : (chinese ? "每个聚合器消费全部显式信号，并生成最终排序分数。" : "Each aggregator consumes all explicit signals and produces the final ranking score.")}</p></div></header>
    {v023 ? <>
      <div className={`aggregation-input-bar${selectedSupervised ? " active" : ""}`}><span>{chinese ? "监督模型 · 有序 Factor Schema" : "Supervised · ordered Factor Schema"}</span><strong>{factorIds.length}</strong>{factorIds.map((key, index) => <code key={key}>{index + 1}. {key}</code>)}<em>{chinese ? "缺失处理和标准化只在训练折内执行" : "Missing-data handling and preprocessing stay inside training folds"}</em></div>
      <div className={`aggregation-input-bar${selectedDeterministic ? " active" : ""}`}><span>{chinese ? "确定性聚合 · 输入视图" : "Deterministic · input views"}</span><strong>{signalIds.length}</strong>{signalIds.length ? signalIds.map((key) => <code key={key}>{key}</code>) : <em>{chinese ? "选择确定性聚合器后在下方配置" : "Configure below after selecting a deterministic aggregator"}</em>}</div>
      {selectedDeterministic && featureSelection ? <V023SignalViewPanel
        key={`aggregation-views:${savedSignals.map((item) => item.signal_fingerprint).join(":") || "none"}`}
        selection={featureSelection}
        saved={savedSignals}
        disabled={disabled}
        chinese={chinese}
        onSave={onSaveSignalViews}
        onClear={onClearSignalViews}
      /> : null}
    </> : <div className="aggregation-input-bar"><span>{chinese ? "显式信号输入" : "Explicit signal inputs"}</span>{data.aggregation_inputs.length ? data.aggregation_inputs.map((key) => <code key={key}>{researchLabel(key, chinese ? "zh-CN" : "en")}</code>) : <strong>{chinese ? "尚未选择" : "None selected"}</strong>}</div>}
    <div className="graph-family-grid">{aggregations.map((item) => {
      const definitions = item.parameter_preset_definitions ?? item.parameter_presets.map((preset) => ({ preset_key: preset, name: researchLabel(preset, chinese ? "zh-CN" : "en"), description: "", version_number: 1, semantics: {}, selected: item.selected_parameter_presets.includes(preset), selectable: true, reason_codes: [] }));
      const consumerIds = v023
        ? item.execution_mode === "supervised" ? factorIds : signalIds
        : data.aggregation_inputs;
      return <article className={`aggregation-card research-rule-card${item.selected ? " selected" : ""}`} key={item.family_key}>
        <small>AGGREGATION FAMILY</small><h3>{researchLabel(item.family_key, chinese ? "zh-CN" : "en")}</h3>{item.name !== researchLabel(item.family_key, chinese ? "zh-CN" : "en") ? <span>{item.name}</span> : null}<code>{item.family_key}</code>
        <p>{aggregationSummary(item.family_key, chinese)}</p>
        <div className="research-definition-grid">
          <section className="research-formula"><span>{chinese ? "计算规则" : "Calculation"}</span>{item.algorithm_identity ? <FormulaDisplay factorKey={item.family_key} formula={item.algorithm_identity} /> : <code>{chinese ? "服务重启后显示精确定义" : "Exact definition available after service restart"}</code>}</section>
          <section><span>{chinese ? "输入约束" : "Input contract"}</span><div><code>{item.minimum_inputs}–{item.maximum_inputs}</code><code>{item.input_payload_contract_key ?? "final_signal_numeric"}</code></div><DefinitionValues values={item.input_policy} empty={chinese ? "消费全部显式输入" : "Consume all explicit inputs"} /></section>
          <section><span>{chinese ? "输出" : "Output"}</span><div><code>{item.output_payload_contract_key ?? "final_signal_numeric"}</code><code>{researchLabel(String(item.output_semantics?.direction ?? "higher_is_better"), chinese ? "zh-CN" : "en")}</code></div></section>
          <section><span>{chinese ? "缺失与并列" : "Missing values and ties"}</span><DefinitionValues values={{ ...(item.missing_policy ?? {}), ...(item.tie_policy ?? {}) }} empty={chinese ? "保留已发布数值" : "Preserve published values"} /></section>
        </div>
        <p>{consumerIds.length} {item.execution_mode === "supervised" ? (chinese ? "个 Factor 输入" : "Factor inputs") : (chinese ? "个 Signal View 输入" : "Signal View inputs")}；{chinese ? "具体数量约束由配置检查严格验证" : "exact count constraints are validated before compile"}</p>
        <button type="button" aria-pressed={item.selected} disabled={disabled} onClick={() => onChange(selected.includes(item.family_key) ? selected.filter((key) => key !== item.family_key) : [...selected, item.family_key])}>{item.selected ? (chinese ? "取消聚合器" : "Deselect") : (chinese ? "选择聚合器" : "Select")}</button>
        {item.selected && definitions.length ? <fieldset className="research-preset-fieldset"><legend>{chinese ? "选择聚合方案（必选）" : "Choose aggregation recipe (required)"}</legend>{definitions.map((preset) => {
          const selectedPreset = item.selected_parameter_presets.includes(preset.preset_key);
          const presetDisabled = disabled || (!preset.selectable && !selectedPreset);
          const reasonsId = `aggregation-${item.family_key}-${preset.preset_key}-reasons`;
          return <label className={`research-preset-option${presetDisabled ? " disabled" : ""}`} key={preset.preset_key}><input type="checkbox" aria-label={preset.preset_key} aria-describedby={preset.reason_codes.length ? reasonsId : undefined} checked={selectedPreset} disabled={presetDisabled} onChange={() => onPresetChange(item.family_key, selectedPreset ? item.selected_parameter_presets.filter((key) => key !== preset.preset_key) : [...item.selected_parameter_presets, preset.preset_key])} /><span><strong>{researchLabel(preset.preset_key, chinese ? "zh-CN" : "en")}</strong><code>{preset.preset_key}@v{preset.version_number}</code>{preset.description ? <small>{researchDescription(preset.preset_key, preset.description, chinese ? "zh-CN" : "en")}</small> : null}<DefinitionValues values={preset.semantics} empty={chinese ? "无额外参数" : "No extra parameters"} />{preset.reason_codes.length ? <small className="compatibility-note" id={reasonsId}>{preset.reason_codes.map((reason) => explainReason(reason, chinese)).join(" · ")}</small> : null}</span></label>;
        })}</fieldset> : <p>{chinese ? "该聚合器没有额外方案轴" : "This aggregator has no additional recipe axis"}</p>}
        {item.selected && item.execution_mode === "supervised" ? <>
          <fieldset className="research-preset-fieldset"><legend>{chinese ? "预测目标（可多选）" : "Prediction targets (multiple allowed)"}</legend>{(item.targets ?? []).map((target) => { const targetSelected = (item.selected_targets ?? []).includes(target.key); return <label className="research-preset-option" key={target.key}><input type="checkbox" aria-label={target.key} checked={targetSelected} disabled={disabled} onChange={() => onTargetChange(item.family_key, targetSelected ? (item.selected_targets ?? []).filter((key) => key !== target.key) : [...(item.selected_targets ?? []), target.key])} /><span><strong>{researchLabel(target.key, chinese ? "zh-CN" : "en")}</strong><code>{target.key}@v{target.version_number}</code><small>{researchDescription(target.key, target.description, chinese ? "zh-CN" : "en")}</small><DefinitionValues values={target.semantics} empty={chinese ? "固定目标定义" : "Frozen target definition"} /></span></label>; })}</fieldset>
          <fieldset className="research-preset-fieldset"><legend>{chinese ? "训练方案（可多选）" : "Training recipes (multiple allowed)"}</legend>{(item.training_presets ?? []).map((preset) => { const presetSelected = (item.selected_training_presets ?? []).includes(preset.key); return <label className="research-preset-option" key={preset.key}><input type="checkbox" aria-label={preset.key} checked={presetSelected} disabled={disabled} onChange={() => onTrainingChange(item.family_key, presetSelected ? (item.selected_training_presets ?? []).filter((key) => key !== preset.key) : [...(item.selected_training_presets ?? []), preset.key])} /><span><strong>{researchLabel(preset.key, chinese ? "zh-CN" : "en")}</strong><code>{preset.key}@v{preset.version_number}</code><small>{researchDescription(preset.key, preset.description, chinese ? "zh-CN" : "en")}</small><DefinitionValues values={preset.semantics} empty={chinese ? "固定训练定义" : "Frozen training definition"} /></span></label>; })}</fieldset>
          <p>{chinese ? `内部集成成员：${item.internal_member_count ?? 0}；同一目标内方案等权，不同目标组再次等权。` : `Internal ensemble members: ${item.internal_member_count ?? 0}; recipes are equal-weighted within each target, then target groups are equal-weighted.`}</p>
        </> : null}
      </article>;
    })}</div>
  </section>;
}

function normalizeStrategies(data: GraphDerivedView): StrategyOption[] {
  return (data.strategies as TransitionalStrategyOption[]).map((item) => ({
    ...item,
    parameter_presets: [...(item.parameter_presets ?? [])].sort((left, right) => (
      Number(right.selected) - Number(left.selected)
      || left.preset_key.localeCompare(right.preset_key)
    )),
  }));
}

function strategyFamilies(data: GraphDerivedView): StrategyFamily[] {
  const grouped = new Map<string, StrategyFamily>();
  for (const strategy of normalizeStrategies(data)) {
    const family = grouped.get(strategy.family_key) ?? {
      familyKey: strategy.family_key,
      name: strategy.name,
      selected: false,
      variants: [],
    };
    family.selected = family.selected
      || strategy.selected
      || strategy.parameter_presets.some((preset) => preset.selected);
    family.variants.push(strategy);
    grouped.set(strategy.family_key, family);
  }
  return [...grouped.values()]
    .map((family) => ({
      ...family,
      variants: family.variants.sort((left, right) => (
        Number(
          right.selected || right.parameter_presets.some((preset) => preset.selected),
        )
        - Number(
          left.selected || left.parameter_presets.some((preset) => preset.selected),
        )
        || left.variant_key.localeCompare(right.variant_key)
      )),
    }))
    .sort((left, right) => (
      Number(right.selected) - Number(left.selected)
      || left.familyKey.localeCompare(right.familyKey)
    ));
}

function StrategyDefensePanel({
  data,
  chinese,
  pendingLabels,
  disabled,
  onStrategyPresets,
  onSelectAllStrategies,
  onClearStrategies,
  onPortfolioDefense,
  onClearPortfolioDefense,
  positionDefenseKey,
  onPositionDefense,
}: {
  data: GraphDerivedView;
  chinese: boolean;
  pendingLabels: Set<string>;
  disabled: boolean;
  onStrategyPresets: (key: string, presetKeys: string[]) => void;
  onSelectAllStrategies: () => void;
  onClearStrategies: () => void;
  onPortfolioDefense: (key: string | null) => void;
  onClearPortfolioDefense: () => void;
  positionDefenseKey: PositionDefenseKey | null;
  onPositionDefense: (policy: PositionDefenseKey) => void;
}) {
  const families = strategyFamilies(data);
  return <section className="graph-stage-panel">
    <header>
      <div>
        <p className="eyebrow">STRATEGY / DEFENSE BRANCH AXES</p>
        <h2>{chinese ? "横截面策略与防御配置" : "Cross-sectional strategy and defense"}</h2>
      </div>
      <strong>{data.summary.strategy_branch_count} {chinese ? "个分支" : "branches"}</strong>
    </header>
    <div className="strategy-defense-grid">
      <div>
        <div className="graph-variant-actions">
          <h3>{chinese ? "策略" : "Strategy"}</h3>
          <button type="button" disabled={disabled} onClick={onSelectAllStrategies}>{chinese ? "全选合法策略" : "Select all compatible"}</button>
          <button type="button" disabled={disabled} onClick={onClearStrategies}>{chinese ? "清空策略" : "Clear strategies"}</button>
        </div>
        <div className="strategy-family-list">
          {families.map((family) => <article
            className={`strategy-family-card${family.selected ? " selected" : ""}`}
            key={family.familyKey}
          >
            <header>
              <small>STRATEGY FAMILY</small>
              <h4>{researchLabel(family.familyKey, chinese ? "zh-CN" : "en")}</h4>
              <code>{family.familyKey}</code>
            </header>
            <div className="strategy-variant-list">
              {family.variants.map((variant) => {
                const selectedPresetKeys = variant.parameter_presets
                  .filter((preset) => preset.selected)
                  .map((preset) => preset.preset_key);
                const pending = pendingLabels.has(`strategy:${variant.variant_key}`);
                return <fieldset
                  className={`strategy-variant-card${variant.selected ? " selected" : ""}`}
                  aria-busy={pending}
                  key={variant.variant_key}
                >
                  <legend>
                    <strong>{researchLabel(variant.variant_key, chinese ? "zh-CN" : "en")}</strong>
                    <code>{variant.variant_key}</code>
                  </legend>
                  {!chinese && variant.name !== researchLabel(variant.variant_key, "en") ? <span>{variant.name}</span> : null}
                  <p>{variant.research_hypothesis
                    ? researchRationale(variant.research_hypothesis, chinese ? "zh-CN" : "en")
                    : (chinese ? "按综合信号在资产之间进行横截面排名，并等权持有排名靠前的资产。" : "Rank assets cross-sectionally by the composite signal and equal-weight the leaders.")}</p>
                  <div className="research-definition-grid strategy-rule-grid">
                    <section><span>{chinese ? "选择规则" : "Selection rule"}</span><DefinitionValues values={variant.selection_semantics} empty={chinese ? "按最终分数降序排名" : "Rank by final score descending"} /></section>
                    <section><span>{chinese ? "策略参数" : "Strategy parameters"}</span><DefinitionValues values={variant.parameters} empty={chinese ? "无固定参数" : "No fixed parameters"} /></section>
                    <section><span>{chinese ? "调仓计划" : "Schedule"}</span><DefinitionValues values={variant.schedule_policy} empty={variant.supported_frequencies.map((value) => researchLabel(value, chinese ? "zh-CN" : "en")).join(" · ")} /></section>
                    <section><span>{chinese ? "执行约束" : "Execution"}</span><DefinitionValues values={variant.execution_policy} empty={chinese ? "多头等权" : "Long-only equal weight"} /></section>
                  </div>
                  {variant.reason_codes.map((reason) => <small className="research-reason" key={reason}>{explainReason(reason, chinese)}</small>)}
                  <div className="strategy-preset-list">
                    {variant.parameter_presets.map((preset) => {
                      const reasonsId = `strategy-${variant.variant_key}-${preset.preset_key}-reasons`;
                      const unavailable = !preset.selectable && !preset.selected;
                      const invalidSelected = preset.selected && !preset.selectable;
                      return <label
                        className={`strategy-preset-option${preset.selected ? " selected" : ""}${unavailable ? " unavailable" : ""}${invalidSelected ? " invalid-selected" : ""}`}
                        key={preset.preset_key}
                      >
                        <input
                          type="checkbox"
                          aria-label={`${variant.variant_key} / ${preset.name}`}
                          aria-describedby={preset.reason_codes.length ? reasonsId : undefined}
                          checked={preset.selected}
                          disabled={disabled || pending || unavailable}
                          onChange={() => onStrategyPresets(
                            variant.variant_key,
                            (preset.selected
                              ? selectedPresetKeys.filter((key) => key !== preset.preset_key)
                              : [...selectedPresetKeys, preset.preset_key]
                            ).sort(),
                          )}
                        />
                        <span className="strategy-preset-copy">
                          <strong>{researchLabel(preset.preset_key, chinese ? "zh-CN" : "en")}</strong>
                          <code>{preset.preset_key}@v{preset.version_number}</code>
                          {!chinese && preset.description ? <small>{preset.description}</small> : null}
                          <DefinitionValues values={preset.parameters} empty={chinese ? "无额外参数" : "No extra parameters"} />
                          {preset.reason_codes.length ? <small
                            className="strategy-preset-reasons"
                            id={reasonsId}
                          >{preset.reason_codes.map((reason) => explainReason(reason, chinese)).join(" · ")}</small> : null}
                        </span>
                      </label>;
                    })}
                  </div>
                </fieldset>;
              })}
            </div>
          </article>)}
        </div>
      </div>
      <div>
        <div className="graph-variant-actions">
          <h3>{chinese ? "防御配置" : "Defense configuration"}</h3>
          <button type="button" disabled={disabled} onClick={onClearPortfolioDefense}>{chinese ? "清除组合级防御" : "Clear portfolio defense"}</button>
        </div>
        <h4>{chinese ? "组合级防御" : "Portfolio defense"}</h4>
        <div className="defense-package-list">
          {(data.defenses as ExplainedDefenseOption[]).map((item) => {
            const reasons = item.reason_codes ?? [];
            const unavailable = !item.compatible && !item.selected;
            const invalidSelected = item.selected && !item.compatible;
            const pending = pendingLabels.has("defense-configuration");
            const reasonsId = `defense-${item.variant_key}-reasons`;
            return <article
              aria-busy={pending}
              className={`aggregation-card defense-package-card${item.selected ? " selected" : ""}${unavailable ? " unavailable" : ""}${invalidSelected ? " invalid-selected" : ""}`}
              key={item.variant_key}
            >
              <header>
                <small>{item.composed ? "DEFENSE PACKAGE" : "DEFENSE"} · {item.family_key}</small>
                <h3>{researchLabel(item.variant_key, chinese ? "zh-CN" : "en")}</h3>
                <code>{item.variant_key}{item.version_number ? `@v${item.version_number}` : ""}</code>
                {item.research_status
                  ? <span className="defense-status">{researchLabel(item.research_status, chinese ? "zh-CN" : "en")}</span>
                  : null}
              </header>
              <p>{item.research_hypothesis
                ? researchRationale(item.research_hypothesis, chinese ? "zh-CN" : "en")
                : (item.variant_key === "none"
                  ? (chinese ? "全部资金保持在风险资产组合中，不创建防御资产袖套。" : "Keep the full portfolio in the risk sleeve; no defensive sleeve is created.")
                  : researchLabel(item.variant_key, chinese ? "zh-CN" : "en"))}</p>
              <div className="research-definition-grid defense-rule-grid">
                <section><span>{chinese ? "风险预算" : "Risk budget"}</span><DefinitionValues values={item.allocation_semantics} empty={item.variant_key === "none" ? (chinese ? "风险 100% · 防御 0%" : "Risk 100% · defense 0%") : (chinese ? "由择时规则决定" : "Set by timing policy")} /></section>
                <section><span>{chinese ? "输入要求" : "Inputs"}</span><DefinitionValues values={item.input_policy} empty={item.variant_key === "none" ? (chinese ? "不需要防御输入" : "No defense inputs") : (chinese ? "使用冻结的防御数据" : "Frozen defense inputs")} /></section>
              </div>
              {item.timing_policy ? <section className="defense-policy-card">
                <small>{chinese ? "择时政策" : "Timing policy"}</small>
                <strong>{researchLabel(item.timing_policy.variant_key, chinese ? "zh-CN" : "en")}</strong>
                <code>{item.timing_policy.variant_key}@v{item.timing_policy.version_number}</code>
                {item.timing_policy.research_hypothesis ? <p>{researchRationale(item.timing_policy.research_hypothesis, chinese ? "zh-CN" : "en")}</p> : null}
                <span>{item.timing_policy.supported_frequencies.map((value) => researchLabel(value, chinese ? "zh-CN" : "en")).join(" · ")}</span>
                {item.timing_policy.formula_identity ? <FormulaDisplay factorKey={item.timing_policy.variant_key} formula={item.timing_policy.formula_identity} /> : null}
                <DefinitionValues values={item.timing_policy.rule} empty={chinese ? "固定预算" : "Fixed budget"} />
              </section> : null}
              {item.allocation_policy ? <section className="defense-policy-card">
                <small>{chinese ? "防守配置" : "Defensive allocation"}</small>
                <strong>{researchLabel(item.allocation_policy.variant_key, chinese ? "zh-CN" : "en")}</strong>
                <code>{item.allocation_policy.variant_key}@v{item.allocation_policy.version_number}</code>
                {item.allocation_policy.research_hypothesis ? <p>{researchRationale(item.allocation_policy.research_hypothesis, chinese ? "zh-CN" : "en")}</p> : null}
                {item.allocation_policy.formula_identity ? <FormulaDisplay factorKey={item.allocation_policy.variant_key} formula={item.allocation_policy.formula_identity} /> : null}
                <span>{item.allocation_policy.asset_set_key}</span>
                <span>{item.allocation_policy.formal_eligible
                  ? (chinese ? "可用于正式研究" : "Formal eligible")
                  : (chinese ? "仅探索 / 对齐研究" : "Exploratory / parity only")}</span>
                <div className="defense-member-list">
                  {item.allocation_policy.members.map((member) => <code key={member.ordinal}>
                    {researchLabel(member.asset_key, chinese ? "zh-CN" : "en")} · {percentage(member.sleeve_weight)}
                  </code>)}
                </div>
              </section> : null}
              {reasons.length ? <small className="defense-reasons" id={reasonsId}>
                {reasons.map((reason) => explainReason(reason, chinese)).join(" · ")}
              </small> : null}
              <button
                type="button"
                aria-describedby={reasons.length ? reasonsId : undefined}
                aria-pressed={item.selected}
                disabled={disabled || pending || unavailable}
                onClick={() => onPortfolioDefense(item.selected ? null : item.variant_key)}
              >{item.selected
                  ? (chinese ? "取消防御分支" : "Deselect defense")
                  : (chinese ? "加入防御分支" : "Select defense")}</button>
            </article>;
          })}
        </div>
        <div className="position-exit-policy-panel">
          <div className="graph-variant-actions">
            <h4>{chinese ? "个股级防御（止盈止损）" : "Position defense (take-profit / stop-loss)"}</h4>
          </div>
          <p>{chinese
            ? "默认关闭并独立于组合级 P00。收盘触发，下一实际开盘退出；退出资金进入 reserve，下一次基础调仓前不补位。特殊场景可以与 P00 同时启用。"
            : "Off by default and independent from portfolio-level P00. Trigger at close, exit at the next actual open, and move proceeds to reserve until the next base rebalance. Explicit combined use with P00 remains available."}</p>
          <label>
            <span>{chinese ? "止盈止损策略" : "Take-profit / stop-loss policy"}</span>
            <select
              aria-label={chinese ? "止盈止损策略" : "Position exit policy"}
              value={positionDefenseKey ?? ""}
              disabled={disabled || pendingLabels.has("defense-configuration")}
              onChange={(event) => onPositionDefense(event.target.value as PositionDefenseKey)}
            >
              <option value="" disabled>{chinese ? "请选择个股级防御" : "Select position defense"}</option>
              {data.position_defenses.map((option) => <option
                key={option.variant_key}
                value={option.variant_key}
              >{option.name}{option.runtime_status === "unavailable"
                  ? (chinese ? "（可保存，暂不可运行）" : " (saveable, runtime unavailable)")
                  : ""}</option>)}
            </select>
          </label>
          {positionDefenseKey && data.position_defenses.find(
            (option) => option.variant_key === positionDefenseKey,
          )?.runtime_status === "unavailable" ? <small className="defense-reasons">
            {chinese
              ? "该配置会被保存，但实验编译会明确阻断，直到阶段 B 发布统一的回测与 Product 执行引擎。"
              : "This selection is saved, but experiment compilation is blocked until the shared Suite/Product runtime ships in Stage B."}
          </small> : null}
          <small>{chinese
            ? "实验原始定义已冻结；严格边界。阶段 A 仅允许保存与预览非 NONE 配置，在统一回测与 Product 运行时发布前不能编译或启动。"
            : "The original experiment semantics and strict boundaries are frozen. In Stage A, non-NONE choices are saveable for preview only and cannot compile or launch until the shared backtest/Product runtime is published."}</small>
        </div>
      </div>
    </div>
  </section>;
}

function ReviewPanel({ data, chinese, onNavigate, onCompile, onProceed, disabled, compiledFingerprint, factorIds, signalIds, positionDefenseKey }: { data: GraphDerivedView; chinese: boolean; onNavigate: (tab: StageTab) => void; onCompile: () => void; onProceed: () => void; disabled: boolean; compiledFingerprint: string | null; factorIds: string[]; signalIds: string[]; positionDefenseKey: PositionDefenseKey | null }) {
  const selectedAggregations = data.aggregations.filter((item) => item.selected);
  const selectedStrategyPresets = normalizeStrategies(data).flatMap((strategy) => (
    strategy.parameter_presets
      .filter((preset) => preset.selected)
      .map((preset) => ({ strategy, preset }))
  ));
  return <section className="graph-stage-panel graph-review" id="configuration-review">
    <header>
      <div>
        <p className="eyebrow">CONFIGURATION REVIEW / EXACT DERIVED STATE</p>
        <h2>{chinese ? "配置检查与编译" : "Configuration review and compile"}</h2>
        <p>{chinese
          ? "这是策略工作流的提交前检查区，不是加工层；编译整个研究图，但尚不启动实验。"
          : "This is the pre-submit validation area in the strategy workflow, not a processing layer. It compiles the whole research graph but does not start an experiment."}</p>
      </div>
      <code>{data.derived_state_fingerprint.slice(0, 16)}</code>
    </header>
    <div className="review-grid">
      {factorIds.length ? <>
        <article>
          <span>{chinese ? "监督模型 · Factor Schema" : "Supervised · Factor Schema"}</span>
          <strong>{factorIds.length}</strong>
          {factorIds.map((key) => <code key={key}>{key}</code>)}
          <button type="button" disabled={disabled} onClick={() => onNavigate("factors")}>{chinese ? "调整因子" : "Edit Factors"}</button>
        </article>
        <article>
          <span>{chinese ? "确定性聚合视图" : "Deterministic aggregation views"}</span>
          <strong>{signalIds.length}</strong>
          {signalIds.map((key) => <code key={key}>{key}</code>)}
          <button type="button" disabled={disabled} onClick={() => onNavigate("aggregation")}>{chinese ? "调整聚合输入" : "Edit aggregation inputs"}</button>
        </article>
      </> : <article>
        <span>{chinese ? "最终信号" : "Final signals"}</span>
        <strong>{data.aggregation_inputs.length}</strong>
        {data.aggregation_inputs.map((key) => <code key={key}>{researchLabel(key, chinese ? "zh-CN" : "en")}</code>)}
        <button type="button" disabled={disabled} onClick={() => onNavigate("aggregation")}>{chinese ? "返回信号配置" : "Back to signals"}</button>
      </article>}
      <article>
        <span>{chinese ? "聚合器 / Preset" : "Aggregators / presets"}</span>
        <strong>{selectedAggregations.length}</strong>
        {selectedAggregations.map((item) => <code key={item.family_key}>{researchLabel(item.family_key, chinese ? "zh-CN" : "en")}: {item.selected_parameter_presets.map((key) => researchLabel(key, chinese ? "zh-CN" : "en")).join(", ") || (chinese ? "无参数轴" : "no parameter axis")}</code>)}
        <button type="button" disabled={disabled} onClick={() => onNavigate("aggregation")}>{chinese ? "调整聚合层" : "Edit aggregation"}</button>
      </article>
      <article>
        <span>Strategy / Defense</span>
        <strong>{selectedStrategyPresets.length}</strong>
        {selectedStrategyPresets.map(({ strategy, preset }) => <div className="review-definition" key={`${strategy.variant_key}/${preset.preset_key}`}>
          <strong>{researchLabel(strategy.variant_key, chinese ? "zh-CN" : "en")} · {researchLabel(preset.preset_key, chinese ? "zh-CN" : "en")}</strong>
          <code
          key={`${strategy.variant_key}/${preset.preset_key}`}
        >
          {strategy.variant_key} · {preset.preset_key}@v{preset.version_number}
        </code><DefinitionValues values={preset.parameters} empty={chinese ? "无额外参数" : "No extra parameters"} /></div>)}
        {data.defenses.filter((item) => item.selected).map((item) => <div className="review-definition" key={item.variant_key}>
          <strong>{researchLabel(item.variant_key, chinese ? "zh-CN" : "en")}</strong>
          <code>{item.composed && item.timing_policy && item.allocation_policy
            ? `${item.variant_key}@v${item.version_number} · ${item.timing_policy.variant_key}@v${item.timing_policy.version_number} · ${item.allocation_policy.variant_key}@v${item.allocation_policy.version_number}`
            : item.variant_key}</code>
        </div>)}
        <div className="review-definition"><strong>{chinese ? "个股级防御" : "Position defense"}</strong><code>{positionDefenseKey ?? (chinese ? "未选择" : "Not selected")}</code></div>
      </article>
      <article>
        <span>{chinese ? "预计实验分支 / Cell" : "Expected branches / cells"}</span>
        <strong>{data.summary.strategy_branch_count} / {data.summary.backtest_cell_count}</strong>
        <small>{data.frequency} · {data.catalog_release.catalog_version}</small>
      </article>
      <article>
        <span>{chinese ? "资源准入" : "Resource admission"}</span>
        <strong>{data.resources.state}</strong>
        <small>{data.resources.policy_id}</small>
        <code>{data.resources.estimates.feature_occurrences} occurrences · {data.resources.estimates.graph_edges} edges · {data.resources.estimates.work_items} work items</code>
      </article>
    </div>
    {data.blockers.length ? <div className="graph-blockers">
      <header><div><strong>{chinese ? "还有配置问题需要处理" : "Configuration issues still need attention"}</strong><p>{chinese ? `解决以下 ${data.blockers.length} 项后即可编译；系统不会静默猜测缺失配置。` : `Resolve these ${data.blockers.length} issues before compiling; missing configuration is never guessed silently.`}</p></div><span>{data.blockers.length}</span></header>
      <div className="review-issue-list">{data.blockers.map((item) => {
        const explanation = explainBlocker(item, chinese, factorIds.length > 0);
        return <article className="review-issue-card" key={`${item.layer}-${item.object_key}-${item.reason_codes.join("-")}`}>
          <div className="review-issue-heading"><span>{researchLabel(item.layer, chinese ? "zh-CN" : "en")}</span><code>{item.object_key}</code></div>
          <h3>{explanation.title}</h3>
          <p>{explanation.detail}</p>
          <small><strong>{chinese ? "影响" : "Impact"}</strong><span>{explanation.impact}</span></small>
          {item.feature_keys?.length ? <div className="review-issue-features">{item.feature_keys.map((key) => <code key={key}>{researchLabel(key, chinese ? "zh-CN" : "en")}</code>)}</div> : null}
          <div className="review-issue-reasons">{item.reason_codes.map((reason) => <code key={reason}>{reason}</code>)}</div>
          <button type="button" onClick={() => onNavigate(explanation.target)}>{explanation.action}</button>
        </article>;
      })}</div>
      <button type="button" disabled>{chinese ? "编译整个研究图" : "Compile the whole research graph"}</button>
    </div> : <div className="graph-ready">
      <strong>{chinese ? "派生状态与资源准入合法" : "Derived state and resource admission are valid"}</strong>
      <button type="button" disabled={disabled} onClick={onCompile}>{chinese ? "编译整个研究图" : "Compile the whole research graph"}</button>
      {compiledFingerprint ? <code>{compiledFingerprint}</code> : null}
      {compiledFingerprint ? <button type="button" disabled={disabled} onClick={onProceed}>
        {chinese ? "前往实验确认" : "Review and start experiment"}
      </button> : null}
    </div>}
  </section>;
}

function ExperimentLaunchPanel({ data, chinese, compiledFingerprint, busy, runtimeReadiness, runtimeReadinessLoading, runtimeReadinessError, onBack, onStart, factorIds, signalIds, positionDefenseKey }: { data: GraphDerivedView; chinese: boolean; compiledFingerprint: string | null; busy: boolean; runtimeReadiness: GraphSuiteRuntimeReadinessResponse | null; runtimeReadinessLoading: boolean; runtimeReadinessError: string | null; onBack: () => void; onStart: (frequencies: Array<"weekly" | "monthly">) => void; factorIds: string[]; signalIds: string[]; positionDefenseKey: PositionDefenseKey | null }) {
  const selectedAggregations = data.aggregations.filter((item) => item.selected);
  const selectedDefenses = data.defenses.filter((item) => item.selected);
  const [frequencies, setFrequencies] = useState<Array<"weekly" | "monthly">>([
    "weekly",
    "monthly",
  ]);
  const toggleFrequency = (frequency: "weekly" | "monthly") => {
    setFrequencies((current) => current.includes(frequency)
      ? current.filter((item) => item !== frequency)
      : [...current, frequency]);
  };
  return <section className="graph-stage-panel experiment-launch-panel">
    <header><div>
      <p className="eyebrow">COMPILED GRAPH / EXPERIMENT CONFIRMATION</p>
      <h2>{chinese ? "确认实验配置并启动" : "Confirm configuration and start"}</h2>
      <p>{chinese
        ? "编译已经把当前修订冻结为不可变研究图。启动后，上游配置保持只读；如需更改，请先重置当前研究。"
        : "Compilation froze the current revision as an immutable graph. Upstream configuration remains read-only after start; reset the research to change it."}</p>
    </div>{compiledFingerprint ? <code>{compiledFingerprint}</code> : null}</header>
    {!compiledFingerprint ? <div className="graph-message error"><strong>{chinese ? "当前修订尚未编译" : "Current revision is not compiled"}</strong><button type="button" onClick={onBack}>{chinese ? "返回策略页检查并编译" : "Return to review and compile"}</button></div> : <>
      <div className="review-grid">
        {factorIds.length ? <>
          <article><span>Factor Schema</span><strong>{factorIds.length}</strong>{factorIds.map((key) => <code key={key}>{key}</code>)}</article>
          <article><span>Signal Views</span><strong>{signalIds.length}</strong>{signalIds.map((key) => <code key={key}>{key}</code>)}</article>
        </> : <article><span>{chinese ? "最终信号" : "Final signals"}</span><strong>{data.aggregation_inputs.length}</strong>{data.aggregation_inputs.map((key) => <code key={key}>{researchLabel(key, chinese ? "zh-CN" : "en")}</code>)}</article>}
        <article><span>{chinese ? "聚合方式" : "Aggregation"}</span><strong>{selectedAggregations.length}</strong>{selectedAggregations.map((item) => <code key={item.family_key}>{researchLabel(item.family_key, chinese ? "zh-CN" : "en")}</code>)}</article>
        <article><span>{chinese ? "策略分支 / 结果单元" : "Branches / cells"}</span><strong>{data.summary.strategy_branch_count} / {data.summary.backtest_cell_count}</strong><small>{data.frequency}</small></article>
        <article><span>{chinese ? "防御方案" : "Defense"}</span><strong>{selectedDefenses.length}</strong>{selectedDefenses.map((item) => <code key={item.variant_key}>{researchLabel(item.variant_key, chinese ? "zh-CN" : "en")}</code>)}<code>{chinese ? "个股级防御" : "Position defense"}: {positionDefenseKey ?? (chinese ? "未选择" : "Not selected")}</code></article>
      </div>
      <fieldset className="experiment-frequency-choice">
        <legend>{chinese ? "实验频率" : "Experiment frequencies"}</legend>
        <p>{chinese
          ? "默认同时创建周频和月频两个独立实验；二者使用相同研究配置，但分别冻结、运行和排行。"
          : "By default, launch separate weekly and monthly experiments from the same research configuration. They remain independently frozen, executed, and ranked."}</p>
        {(["weekly", "monthly"] as const).map((frequency) => <label key={frequency}>
          <input
            type="checkbox"
            checked={frequencies.includes(frequency)}
            onChange={() => toggleFrequency(frequency)}
          />
          <span>{frequency === "weekly"
            ? (chinese ? "周频" : "Weekly")
            : (chinese ? "月频" : "Monthly")}</span>
        </label>)}
      </fieldset>
      {runtimeReadiness?.ready ? <div className="graph-message success">
        <strong>{chinese ? "回测运行服务已就绪" : "Backtest runtime is ready"}</strong>
        <span>{chinese ? "启动后，实验会进入持久队列并由本地运行服务继续处理。" : "After submission, the durable local runtime will continue processing the experiment."}</span>
      </div> : <div className="graph-message error">
        <strong>{chinese ? "回测运行服务尚未就绪" : "Backtest runtime is not ready"}</strong>
        <span>{runtimeReadinessLoading
          ? (chinese ? "正在检查本地运行服务……" : "Checking the local runtime…")
          : runtimeReadinessError
          ? runtimeReadinessError
          : `${chinese ? "当前状态" : "Current state"}: ${runtimeReadiness?.state ?? "unavailable"}`}</span>
      </div>}
      <div className="graph-ready experiment-launch-actions"><button type="button" onClick={onBack}>{chinese ? "返回修改" : "Back"}</button><button type="button" disabled={busy || !runtimeReadiness?.ready || frequencies.length === 0} onClick={() => onStart(frequencies)}>{busy ? (chinese ? "正在启动…" : "Starting…") : (chinese ? `启动 ${frequencies.length} 个频率实验` : `Start ${frequencies.length} frequency experiment${frequencies.length === 1 ? "" : "s"}`)}</button></div>
    </>}
  </section>;
}

function CatalogRebaseDialog({ preview, busy, onCancel, onConfirm }: { preview: GraphChangePreviewResponse; busy: boolean; onCancel: () => void; onConfirm: () => void }) {
  const dialogRef = useDialogFocus(() => { if (!busy) onCancel(); });
  const removed = preview.impact.removed_explicit_occurrences as string[] | undefined;
  return <div className="graph-drawer-backdrop"><aside ref={dialogRef} className="graph-lineage-drawer" role="dialog" aria-modal="true" aria-label="Confirm Catalog rebase"><header><div><p className="eyebrow">CATALOG REBASE PREVIEW</p><h2>Catalog rebase preview</h2></div></header><p><code>{String(preview.impact.from_catalog_release_id)}</code> → <code>{String(preview.impact.to_catalog_release_id)}</code></p>{removed?.map((item) => <code key={item}>{item}</code>)}<div className="graph-variant-actions"><button type="button" disabled={busy} onClick={onCancel}>Keep current Catalog</button><button type="button" disabled={busy} onClick={onConfirm}>Confirm rebase</button></div></aside></div>;
}

function ResetResearchDialog({ chinese, busy, error, onCancel, onConfirm }: { chinese: boolean; busy: boolean; error: string | null; onCancel: () => void; onConfirm: () => void }) {
  const dialogRef = useDialogFocus(() => { if (!busy) onCancel(); });
  return <div className="graph-drawer-backdrop"><aside ref={dialogRef} className="graph-lineage-drawer" role="dialog" aria-modal="true" aria-label={chinese ? "确认重置当前研究" : "Confirm research reset"}>
    <header><div><p className="eyebrow">CURRENT RESEARCH RESET</p><h2>{chinese ? "确认清空这一轮研究？" : "Reset this research round?"}</h2></div></header>
    <p>{chinese
      ? "确认后将终止尚未完成的实验，立即从当前实验页隐藏未晋升的普通结果，并由后台安全清理其独占产物。新一轮只保留默认周频，资产、因子、模型、策略和防御均为空。已发布 Product、其冻结回测 Evidence 与完整血缘永久保留。"
      : "This stops unfinished experiments, immediately hides ordinary unpromoted results, and schedules their exclusively owned artifacts for safe background cleanup. The new round keeps only weekly as the UI default; assets, factors, models, strategy, and defense are empty. Published Products, their frozen backtest Evidence, and complete lineage are permanently retained."}</p>
    {error ? <div className="graph-message error" role="alert"><strong>{chinese ? "重置失败" : "Reset failed"}</strong><span>{error}</span></div> : null}
    <div className="graph-variant-actions"><button type="button" disabled={busy} onClick={onCancel}>{chinese ? "保留当前研究" : "Keep current research"}</button><button type="button" className="danger" disabled={busy} onClick={onConfirm}>{chinese ? "确认重置" : "Confirm reset"}</button></div>
  </aside></div>;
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
