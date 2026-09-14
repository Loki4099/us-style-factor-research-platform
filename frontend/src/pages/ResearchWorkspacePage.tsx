import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { NavLink, useLocation, useNavigate } from "react-router-dom";

import {
  api,
  type CurrentAssetInformation,
  type CurrentAssetPoolCatalog,
  type CurrentAssetPoolSelectableCatalog,
  type CurrentExperimentDraft,
  type FactorDefinitionSummary,
  type ResearchMethods,
} from "../api/client";
import { ErrorState, LoadingState } from "../components/QueryState";
import {
  buildCurrentExperimentDraft,
  type ExperimentFactorChoice,
} from "../experiment/draft";
import {
  currentExperimentSubmissionKey,
  readCurrentExperimentDraft,
  storeCurrentExperimentDraft,
  storeCurrentExperimentTask,
} from "../experiment/session";
import { useResearchWorkspace } from "../research/ResearchWorkspaceContext";
import { FactorCatalog } from "../research/FactorCatalog";
import {
  RESEARCH_WORKSPACE_ROUTES,
  type ResearchWorkspaceView,
} from "../research/routes";
import {
  assetTypeFromInstrumentFamilies,
  validateResearchWorkspace,
  type ResearchWorkspaceBlocker,
  type ResearchWorkspaceCatalog,
  type ResearchWorkspaceChange,
} from "../research/workspaceState";

export function ResearchWorkspacePage({ view }: { view: ResearchWorkspaceView }) {
  const { i18n } = useTranslation();
  const chinese = i18n.resolvedLanguage === "zh-CN";
  const navigate = useNavigate();
  const location = useLocation();
  const workspace = useResearchWorkspace();
  const reconcileWorkspace = workspace.reconcile;
  const needsCatalog = view !== "context" || workspace.pendingReconciliation;
  const pools = useQuery({
    queryKey: ["current", "asset-pools", "research_backtest"],
    queryFn: () => api.assetPools("research_backtest"),
    retry: false,
  });
  const selectedPool = pools.data?.items.find(
    (item) => item.activation_channel === workspace.state.activationChannel,
  );
  const assetType = selectedPool
    ? assetTypeFromInstrumentFamilies(selectedPool.instrument_families)
    : null;
  const selectableAssets = useQuery({
    queryKey: [
      "current",
      "asset-pool-assets",
      workspace.state.activationChannel,
      "research_backtest",
    ],
    queryFn: () => api.assetPoolAssets(
      workspace.state.activationChannel,
      "research_backtest",
    ),
    enabled: workspace.state.activationChannel.length > 0,
    retry: false,
  });
  const methods = useQuery({
    queryKey: ["current", "research-methods", workspace.state.activationChannel],
    queryFn: () => api.researchMethods(workspace.state.activationChannel),
    enabled: needsCatalog && workspace.state.activationChannel.length > 0,
    retry: false,
  });
  const selectedFactorResolution = useQuery({
    queryKey: [
      "current",
      "factor-selections",
      assetType,
      workspace.state.selectedFactorIds,
    ],
    queryFn: () => {
      if (!assetType) throw new Error("asset_pool_runtime_identity_is_unavailable");
      return api.resolveFactorSelection(
        assetType,
        workspace.state.selectedFactorIds,
      );
    },
    enabled: needsCatalog && assetType !== null && workspace.state.selectedFactorIds.length > 0,
    placeholderData: (previous) => previous,
    retry: false,
  });
  const selectedFactors: FactorDefinitionSummary[] =
    selectedFactorResolution.data?.items ?? [];
  const catalog = useMemo<ResearchWorkspaceCatalog | null>(() => {
    const selectionReady = !workspace.state.selectedFactorIds.length || (
      selectedFactorResolution.data
      && !(workspace.pendingReconciliation && selectedFactorResolution.isPlaceholderData)
    );
    if (
      !needsCatalog
      || !pools.data
      || !selectableAssets.data
      || !methods.data
      || !selectedPool
      || !assetType
      || methods.data.scope.activation_channel !== workspace.state.activationChannel
      || methods.data.scope.asset_pool_revision_id !== selectedPool.asset_pool_revision_id
      || methods.data.scope.instrument_family !== assetType
      || !selectionReady
    ) return null;
    const resolvedIds = selectedFactorResolution.data?.items.map(
      (item) => item.definition_id,
    ) ?? [];
    const availableFactorIds = selectedFactorResolution.isPlaceholderData
      ? [...new Set([...resolvedIds, ...workspace.state.selectedFactorIds])]
      : resolvedIds;
    return {
      methods: methods.data.methods,
      activationChannels: pools.data.items.flatMap((item) => {
        const itemAssetType = assetTypeFromInstrumentFamilies(item.instrument_families);
        return itemAssetType === null ? [] : [{
          activationChannel: item.activation_channel,
          assetType: itemAssetType,
        }];
      }),
      availableFactorIds,
      availableSecuritySids: selectableAssets.data.items.map((item) => item.security_sid),
    };
  }, [
    methods.data,
    needsCatalog,
    pools.data,
    selectedFactorResolution.data,
    selectedFactorResolution.isPlaceholderData,
    selectableAssets.data,
    selectedPool,
    assetType,
    workspace.pendingReconciliation,
    workspace.state.activationChannel,
    workspace.state.selectedFactorIds,
  ]);
  useEffect(() => {
    if (catalog) reconcileWorkspace(catalog);
  }, [catalog, reconcileWorkspace]);

  const loading = pools.isLoading || selectableAssets.isLoading || (needsCatalog && (
    methods.isLoading
    || (workspace.state.selectedFactorIds.length > 0 && selectedFactorResolution.isLoading)
    || (workspace.pendingReconciliation && selectedFactorResolution.isPlaceholderData)
  ));
  const loadError = pools.error ?? selectableAssets.error ?? (needsCatalog
    ? methods.error ?? selectedFactorResolution.error
    : null);
  const titles: Record<ResearchWorkspaceView, [string, string]> = {
    context: ["资产池", "Asset Pool"],
    factors: ["因子与信号", "Factors and signals"],
    model: ["模型", "Model"],
    strategy: ["策略与调仓", "Strategy and schedules"],
    launch: ["实验确认", "Experiment review"],
  };

  return <div className="page graph-workspace-page">
    <header className="page-heading"><div>
      <p className="eyebrow">MIGRATORYBIRD / SESSION RESEARCH</p>
      <h1>{titles[view][chinese ? 0 : 1]}</h1>
      <p>{chinese
        ? "每次上游变更都会重新校验下游选择；只有完整合法的会话状态才能进入实验编译。"
        : "Every upstream change revalidates downstream choices. Only a complete legal session state can reach experiment compilation."}</p>
    </div><button type="button" className="secondary-button" onClick={workspace.reset}>
      {chinese ? "重置会话配置" : "Reset session draft"}
    </button></header>

    <nav className="graph-stage-tabs" aria-label={chinese ? "研究配置步骤" : "Research steps"}>
      {RESEARCH_WORKSPACE_ROUTES.map((route) => <NavLink
        className={({ isActive }) => isActive ? "active" : ""}
        key={route.path}
        to={{ pathname: route.path, search: location.search }}
      >{route.label}</NavLink>)}
    </nav>

    <WorkspaceNotices
      chinese={chinese}
      notices={workspace.notices}
      pending={workspace.pendingReconciliation}
      dismiss={workspace.dismissNotices}
    />
    {loading ? <LoadingState /> : null}
    {loadError ? <ErrorState error={loadError} /> : null}
    {view === "context" && pools.data ? <AssetPoolStep
      chinese={chinese}
      pools={pools.data}
      assets={selectableAssets.data ?? null}
    /> : null}
    {catalog && methods.data ? <>
      {view === "factors" ? <FactorCatalog
        chinese={chinese}
        catalog={catalog}
        selectedFactors={selectedFactors}
      /> : null}
      {view === "model" ? <ModelStep chinese={chinese} methods={methods.data.methods} catalog={catalog} /> : null}
      {view === "strategy" ? <StrategyStep chinese={chinese} methods={methods.data.methods} catalog={catalog} /> : null}
      {view === "launch" ? <LaunchStep
        chinese={chinese}
        methods={methods.data.methods}
        factors={selectedFactors}
        catalog={catalog}
        onSubmitted={(taskId) => navigate({
          pathname: "/experiments",
          search: `?${new URLSearchParams({
            ...Object.fromEntries(new URLSearchParams(location.search)),
            experiment_task: taskId,
          })}`,
        })}
      /> : null}
    </> : null}
  </div>;
}

