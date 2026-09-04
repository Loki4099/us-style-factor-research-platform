import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useLocation, useNavigate } from "react-router-dom";

import { api } from "../api/client";
import { ErrorState, LoadingState } from "../components/QueryState";
import {
  buildCurrentExperimentDraft,
  type ExperimentFactorChoice,
} from "../experiment/draft";
import {
  currentExperimentSubmissionKey,
  storeCurrentExperimentDraft,
  storeCurrentExperimentTaskId,
} from "../experiment/session";
import {
  selectedAssetType,
  type ScheduleKey,
  useResearchWorkspace,
} from "../research/ResearchWorkspaceContext";

export type ResearchWorkspaceView = "context" | "factors" | "model" | "strategy" | "launch";

export function ResearchWorkspacePage({ view }: { view: ResearchWorkspaceView }) {
  const { i18n } = useTranslation();
  const chinese = i18n.resolvedLanguage === "zh-CN";
  const navigate = useNavigate();
  const location = useLocation();
  const workspace = useResearchWorkspace();
  const assetType = selectedAssetType(workspace.state.activationChannel);
  const methods = useQuery({
    queryKey: ["current", "research-methods"],
    queryFn: api.researchMethods,
    retry: false,
  });
  const assetFactors = useQuery({
    queryKey: ["current", "factor-library", assetType, "asset"],
    queryFn: () => api.allFactors({ assetType, scope: "asset" }),
    retry: false,
  });
  const contextFactors = useQuery({
    queryKey: ["current", "factor-library", assetType, "context"],
    queryFn: () => api.allFactors({ assetType, scope: "context" }),
    retry: false,
  });
  const allFactors = useMemo(
    () => [...(assetFactors.data?.items ?? []), ...(contextFactors.data?.items ?? [])],
    [assetFactors.data?.items, contextFactors.data?.items],
  );

  const go = (path: string) => navigate({ pathname: path, search: location.search });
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
        ? "配置只保存在当前浏览器会话；后端只接收高层选择，并解析全部数据与运行身份。"
        : "Configuration lives only in this browser session. The backend resolves every data and runtime identity."}</p>
    </div><button type="button" className="secondary-button" onClick={workspace.reset}>
      {chinese ? "重置会话配置" : "Reset session draft"}
    </button></header>

    <nav className="graph-stage-tabs" aria-label={chinese ? "研究配置步骤" : "Research steps"}>
      {([
        ["/research-context", "1 · Asset Pool"],
        ["/factors", "2 · Factors"],
        ["/aggregation", "3 · Model"],
        ["/strategy-configuration", "4 · Strategy"],
        ["/experiment-launch", "5 · Launch"],
      ] as const).map(([path, label]) => <button
        type="button"
        className={location.pathname === path ? "active" : ""}
        key={path}
        onClick={() => go(path)}
      >{label}</button>)}
    </nav>

    {view === "context" ? <AssetPoolStep chinese={chinese} /> : null}
    {view === "factors" ? <FactorStep
      chinese={chinese}
      loading={assetFactors.isLoading || contextFactors.isLoading}
      error={assetFactors.error ?? contextFactors.error}
      factors={allFactors as ExperimentFactorChoice[]}
    /> : null}
    {view === "model" ? <ModelStep chinese={chinese} /> : null}
    {view === "strategy" ? <StrategyStep chinese={chinese} /> : null}
    {view === "launch" ? <LaunchStep
      chinese={chinese}
      factors={allFactors as ExperimentFactorChoice[]}
      loading={methods.isLoading || assetFactors.isLoading || contextFactors.isLoading}
      error={methods.error ?? assetFactors.error ?? contextFactors.error}
      onSubmitted={(taskId) => navigate({
        pathname: "/experiments",
        search: `?${new URLSearchParams({
          ...Object.fromEntries(new URLSearchParams(location.search)),
          experiment_task: taskId,
        })}`,
      })}
    /> : null}
  </div>;
}

