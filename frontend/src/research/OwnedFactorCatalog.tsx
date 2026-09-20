import { useDeferredValue, useEffect, useRef, useState } from "react";
import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { api } from "../api/client";
import type { components } from "../api/schema.generated";
import { ErrorState } from "../components/QueryState";

export type OwnedCatalog = components["schemas"]["FactorCatalogContract"];
export type OwnedEntry = components["schemas"]["FactorCatalogEntry"];
export function useFactorCapabilities() {
  return useQuery({queryKey: ["factor-catalog-capabilities"], queryFn: api.factorCapabilities,
    retry: false, staleTime: Infinity});
}

export function OwnedFactorCatalog({catalog, selected, onToggle, zh}: {
  catalog: OwnedCatalog; selected: string[]; onToggle: (e: OwnedEntry) => void; zh: boolean;
}) {
  const [search, setSearch] = useState("");
  const [scope, setScope] = useState("");
  const [collection, setCollection] = useState("");
  const [category, setCategory] = useState("");
  const [profile, setProfile] = useState<string | null>(null);
  const query = useDeferredValue(search.trim());
  const filters = {search: query, ...(scope ? {scope} : {}), ...(collection ? {collection} : {}), ...(category ? {category} : {})};
  const pages = useInfiniteQuery({queryKey: ["owned-factor-pages", filters],
    queryFn: ({pageParam}) => api.ownedFactorPage({...filters, offset: String(pageParam), limit: "40"}),
    initialPageParam: 0, getNextPageParam: page => page.offset + page.items.length < page.total_count ? page.offset + page.items.length : undefined,
    retry: false});
  const label = (v: {zh: string; en: string}) => zh ? v.zh : v.en;
  const entries = pages.data?.pages.flatMap(p => p.items) ?? [];
  return <section className="catalog-section factor-workbench">
    <h2>{zh ? "因子选择" : "Choose factors"}</h2>
    <p>{zh ? "直接选择因子，系统自动关联计算所需的数据。搜索与翻页不会清除已选项。" : "Select factors; the system resolves their data. Search and paging preserve your selection."}</p>
    <div className="framework-grid">
      <label>{zh ? "中英文搜索" : "Search in Chinese or English"}<input type="search" value={search} onChange={e => setSearch(e.target.value)} placeholder={zh ? "中文名、英文名、历史代码、RSP/SPY…" : "Name, historical ID, RSP/SPY…"}/></label>
      <label>{zh ? "范围" : "Scope"}<select value={scope} onChange={e => setScope(e.target.value)}><option value="">{zh ? "全部范围" : "All scopes"}</option><option value="asset_technical">{zh ? "资产技术因子" : "Asset technical"}</option><option value="market_technical">{zh ? "市场技术因子" : "Market technical"}</option></select></label>
      <label>{zh ? "来源分组" : "Collection"}<select value={collection} onChange={e => setCollection(e.target.value)}><option value="">{zh ? "全部来源分组" : "All collections"}</option>{Object.entries(catalog.collections).filter(([key]) => key !== "macro").map(([key, value]) => <option key={key} value={key}>{label(value)}</option>)}</select></label>
      <label>{zh ? "因子类型" : "Category"}<select value={category} onChange={e => setCategory(e.target.value)}><option value="">{zh ? "全部类型" : "All categories"}</option>{Object.entries(catalog.categories).filter(([key]) => key !== "rates").map(([key, value]) => <option key={key} value={key}>{label(value)}</option>)}</select></label>
    </div>
    <p aria-live="polite">{zh ? "当前筛选命中" : "Matches within current filters"}: {pages.data?.pages[0]?.total_count ?? "…"} · {zh ? "已选" : "Selected"}: {selected.length}/256</p>
    {pages.isPending && <p role="status">{zh ? "加载中…" : "Loading…"}</p>}
    {pages.error && <ErrorState error={pages.error} retry={() => void pages.refetch()}/>}
    {!pages.isPending && !pages.error && !entries.length && <p>{zh ? "当前筛选没有结果，请调整范围或关键词。" : "No matches. Adjust filters or search."}</p>}
    <ul className="owned-factor-list">{entries.map(entry => <li key={entry.factor_id}>
      <label><input type="checkbox" checked={selected.includes(entry.factor_id)} disabled={!selected.includes(entry.factor_id) && selected.length >= 256} onChange={() => onToggle(entry)}/><strong>{label(entry.name)}</strong></label>
      <span>{label(catalog.categories[entry.category])} · {label(catalog.collections[entry.collection])} · {entry.scope === "market_technical" ? (zh ? "固定市场参考" : "Fixed market reference") : (zh ? "投资资产" : "Investment assets")}</span>
      <button type="button" onClick={() => setProfile(entry.factor_id)}>{zh ? "公式与资料" : "Formula and details"} · {label(entry.name)}</button>
    </li>)}</ul>
    {pages.hasNextPage && <button disabled={pages.isFetchingNextPage} onClick={() => void pages.fetchNextPage()}>{zh ? "加载更多" : "Load more"}</button>}
    <p>{label(catalog.qlib_disclosure)}</p>
    {profile && <OwnedFactorProfile id={profile} zh={zh} onClose={() => setProfile(null)}/>}
  </section>;
}

