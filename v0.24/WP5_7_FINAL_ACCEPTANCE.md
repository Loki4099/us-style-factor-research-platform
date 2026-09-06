# MigratoryBird v0.24 — WP5.7 最终验收与旧代码清退

状态：**通过。WP5.0—WP5.7 已闭环，v0.24 只有一条可达研究实验运行链。**

## 1. 七项正确性红线

WP5.0 冻结的七个案例均已绑定到新引擎行为测试并通过：

1. 观察日冻结 label cohort，合法结果可以跨 membership exit；
2. Backtest 消费策略声明的边界同分 fractional slots，不重新 Top-K；
3. half-K buffer 使用实际成交持仓，未成交旧目标不获得 incumbent 权利；
4. Strategy 与 SPY 从首次决策收盘的 NAV=1 基线开始；
5. Sharpe 与 reserve 使用区间开始时可知的 DGS3MO 和 ACT/365 单利；
6. 编译期 `cell_request_id` 与晚绑定 `experiment_run_id` 分离；
7. 单分支失败只阻断后代，兄弟结果保留，任务为 incomplete 且禁止 Product 晋升。

本轮发现并补齐了第 3 项原先缺少的新引擎专项回归测试。最终七个案例为
`7 passed`，不再借用旧 `strategy.topk` 测试代表新运行语义。

## 2. 最终性能

冻结工作负载仍为同机、同 PostgreSQL、`full_cycle_2007`、Ridge、weekly/monthly、
10/20 bps 四分支。WP5.6 的三个 fresh worker 作为 WP5.7 最终性能证据：

| 指标 | WP5.0 基线 | WP5 最终值 | 改善 |
|---|---:|---:|---:|
| 冷运行总计 | 201.885 s | 38.489 s 中位数 | 80.94% |
| Strategy + Backtest + Evaluation | 80.171 s | 6.509 s | 91.88% |
| exact repeat | 3.429 s | 0.622 s | 81.86% |

三个 fresh worker 的 Plan、Result 和四个最终 Run ID 完全一致。每一个冻结阶段都没有
超过基线 10% 的回退；总耗时、尾段和 exact repeat 同时通过 WP5.0 门槛。最终身份为：

- Plan fingerprint：`191b5bbc701c89776c214630cfa934a2adddda1f9b405b2065e57502b0e4e1b1`；
- Result fingerprint：`0ada739d380b3900ccc9105eee4dde7f7578015cba6a90a55ba38b16a1d54d9c`。

## 3. 唯一运行链与清退

运行清单现在同时解析 Python 静态 import 和 v0.24 注册表中的动态模型 adapter。现役研究闭包只包含：

- Experiment：编译、会话、任务运行、日程、执行约束、Backtest、Evaluation；
- Model：唯一列式 daily runtime，以及 OLS/Ridge/RF/LightGBM/XGBoost 数值 adapter；
- Strategy：唯一 Target runtime 与 RSP/SPY63 defense；
- Runtime boundary：current state 与训练模型共同数据结构。

永久删除了 8 个没有生产调用者的旧实现：旧 benchmark、compare/comparison、ranking、
processing diagnostics、strategy calculator 与 product service；同时删除它们的 5 份专属旧测试。
最终清单将 4 个注册表动态 adapter 正确列为现役，避免为了静态“不可达”而误删当前模型。
最初会误分类这些 adapter 的审计报告也已删除，没有作为另一份 v0.24 清单保留。

仍存在的旧 Product/Ops 模块不在 API/CLI 导入闭包，也不是另一条实验运行路径。它们按既有边界留给
专门的 Product 重建工作包处理；WP5.7 没有借清理研究引擎之名越界改写尚未实现的产品运行系统。

## 4. 最终验证

- Python unit：346 passed；
- WP5.0 七项专项：7 passed；
- PostgreSQL `style_rotation_v024_test` 从受控 reset 到唯一迁移与数据/因子基线：1 passed；
- 前端 TypeScript production build、ESLint、2 files / 6 tests：通过；
- Ruff 全树：通过；
- strict mypy（当前 API 活跃闭包与 WP5.7 验收脚本）：通过；
- v0.24 契约 release 与组件 SHA-256：通过；
- `git diff --check`：通过。

权威机器证据：

- `reports/v0.24/wp5-7-final-acceptance.v0.24.json`，SHA-256
  `E375F0CEC6F2BE3C9A827F5DAB02689B920A08E36EF7A4E3C8EA5D95DD3F28E6`；
- `reports/v0.24/wp5-7-runtime-inventory-after.v0.24.json`，SHA-256
  `5F2C071CF5EC158C47A81AC55111682BBEFE1848C8B23A7581988C3CF45F78B7`。

可用 `scripts/accept_v024_wp5_final.py` 重跑最终正确性、证据、性能阈值、动态模块和清退门禁。
