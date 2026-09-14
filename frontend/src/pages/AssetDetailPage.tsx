import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { api } from "../api/client";
import "../research/framework.css";

export function AssetDetailPage() {
  const zh = useTranslation().i18n.resolvedLanguage === "zh-CN";
  const [params] = useSearchParams();
  const location = useLocation();
  const channel = params.get("channel") ?? "", sid = params.get("sid") ?? "";
  const [range, setRange] = useState(12);
  const information = useQuery({queryKey: ["framework-asset-information", channel, sid], queryFn: () => api.assetInformation(channel, sid), enabled: !!channel && !!sid, retry: false});
  const market = useQuery({queryKey: ["asset-market", channel, sid], queryFn: () => api.assetMarket(channel, sid), enabled: !!channel && !!sid, retry: false});
  const info = information.data;
  const observations = market.data?.bars ?? [];
  const cutoff = new Date(observations.at(-1)?.session_date ?? "1970-01-01");
  cutoff.setUTCMonth(cutoff.getUTCMonth() - range);
  const bars = observations.filter(b => b.session_date >= cutoff.toISOString().slice(0, 10));
  const prices = bars.map(b => b.close), last = bars.at(-1);
  const low = Math.min(...prices), high = Math.max(...prices);
  const change = bars.length > 1 ? bars[bars.length - 1].close / bars[0].close - 1 : null;
  let peak = 0, drawdown = 0;
  for (const price of prices) {peak = Math.max(peak, price); drawdown = Math.min(drawdown, price / peak - 1);}
  const maxVolume = Math.max(1, ...bars.map(b => b.volume ?? 0));
  const fmt = (n: number | null | undefined, percent = false) => n == null || !Number.isFinite(n) ? "—" : percent ? `${(n * 100).toFixed(2)}%` : n.toLocaleString(undefined, {maximumFractionDigits: 3});
  const back = location.state?.returnTo;
  return <div className="page framework-workspace asset-detail">
    <Link to={typeof back === "string" && ["/research-context", "/signal-sources"].some(p => back.startsWith(p)) ? back : "/research-context"} state={{restoreScroll: location.state?.scrollY ?? 0}}>{zh ? "← 返回资产列表" : "← Back to assets"}</Link>
    <p className="eyebrow">ASSET RESEARCH</p><h1>{info ? `${info.symbol} · ${info.name}` : (zh ? "资产详情" : "Asset profile")}</h1>
    {information.isLoading && <p role="status">{zh ? "正在读取简介…" : "Loading profile…"}</p>}
    {information.isError && <p role="alert">{zh ? "简介暂时不可用。" : "Profile unavailable."}<button onClick={() => information.refetch()}>{zh ? "重试" : "Retry"}</button></p>}
    <p>{info?.market_key} · {info?.instrument_family} · {info?.currency} · {info?.venue_mic}</p>
    <section className="market-panel"><header><h2>{zh ? "市场数据分析" : "Market data"}</h2><div className="range-buttons">{[[3,"3M"],[6,"6M"],[12,"1Y"],[36,"3Y"]].map(([n,label]) => <button key={n} aria-pressed={range === n} onClick={() => setRange(Number(n))}>{label}</button>)}</div></header>
      <p className="scope-note">{zh ? "总收益复权收盘价 · 本地已发布日频数据，非实时行情" : "Total-return adjusted close · published daily data, not live quotes"}</p>
      {market.isLoading && <p role="status">{zh ? "正在加载行情…" : "Loading market data…"}</p>}
      {market.isError && <p role="alert">{zh ? "市场数据暂时无法读取，简介仍可查看。" : "Market data unavailable; the profile remains available."}<button onClick={() => market.refetch()}>{zh ? "重试行情" : "Retry market data"}</button></p>}
      {market.data && !bars.length && <p>{zh ? "该资产在当前数据区间没有可用行情。" : "No observations in this data window."}</p>}
      {!!bars.length && <><div className="market-stats">{[[zh ? "最新复权收盘" : "Adjusted close",fmt(last?.close)],[zh ? "区间涨跌" : "Period return",fmt(change,true)],[zh ? "区间最大回撤" : "Period drawdown",fmt(drawdown,true)],[zh ? "数据截至" : "As of",last?.session_date]].map(([label,value]) => <div key={label}><span>{label}</span><strong>{value}</strong></div>)}</div>
      <svg viewBox="0 0 960 360" role="img" aria-label={zh ? "复权价格与成交量走势" : "Adjusted price and volume"} className="market-chart">
        <text x="12" y="25">{fmt(high)}</text><text x="12" y="245">{fmt(low)}</text>
        <polyline fill="none" stroke="#247061" strokeWidth="2.5" points={bars.map((b,i) => `${85 + i / Math.max(1,bars.length-1)*850},${240-(b.close-low)/Math.max(1e-9,high-low)*215}`).join(" ")}/>
        {bars.map((b,i) => <g key={b.session_date}><circle cx={85+i/Math.max(1,bars.length-1)*850} cy={240-(b.close-low)/Math.max(1e-9,high-low)*215} r="3" fill="transparent"><title>{b.session_date} · {fmt(b.close)}</title></circle>{b.volume != null && <rect x={85+i/Math.max(1,bars.length-1)*850} y={325-b.volume/maxVolume*55} width={Math.max(1,800/bars.length)} height={b.volume/maxVolume*55} fill="#9fbfb3"><title>{b.session_date} · {fmt(b.volume)}</title></rect>}</g>)}
        <text x="85" y="353">{bars[0].session_date}</text><text x="820" y="353">{last?.session_date}</text>
      </svg><p>{zh ? "下方柱图：数据源拆股调整成交量；缺失值不补零。" : "Lower bars: provider split-normalized volume; missing values are not filled."}</p>
      <details><summary>{zh ? "查看最近市场数据" : "Recent observations"}</summary><table><thead><tr><th>{zh ? "日期" : "Date"}</th><th>{zh ? "复权收盘" : "Adjusted close"}</th><th>{zh ? "成交量" : "Volume"}</th></tr></thead><tbody>{bars.slice(-10).reverse().map(b => <tr key={b.session_date}><td>{b.session_date}</td><td>{fmt(b.close)}</td><td>{fmt(b.volume)}</td></tr>)}</tbody></table></details></>}
    </section>
    <section className="market-panel"><h2>{zh ? "资产简介" : "About this asset"}</h2><p>{zh ? info?.summary_zh : info?.summary_en}</p><p>{zh ? info?.research_notes_zh : info?.research_notes_en}</p><dl className="market-stats">{Object.entries(info?.classification ?? {}).filter(([k,v]) => !k.startsWith("classification_") && v != null).map(([k,v]) => <div key={k}><dt>{k}</dt><dd>{String(v)}</dd></div>)}</dl>{info?.sources?.length ? <details><summary>{zh ? "资料来源" : "Profile sources"}</summary>{info.sources.map((s,i) => <p key={i}>{s.uri?.startsWith("https://") ? <a href={s.uri} target="_blank" rel="noreferrer">{s.label}</a> : s.label} {s.as_of}</p>)}</details> : null}</section>
  </div>;
}
