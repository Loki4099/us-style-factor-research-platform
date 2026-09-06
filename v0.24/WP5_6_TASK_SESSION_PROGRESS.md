# MigratoryBird v0.24 — WP5.6 任务、会话与进度总优化

状态：**完成。** 本工作包只收口实验任务编排、会话状态、进度语义和最终身份；没有修改
资产、因子、信号、模型、策略、回测或评价公式。

## 1. 最终运行身份晚绑定

- 编译阶段的分支只生成 `cell_request_id`，不再提前伪造 `experiment_run_id`。
- 成本无关的 Strategy Target 继续排除 cell、Experiment Run 和成本字段；10/20 bps
  分支共享同一个精确 `strategy_target_id`。
- `experiment_run_id` 只在因子 revision、信号指纹、训练上下文、模型分数、策略目标、
  日程、窗口、基准、成本、DGS3MO 与生命周期证据全部解析后生成。
- 运行时逐字段核对契约声明的 17 个身份字段，缺失或额外字段都会 fail closed。
- 三个 fresh worker 得到相同的四个最终 Run ID。新的 Plan fingerprint 为
  `191b5bbc701c89776c214630cfa934a2adddda1f9b405b2065e57502b0e4e1b1`；它取代
  WP5.5 仍把最终 Run ID 放在编译分支中的旧 Plan fingerprint。

## 2. 分支失败隔离与 incomplete

- 模型、日程、策略目标、回测和评价阶段按依赖关系记录分支失败；一个分支失败只阻断
  它的后代，独立兄弟继续。
- 任务新增 `incomplete` 终态。成功 cells 与结构化 branch failures 同时保留到当前浏览器
  会话结束。
- 每条失败记录包含 compile cell、可用时的最终 Run ID、失败阶段、被阻断的后续阶段、
  错误类型、摘要和时间。
- `completed + 无失败分支` 才允许 Product 晋升；`incomplete` 始终禁止晋升。
- 故障注入测试让 monthly/20bps 在 Backtest 失败，另外三个结果仍可读取，失败分支只阻断
  Evaluation，任务正确标记 incomplete。

## 3. 会话与进度

- 输入解析到 Strategy Target 的共享阶段只发布任务级事件，此时
  `experiment_run_id=null`，不会用 compile cell 冒充最终运行身份。
- 最终身份生成后，Backtest/Evaluation 才发布 Run 级成功或失败事件。
- 前端把 `incomplete` 视为终态：停止轮询，继续载入成功结果，显示失败分支摘要和禁止
  Product 晋升的原因。
- 页面导航仍只保存任务 ID；GET 状态不会改变 revision，离开再返回会恢复同一后台任务。
  只有显式“释放本次会话”才删除任务及其任务级缓存。
- 四分支冷任务从过去约 170 次 revision 降到 52，事件数为 50；exact repeat 为 48 次
  revision、46 条事件。

## 4. 最终性能验收

同一 PostgreSQL、`full_cycle_2007`、Ridge、weekly/monthly、10/20 bps 四分支：

| 指标 | WP5.0 基线 | WP5.6 三个 fresh worker 中位数 |
|---|---:|---:|
| 冷运行总计 | 201.885 s | 38.489 s |
| Strategy + Backtest + Evaluation | 80.171 s | 6.509 s |
| exact repeat | 3.429 s | 0.622 s |

三个 fresh worker 的冷运行分别为 39.120 s、38.030 s、38.489 s，Plan、Result 和四个最终
Run ID 全部一致。最终 Result fingerprint 为
`0ada739d380b3900ccc9105eee4dde7f7578015cba6a90a55ba38b16a1d54d9c`。

权威机器证据位于
`reports/v0.24/wp5-6-task-session-progress.v0.24.json`，SHA-256 为
`FE9B384E568CADA0D361D96FAAF5F1384F87BBAF677C1A0A8B282B70CE4F9FA3`，可用
`scripts/accept_v024_task_session_progress.py` 重现。

## 5. 验证

- 362 个 unit tests 通过，包括晚绑定身份、单分支失败隔离、会话保留与 API 投影。
- PostgreSQL v0.24 数据库基线 integration test 通过。
- 前端 TypeScript、ESLint 和 Vitest 通过；OpenAPI 客户端已重新生成。
- 修改范围 Ruff 与 mypy 通过；当前 v0.24 契约发布与补丁完整性门禁在最终收尾中执行。