function WorkspaceNotices({
  chinese,
  notices,
  pending,
  dismiss,
}: {
  chinese: boolean;
  notices: ResearchWorkspaceChange[];
  pending: boolean;
  dismiss: () => void;
}) {
  if (!pending && !notices.length) return null;
  return <section className="workspace-reconciliation" role="status">
    <div><strong>{chinese ? "已重新校验下游选择" : "Downstream selections revalidated"}</strong>
      {pending ? <p>{chinese ? "正在读取新资产池的合法因子与策略范围…" : "Loading the new Asset Pool's legal factor and Strategy scope…"}</p> : null}
      {notices.filter((item) => item.code !== "catalog_revalidation_pending").map((item) =>
        <p key={`${item.code}:${item.field}`}>{workspaceChangeLabel(item, chinese)}</p>)}
    </div>{notices.length ? <button type="button" className="secondary-button" onClick={dismiss}>
      {chinese ? "知道了" : "Dismiss"}
    </button> : null}
  </section>;
}

function AssetPoolStep({
  chinese,
  pools,
  assets,
}: {
  chinese: boolean;
  pools: CurrentAssetPoolCatalog;
  assets: CurrentAssetPoolSelectableCatalog | null;
}) {
  const workspace = useResearchWorkspace();
  const [search, setSearch] = useState("");
  const [informationSecuritySid, setInformationSecuritySid] = useState<string | null>(null);
  const filteredAssets = useMemo(() => {
    const needle = search.trim().toLocaleLowerCase();
    if (!assets) return [];
    return assets.items.filter((item) => !needle || (
      item.symbol.toLocaleLowerCase().includes(needle)
      || item.name.toLocaleLowerCase().includes(needle)
      || item.venue_mic.toLocaleLowerCase().includes(needle)
    ));
  }, [assets, search]);
  const visibleAssets = filteredAssets.slice(0, 120);
  const requestedInformationSecuritySid = assets?.items.some(
    (item) => item.security_sid === informationSecuritySid,
  ) ? informationSecuritySid : null;
  const information = useQuery({
    queryKey: [
      "current",
      "asset-information",
      assets?.activation_channel,
      requestedInformationSecuritySid,
    ],
    queryFn: () => api.assetInformation(
      assets!.activation_channel,
      requestedInformationSecuritySid!,
      "research_backtest",
    ),
    enabled: assets !== null && requestedInformationSecuritySid !== null,
    retry: false,
  });
  return <section className="catalog-section">
    <div className="section-heading"><div>
      <h2>{chinese ? "通过质量门的研究资产池" : "Quality-passed research Asset Pools"}</h2>
      <p>{chinese ? "切换资产类型后，旧因子和策略会按新目录重新校验。" : "Changing asset type revalidates Factors and Strategies against the new catalog."}</p>
    </div></div>
    <div className="review-grid">
      {pools.items.map((pool) => <label className="aggregation-card" key={pool.activation_channel}>
        <input
          type="radio"
          name="asset-pool"
          checked={workspace.state.activationChannel === pool.activation_channel}
          onChange={() => workspace.transition({
            type: "select_asset_pool",
            activationChannel: pool.activation_channel,
          })}
        />
        <strong>{pool.display_name ?? pool.universe_key}</strong>
        <code>{pool.activation_channel}</code>
        <span>{pool.coverage_start} → {pool.coverage_end}</span>
        <small>{pool.available_security_count} {chinese ? "个可用资产身份" : "available Security identities"}</small>
      </label>)}
    </div>
    <div className="asset-selection-panel">
      <div className="section-heading"><div>
        <h3>{chinese ? "实验资产组合" : "Experiment asset composition"}</h3>
        <p>{chinese
          ? "全池模式按历史时点动态进入和退出；自选模式使用固定白名单，并要求全部入选资产连同暖机数据共同就绪后才允许开始。"
          : "All-pool mode follows time-local entry and exit. Subset mode uses a fixed whitelist and starts only after every selected asset, including warmup, is ready."}</p>
      </div></div>
      <div className="asset-selection-modes">
        <label><input type="radio" name="asset-selection-mode"
          checked={workspace.state.assetSelectionMode === "all_pool"}
          onChange={() => workspace.transition({ type: "select_asset_selection_mode", mode: "all_pool" })} />
        {chinese ? "动态整池（按历史时点解析）" : "Dynamic pool (time-local)"}</label>
        <label><input type="radio" name="asset-selection-mode"
          checked={workspace.state.assetSelectionMode === "subset"}
          onChange={() => workspace.transition({ type: "select_asset_selection_mode", mode: "subset" })} />
        {chinese ? "严格人工子集（固定白名单）" : "Strict manual subset (fixed whitelist)"}</label>
      </div>
      <div className="asset-selection-toolbar">
        <label>{chinese ? "搜索代码、名称或市场" : "Search symbol, name, or venue"}
          <input value={search} onChange={(event) => setSearch(event.target.value)} />
        </label>
        {workspace.state.assetSelectionMode === "subset" ? <>
          <span>{workspace.state.selectedSecuritySids.length} {chinese ? "个已选" : "selected"}</span>
          <button type="button" className="secondary-button" disabled={!filteredAssets.length}
            onClick={() => workspace.transition({
              type: "select_assets",
              securitySids: [
                ...workspace.state.selectedSecuritySids,
                ...filteredAssets.map((item) => item.security_sid),
              ],
            })}>{chinese ? "全部加入固定子集" : "Add all matches to fixed subset"}</button>
          <button type="button" className="secondary-button"
            onClick={() => workspace.transition({ type: "clear_selected_assets" })}>
            {chinese ? "清空" : "Clear"}</button>
        </> : <span>{assets?.items.length ?? 0} {chinese ? "个资产资料" : "Asset profiles"}</span>}
      </div>
      {workspace.state.assetSelectionMode === "subset" ? <p className="scope-note">{chinese
          ? "这里的“全部加入”会把当前搜索结果固定为实验白名单，不等于动态整池；动态整池会在每个历史时点解析当时的合法成员。"
          : "Adding all matches freezes those identities as the experiment whitelist. It is not the dynamic pool, which resolves eligible members at each historical point."}</p>
        : <p className="scope-note">{chinese
          ? "动态整池仍按历史时点决定实验成员；下方目录仅用于查看资产资料，不会把当前名单固定进实验。"
          : "Dynamic-pool membership remains time-local. The directory below is informational and does not freeze today's list into an Experiment."}</p>}
      <div className="asset-checklist">
        {visibleAssets.map((item) => <article key={item.security_sid}>
          {workspace.state.assetSelectionMode === "subset" ? <label>
            <input type="checkbox"
              checked={workspace.state.selectedSecuritySids.includes(item.security_sid)}
              onChange={() => workspace.transition({ type: "toggle_asset", securitySid: item.security_sid })} />
            <strong>{item.symbol}</strong><span>{item.name}</span>
          </label> : <div className="asset-directory-identity">
            <strong>{item.symbol}</strong><span>{item.name}</span>
          </div>}
          <small>{item.venue_mic} · {item.available_from ?? "—"} → {item.available_to ?? "current"}</small>
          <button type="button" className="asset-information-button"
            aria-label={chinese ? `查看 ${item.symbol} 资料` : `View ${item.symbol} information`}
            onClick={() => setInformationSecuritySid(item.security_sid)}>
            {chinese ? "查看资料" : "View profile"}
          </button>
        </article>)}
      </div>
      {filteredAssets.length > visibleAssets.length ? <p className="scope-note">
        {chinese
          ? `当前显示前 ${visibleAssets.length} 项；搜索可定位其他资产${workspace.state.assetSelectionMode === "subset" ? `，“全部加入固定子集”会加入全部 ${filteredAssets.length} 项` : ""}。`
          : `Showing the first ${visibleAssets.length}; search locates other Assets${workspace.state.assetSelectionMode === "subset" ? `, while “Add all matches” adds all ${filteredAssets.length}` : ""}.`}
      </p> : null}
      {requestedInformationSecuritySid ? <AssetInformationPanel
        chinese={chinese}
        information={information.data ?? null}
        loading={information.isLoading}
        error={information.error}
        close={() => setInformationSecuritySid(null)}
        retry={() => void information.refetch()}
      /> : null}
    </div>
  </section>;
}