function AssetPoolStep({ chinese }: { chinese: boolean }) {
  const workspace = useResearchWorkspace();
  const pools = useQuery({
    queryKey: ["current", "asset-pools", "research_backtest"],
    queryFn: () => api.assetPools("research_backtest"),
    retry: false,
  });
  if (pools.isLoading) return <LoadingState />;
  if (pools.error) return <ErrorState error={pools.error} retry={() => void pools.refetch()} />;
  return <section className="catalog-section">
    <div className="section-heading"><div>
      <h2>{chinese ? "通过质量门的研究资产池" : "Quality-passed research Asset Pools"}</h2>
      <p>{chinese ? "数量仅描述当前版本，不是固定数量契约。" : "Counts describe this release; they are not fixed-size contracts."}</p>
    </div></div>
    <div className="review-grid">
      {(pools.data?.items ?? []).map((pool) => <label className="aggregation-card" key={pool.activation_channel}>
        <input
          type="radio"
          name="asset-pool"
          checked={workspace.state.activationChannel === pool.activation_channel}
          onChange={() => workspace.update({
            activationChannel: pool.activation_channel,
            strategyVariantKey: pool.activation_channel.includes("etf")
              ? "cross_section_rank_top_k_etf"
              : "cross_section_rank_top_k_large_cap",
            strategyPresetKey: pool.activation_channel.includes("etf") ? "k2" : "k10",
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

function FactorStep({
  chinese,
  loading,
  error,
  factors,
}: {
  chinese: boolean;
  loading: boolean;
  error: Error | null;
  factors: ExperimentFactorChoice[];
}) {
  const workspace = useResearchWorkspace();
  const [search, setSearch] = useState("");
  if (loading) return <LoadingState />;
  if (error) return <ErrorState error={error} />;
  const needle = search.trim().toLocaleLowerCase();
  const visible = factors.filter((item) => !needle || item.definition_id.toLocaleLowerCase().includes(needle));
  const toggle = (definitionId: string) => workspace.update({
    selectedFactorIds: workspace.state.selectedFactorIds.includes(definitionId)
      ? workspace.state.selectedFactorIds.filter((item) => item !== definitionId)
      : [...workspace.state.selectedFactorIds, definitionId],
  });
  return <section className="catalog-section">
    <div className="section-heading"><div>
      <h2>{chinese ? "选择模型输入因子" : "Select model input factors"}</h2>
      <p>{chinese ? "信号视图由当前模型类型确定并在后端再次验证。" : "Signal views follow the selected model type and are validated again by the backend."}</p>
    </div><strong>{workspace.state.selectedFactorIds.length}</strong></div>
    <label>{chinese ? "搜索" : "Search"}<input
      type="search"
      value={search}
      onChange={(event) => setSearch(event.target.value)}
    /></label>
    <div className="factor-card-grid">
      {visible.map((factor) => <label className="factor-library-card" key={factor.definition_id}>
        <input
          type="checkbox"
          checked={workspace.state.selectedFactorIds.includes(factor.definition_id)}
          onChange={() => toggle(factor.definition_id)}
        />
        <strong>{factor.definition_id}</strong>
        <span>{factor.taxonomy.primary_dimension_key}</span>
        <small>{factor.definition_kind}</small>
      </label>)}
    </div>
  </section>;
}

function ModelStep({ chinese }: { chinese: boolean }) {
  const workspace = useResearchWorkspace();
  const query = useQuery({ queryKey: ["current", "research-methods"], queryFn: api.researchMethods });
  if (query.isLoading) return <LoadingState />;
  if (query.error || !query.data) return <ErrorState error={query.error ?? new Error("methods unavailable")} />;
  const methods = query.data.methods;
  const selected = methods.models.find((item) => item.family_key === workspace.state.modelFamilyKey);
  const changeModel = (familyKey: string) => {
    const model = methods.models.find((item) => item.family_key === familyKey)!;
    workspace.update({
      modelFamilyKey: familyKey,
      targetKey: model.target_keys[0] ?? null,
      trainingPresetKey: model.training_preset_keys[0] ?? null,
    });
  };
  return <section className="catalog-section">
    <div className="section-heading"><div><h2>{chinese ? "模型运行方法" : "Model runtime"}</h2>
      <p>{chinese ? "所有调仓频率共享一次日频训练和评分。" : "Every decision schedule shares one daily training and scoring pass."}</p></div></div>
    <div className="review-grid">{methods.models.map((model) => <label className="aggregation-card" key={model.family_key}>
      <input type="radio" name="model" checked={selected?.family_key === model.family_key} onChange={() => changeModel(model.family_key)} />
      <strong>{model.name}</strong><code>{model.family_key}</code>
      <small>{model.execution_mode} · {model.minimum_inputs}–{model.maximum_inputs} inputs</small>
    </label>)}</div>
    {selected?.execution_mode === "supervised" ? <div className="research-definition-grid">
      <label>{chinese ? "预测目标" : "Target"}<select value={workspace.state.targetKey ?? ""} onChange={(event) => workspace.update({ targetKey: event.target.value })}>
        {selected.target_keys.map((key) => <option key={key} value={key}>{key}</option>)}
      </select></label>
      <label>{chinese ? "训练预设" : "Training preset"}<select value={workspace.state.trainingPresetKey ?? ""} onChange={(event) => workspace.update({ trainingPresetKey: event.target.value })}>
        {selected.training_preset_keys.map((key) => <option key={key} value={key}>{key}</option>)}
      </select></label>
    </div> : null}
  </section>;
}

function StrategyStep({ chinese }: { chinese: boolean }) {
  const workspace = useResearchWorkspace();
  const query = useQuery({ queryKey: ["current", "research-methods"], queryFn: api.researchMethods });
  if (query.isLoading) return <LoadingState />;
  if (query.error || !query.data) return <ErrorState error={query.error ?? new Error("methods unavailable")} />;
  const methods = query.data.methods;
  const assetType = selectedAssetType(workspace.state.activationChannel);
  const strategies = methods.strategies.filter((item) => (
    assetType === "etf" ? item.variant_key.endsWith("_etf") : item.variant_key.endsWith("_large_cap")
  ));
  const presets = methods.strategy_presets.filter(
    (item) => item.strategy_variant_key === workspace.state.strategyVariantKey,
  );
  const toggleSchedule = (key: ScheduleKey) => workspace.update({
    schedules: workspace.state.schedules.includes(key)
      ? workspace.state.schedules.filter((item) => item !== key)
      : [...workspace.state.schedules, key],
  });
  return <section className="catalog-section">
    <div className="section-heading"><div><h2>{chinese ? "策略、频率与防御" : "Strategy, schedules and defense"}</h2></div></div>
    {strategies.map((strategy) => <label className="aggregation-card" key={strategy.variant_key}>
      <input type="radio" checked={workspace.state.strategyVariantKey === strategy.variant_key} onChange={() => {
        const firstPreset = methods.strategy_presets.find((item) => item.strategy_variant_key === strategy.variant_key);
        workspace.update({ strategyVariantKey: strategy.variant_key, strategyPresetKey: firstPreset?.preset_key ?? "" });
      }} />
      <strong>{strategy.name}</strong><code>{strategy.variant_key}</code>
    </label>)}
    <div className="research-definition-grid">
      <label>{chinese ? "参数预设" : "Strategy preset"}<select value={workspace.state.strategyPresetKey} onChange={(event) => workspace.update({ strategyPresetKey: event.target.value })}>
        {presets.map((item) => <option key={item.preset_key} value={item.preset_key}>{item.name}</option>)}
      </select></label>
      <fieldset><legend>{chinese ? "调仓频率" : "Decision schedules"}</legend>
        {(["weekly", "monthly"] as const).map((key) => <label key={key}><input type="checkbox" checked={workspace.state.schedules.includes(key)} onChange={() => toggleSchedule(key)} />{key}</label>)}
      </fieldset>
      <label>{chinese ? "组合防御" : "Portfolio defense"}<select value={workspace.state.defenseVariantKey} onChange={(event) => workspace.update({ defenseVariantKey: event.target.value as typeof workspace.state.defenseVariantKey })}>
        <option value="none">none</option>
        {methods.defenses.map((item) => <option key={item.variant_key} value={item.variant_key}>{item.name} ({item.research_status})</option>)}
      </select></label>
    </div>
  </section>;
}

function LaunchStep({
  chinese,
  factors,
  loading,
  error,
  onSubmitted,
}: {
  chinese: boolean;
  factors: ExperimentFactorChoice[];
  loading: boolean;
  error: Error | null;
  onSubmitted: (taskId: string) => void;
}) {
  const workspace = useResearchWorkspace();
  const methods = useQuery({ queryKey: ["current", "research-methods"], queryFn: api.researchMethods });
  const [busy, setBusy] = useState(false);
  const [launchError, setLaunchError] = useState<string | null>(null);
  if (loading || methods.isLoading) return <LoadingState />;
  if (error || methods.error || !methods.data) return <ErrorState error={error ?? methods.error ?? new Error("configuration unavailable")} />;
  const launch = async () => {
    setBusy(true);
    setLaunchError(null);
    try {
      const draft = buildCurrentExperimentDraft(workspace.state, methods.data.methods, factors);
      storeCurrentExperimentDraft(draft);
      const choices = await api.experimentWindowChoices(draft);
      const choice = choices.choices.find((item) => item.is_default) ?? choices.choices[0];
      const compiled = await api.compileExperiment(draft, choice.choice_id);
      storeCurrentExperimentDraft(draft, {
        windowChoiceId: choice.choice_id,
        compiledExperimentId: compiled.compiled_experiment_id,
      });
      const task = await api.submitExperimentTask(
        compiled.compiled_experiment_id,
        currentExperimentSubmissionKey(compiled.compiled_experiment_id),
      );
      storeCurrentExperimentTaskId(task.task_id);
      onSubmitted(task.task_id);
    } catch (caught) {
      setLaunchError(caught instanceof Error ? caught.message : String(caught));
    } finally {
      setBusy(false);
    }
  };
  return <section className="catalog-section">
    <div className="section-heading"><div><h2>{chinese ? "确认并启动" : "Review and launch"}</h2>
      <p>{chinese ? "窗口、资产修订、成本分支与运行身份均由后端生成。" : "The backend generates the window, Asset Pool revision, cost branches and run identities."}</p></div></div>
    <div className="research-definition-grid">
      <section><span>Asset Pool</span><strong>{workspace.state.activationChannel}</strong></section>
      <section><span>Factors</span><strong>{workspace.state.selectedFactorIds.length}</strong></section>
      <section><span>Model</span><strong>{workspace.state.modelFamilyKey}</strong></section>
      <section><span>Strategy</span><strong>{workspace.state.strategyVariantKey} / {workspace.state.strategyPresetKey}</strong></section>
      <section><span>Schedules</span><strong>{workspace.state.schedules.join(" + ") || "—"}</strong></section>
      <section><span>Costs</span><strong>10 bps + 20 bps / side</strong></section>
    </div>
    {launchError ? <div className="graph-message error" role="alert"><strong>{chinese ? "无法启动实验" : "Experiment launch failed"}</strong><span>{launchError}</span></div> : null}
    <button type="button" disabled={busy} onClick={() => void launch()}>{busy ? (chinese ? "正在编译并提交…" : "Compiling and submitting…") : (chinese ? "启动 v0.24 实验" : "Launch v0.24 experiment")}</button>
  </section>;
}
