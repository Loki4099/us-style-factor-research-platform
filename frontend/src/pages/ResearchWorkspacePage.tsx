import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { NavLink, useLocation, useNavigate } from "react-router-dom";

import {
  api,
  type CurrentAssetPoolCatalog,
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
  selectedAssetType,
  strategyAssetType,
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
  const assetType = selectedAssetType(workspace.state.activationChannel);
  const needsCatalog = view !== "context" || workspace.pendingReconciliation;
  const pools = useQuery({
    queryKey: ["current", "asset-pools", "research_backtest"],
    queryFn: () => api.assetPools("research_backtest"),
    retry: false,
  });
  const methods = useQuery({
    queryKey: ["current", "research-methods"],
    queryFn: api.researchMethods,
    enabled: needsCatalog,
    retry: false,
  });
  const selectedFactorResolution = useQuery({
    queryKey: [
      "current",
      "factor-selections",
      assetType,
      workspace.state.selectedFactorIds,
    ],
    queryFn: () => api.resolveFactorSelection(
      assetType,
      workspace.state.selectedFactorIds,
    ),
    enabled: needsCatalog && workspace.state.selectedFactorIds.length > 0,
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
    if (!needsCatalog || !pools.data || !methods.data || !selectionReady) return null;
    const resolvedIds = selectedFactorResolution.data?.items.map(
      (item) => item.definition_id,
    ) ?? [];
    const availableFactorIds = selectedFactorResolution.isPlaceholderData
      ? [...new Set([...resolvedIds, ...workspace.state.selectedFactorIds])]
      : resolvedIds;
    return {
      methods: methods.data.methods,
      activationChannels: pools.data.items.map((item) => ({
        activationChannel: item.activation_channel,
        assetType: selectedAssetType(item.activation_channel),
      })),
      availableFactorIds,
    };
  }, [
    methods.data,
    needsCatalog,
    pools.data,
    selectedFactorResolution.data,
    selectedFactorResolution.isPlaceholderData,
    workspace.pendingReconciliation,
    workspace.state.selectedFactorIds,
  ]);
  useEffect(() => {
    if (catalog) reconcileWorkspace(catalog);
  }, [catalog, reconcileWorkspace]);

  const loading = pools.isLoading || (needsCatalog && (
    methods.isLoading
    || (workspace.state.selectedFactorIds.length > 0 && selectedFactorResolution.isLoading)
    || (workspace.pendingReconciliation && selectedFactorResolution.isPlaceholderData)
  ));
  const loadError = pools.error ?? (needsCatalog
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
      <p className="eyebrow">MIGRATORYBIRD V0.24 / SESSION RESEARCH</p>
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
}: {
  chinese: boolean;
  pools: CurrentAssetPoolCatalog;
}) {
  const workspace = useResearchWorkspace();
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
        <strong>{pool.universe_key}</strong>
        <code>{pool.activation_channel}</code>
        <span>{pool.coverage_start} → {pool.coverage_end}</span>
        <small>{pool.eligible_security_count} {chinese ? "个当前合格身份" : "currently eligible identities"}</small>
      </label>)}
    </div>
  </section>;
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
  const assetType = selectedAssetType(workspace.state.activationChannel);
  const strategies = methods.strategies.filter((item) => (
    strategyAssetType(item.variant_key) === assetType
  ));
  const selected = strategies.find((item) => item.variant_key === workspace.state.strategyVariantKey);
  const presets = methods.strategy_presets.filter(
    (item) => item.strategy_variant_key === workspace.state.strategyVariantKey,
  );
  return <section className="catalog-section">
    <div className="section-heading"><div><h2>{chinese ? "策略、频率与防御" : "Strategy, schedules and defense"}</h2>
      <p>{chinese ? "只显示与当前资产类型兼容的策略；变体变更后必须重新确认预设。" : "Only Strategies compatible with the current asset type are shown. A new variant requires an explicit preset."}</p>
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
      return buildCurrentExperimentDraft(workspace.state, methods, factors);
    } catch {
      return null;
    }
  }, [blockers.length, factors, methods, workspace.state]);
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
      setLaunchError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  };

  return <section className="catalog-section">
    <div className="section-heading"><div><h2>{chinese ? "确认配置与合法窗口" : "Confirm configuration and legal window"}</h2>
      <p>{chinese ? "后端只提供通过数据就绪检查的窗口；即使只有一个选项，也必须由研究者明确确认。" : "The backend returns only data-ready windows. Even a single option must be explicitly confirmed by the researcher."}</p></div></div>
    <div className="research-definition-grid">
      <section><span>Asset Pool</span><strong>{workspace.state.activationChannel || "—"}</strong></section>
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
      {(choices.data?.choices ?? []).map((choice) => <label key={choice.choice_id}
        className={selectedWindowChoiceId === choice.choice_id ? "selected" : ""}>
        <input type="radio" name="experiment-window" value={choice.choice_id}
          checked={selectedWindowChoiceId === choice.choice_id}
          onChange={() => selectWindow(choice.choice_id)} />
        <span><strong>{choice.label}</strong>
          <small>{choice.window.requested_start} → {choice.window.requested_end}
            {` · ${choice.window.first_execution_session} execution start`}</small></span>
        {choice.is_default ? <em>{chinese ? "建议" : "Recommended"}</em> : null}
      </label>)}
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