function AssetInformationPanel({
  chinese,
  information,
  loading,
  error,
  close,
  retry,
}: {
  chinese: boolean;
  information: CurrentAssetInformation | null;
  loading: boolean;
  error: Error | null;
  close: () => void;
  retry: () => void;
}) {
  return <section className="asset-information-panel" aria-live="polite">
    <header><div>
      <p className="eyebrow">ASSET RESEARCH INFORMATION</p>
      <h3>{information
        ? `${information.symbol} · ${information.name}`
        : chinese ? "资产资料" : "Asset information"}</h3>
    </div><button type="button" className="secondary-button" onClick={close}>
      {chinese ? "关闭" : "Close"}
    </button></header>
    {loading ? <LoadingState /> : null}
    {error ? <ErrorState error={error} retry={retry} /> : null}
    {information ? <>
      <div className="asset-information-status">
        <strong>{information.information_quality === "curated"
          ? chinese ? "已整理说明" : "Curated profile"
          : chinese ? "身份级说明" : "Identity-only profile"}</strong>
        <code>{String(information.classification.classification_key ?? "identity_only")}</code>
        <span>{chinese ? "仅供研究理解，不参与实验准入" : "For research understanding; never an Experiment gate"}</span>
      </div>
      <p className="asset-information-summary">{chinese
        ? information.summary_zh
        : information.summary_en}</p>
      <p>{chinese ? information.research_notes_zh : information.research_notes_en}</p>
      <dl className="asset-information-coordinates">
        <div><dt>{chinese ? "市场 / 类型" : "Market / family"}</dt><dd>{information.market_key} / {information.instrument_family}</dd></div>
        <div><dt>{chinese ? "市场场所 / 币种" : "Venue / currency"}</dt><dd>{information.venue_mic} / {information.currency}</dd></div>
        <div><dt>{chinese ? "交易日历" : "Calendar"}</dt><dd>{information.calendar_key}</dd></div>
        <div><dt>{chinese ? "数据可用区间" : "Available data"}</dt><dd>{information.available_from ?? "—"} → {information.available_to ?? (chinese ? "当前" : "current")}</dd></div>
      </dl>
      {Object.entries(information.classification).some(
        ([key, value]) => !["classification_key", "classification_role"].includes(key) && value !== null,
      ) ? <dl className="asset-information-classification">
        {Object.entries(information.classification).flatMap(([key, value]) => (
          ["classification_key", "classification_role"].includes(key) || value === null
            ? []
            : [<div key={key}><dt>{assetInformationFieldLabel(key, chinese)}</dt><dd>{String(value)}</dd></div>]
        ))}
      </dl> : null}
      <div className="asset-information-sources">
        <strong>{chinese ? "资料来源" : "Sources"}</strong>
        {information.sources.length ? <ul>{information.sources.map((source, index) => <li key={`${source.label}-${index}`}>
          {source.uri?.startsWith("http")
            ? <a href={source.uri} target="_blank" rel="noreferrer">{source.label}</a>
            : <span>{source.label}</span>}
          {source.as_of ? <small>{source.as_of}</small> : null}
        </li>)}</ul> : <p>{chinese ? "当前仅有资产身份证据。" : "Only identity evidence is currently available."}</p>}
      </div>
    </> : null}
  </section>;
}

