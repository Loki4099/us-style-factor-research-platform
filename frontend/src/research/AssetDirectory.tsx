import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useLocation } from "react-router-dom";
import { api } from "../api/client";
import type { components } from "../api/schema.generated";

type Selection = components["schemas"]["SubjectSelection"];
export function AssetDirectory({channel, value, onChange, zh}: {channel: string; value: Selection; onChange: (value: Selection) => void; zh: boolean}) {
  const location = useLocation();
  const storageKey = `asset-directory:${location.pathname}:${channel}`;
  const [search, setSearch] = useState(() => sessionStorage.getItem(storageKey) ?? "");
  const [limit, setLimit] = useState(() => Math.max(48, Number(sessionStorage.getItem(`${storageKey}:limit`)) || 48));
  const show = (n: number) => {setLimit(n); sessionStorage.setItem(`${storageKey}:limit`, String(n));};
  const assets = useQuery({queryKey: ["framework-assets", channel], queryFn: () => api.assetPoolAssets(channel), enabled: !!channel, retry: false});
  const matches = assets.data?.items.filter(a => `${a.symbol} ${a.security_key} ${a.name}`.toLowerCase().includes(search.toLowerCase())) ?? [];
  return <section className="asset-directory">
    <div className="framework-grid"><label>{zh ? "资产选择" : "Selection"}<select value={value.mode} onChange={e => onChange({mode: e.target.value as Selection["mode"], subject_keys: []})}>
      <option value="all_pool">{zh ? "全池时点合格资产" : "All eligible members"}</option><option value="subset">{zh ? "指定资产" : "Select assets"}</option>
    </select></label><label>{zh ? "搜索资产" : "Search assets"}<input value={search} placeholder={zh ? "代码或名称" : "Symbol or name"} onChange={e => {setSearch(e.target.value); sessionStorage.setItem(storageKey, e.target.value); show(48);}}/></label></div>
    <p>{zh ? `找到 ${matches.length} 个资产 · ${value.mode === "subset" ? `已选择 ${value.subject_keys.length} 个` : "按各交易日的合格成员范围使用全池"}` : `${matches.length} assets · ${value.subject_keys.length} selected`}</p>
    {value.mode === "subset" && <div className="directory-actions"><button onClick={() => onChange({...value, subject_keys: [...new Set([...value.subject_keys, ...matches.filter(a => a.currently_available !== false).map(a => a.security_key)])]})}>{zh ? "加入全部搜索结果" : "Select all matches"}</button><button onClick={() => onChange({...value, subject_keys: []})}>{zh ? "清空选择" : "Clear selection"}</button></div>}
    {assets.isLoading && <p role="status">{zh ? "正在读取资产目录…" : "Loading assets…"}</p>}
    {assets.isError && <p role="alert">{zh ? "资产目录读取失败。" : "Could not load assets."}<button onClick={() => assets.refetch()}>{zh ? "重试" : "Retry"}</button></p>}
    <div className="asset-card-grid">{matches.slice(0, limit).map(a => <article className={`asset-card ${value.subject_keys.includes(a.security_key) ? "selected" : ""}`} key={a.security_key}>
      <Link className="asset-card-profile" to={`/asset-details?channel=${encodeURIComponent(channel)}&sid=${a.security_sid}`} state={{returnTo: location.pathname + location.search, scrollY: window.scrollY}} aria-label={`${zh ? "查看" : "View"} ${a.symbol} ${zh ? "资料" : "profile"}`}><span className="asset-symbol">{a.symbol}</span><h3>{a.name !== a.symbol ? a.name : a.instrument_family === "etf" ? "ETF" : (zh ? "股票" : "Equity")}</h3><p>{a.market_key} · {a.venue_mic} · {a.currency}</p><small>{a.available_from ?? "—"} → {a.available_to ?? (zh ? "当前" : "current")}</small><span className="asset-card-open">{zh ? "市场数据与资产简介 →" : "Market data and profile →"}</span></Link>
      {value.mode === "subset" && <label className="asset-select"><input type="checkbox" disabled={a.currently_available === false && !value.subject_keys.includes(a.security_key)} checked={value.subject_keys.includes(a.security_key)} aria-label={`${zh ? "选择" : "Select"} ${a.symbol}`} onChange={e => onChange({...value, subject_keys: e.target.checked ? [...value.subject_keys, a.security_key] : value.subject_keys.filter(k => k !== a.security_key)})}/>{a.currently_available === false ? (zh ? "当前不可选（保留历史记录）" : "Currently unavailable (history retained)") : (zh ? "加入所选资产" : "Include asset")}</label>}
    </article>)}</div>
    {matches.length > limit && <button onClick={() => show(limit + 48)}>{zh ? "显示更多资产" : "Show more assets"}</button>}
  </section>;
}
