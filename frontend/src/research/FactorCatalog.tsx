import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import {
  useDeferredValue,
  useEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type SetStateAction,
} from "react";
import { createPortal } from "react-dom";

import {
  api,
  type FactorConstructionGraph,
  type FactorDefinitionDetail,
  type FactorDefinitionSummary,
} from "../api/client";
import { EmptyState, ErrorState, LoadingState } from "../components/QueryState";
import { useResearchWorkspace } from "./ResearchWorkspaceContext";
import type { ResearchWorkspaceCatalog } from "./workspaceState";

const PAGE_SIZE = 40;
type FactorScope = "asset" | "context";
type FactorNamespace = "core" | "qlib_alpha158_no_vwap_v0_9_7" | "xs";

export function FactorCatalog({
  chinese,
  catalog,
  selectedFactors,
}: {
  chinese: boolean;
  catalog: ResearchWorkspaceCatalog;
  selectedFactors: FactorDefinitionSummary[];
}) {
  const workspace = useResearchWorkspace();
  const assetType = catalog.activationChannels.find(
    (item) => item.activationChannel === workspace.state.activationChannel,
  )?.assetType;
  const [scope, setScope] = useState<FactorScope>("asset");
  const [namespace, setNamespace] = useState<FactorNamespace | "">("");
  const [search, setSearch] = useState("");
  const [informationDefinitionId, setInformationDefinitionId] = useState<string | null>(null);
  const deferredSearch = useDeferredValue(search.trim());
  const facets = useQuery({
    queryKey: ["current", "factor-library", "facets", assetType],
    queryFn: () => {
      if (!assetType) throw new Error("asset_pool_runtime_identity_is_unavailable");
      return api.factorFacets(assetType);
    },
    enabled: assetType !== undefined,
    retry: false,
  });
  const pages = useInfiniteQuery({
    queryKey: [
      "current",
      "factor-library",
      "pages",
      assetType,
      scope,
      namespace,
      deferredSearch,
    ],
    queryFn: ({ pageParam }) => {
      if (!assetType) throw new Error("asset_pool_runtime_identity_is_unavailable");
      return api.factorPage({
        assetType,
        scope,
        namespace: scope === "asset" && namespace ? namespace : undefined,
        search: deferredSearch,
        offset: pageParam,
        limit: PAGE_SIZE,
      });
    },
    enabled: assetType !== undefined,
    initialPageParam: 0,
    getNextPageParam: (lastPage) => {
      const next = lastPage.offset + lastPage.items.length;
      return next < lastPage.total_count ? next : undefined;
    },
    retry: false,
  });
  const definitions = useMemo(() => {
    const byId = new Map<string, FactorDefinitionSummary>();
    for (const page of pages.data?.pages ?? []) {
      for (const item of page.items) byId.set(item.definition_id, item);
    }
    return [...byId.values()];
  }, [pages.data?.pages]);
  const requestedInformationDefinitionId = informationDefinitionId !== null && [
    ...definitions,
    ...selectedFactors,
  ].some((item) => item.definition_id === informationDefinitionId)
    ? informationDefinitionId
    : null;
  const detail = useQuery({
    queryKey: ["current", "factor-information", "detail", requestedInformationDefinitionId],
    queryFn: () => api.factorDetail(requestedInformationDefinitionId!),
    enabled: requestedInformationDefinitionId !== null,
    retry: false,
  });
  const construction = useQuery({
    queryKey: ["current", "factor-information", "construction", requestedInformationDefinitionId],
    queryFn: () => api.factorConstruction(requestedInformationDefinitionId!),
    enabled: requestedInformationDefinitionId !== null,
    retry: false,
  });
  const totalCount = pages.data?.pages[0]?.total_count ?? 0;
  const selectedIds = new Set(workspace.state.selectedFactorIds);
  const model = catalog.methods.models.find(
    (item) => item.family_key === workspace.state.modelFamilyKey,
  );
  const maximumInputs = model?.maximum_inputs ?? 256;
  const changeScope = (next: FactorScope) => {
    setScope(next);
    setNamespace("");
  };
  const toggle = (factor: FactorDefinitionSummary) => {
    workspace.transition({
      type: "toggle_factor",
      definitionId: factor.definition_id,
    }, {
      ...catalog,
      availableFactorIds: [...new Set([
        ...catalog.availableFactorIds,
        factor.definition_id,
      ])],
    });
  };

  return <section className="catalog-section factor-workbench">
    <div className="section-heading factor-workbench-heading"><div>
      <h2>{chinese ? "研究因子目录" : "Research Factor catalog"}</h2>
      <p>{chinese
        ? "目录由服务端检索并分批加载；分页不会改变或清除不在当前页面的已选因子。"
        : "The server searches and pages the catalog. Paging never changes selected Factors outside the current page."}</p>
    </div><div className="factor-workbench-status">
      <span>{chinese ? "已选模型输入" : "Selected model inputs"}</span>
      <strong>{workspace.state.selectedFactorIds.length}</strong>
      <code>{model ? `${model.minimum_inputs}–${model.maximum_inputs}` : "—"}</code>
    </div></div>

    <div className="factor-workbench-layout">
      <aside className="factor-facets">
        <h2>{chinese ? "检索与筛选" : "Search and filters"}</h2>
        <label><span>{chinese ? "搜索全部目录" : "Search the catalog"}</span><input
          aria-label={chinese ? "搜索全部因子" : "Search all Factors"}
          type="search"
          value={search}
          onChange={(event) => setSearch(event.target.value)}
          placeholder={chinese ? "名称、公式、维度…" : "Name, formula, dimension…"}
        /></label>
        <div className="factor-scope-switch" aria-label={chinese ? "因子范围" : "Factor scope"}>
          <button type="button" className={scope === "asset" ? "active" : ""}
            onClick={() => changeScope("asset")}>
            {chinese ? "资产因子" : "Asset Factors"} · {facets.data?.scope_counts.asset ?? "—"}
          </button>
          <button type="button" className={scope === "context" ? "active" : ""}
            onClick={() => changeScope("context")}>
            {chinese ? "市场上下文" : "Market context"} · {facets.data?.scope_counts.context ?? "—"}
          </button>
        </div>
        {scope === "asset" ? <label><span>{chinese ? "命名空间" : "Namespace"}</span><select
          aria-label={chinese ? "命名空间" : "Namespace"}
          value={namespace}
          onChange={(event) => setNamespace(event.target.value as FactorNamespace | "")}
        >
          <option value="">{chinese ? "全部资产因子" : "All asset Factors"}</option>
          <option value="core">core · {facets.data?.namespace_counts.core ?? 0}</option>
          <option value="qlib_alpha158_no_vwap_v0_9_7">
            qlib_alpha158 · {facets.data?.namespace_counts.qlib_alpha158_no_vwap_v0_9_7 ?? 0}
          </option>
          <option value="xs">xs · {facets.data?.namespace_counts.xs ?? 0}</option>
        </select></label> : null}
        {facets.isLoading ? <LoadingState /> : null}
        {facets.error ? <ErrorState error={facets.error} retry={() => void facets.refetch()} /> : null}
      </aside>

      <section className="factor-catalog-table">
        <header><div><span className="eyebrow">CATALOG / {assetType?.toUpperCase() ?? "UNAVAILABLE"}</span>
          <h2>{scope === "asset"
            ? (chinese ? "资产因子" : "Asset Factors")
            : (chinese ? "市场上下文" : "Market context")}</h2></div>
          <strong aria-live="polite">{definitions.length} / {totalCount}</strong>
        </header>
        {pages.isLoading ? <LoadingState /> : null}
        {pages.error ? <ErrorState error={pages.error} retry={() => void pages.refetch()} /> : null}
        {!pages.isLoading && !pages.error && !definitions.length ? <EmptyState /> : null}
        {definitions.length ? <div className="factor-table">
          <div className="factor-table-head">
            <span /><span>{chinese ? "定义" : "Definition"}</span>
            <span>{chinese ? "研究维度" : "Research dimension"}</span>
            <span>{chinese ? "来源" : "Source"}</span>
            <span>{chinese ? "历史" : "History"}</span>
            <span>{chinese ? "状态" : "Status"}</span>
            <span>{chinese ? "资料" : "Profile"}</span>
          </div>
          {definitions.map((factor) => {
            const selected = selectedIds.has(factor.definition_id);
            const atLimit = !selected && selectedIds.size >= maximumInputs;
            return <div className={`factor-table-row${selected ? " selected" : ""}`}
              key={factor.definition_id}>
              <input type="checkbox" checked={selected} disabled={atLimit}
                aria-label={`${selected ? "Remove" : "Select"} ${factor.definition_id}`}
                onChange={() => toggle(factor)} />
              <span><strong>{factor.display_name}</strong><code>{factor.definition_id}</code></span>
              <span><strong>{chinese
                ? factor.taxonomy.primary_dimension_zh
                : factor.taxonomy.primary_dimension_en}</strong>
              <small>{chinese
                ? factor.taxonomy.subdimension_zh
                : factor.taxonomy.subdimension_en}</small></span>
              <span>{factor.namespace}</span>
              <span>{factor.required_history_sessions}d</span>
              <span>{factor.research_status}</span>
              <button type="button" className="factor-information-button"
                aria-label={chinese
                  ? `查看 ${factor.definition_id} 资料`
                  : `View ${factor.definition_id} information`}
                onClick={() => setInformationDefinitionId(factor.definition_id)}>
                {chinese ? "查看" : "View"}
              </button>
            </div>;
          })}
        </div> : null}
        {pages.hasNextPage ? <footer className="factor-pagination">
          <button type="button" disabled={pages.isFetchingNextPage}
            onClick={() => void pages.fetchNextPage()}>{pages.isFetchingNextPage
              ? (chinese ? "正在加载…" : "Loading…")
              : (chinese ? "加载下一页" : "Load next page")}</button>
          <span>{chinese
            ? `还剩 ${Math.max(0, totalCount - definitions.length)} 个定义`
            : `${Math.max(0, totalCount - definitions.length)} definitions remaining`}</span>
        </footer> : null}
      </section>

      <aside className="factor-selection-tray">
        <h2>{chinese ? "当前选择" : "Current selection"}</h2>
        <strong>{selectedFactors.length}</strong>
        <span>{chinese ? "由服务端按当前资产类型重新解析" : "Resolved by the server for the current asset type"}</span>
        <div className="factor-selected-list">
          {selectedFactors.map((factor) => <article key={factor.definition_id}>
            <strong>{factor.display_name}</strong>
            <code>{factor.definition_id}</code>
            <div><button type="button"
              aria-label={chinese
                ? `查看已选 ${factor.definition_id} 资料`
                : `View selected ${factor.definition_id} information`}
              onClick={() => setInformationDefinitionId(factor.definition_id)}>
              {chinese ? "资料" : "Profile"}
            </button><button type="button"
              aria-label={`${chinese ? "移除" : "Remove"} ${factor.definition_id}`}
              onClick={() => toggle(factor)}>
              {chinese ? "移除" : "Remove"}
            </button></div>
          </article>)}
        </div>
        {!selectedFactors.length ? <p>{chinese ? "尚未选择因子。" : "No Factors selected."}</p> : null}
      </aside>
    </div>
    {requestedInformationDefinitionId ? <FactorInformationPanel
      chinese={chinese}
      detail={detail.data ?? null}
      construction={construction.data ?? null}
      loading={detail.isLoading}
      constructionLoading={construction.isLoading}
      error={detail.error ?? construction.error}
      setOpenDefinitionId={setInformationDefinitionId}
      retry={() => {
        void detail.refetch();
        void construction.refetch();
      }}
    /> : null}
  </section>;
}