function assetInformationFieldLabel(key: string, chinese: boolean): string {
  const labels: Record<string, [string, string]> = {
    gics_sector: ["GICS 行业", "GICS sector"],
    gics_sub_industry: ["GICS 子行业", "GICS sub-industry"],
    headquarters: ["总部", "Headquarters"],
    date_added_reference: ["参考名单加入日", "Reference index-add date"],
    cik: ["SEC CIK", "SEC CIK"],
    founded: ["成立时间", "Founded"],
    reference_as_of: ["资料截止日", "Reference as of"],
  };
  return labels[key]?.[chinese ? 0 : 1] ?? key;
}

function ModelStep({
  chinese,
  methods,
  catalog,
}: {
  chinese: boolean;
  methods: ResearchMethods;
  catalog: ResearchWorkspaceCatalog;
}) {
  const workspace = useResearchWorkspace();
  const selected = methods.models.find((item) => item.family_key === workspace.state.modelFamilyKey);
  return <section className="catalog-section">
    <div className="section-heading"><div><h2>{chinese ? "模型运行方法" : "Model runtime"}</h2>
      <p>{chinese ? "更换模型时只保留新模型明确支持的 target 和 training preset。" : "Changing Model preserves only target and training presets explicitly supported by the new Model."}</p></div></div>
    <div className="review-grid">{methods.models.map((model) => <label className="aggregation-card" key={model.family_key}>
      <input type="radio" name="model" checked={selected?.family_key === model.family_key}
        onChange={() => workspace.transition({ type: "select_model", familyKey: model.family_key }, catalog)} />
      <strong>{model.name}</strong><code>{model.family_key}</code>
      <small>{model.execution_mode} · {model.minimum_inputs}–{model.maximum_inputs} inputs</small>
    </label>)}</div>
    {selected?.execution_mode === "supervised" ? <div className="research-definition-grid">
      <label>{chinese ? "预测目标" : "Target"}<select value={workspace.state.targetKey ?? ""}
        onChange={(event) => workspace.transition({ type: "select_target", targetKey: event.target.value || null }, catalog)}>
        <option value="">{chinese ? "请选择合法目标" : "Select a legal target"}</option>
        {selected.target_keys.map((key) => <option key={key} value={key}>{key}</option>)}
      </select></label>
      <label>{chinese ? "训练预设" : "Training preset"}<select value={workspace.state.trainingPresetKey ?? ""}
        onChange={(event) => workspace.transition({ type: "select_training_preset", trainingPresetKey: event.target.value || null }, catalog)}>
        <option value="">{chinese ? "请选择合法训练预设" : "Select a legal training preset"}</option>
        {selected.training_preset_keys.map((key) => <option key={key} value={key}>{key}</option>)}
      </select></label>
    </div> : null}
  </section>;
}

