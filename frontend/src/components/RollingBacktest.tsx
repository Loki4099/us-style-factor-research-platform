import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useTranslation } from "react-i18next";

type Result = { input_readiness?: string; inputs_current?: boolean; expected_market_session?: string; market_current?: boolean; coverage_start: string; coverage_end: string; paths: { unknown_status_sessions?: number; unknown_status_subjects?: string[]; cost_profile: string; latest_valuation?: { session_date: string; net_nav: number; reserve_weight: number; cash_receivable_weight?: number }; latest_holdings?: { security_sid: string; close_weight: number }[]; series: { session_date: string; net_nav: number }[] }[] };
export function RollingBacktest({ productKey }: { productKey: string }) {
  const [selectedPath, setSelectedPath] = useState(0);
  const zh = useTranslation().i18n.resolvedLanguage === "zh-CN";
  const query = useQuery<Result | null>({ queryKey: ["rolling-backtest", productKey], refetchInterval: 60_000,
    queryFn: async () => { const r = await fetch(`/api/v2/products/${encodeURIComponent(productKey)}/rolling-backtest`); if (r.status === 404) return null; if (!r.ok) throw new Error("Rolling backtest unavailable"); return r.json(); } });
  if (query.isError) return <p role="status">{zh ? "滚动回测暂不可读" : "Rolling backtest unavailable"}</p>;
  if (!query.data) return null;
  const data = query.data;
  const values = data.paths[selectedPath]?.series.map(row => row.net_nav) ?? [];
  const lo = Math.min(...values), span = Math.max(...values) - lo || 1;
  const points = values.map((v, i) => `${i * 720 / Math.max(1, values.length - 1)},${210 - (v - lo) * 210 / span}`).join(" ");
  return <section className="panel"><h3>{zh ? "持续更新的回测" : "Rolling backtest"}</h3><p>{data.coverage_start} — {data.coverage_end}</p>
    {data.input_readiness === "waiting" && <p role="status">{zh ? "数据发布尚未完成，当前展示最近完整回测。" : "Data publication is pending; showing the last complete backtest."}</p>}
    {data.inputs_current === false && data.input_readiness !== "waiting" && <p role="status">{zh ? "上游输入已有修订，当前展示上一版结果；更新状态和阻断原因请查看数据更新详情。" : "Inputs have changed. The previous result remains visible; see data update details for progress or blockers."}</p>}
    {data.market_current === false && data.inputs_current !== false && <p role="status">{zh ? `可计算数据尚未覆盖市场应更新日期 ${data.expected_market_session}；当前结果截至 ${data.coverage_end}。` : `Admitted data coverage is behind market date ${data.expected_market_session}; results end on ${data.coverage_end}.`}</p>}
    <label>{zh ? "成本场景" : "Cost profile"} <select value={selectedPath} onChange={event => setSelectedPath(Number(event.target.value))}>{data.paths.map((path, index) => <option key={index} value={index}>{path.cost_profile === "unrecorded" ? (zh ? "旧验证记录：成本标签未保存" : "Older validation record: cost label absent") : path.cost_profile}</option>)}</select></label>
    <p>{zh ? "按当前产品版本和统一资产数据重新计算；下方保留产品最初的研究证据。" : "Recomputed using the active product version and shared asset inputs. Original product evidence remains below."}</p>
    {data.paths[selectedPath]?.latest_valuation && <p>{zh ? "模拟持仓估值日" : "Simulated holdings valued through"}: {data.paths[selectedPath].latest_valuation!.session_date.slice(0, 10)} · {zh ? "持有资产数" : "Holdings"}: {data.paths[selectedPath].latest_holdings?.length ?? 0} · {zh ? "可用现金占比" : "Available cash weight"}: {(100 * data.paths[selectedPath].latest_valuation!.reserve_weight).toFixed(2)}% · {zh ? "待到账应收款（不可用于买入）" : "Receivables pending receipt (not spendable)"}: {(100 * (data.paths[selectedPath].latest_valuation!.cash_receivable_weight ?? 0)).toFixed(2)}%</p>}
    {!!data.paths[selectedPath]?.unknown_status_sessions && <p role="status">{zh ? `历史结果中有 ${data.paths[selectedPath].unknown_status_sessions} 个交易日的持仓缺少交易状态证据：相关订单被阻止，有效行情仍用于估值，缺报价时保留最后估值。这会影响回测结果，详见完整证据。` : `Holdings lack trading-status evidence on ${data.paths[selectedPath].unknown_status_sessions} sessions. Orders are blocked; available quotes value holdings, otherwise the last value is carried. This affects results; see full evidence.`}</p>}
    {values.length > 1 && <figure className="product-chart"><svg viewBox="0 0 720 210" role="img" aria-label={zh ? "滚动回测净值" : "Rolling backtest NAV"}><polyline points={points} /></svg></figure>}
  </section>;
}
