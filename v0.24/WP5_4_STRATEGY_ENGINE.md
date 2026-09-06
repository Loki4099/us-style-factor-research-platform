# MigratoryBird v0.24 — WP5.4 策略与可执行目标优化

状态：**完成。** 本工作包优化 Decision Schedule 和 Strategy Target，
并把 half-K 缓冲、冻结持仓、执行递补与边界同分 slot 修正到已冻结的
v0.24 契约语义。没有修改模型分数、因子公式、调仓频率、成本参数或评价指标。

## 1. 问题定位

真实 `full_cycle_2007` 任务中：

- weekly 有 974 个决策、389,159 个完整候选行；
- monthly 有 224 个决策、89,401 个完整候选行；
- 旧 `_build_decision` 对每个决策创建多个 DataFrame，并对近 48 万个候选
  反复执行 `iterrows`，一次运行会创建约 50 万个临时 Pandas Series。
- 每个决策又在 Arrow string 列上单独 `isin`，并重复解析相同
  `security_sid` 为 UUID。
- Decision Schedule 虽有结果缓存，但查缓存之前仍重新复制、解析、
  分组整份交易日历，因此 exact repeat 仍要花约 3 秒采样日程。

性能剖析还暴露了三个正确性问题：

1. `experiment_run_id` 被放进 Strategy Target 身份和目标表，但 v0.24 契约明确
   禁止它进入成本无关的 Strategy Target。
2. half-K 留存缓冲使用“上次想买的 Target”，不是执行约束和生命周期
   结算后的“实际持仓”。
3. Strategy 已声明的边界同分 fractional slot 在执行时被重新等权化，
   没有真正消费声明的 positions。

## 2. 性能实现

- 排名、competition rank、half-K 分区和同分 slot 分配改为 NumPy 列数组；
  只在最终边界创建不可变候选/持仓对象。
- eligibility interval 一次投影到已冻结 schedule，不再对 974 个决策反复扫描
  全部资格记录。
- `security_sid` 文本/UUID 映射在任务内构造一次，不再为每个候选
  重复解析。
- Strategy Target 表按列批量构造，避免数十万个逐行 `dict`。
- 交易日历解析轴按精确 Run Context 缓存，weekly/monthly 和 exact repeat
  共用同一不可变日历轴。
- 新增 Strategy 统计：Score 验证、决策构造、目标表构造、决策数和行数。

## 3. 目标身份与可执行语义

Strategy Target 现在严格使用契约声明的八个身份字段：

`contract release + asset pool + score dataset + strategy/preset + schedule + window +
execution market binding + lifecycle evidence`。

- `cell_request_id`、`experiment_run_id` 和 `cost_profile_key` 不再进入 Target 身份。
- 同一 schedule 的 10/20 bps 分支共用同一 `strategy_target_id`、fingerprint
  和目标行；分支身份只在后续 Experiment Run/Backtest 边界绑定。
- 目标表主键改为 `strategy_target_id + decision_session + security_sid`，
  并显式带 `decision_schedule_id`。
- Strategy 以上次真正可执行的候选、冻结证据和 lifecycle settlement 维护
  实际持仓身份，half-K 只留存其中仍合法的资产。
- 无执行约束时，Backtest 直接消费 Strategy 声明的 positions 和 fractional
  slot shares；只有冻结/不可交易时才按已冻结候选优先级递补，不重排分数。
- Strategy、Schedule、Model 和 Run Input 缓存现在都随浏览器任务释放，
  不再让数十万行 Target 与候选对象长期滞留。

## 4. 验收

同一 PostgreSQL、同一 `full_cycle_2007` Ridge、weekly/monthly、10/20 bps 四分支：

| 指标 | WP5.3 冻结基线 | WP5.4 | 改善 |
|---|---:|---:|---:|
| Decision Schedule | 3.001 s | 1.437 s | 52.13% |
| Strategy Target | 28.604 s | 4.418 s | 84.55% |
| 冷运行总计 | 120.760 s | 88.244 s | 26.93% |
| exact repeat 整任务 | 4.171 s | 0.796 s | 80.92% |

单次冷运行已低于 WP5.0 设定的 90 秒追求目标，但 WP5 最终数值仍应以封板时
三个 fresh worker 的中位数为准。

- Plan fingerprint 保持
  `e522d6b6623954ed7badb0fe18aa850ec00da64b1cdf28290dd06fffb270d7fa`。
- 新的正式 Result fingerprint 为
  `7205d84e0cd475b9ac39da564820b31e7b70cf573bd31bb18fb21a6e9332ef78`，精确复跑一致。
- WP5.3 的 Result fingerprint
  `7d91d9d8021df26675854d36b30e9cf2496b868097dd2ddde71a43690fbafbe1`
  已退役；变化原因是它编入了契约禁止的分支 `experiment_run_id`，不能把错误身份
  为了“指纹不变”而继续保留。
- 359 个 unit tests 通过；PostgreSQL v0.24 baseline integration 1 个通过；
  Ruff、本轮源码/脚本 mypy 和 current contract release 验证通过。

权威机器证据位于 `reports/v0.24/wp5-4-strategy-engine.v0.24.json`，可通过
`scripts/accept_v024_strategy_engine.py` 重现。优化前的函数级剖析仅作问题定位证据，
不是另一套运行契约。

## 5. WP5.4 边界

WP5.4 已将 Strategy Target 降到 5 秒以内。当前最大的剩余冷运行成本是
Backtest 约 38.60 秒和 Evaluation 约 14.84 秒；它们应在后续工作包按各自的
会计和统计语义优化。