function StrategyStep({
  chinese,
  methods,
  catalog,
}: {
  chinese: boolean;
  methods: ResearchMethods;
  catalog: ResearchWorkspaceCatalog;
}) {
  const workspace = useResearchWorkspace();
  const strategies = methods.strategies;
  const selected = strategies.find((item) => item.variant_key === workspace.state.strategyVariantKey);
  const presets = methods.strategy_presets.filter(
    (item) => item.strategy_variant_key === workspace.state.strategyVariantKey,
  );
  return <section className="catalog-section">
    <div className="section-heading"><div><h2>{chinese ? "策略、频率与防御" : "Strategy, schedules and defense"}</h2>
      <p>{chinese ? "只显示后端为当前资产池身份解析出的合法策略与防御方法；变体变更后必须重新确认预设。" : "Only Strategies and defenses resolved by the backend for the exact Asset Pool identity are shown. A new variant requires an explicit preset."}</p>
    </div></div>
    <div className="review-grid">{strategies.map((strategy) => <label className="aggregation-card" key={strategy.variant_key}>
      <input type="radio" name="strategy" checked={selected?.variant_key === strategy.variant_key}
        onChange={() => workspace.transition({ type: "select_strategy", variantKey: strategy.variant_key }, catalog)} />
      <strong>{strategy.name}</strong><code>{strategy.variant_key}</code>
    </label>)}</div>
    <div className="research-definition-grid">
      <label>{chinese ? "参数预设" : "Strategy preset"}<select value={workspace.state.strategyPresetKey}
        disabled={!selected}
        onChange={(event) => workspace.transition({ type: "select_strategy_preset", presetKey: event.target.value }, catalog)}>
        <option value="">{chinese ? "请选择合法预设" : "Select a legal preset"}</option>
        {presets.map((item) => <option key={item.preset_key} value={item.preset_key}>{item.name}</option>)}
      </select></label>
      <fieldset><legend>{chinese ? "调仓频率" : "Decision schedules"}</legend>
        {(["weekly", "monthly"] as const).map((key) => <label key={key}><input type="checkbox"
          disabled={!selected || !selected.decision_schedule_keys.includes(key)}
          checked={workspace.state.schedules.includes(key)}
          onChange={() => workspace.transition({ type: "toggle_schedule", scheduleKey: key }, catalog)} />{key}</label>)}
      </fieldset>
      <label>{chinese ? "市场择时结构" : "Market timing overlay"}<select value={workspace.state.timing?.method_key ?? ""}
        onChange={(event) => workspace.transition({ type: "select_timing", timing: event.target.value ? {
          method_key: event.target.value, factor_definition_id: workspace.state.timing?.factor_definition_id ?? "core.normalized_atr.w20",
          anchor_activation_channel: workspace.state.timing?.anchor_activation_channel ?? workspace.state.activationChannel,
          anchor_security: workspace.state.timing?.anchor_security ?? "",
        } : null }, catalog)}>
        <option value="">{chinese ? "不使用择时" : "No timing"}</option>
        {(methods.timing_methods ?? []).map((item) => <option key={item.method_key} value={item.method_key}>{item.name}</option>)}
      </select></label>
      {workspace.state.timing && <>
        <p>{chinese ? "每日计算择时，下一交易日生效；缩放最近一次父策略目标，自融资执行。锚资产仅指定输入，因子公式适用于各资产自身数据。" : "Daily timing takes effect next session and scales the latest parent target with self-financing execution."}</p>
        <label>{chinese ? "择时因子 ID" : "Timing factor ID"}<input value={workspace.state.timing.factor_definition_id}
          onChange={(event) => workspace.transition({ type: "select_timing", timing: { ...workspace.state.timing!, factor_definition_id: event.target.value } }, catalog)} /></label>
        <label>{chinese ? "锚资产数据池" : "Anchor asset pool"}<input value={workspace.state.timing.anchor_activation_channel}
          onChange={(event) => workspace.transition({ type: "select_timing", timing: { ...workspace.state.timing!, anchor_activation_channel: event.target.value } }, catalog)} /></label>
        <label>{chinese ? "锚资产标识" : "Anchor security key"}<input value={workspace.state.timing.anchor_security} placeholder="cn:xshg:510300"
          onChange={(event) => workspace.transition({ type: "select_timing", timing: { ...workspace.state.timing!, anchor_security: event.target.value } }, catalog)} /></label>
      </>}
      <label>{chinese ? "组合防御" : "Portfolio defense"}<select value={workspace.state.defenseVariantKey}
        onChange={(event) => workspace.transition({
          type: "select_defense",
          variantKey: event.target.value as typeof workspace.state.defenseVariantKey,
        }, catalog)}>
        <option value="none">none</option>
        {methods.defenses.map((item) => <option key={item.variant_key} value={item.variant_key}>{item.name} ({item.research_status})</option>)}
      </select></label>
    </div>
  </section>;
}

