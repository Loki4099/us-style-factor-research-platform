# MigratoryBird v0.24 — WP5.5 回测执行与结果评价优化

状态：**完成。** 本工作包优化日频 Backtest 与 Evaluation，并补齐两项已经冻结、
但旧实现尚未真正满足的 v0.24 语义：首次决策收盘的财富 1 基线，以及 Sharpe 与
现金 reserve 共用的因果 DGS3MO ACT/365 单利区间。没有修改模型分数、策略目标、
持仓冻结规则、生命周期结算、交易成本水平、SPY 基准或评价指标清单。

## 1. 修改前诊断

函数级剖析确认耗时来自运行实现，而不是投资组合公式：

- weekly/monthly 两条成本中性路径共执行约 41.7 万次 Pandas 多级索引 `.at` 取价；
- 每个 10/20 bps 成本分支都把几十万完整候选对象重新 canonicalize，尽管成本分支
  实际共用同一个 Strategy Target 和 gross path；
- 每个评价窗口、每个交易日都用 DataFrame 条件筛选从头寻找最新可用 DGS3MO，
  形成重复的历史扫描；
- 旧路径从首次执行日开始，并在第一行立即计入交易和开盘到收盘收益，不符合已冻结的
  `decision-close baseline`；
- 旧 Sharpe 把年利率按固定一天复利近似，没有使用区间开始时可知利率与实际日历天数。

修改前函数级证据位于
`reports/v0.24/wp5-5-backtest-evaluation-before.v0.24.json`。其中 profiler 会放大
绝对耗时，因此性能验收仍以 WP5.4 未插桩实测作为正式对照。

## 2. Backtest 实现

- execution/benchmark market 在任务内一次规范化为按 Security 排序的 NumPy 日期与
  价格轴；日频循环用二分定位，不再进入 Pandas 多级索引。
- 成本中性 gross path 身份引用精确的 `strategy_target_id + target_fingerprint`，
  不再重新序列化完整 decisions。10/20 bps 只分别应用一次成本向量。
- 结果 session 从首次 `decision_session` 开始：第一行 strategy gross/net 与 SPY
  均精确为 1，成交额和成本均为 0；首次成交、成本和 open-to-close 收益从随后的
  `execution_session` 开始。
- 每一条 Backtest path 显式携带所消费的 `strategy_target_id`，并在结果门禁中校验。
- 原有冻结持仓、候选递补、fractional slot、生命周期结算、复权坐标和自融资预算校验
  保持不变。

## 3. Evaluation 实现

- DGS3MO 只规范化一次为按 `available_date, observation_date` 排序的不可变 NumPy 轴。
- 每个收益区间用 `searchsorted` 找到“区间开始时已经可知”的最后一条利率。
- 无风险区间收益统一为
  `annual_rate_percent / 100 * actual_calendar_days / 365`；基线行区间为零，
  跨周末和节假日使用实际日历天数。
- 数据未绑定继续发布原有 warning/reason；已绑定但超过冻结时效门则 fail closed。
- full-history、10y、4y、1y 的 carry-in、CAGR、Sharpe 和最大回撤定义未改变。

## 4. 性能验收

同一 PostgreSQL、同一 `full_cycle_2007` Ridge、weekly/monthly、10/20 bps 四分支：

| 指标 | WP5.4 冻结基线 | WP5.5 | 改善 |
|---|---:|---:|---:|
| Backtest | 38.603 s | 1.962 s | 94.92% |
| Evaluation | 14.839 s | 0.074 s | 99.50% |
| 冷运行总计 | 88.244 s | 37.764 s | 57.20% |
| exact repeat 整任务 | 0.796 s | 0.859 s | 均低于 5 秒门槛 |

- Plan fingerprint 保持
  `e522d6b6623954ed7badb0fe18aa850ec00da64b1cdf28290dd06fffb270d7fa`。
- 新的正式 Result fingerprint 为
  `9c6c081d10303696fbc34ee504d3375d0d597b2e3d9c0118c73bb41bf44a09e5`，精确复跑一致。
- WP5.4 的 Result fingerprint
  `7205d84e0cd475b9ac39da564820b31e7b70cf573bd31bb18fb21a6e9332ef78`
  已退役；变化来自首行基线和无风险区间的契约纠正，不是模型或策略漂移。
- 360 个 unit tests 通过；PostgreSQL v0.24 baseline integration 通过；Ruff、mypy、
  current contract release 和补丁完整性检查通过。

权威机器证据位于 `reports/v0.24/wp5-5-backtest-evaluation.v0.24.json`，可通过
`scripts/accept_v024_backtest_evaluation.py` 重现。

## 5. 任务生命周期与后续边界

Backtest 结果、gross path、价格轴、Evaluation 结果和利率轴现在都随浏览器任务释放，
不再跨已结束会话滞留。WP5.5 不处理实验编译/调度边界；late-bound Experiment Run
身份和单分支失败隔离仍属于后续运行编排收尾，而不是回测或评价计算的一部分。
