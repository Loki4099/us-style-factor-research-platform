import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useDeferredValue, useMemo, useState } from "react";

import {
  api,
  type FactorDefinitionSummary,
} from "../api/client";
import { EmptyState, ErrorState, LoadingState } from "../components/QueryState";
import { useResearchWorkspace } from "./ResearchWorkspaceContext";
import {
  selectedAssetType,
  type ResearchWorkspaceCatalog,
} from "./workspaceState";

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
  const assetType = selectedAssetType(workspace.state.activationChannel);
  const [scope, setScope] = useState<FactorScope>("asset");
  const [namespace, setNamespace] = useState<FactorNamespace | "">("");
  const [search, setSearch] = useState("");
  const deferredSearch = useDeferredValue(search.trim());
  const facets = useQuery({
    queryKey: ["current", "factor-library", "facets", assetType],
    queryFn: () => api.factorFacets(assetType),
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
    queryFn: ({ pageParam }) => api.factorPage({
      assetType,
      scope,
      namespace: scope === "asset" && namespace ? namespace : undefined,
      search: deferredSearch,
      offset: pageParam,
      limit: PAGE_SIZE,
    }),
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
        <header><div><span className="eyebrow">CATALOG / {assetType.toUpperCase()}</span>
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
          </div>
          {definitions.map((factor) => {
            const selected = selectedIds.has(factor.definition_id);
            const atLimit = !selected && selectedIds.size >= maximumInputs;
            return <label className={`factor-table-row${selected ? " selected" : ""}`}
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
            </label>;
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
          {selectedFactors.map((factor) => <button type="button" key={factor.definition_id}
            onClick={() => toggle(factor)}>
            <strong>{factor.display_name}</strong>
            <code>{factor.definition_id}</code>
            <span>{chinese ? "移除" : "Remove"}</span>
          </button>)}
        </div>
        {!selectedFactors.length ? <p>{chinese ? "尚未选择因子。" : "No Factors selected."}</p> : null}
      </aside>
    </div>
  </section>;
}