function LaunchStep({
  chinese,
  methods,
  factors,
  catalog,
  onSubmitted,
}: {
  chinese: boolean;
  methods: ResearchMethods;
  factors: ExperimentFactorChoice[];
  catalog: ResearchWorkspaceCatalog;
  onSubmitted: (taskId: string) => void;
}) {
  const workspace = useResearchWorkspace();
  const [busy, setBusy] = useState(false);
  const [launchError, setLaunchError] = useState<string | null>(null);
  const blockers = useMemo(
    () => validateResearchWorkspace(workspace.state, catalog),
    [catalog, workspace.state],
  );
  const draft = useMemo<CurrentExperimentDraft | null>(() => {
    if (blockers.length) return null;
    try {
      const resolvedAssetType = catalog.activationChannels.find(
        (item) => item.activationChannel === workspace.state.activationChannel,
      )?.assetType;
      if (!resolvedAssetType) return null;
      return buildCurrentExperimentDraft(
        workspace.state,
        methods,
        factors,
        resolvedAssetType,
      );
    } catch {
      return null;
    }
  }, [blockers.length, catalog.activationChannels, factors, methods, workspace.state]);
  const draftIdentity = draft ? JSON.stringify(draft) : "blocked";
  const [windowSelection, setWindowSelection] = useState(() => {
    const stored = readCurrentExperimentDraft();
    return {
      draftIdentity: stored ? JSON.stringify(stored.draft) : "",
      choiceId: stored?.windowChoiceId ?? null,
    };
  });
  const choices = useQuery({
    queryKey: ["current", "experiment-window-choices", draft],
    queryFn: () => api.experimentWindowChoices(draft!),
    enabled: draft !== null,
    retry: false,
    staleTime: 0,
  });
  const selectedWindowChoiceId = choices.data
    && windowSelection.draftIdentity === draftIdentity
    && choices.data.choices.some((item) => item.choice_id === windowSelection.choiceId)
    ? windowSelection.choiceId
    : null;
  const selectedWindowChoice = choices.data?.choices.find(
    (item) => item.choice_id === selectedWindowChoiceId,
  ) ?? null;
  useEffect(() => {
    if (!draft) return;
    const stored = readCurrentExperimentDraft();
    if (!stored || JSON.stringify(stored.draft) !== draftIdentity) {
      storeCurrentExperimentDraft(draft);
    }
  }, [draft, draftIdentity]);
  useEffect(() => {
    if (
      draft
      && choices.data
      && windowSelection.draftIdentity === draftIdentity
      && windowSelection.choiceId
      && !choices.data.choices.some((item) => item.choice_id === windowSelection.choiceId)
    ) {
      storeCurrentExperimentDraft(draft);
    }
  }, [choices.data, draft, draftIdentity, windowSelection]);

  const selectWindow = (choiceId: string) => {
    if (!draft) return;
    setWindowSelection({ draftIdentity, choiceId });
    storeCurrentExperimentDraft(draft, { windowChoiceId: choiceId });
  };
  const launch = async () => {
    const selectedChoice = choices.data?.choices.find(
      (item) => item.choice_id === selectedWindowChoiceId,
    );
    if (!draft || !selectedChoice) {
      setLaunchError("experiment_window_choice_must_be_explicitly_selected");
      return;
    }
    setBusy(true);
    setLaunchError(null);
    try {
      const compiled = await api.compileExperiment(draft, selectedChoice.choice_id);
      storeCurrentExperimentDraft(draft, {
        windowChoiceId: selectedChoice.choice_id,
        compiledExperimentId: compiled.compiled_experiment_id,
      });
      const task = await api.submitExperimentTask(
        compiled.compiled_experiment_id,
        currentExperimentSubmissionKey(compiled.compiled_experiment_id),
      );
      storeCurrentExperimentTask(task.task_id, {
        compiledExperimentId: compiled.compiled_experiment_id,
        status: task.status,
        revision: task.revision,
        submittedAt: task.submitted_at,
      });
      onSubmitted(task.task_id);
    } catch (caught) {
      setLaunchError(caught instanceof Error ? `${caught.message}${"code" in caught ? ` (${caught.code})` : ""}` : String(caught));
    } finally {
      setBusy(false);
    }
  };

  return <section className="catalog-section">
    <div className="section-heading"><div><h2>{chinese ? "确认配置与合法窗口" : "Confirm configuration and legal window"}</h2>
      <p>{chinese ? "后端只提供通过数据就绪检查的窗口；即使只有一个选项，也必须由研究者明确确认。" : "The backend returns only data-ready windows. Even a single option must be explicitly confirmed by the researcher."}</p></div></div>
    <div className="research-definition-grid">
      <section><span>Asset Pool</span><strong>{workspace.state.activationChannel || "—"}</strong></section>
      <section><span>Asset selection</span><strong>{workspace.state.assetSelectionMode === "all_pool"
        ? (chinese ? "动态全池" : "Dynamic full pool")
        : `${workspace.state.selectedSecuritySids.length} ${chinese ? "个自选资产" : "selected assets"}`}</strong></section>
      <section><span>Factors</span><strong>{workspace.state.selectedFactorIds.length}</strong></section>
      <section><span>Model</span><strong>{workspace.state.modelFamilyKey || "—"}</strong></section>
      <section><span>Strategy</span><strong>{workspace.state.strategyVariantKey || "—"} / {workspace.state.strategyPresetKey || "—"}</strong></section>
      <section><span>Schedules</span><strong>{workspace.state.schedules.join(" + ") || "—"}</strong></section>
      <section><span>Costs</span><strong>10 bps + 20 bps / side</strong></section>
    </div>
    {blockers.length ? <div className="graph-message error" role="alert">
      <strong>{chinese ? "配置尚不可运行" : "Configuration is not runnable"}</strong>
      {blockers.map((item) => <span key={`${item.code}:${item.field}`}>{workspaceBlockerLabel(item, chinese)}</span>)}
    </div> : null}
    {!blockers.length ? <section className="experiment-window-choices">
      <h3>{chinese ? "选择回测窗口" : "Select a backtest window"}</h3>
      {choices.isLoading ? <LoadingState /> : null}
      {choices.error ? <ErrorState error={choices.error} retry={() => void choices.refetch()} /> : null}
      {choices.data ? <label className="experiment-window-selector">
        <span>{chinese ? "回测评价起点（仅列出合法日期）" : "Evaluation start (legal dates only)"}</span>
        <select value={selectedWindowChoiceId ?? ""}
          aria-label={chinese ? "回测评价起点" : "Backtest evaluation start"}
          onChange={(event) => selectWindow(event.target.value)}>
          <option value="" disabled>{chinese ? "请选择合法起点" : "Select a legal start"}</option>
          {choices.data.choices.map((choice) => <option key={choice.choice_id} value={choice.choice_id}>
            {choice.window.requested_start} · {choice.policy_choice_key === "earliest_complete"
              ? (chinese ? "最早完整窗口" : "earliest complete")
              : (chinese ? `${choice.window.requested_start.slice(0, 4)} 年度起点` : `${choice.window.requested_start.slice(0, 4)} annual start`)}
          </option>)}
        </select>
      </label> : null}
      {selectedWindowChoice ? <article className="experiment-window-detail">
        <header><strong>{selectedWindowChoice.label}</strong>
          {selectedWindowChoice.is_default ? <em>{chinese ? "最早完整" : "Earliest complete"}</em> : null}</header>
        <span><small>{selectedWindowChoice.window.requested_start} → {selectedWindowChoice.window.requested_end}
            {` · ${selectedWindowChoice.window.first_execution_session} execution start`}</small>
          <small>{chinese
            ? `${selectedWindowChoice.eligibility_algorithm_key === "dynamic_time_local_pool_v1" ? "逐日动态成员" : "严格固定白名单"} · ${selectedWindowChoice.selected_security_count} 个资产身份 · 因子暖机 ${selectedWindowChoice.required_factor_history_sessions} 日 · 模型就绪 ${selectedWindowChoice.required_model_readiness_sessions} 日 · 策略最小横截面 ${selectedWindowChoice.minimum_strategy_population} · 起点质量横截面 ${selectedWindowChoice.required_start_population} · 因子覆盖率 ≥ ${(selectedWindowChoice.minimum_factor_coverage_ratio * 100).toFixed(0)}%${selectedWindowChoice.eligibility_algorithm_key === "dynamic_time_local_pool_v1" ? ` · 历史成员覆盖率 ≥ ${(selectedWindowChoice.minimum_member_coverage_ratio * 100).toFixed(0)}%` : ""}`
            : `${selectedWindowChoice.eligibility_algorithm_key === "dynamic_time_local_pool_v1" ? "time-local dynamic membership" : "strict fixed whitelist"} · ${selectedWindowChoice.selected_security_count} Security identities · ${selectedWindowChoice.required_factor_history_sessions} factor-warmup sessions · ${selectedWindowChoice.required_model_readiness_sessions} model-readiness sessions · strategy minimum ${selectedWindowChoice.minimum_strategy_population} · start-quality population ${selectedWindowChoice.required_start_population} · factor coverage ≥ ${(selectedWindowChoice.minimum_factor_coverage_ratio * 100).toFixed(0)}%${selectedWindowChoice.eligibility_algorithm_key === "dynamic_time_local_pool_v1" ? ` · member coverage ≥ ${(selectedWindowChoice.minimum_member_coverage_ratio * 100).toFixed(0)}%` : ""}`}</small>
          <small>{chinese
            ? `起点诊断：${selectedWindowChoice.factor_ready_start_population}/${selectedWindowChoice.active_start_population} 个时点成员因子就绪${selectedWindowChoice.expected_member_start_population === null ? "（固定白名单）" : `；历史证据期望成员 ${selectedWindowChoice.expected_member_start_population} 个`}`
            : `Start diagnostic: ${selectedWindowChoice.factor_ready_start_population}/${selectedWindowChoice.active_start_population} time-local members are factor-ready${selectedWindowChoice.expected_member_start_population === null ? " (fixed whitelist)" : `; ${selectedWindowChoice.expected_member_start_population} historical members expected`}`}</small>
          <small>{chinese
            ? `配置数据：暖机依赖从 ${selectedWindowChoice.history_coverage_start} 可用（${selectedWindowChoice.history_dataset_roles.join("、")}）；评价依赖从 ${selectedWindowChoice.result_coverage_start} 可用，公共结束 ${selectedWindowChoice.configuration_coverage_end}。${selectedWindowChoice.window.requested_start} 以现金净值、策略净值及 市场基准均为 1 开始比较。`
            : `Configuration data: warm-up inputs are available from ${selectedWindowChoice.history_coverage_start} (${selectedWindowChoice.history_dataset_roles.join(", ")}); evaluation inputs are available from ${selectedWindowChoice.result_coverage_start}, with a common end of ${selectedWindowChoice.configuration_coverage_end}. Cash, strategy NAV, and market benchmark all start at 1 on ${selectedWindowChoice.window.requested_start}.`}</small></span>
      </article> : null}
      {choices.data && selectedWindowChoiceId === null ? <p className="scope-note">
        {chinese ? "尚未选择窗口；系统不会自动编译或提交。" : "No window selected. The system will not compile or submit automatically."}
      </p> : null}
    </section> : null}
    {launchError ? <div className="graph-message error" role="alert"><strong>{chinese ? "无法启动实验" : "Experiment launch failed"}</strong><span>{launchError}</span></div> : null}
    <button type="button" disabled={busy || !draft || !selectedWindowChoiceId}
      onClick={() => void launch()}>{busy
        ? (chinese ? "正在编译并提交…" : "Compiling and submitting…")
        : (chinese ? "确认窗口并启动实验" : "Confirm window and launch")}</button>
  </section>;
}

