import { useQuery } from "@tanstack/react-query";
import { api, type FrameworkDraft } from "../api/client";

const frequencies: Record<string, string> = {daily: "日频", weekly: "周频", monthly: "月频"};
export function ExperimentConfigurationSummary({request, zh}: {request: FrameworkDraft; zh: boolean}) {
  const catalog = useQuery({queryKey: ["factor-catalog-capabilities"], queryFn: api.factorCapabilities, enabled: request.selection.schema_version === "v0.26.framework_experiment.v1", retry: false, staleTime: Infinity});
  const factorName = (key: string) => {const e = catalog.data?.catalog?.entries.find(e => e.factor_id === key); return e ? (zh ? e.name.zh : e.name.en) : key;};
  const pools = useQuery({queryKey: ["current", "asset-pools", "research_backtest"], queryFn: () => api.assetPools("research_backtest"), retry: false});
  const poolName = (key: string) => pools.data?.items.find(p => p.activation_channel === key)?.display_name ?? key;
  const modelName = (key: string) => ({single_signal_identity: zh ? "单因子模型" : "Single signal", flat_equal_weight_mean: zh ? "因子等权平均" : "Equal-weight mean"}[key] ?? key);
  const outputName = (key: string) => ({same_security_identity: zh ? "按相同资产身份评分" : "Same asset", single_subject: zh ? "单一来源资产信号" : "Single subject", equal_weight_mean: zh ? "来源资产信号等权平均" : "Equal-weight subjects"}[key] ?? key);
  const {investment, branches} = request.selection;
  const subjects = (s: typeof investment.selection) => s.mode === "all_pool" ? (zh ? "全部池内资产" : "All pool assets") : s.subject_keys.map(k => k.split(":").at(-1)?.toUpperCase()).join(", ");
  return <section className="experiment-configuration-summary" aria-label={zh ? "上游配置总览" : "Configuration summary"}>
    <h2>{zh ? "上游配置总览" : "Configuration summary"}</h2>
    <p>{zh ? "请求日期区间：" : "Requested dates: "}{request.start ?? (zh ? "最早合法日期" : "Earliest legal date")} → {request.end ?? (zh ? "最新共同可用日期" : "Latest common date")}{zh ? "；休市日向区间内的交易日对齐，以编译后的实际交易区间为准。" : "; non-trading dates align inward to sessions shown in the compiled interval."}</p>
    <p><strong>{zh ? "投资资产池：" : "Investments: "}</strong>{poolName(investment.activation_channel) || (zh ? "尚未选择" : "Not selected")} · {subjects(investment.selection)}</p>
    <div className="framework-grid">{branches.map(b => <article className="framework-notice" key={b.framework}>
      <h3>{b.framework === "timing" ? (zh ? "择时策略" : "Timing") : (zh ? "横截面策略" : "Cross-sectional")}</h3>
      <p>{b.frequencies.map(f => zh ? frequencies[f] : f).join(" / ")} · {b.framework === "cross_sectional" ? `Top-K: ${b.top_k}` : `${zh ? "触发后总仓位" : "Triggered exposure"}: ${b.triggered_target_exposure_percent}%`}</p>
      {b.framework === "cross_sectional" && <p>{zh ? "持仓缓冲：" : "Holding buffer: "}{b.holding_buffer_rank == null ? (zh ? "关闭" : "Off") : (zh ? `原入选资产保留至第 ${b.holding_buffer_rank} 名` : `Retain selections through rank ${b.holding_buffer_rank}`)}</p>}
      {"sources" in b.signals ? b.signals.sources.map(s => <div key={s.source_key}><strong>{zh ? "信号来源：" : "Signal source: "}</strong>{poolName(s.activation_channel)} · {subjects(s.selection)}
        <ul>{b.signals.factors.filter(f => "source_key" in f && f.source_key === s.source_key).map(f => <li key={f.signal_key}>{"definition_id" in f ? f.definition_id : f.factor_id} · {f.transforms.length ? f.transforms.map(t => t.transform).join(" → ") : (zh ? "原始因子" : "Raw factor")}</li>)}</ul>
      </div>) : <ul>{b.signals.factors.map(f => <li key={f.signal_key}>{factorName(f.factor_id)} · {f.transforms.map(t => t.transform).join(" → ") || (zh ? "原始值" : "Raw")}</li>)}</ul>}
      <p>{zh ? "聚合模型：" : "Model: "}{modelName(b.signals.model.family_key)}</p>
      <p>{zh ? "参数预设 / 训练预设 / 收益标签：" : "Parameters / training / target: "}{[b.signals.model.parameter_preset_key, b.signals.model.training_preset_key, b.signals.model.target_key].map(x => x ?? "—").join(" / ")}</p>
      <p>{zh ? "输出映射：" : "Output mapping: "}{typeof b.signals.output === "string" ? ({investment_security: zh ? "投资资产评分" : "Investment scores", market_scalar: zh ? "市场择时信号" : "Market timing", equal_weight_analysis_assets: zh ? "投资资产等权平均" : "Investment mean"}[b.signals.output]) : outputName(b.signals.output.method)}</p>
      {b.framework === "timing" && <p>{zh ? "进入 / 退出风险分位：" : "Entry / exit percentile: "}{String(b.rule.entry_percentile)} / {String(b.rule.exit_percentile)} · {zh ? "参考观察数：" : "Reference observations: "}{b.rule.minimum_reference_observations} · {Number(b.rule.risk_map) === 1 ? (zh ? "高信号为高风险" : "High signal means high risk") : (zh ? "低信号为高风险" : "Low signal means high risk")}</p>}
    </article>)}</div>
    <p>{zh ? "单边成本：10 / 20 bps；各策略频率组合分别回测。" : "Costs: 10 / 20 bps per side; each frequency combination runs separately."}</p>
    <details><summary>{zh ? "完整配置参数" : "Complete configuration"}</summary><pre style={{whiteSpace: "pre-wrap", overflowWrap: "anywhere"}}>{JSON.stringify(request, null, 2)}</pre></details>
  </section>;
}
