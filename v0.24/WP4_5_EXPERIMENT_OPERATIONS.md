# MigratoryBird v0.24 — WP4.5 实验调度、进度、取消、重试与诊断

状态：**实现完成；继续使用唯一 API 进程内的串行研究任务通道，不新增旧式 worker、Suite 或实验持久化表。**

WP4.5 将 WP4.4 已定位的输入装载瓶颈接入当前会话任务生命周期。实验草稿、中间状态、模型和结果
仍只在当前服务进程与浏览器会话中存在；离开实验页面不会删除任务，显式释放或服务进程结束后不会
留下永久实验历史。Product 的长期证据仍只能通过后续独立的原子晋升产生。

## 1. 精确 Run Input 复用

- `RunContextService` 以完整 `run_context_id` 为唯一缓存键；频率、日期捷径或“相似资产池”不能命中。
- 缓存对象是已经通过 Asset Pool 重钉、质量门和窗口裁剪的完整不可变输入 bundle。失败或取消时的
  半成品不会进入缓存。
- 首次装载使用线程安全的 single-flight 边界；相同身份不会并行构造两份可变输入。
- 缓存采用有界 LRU。串行执行通道默认只保留一个大型 bundle，可由
  `STYLE_ROTATION_EXPERIMENT_INPUT_CACHE_MAXIMUM_BUNDLES` 在 1–4 之间配置。
- API 会话显式释放任务时，同时驱逐该任务的 Run Input；它不是永久数据层，也不是新的 Dataset
  publication。
- 输入阶段按已绑定 dataset role 报告进度。当前真实研究池为 5 个 role，页面可见 `0/5` 至 `5/5`，
  不再以一个无法解释的长时间 `0/1` 掩盖输入装载。

## 2. 唯一任务状态机

- 仍只有一个 `ExperimentTaskScheduler` 和一个串行执行 lane；没有恢复旧数据库队列、研究 worker、
  Suite 或并发写入路径。
- `task_id`、actor ownership、提交幂等键和服务端编译计划保持不变。重试只能再次运行服务端保存的
  同一 `ExperimentPlan`，客户端不能在重试时替换输入、参数或 lineage。
- Snapshot 新增尝试次数、最大尝试数、取消请求状态、结构化失败、尝试历史和阶段诊断；每次状态、
  进度或取消请求仍推进单调 `revision`。
- 默认最多两次真实执行，可配置范围为 1–3。重试由
  `POST /api/v2/current/experiment-tasks/{task_id}/retry` 显式触发，不进行不可见的无限自动重跑。

## 3. 失败与重试规则

- 连接、超时、I/O、SQLAlchemy/psycopg 类基础设施故障标记为 `infrastructure`，在次数预算内允许重试。
- 数据/契约校验失败标记为 `contract_validation`；普通运行逻辑错误和未知内部错误也不可重试。
  monthly 输入矛盾之类的确定性错误因此不会通过重复执行被掩盖。
- 结构化失败记录失败阶段、最后完成阶段、原始异常类型、公开摘要和发生时间；API 继续过滤 traceback
  与本地路径。
- 取消请求会立即写入 snapshot。尚未开始的 Future 可直接取消；运行中的任务在当前计算单元结束后的
  下一安全边界停止。被取消任务可以在剩余次数预算内重新运行同一计划。

## 4. 用户可见诊断

- 状态 API 返回每个已进入阶段的开始时间、更新时间、耗时、完成单元、总单元和状态。
- 实验页主进度条纳入当前阶段的单元比例，并显示当前阶段耗时、尝试次数和 revision。
- 页面提供可展开的“阶段诊断”，可直接区分输入装载、模型训练、策略目标、回测或评价耗时；任务完成
  后还会显示输入 bundle 是冷装载还是精确复用。
- 页面明确显示“正在安全取消”、失败类别、失败阶段与最后完成阶段；只有后端判定可重试时才显示
  “重试同一实验”。导航与 sessionStorage 恢复语义没有改变。

## 5. 验收证据

- 全量 Python unit tests：344 passed；
- PostgreSQL v0.24 baseline integration：1 passed；
- 前端 TypeScript、ESLint、生产构建通过；Vitest：2 files / 6 tests passed；
- Ruff 与 mypy 定向检查通过；
- 基础设施故障与契约失败故障注入验证：前者只允许一次有界重试并复用同一计划指纹，后者拒绝重试；
- 真实证据位于 `reports/v0.24/wp4-experiment-operations.v0.24.json`。

真实验收连续运行同一服务端编译的 2007-01-03 至 2026-06-30 Ridge 实验，覆盖 weekly/monthly 与
10/20 bps 四分支：

| 运行 | 完整耗时 | 输入 bundle | 输入装载诊断 | 结果 |
|---|---:|---|---:|---|
| 首次冷运行 | 195.507 s | 未复用 | 96.597 s | 4 分支完成 |
| 同会话精确重跑 | 3.586 s | 精确复用 | 0.000607 s | 4 分支完成 |

第二轮 `resolve_inputs` 包含重新解析服务端上下文共 0.417 秒；Factor 0.328 秒，Signal 0.010 秒，
模型训练和评分命中精确上下文缓存为观测上的 0 秒，策略/回测/评价也复用相同合法结果。两轮
`plan_fingerprint` 均为
`e522d6b6623954ed7badb0fe18aa850ec00da64b1cdf28290dd06fffb270d7fa`。

该证据确认：此前约百秒的剩余瓶颈是候鸟对同一冻结输入的重复装载，不是 Ridge 本身，也不是
monthly 必然比 weekly 更慢。

全包 mypy 仍会扫描 18 个未进入当前 API 导入闭包的旧 Product/maintenance/consumer 文件，并报告
41 个旧模块缺失或旧结果接口错误。WP4.5 涉及的 8 个运行、API 与 Factor 文件已零错误；上述旧代码
债没有在本工作包中通过 ignore 隐藏，也没有为了追求一次全绿而越界重建 Product，应在对应模块的
唯一代码主线清退/重建工作包中处理。

## 6. WP4.6 边界

WP4.5 没有删除旧缓存或切换新的长期 Head。WP4.6 仍需完成新旧结果对比、激活判定、旧 Factor/Signal
缓存清退和 WP4 最终验收；若数值或 lineage 对比失败，应保持当前激活状态并 fail closed。