function FactorInformationPanel({
  chinese,
  detail,
  construction,
  loading,
  constructionLoading,
  error,
  setOpenDefinitionId,
  retry,
}: {
  chinese: boolean;
  detail: FactorDefinitionDetail | null;
  construction: FactorConstructionGraph | null;
  loading: boolean;
  constructionLoading: boolean;
  error: Error | null;
  setOpenDefinitionId: Dispatch<SetStateAction<string | null>>;
  retry: () => void;
}) {
  const formula = detail?.formula_display;
  const caveats = detail
    ? (chinese ? detail.taxonomy.caveats_zh : detail.taxonomy.caveats_en)
    : [];
  const closeButtonRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    const previousFocus = document.activeElement instanceof HTMLElement
      ? document.activeElement
      : null;
    const previousOverflow = document.body.style.overflow;
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpenDefinitionId(null);
    };
    document.body.style.overflow = "hidden";
    document.addEventListener("keydown", handleKeyDown);
    closeButtonRef.current?.focus();
    return () => {
      document.body.style.overflow = previousOverflow;
      document.removeEventListener("keydown", handleKeyDown);
      previousFocus?.focus();
    };
  }, [setOpenDefinitionId]);
  return createPortal(<div className="factor-information-backdrop" role="presentation">
    <section className="factor-information-panel" role="dialog" aria-modal="true"
      aria-labelledby="factor-information-title" aria-live="polite">
    <header><div>
      <p className="eyebrow">FACTOR RESEARCH INFORMATION</p>
      <h2 id="factor-information-title">{detail
        ? `${detail.display_name} · ${detail.definition_id}`
        : chinese ? "因子资料" : "Factor information"}</h2>
    </div><button ref={closeButtonRef} type="button" className="secondary-button"
      onClick={() => setOpenDefinitionId(null)}>
      {chinese ? "关闭" : "Close"}
    </button></header>
    {loading ? <LoadingState /> : null}
    {error ? <ErrorState error={error} retry={retry} /> : null}
    {detail ? <>
      <div className="factor-information-status">
        <strong>{chinese
          ? detail.taxonomy.primary_dimension_zh
          : detail.taxonomy.primary_dimension_en}</strong>
        <span>{chinese
          ? detail.taxonomy.subdimension_zh
          : detail.taxonomy.subdimension_en}</span>
        <code>{detail.namespace} / {detail.family_key}</code>
        <span>{detail.status.research_status}</span>
      </div>

      <section className="factor-information-section">
        <h3>{chinese ? "研究含义" : "Research meaning"}</h3>
        <p className="factor-information-summary">{chinese
          ? detail.taxonomy.research_summary_zh
          : detail.taxonomy.research_summary_en}</p>
        {caveats.length ? <div className="factor-information-caveats">
          <strong>{chinese ? "容易误解的地方" : "Interpretation caveats"}</strong>
          <ul>{caveats.map((item) => <li key={item}>{item}</li>)}</ul>
        </div> : null}
      </section>

      <section className="factor-information-section factor-formula-section">
        <h3>{chinese ? "精确计算公式" : "Exact formula"}</h3>
        <code className="factor-formula-primary">{formula?.formula_plain}</code>
        <dl className="factor-formula-variants">
          <div><dt>{chinese ? "来源记法" : "Source notation"}</dt><dd>{detail.source_formula}</dd></div>
          <div><dt>{chinese ? "原始公式" : "Raw formula"}</dt><dd>{formula?.raw_formula_plain}</dd></div>
          {formula?.research_view_formula_plain ? <div>
            <dt>{chinese ? "研究视图" : "Research view"}</dt>
            <dd>{formula.research_view_formula_plain}</dd>
          </div> : null}
        </dl>
        {formula?.symbol_legend.length ? <div className="factor-information-grid">
          <h4>{chinese ? "符号说明" : "Symbol legend"}</h4>
          <dl>{formula.symbol_legend.map((item) => <div key={item.symbol}>
            <dt>{item.symbol}</dt><dd>{chinese ? item.meaning_zh : item.meaning_en}</dd>
          </div>)}</dl>
        </div> : null}
        {formula?.parameter_table.length ? <div className="factor-information-grid">
          <h4>{chinese ? "参数" : "Parameters"}</h4>
          <dl>{formula.parameter_table.map((item) => <div key={item.name}>
            <dt>{item.name}</dt><dd>{item.value}</dd>
          </div>)}</dl>
        </div> : null}
      </section>

      {formula?.formula_steps.length ? <section className="factor-information-section">
        <h3>{chinese ? "计算步骤" : "Calculation steps"}</h3>
        <ol className="factor-formula-steps">{formula.formula_steps.map((step) => <li
          key={`${step.ordinal}-${step.operator_key}`}>
          <header><strong>{step.ordinal}. {step.operator_key}</strong><code>{step.formula_plain}</code></header>
          <p>{chinese ? step.explanation_zh : step.explanation_en}</p>
        </li>)}</ol>
      </section> : null}

      <section className="factor-information-section">
        <h3>{chinese ? "运行语义" : "Runtime semantics"}</h3>
        <dl className="factor-runtime-semantics">
          <div><dt>{chinese ? "定义类型" : "Definition kind"}</dt><dd>{detail.definition_kind}</dd></div>
          <div><dt>{chinese ? "实体轴" : "Entity axis"}</dt><dd>{detail.entity_axis}</dd></div>
          <div><dt>{chinese ? "可知时间" : "Known at"}</dt><dd>{detail.known_at}</dd></div>
          <div><dt>{chinese ? "暖机交易日" : "Warm-up sessions"}</dt><dd>{detail.history.required_history_sessions}</dd></div>
          <div><dt>{chinese ? "日历暖机" : "Calendar warm-up"}</dt><dd>{detail.history.required_calendar_history ?? "—"}</dd></div>
          <div><dt>{chinese ? "方向" : "Direction"}</dt><dd>{detail.direction}</dd></div>
          <div><dt>{chinese ? "存储终点" : "Stored terminal"}</dt><dd>{detail.stored_terminal}</dd></div>
          <div><dt>{chinese ? "数值契约" : "Numeric contract"}</dt><dd>{detail.numeric_contract}</dd></div>
          <div><dt>{chinese ? "适用资产" : "Applicable assets"}</dt><dd>{detail.applicable_asset_types.join(", ")}</dd></div>
          <div><dt>{chinese ? "特征包" : "Feature packs"}</dt><dd>{detail.pack_keys.join(", ") || "—"}</dd></div>
        </dl>
      </section>

      <section className="factor-information-section">
        <h3>{chinese ? "定义来源" : "Definition provenance"}</h3>
        <p><strong>{chinese ? "来源身份：" : "Source identity: "}</strong><code>{detail.source_identity}</code></p>
        <ul>{detail.evidence_source.map((source) => <li key={source}>{source}</li>)}</ul>
        <details className="factor-fingerprints"><summary>{chinese ? "显示不可变指纹" : "Show immutable fingerprints"}</summary>
          <dl>
            <div><dt>expression</dt><dd>{detail.expression_fingerprint}</dd></div>
            <div><dt>documentation</dt><dd>{detail.taxonomy.documentation_fingerprint}</dd></div>
            <div><dt>display</dt><dd>{formula?.display_fingerprint}</dd></div>
          </dl>
        </details>
      </section>

      <section className="factor-information-section">
        <h3>{chinese ? "完整计算构造" : "Complete construction"}</h3>
        {constructionLoading ? <LoadingState /> : null}
        {construction ? <details className="factor-construction" open>
          <summary>{chinese
            ? `${construction.nodes.length} 个节点 · ${construction.edges.length} 条依赖`
            : `${construction.nodes.length} nodes · ${construction.edges.length} dependencies`}</summary>
          <ol>{construction.nodes.map((node) => <li key={node.node_fingerprint}>
            <header><strong>{node.operator_key}</strong><code>{node.formula_plain}</code></header>
            <p>{chinese ? node.explanation_zh : node.explanation_en}</p>
            <small>{node.role} · {node.axis} · {node.dtype} · {node.unit}</small>
          </li>)}</ol>
        </details> : null}
      </section>
    </> : null}
    </section>
  </div>, document.body);
}