function OwnedFactorProfile({id, zh, onClose}: {id: string; zh: boolean; onClose: () => void}) {
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {const element = dialog.current; element?.showModal(); return () => element?.close();}, []);
  const detail = useQuery({queryKey: ["owned-factor-profile", id], queryFn: () => api.ownedFactorDetail(id), retry: false});
  const d = detail.data;
  return <dialog ref={dialog} onCancel={onClose} aria-label={zh ? "因子资料" : "Factor details"} className="owned-factor-dialog">
    <button autoFocus onClick={onClose}>{zh ? "关闭" : "Close"}</button>
    {detail.error && <ErrorState error={detail.error} retry={() => void detail.refetch()}/>}
    {!d && !detail.error && <p role="status">{zh ? "加载中…" : "Loading…"}</p>}
    {d && <><h2>{zh ? d.catalog.entry.name.zh : d.catalog.entry.name.en}</h2><code>{id}</code>
      <h3>{zh ? "计算公式" : "Formula"}</h3><pre>{d.computation.formula_display.formula_plain}</pre>
      <ul>{d.computation.formula_display.symbol_legend.map(s => <li key={s.symbol}>{s.symbol}: {zh ? s.meaning_zh : s.meaning_en}</li>)}</ul>
      <p>{zh ? "预热交易日" : "Warm-up sessions"}: {d.catalog.input_history_sessions}{d.catalog.full_history_required ? (zh ? "；递归计算需要完整历史" : "; recursive calculation requires full history") : ""}</p>
      <h3>{zh ? "固定输入" : "Fixed inputs"}</h3><ul>{d.catalog.entry.inputs.map(i => <li key={i.field_key}>{i.field_key}: {i.subject_key ?? (zh ? "所选投资资产" : "Selected investments")}</li>)}</ul>
      {d.catalog.notes.map((n, i) => <p key={i}>{zh ? n.zh : n.en}</p>)}
      <p>{zh ? "数据可用性在实验检查时按资产、日期和数据版本验证。" : "Data availability is checked against assets, dates and revisions during experiment validation."}</p>
      {d.catalog.source_urls.map(url => <p key={url}><a href={url} target="_blank" rel="noreferrer">{url}</a></p>)}
      <details><summary>{zh ? "逐步计算" : "Calculation steps"}</summary>{d.computation.formula_display.formula_steps.map(s => <p key={s.ordinal}>{s.formula_plain} · {zh ? s.explanation_zh : s.explanation_en}</p>)}</details>
    </>}
  </dialog>;
}
