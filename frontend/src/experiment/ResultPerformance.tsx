import type { CurrentExperimentResult } from "../api/client";

type ResultBranch = CurrentExperimentResult["branches"][number];
export type Performance = Pick<ResultBranch, "windows" | "series" | "execution_stats" | "quality_status" | "total_path_points" | "returned_path_points">;
type ResultPoint = ResultBranch["series"][number];
const ratio = (value: number | null | undefined) => value == null ? "—" : `${(value * 100).toFixed(2)}%`;
const decimal = (value: number | null | undefined) => value == null ? "—" : value.toFixed(3);

export function ResultPerformance({ branch, chinese }: { branch: Performance; chinese: boolean }) {
  const full = branch.windows.find((window) => window.window_key === "full_history");
  const finalPoint = branch.series.at(-1);
  const unavailableMetrics = branch.windows.flatMap((window) => (window.metrics ?? [])
    .filter((metric) => metric.value == null && metric.reason_code)
    .map((metric) => ({ windowKey: window.window_key, ...metric })));
  return <section className="experiment-result-detail">
    <div className="result-metric-grid">
      <SessionMetric label="CAGR" value={ratio(sessionMetric(full, "strategy", "cagr"))} />
      <SessionMetric label={chinese ? "基准年化" : "Benchmark CAGR"} value={ratio(sessionMetric(full, "benchmark", "cagr"))} />
      <SessionMetric label={chinese ? "相对年化" : "Relative CAGR"} value={ratio(sessionMetric(full, "relative", "cagr_spread"))} />
      <SessionMetric label="Sharpe" value={decimal(sessionMetric(full, "strategy", "sharpe_ratio"))} />
      <SessionMetric label={chinese ? "最大回撤" : "Maximum drawdown"} value={ratio(sessionMetric(full, "strategy", "maximum_drawdown"))} />
      <SessionMetric label={chinese ? "期末净值" : "Terminal NAV"} value={decimal(finalPoint?.net_nav)} />
    </div>
    <ResultCharts branch={branch} chinese={chinese} />
    <div className="experiment-result-execution">
      <span>{branch.execution_stats.session_count.toLocaleString()} {chinese ? "个交易日" : "sessions"}</span>
      <span>{branch.execution_stats.decision_count.toLocaleString()} {chinese ? "次决策" : "decisions"}</span>
      <span>{branch.execution_stats.trade_count.toLocaleString()} {chinese ? "笔成交" : "trades"}</span>
      <span>{branch.execution_stats.unique_traded_security_count.toLocaleString()} {chinese ? "只成交资产" : "traded securities"}</span>
      <span>{branch.returned_path_points.toLocaleString()} / {branch.total_path_points.toLocaleString()} {chinese ? "个曲线点" : "path points"}</span>
      <span>{chinese ? "输入面板" : "input panel"}: {branch.execution_stats.input_panel_reused ? (chinese ? "复用" : "reused") : (chinese ? "新建" : "fresh")}</span>
      <span>{chinese ? "毛收益路径" : "gross path"}: {branch.execution_stats.gross_path_reused ? (chinese ? "复用" : "reused") : (chinese ? "新建" : "fresh")}</span>
    </div>
    <ResultWindows branch={branch} chinese={chinese} />
    {unavailableMetrics.length ? <details className="experiment-metric-notices">
      <summary>{chinese ? "未定义指标原因" : "Undefined metric reasons"}</summary>
      {unavailableMetrics.map((metric) => <p key={`${metric.windowKey}-${metric.scope}-${metric.metric_key}`}>
        <strong>{metric.windowKey} · {metric.scope}.{metric.metric_key}</strong>
        <span>{metric.reason_code === "zero_excess_volatility" ? (chinese ? "超额收益波动为零，夏普无定义" : "Zero excess-return volatility; Sharpe is undefined") : metric.reason_code}</span>
      </p>)}
    </details> : null}
  </section>;
}