function workspaceChangeLabel(change: ResearchWorkspaceChange, chinese: boolean): string {
  const labels: Record<ResearchWorkspaceChange["code"], [string, string]> = {
    catalog_revalidation_pending: ["正在重新校验。", "Revalidation is pending."],
    assets_removed_for_asset_pool: [`已移除 ${change.count ?? 0} 个不属于当前资产池的自选资产。`, `${change.count ?? 0} selected assets outside the current Asset Pool were removed.`],
    factors_removed_for_asset_pool: [`已移除 ${change.count ?? 0} 个不适用于新资产池的因子。`, `${change.count ?? 0} Factors unavailable in the new Asset Pool were removed.`],
    model_cleared: ["旧模型不在当前方法目录中，已清除。", "The old Model is absent from the current catalog and was cleared."],
    target_cleared: ["预测目标与新模型不兼容，请重新选择。", "The target is incompatible with the new Model; select it again."],
    training_preset_cleared: ["训练预设与新模型不兼容，请重新选择。", "The training preset is incompatible with the new Model; select it again."],
    strategy_cleared_for_asset_pool: ["旧策略与当前资产类型不兼容，已清除。", "The old Strategy is incompatible with the current asset type and was cleared."],
    strategy_preset_cleared: ["策略预设已清除，请为当前变体重新选择。", "The Strategy preset was cleared; select one for the current variant."],
    schedules_cleared: ["策略频率已清除，请在选定策略后重新确认。", "Schedules were cleared; confirm them after selecting a Strategy."],
    schedules_removed: [`已移除 ${change.count ?? 0} 个不受新策略支持的频率。`, `${change.count ?? 0} unsupported schedules were removed.`],
    defense_cleared: ["防御方法与新配置不兼容，已恢复为 none。", "The defense is incompatible with the new configuration and was reset to none."],
  };
  return labels[change.code][chinese ? 0 : 1];
}

function workspaceBlockerLabel(blocker: ResearchWorkspaceBlocker, chinese: boolean): string {
  const labels: Record<ResearchWorkspaceBlocker["code"], [string, string]> = {
    asset_pool_is_unknown: ["必须选择当前发布的资产池。", "Select a currently published Asset Pool."],
    asset_subset_is_required: ["自定义资产子集至少需要选择一个资产。", "Select at least one asset for a custom subset."],
    asset_is_not_available: ["自选资产中仍有不属于当前资产池的身份。", "A selected asset is unavailable in the current Asset Pool."],
    asset_subset_is_smaller_than_strategy: ["自选资产数量小于当前 Top-K 策略要求。", "The selected asset subset is smaller than the current Top-K Strategy."],
    factor_selection_is_required: ["至少选择一个合法因子。", "Select at least one legal Factor."],
    factor_is_not_available: ["因子选择中仍有不属于当前资产池的项。", "A selected Factor is unavailable for the current Asset Pool."],
    model_is_unknown: ["必须选择当前方法目录中的模型。", "Select a Model from the current method catalog."],
    model_input_count_is_outside_contract: ["当前因子数量超出所选模型的输入范围。", "The selected Factor count is outside the Model input contract."],
    model_target_is_required: ["必须重新选择模型支持的预测目标。", "Select a target supported by the Model."],
    model_training_preset_is_required: ["必须重新选择模型支持的训练预设。", "Select a training preset supported by the Model."],
    strategy_is_unknown_or_incompatible: ["必须选择与当前资产类型兼容的策略。", "Select a Strategy compatible with the current asset type."],
    strategy_preset_is_required: ["必须为当前策略选择合法预设。", "Select a legal preset for the current Strategy."],
    strategy_schedule_is_required_or_incompatible: ["至少选择一个当前策略支持的调仓频率。", "Select at least one schedule supported by the Strategy."],
    defense_is_unknown: ["所选防御方法不在当前目录中。", "The selected defense is absent from the current catalog."],
  };
  return labels[blocker.code][chinese ? 0 : 1];
}