function ResultCharts({ branch, chinese }: { branch: Performance; chinese: boolean }) {
  const navValues = branch.series.flatMap((point) => [
    point.net_nav,
    point.gross_nav,
    point.benchmark_nav,
  ]);
  const navRange: [number, number] = [Math.min(...navValues), Math.max(...navValues)];
  const drawdownRange: [number, number] = [
    Math.min(...branch.series.map((point) => point.drawdown)),
    0,
  ];
  return <div className="experiment-chart-grid">
    <figure className="experiment-chart result-nav-chart">
      <figcaption><strong>{chinese ? "净值路径" : "NAV path"}</strong>
        <span className="result-chart-legend"><span className="legend-net">{chinese ? "净值" : "Net"}</span><span className="legend-gross">{chinese ? "毛值" : "Gross"}</span><span className="legend-benchmark">{chinese ? "基准" : "Benchmark"}</span></span></figcaption>
      <svg viewBox="0 0 100 48" role="img" aria-label={chinese ? "净值、毛值和基准净值曲线" : "Net, gross and benchmark NAV paths"}>
        <polyline points={chartPoints(branch.series, (point) => point.net_nav, navRange)} />
        <polyline className="series-1" points={chartPoints(branch.series, (point) => point.benchmark_nav, navRange)} />
        <polyline className="series-2" points={chartPoints(branch.series, (point) => point.gross_nav, navRange)} />
      </svg>
      <footer><span>{branch.series[0].session_date}</span><span>{branch.series.at(-1)?.session_date}</span></footer>
    </figure>
    <figure className="experiment-chart result-drawdown-chart">
      <figcaption><strong>{chinese ? "净值回撤" : "Net drawdown"}</strong>
        <span>{ratio(drawdownRange[0])}</span></figcaption>
      <svg viewBox="0 0 100 48" role="img" aria-label={chinese ? "净值回撤曲线" : "Net drawdown path"}>
        <polyline points={chartPoints(branch.series, (point) => point.drawdown, drawdownRange)} />
      </svg>
      <footer><span>{branch.series[0].session_date}</span><span>{branch.series.at(-1)?.session_date}</span></footer>
    </figure>
  </div>;
}

function chartPoints(
  series: ResultPoint[],
  value: (point: ResultPoint) => number,
  [minimum, maximum]: [number, number],
) {
  const span = maximum - minimum || 1;
  const firstTime = Date.parse(series[0].session_date);
  const horizontal = Math.max(1, Date.parse(series.at(-1)?.session_date ?? "") - firstTime);
  return series.map((point) => {
    const x = (Date.parse(point.session_date) - firstTime) / horizontal * 100;
    const y = 4 + (maximum - value(point)) / span * 40;
    return `${x.toFixed(3)},${y.toFixed(3)}`;
  }).join(" ");
}

function ResultWindows({ branch, chinese }: { branch: Performance; chinese: boolean }) {
  const labels: Record<string, [string, string]> = {
    full_history: ["全区间", "Full history"],
    trailing_10_years: ["近 10 年", "Trailing 10 years"],
    trailing_4_years: ["近 4 年", "Trailing 4 years"],
    trailing_1_year: ["近 1 年", "Trailing 1 year"],
  };
  return <section className="experiment-result-windows">
    <h4>{chinese ? "评价窗口" : "Evaluation windows"}</h4>
    <div>{branch.windows.map((window) => <article key={window.window_key}
      className={window.availability_status}>
      <header><strong>{labels[window.window_key]?.[chinese ? 0 : 1] ?? window.window_key}</strong>
        <span>{window.availability_status === "eligible"
          ? `${window.observation_count.toLocaleString()} ${chinese ? "个观测" : "observations"}`
          : (chinese ? "不可评价" : "excluded")}</span></header>
      <p>{window.resolved_start ?? window.requested_start} → {window.resolved_end ?? window.requested_end}</p>
      {window.availability_status === "eligible" ? <div className="result-window-metrics">
        <SessionMetric label="CAGR" value={ratio(sessionMetric(window, "strategy", "cagr"))} />
        <SessionMetric label={chinese ? "基准年化" : "Benchmark CAGR"} value={ratio(sessionMetric(window, "benchmark", "cagr"))} />
        <SessionMetric label={chinese ? "相对年化" : "Relative CAGR"} value={ratio(sessionMetric(window, "relative", "cagr_spread"))} />
        <SessionMetric label="Sharpe" value={decimal(sessionMetric(window, "strategy", "sharpe_ratio"))} />
        <SessionMetric label={chinese ? "最大回撤" : "Max drawdown"} value={ratio(sessionMetric(window, "strategy", "maximum_drawdown"))} />
      </div> : <p>{(window.exclusion_reason === "insufficient_history" ? (chinese ? "历史长度不足以覆盖本窗口" : "Insufficient history for this window") : window.exclusion_reason) ?? (chinese ? "观测不足" : "Insufficient observations")}</p>}
    </article>)}</div>
  </section>;
}

export function sessionMetric(
  window: CurrentExperimentResult["branches"][number]["windows"][number] | undefined,
  scope: "strategy" | "benchmark" | "relative",
  metricKey: "cagr" | "cagr_spread" | "sharpe_ratio" | "maximum_drawdown",
) {
  return window?.metrics?.find((metric) => metric.scope === scope && metric.metric_key === metricKey)?.value ?? null;
}

function SessionMetric({ label, value }: { label: string; value: string }) {
  return <div><span>{label}</span><strong>{value}</strong></div>;
}
