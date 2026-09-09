# WP3.6 API 与最小前端接入

状态：**WP3.6 与旧研究链清退均已完成；v0.24 研究运行已通过最终验收。产品运行仍按计划 fail closed。**

## 1. 已完成：WP3.6.0

- API 只接受后端编译产生的 `compiled_experiment_id`，不接受浏览器自行拼装
  `ExperimentPlan`，防止客户端伪造资产池修订、质量门、时间窗口或上游身份。
- `ExperimentTaskControl` 在进程内持有编译计划、actor ownership 和提交幂等关系；同一
  actor 与 idempotency key 只对应一个任务，跨 actor 查询表现为 not found。
- API 已提供提交、状态、取消和终态释放四个薄接口。状态响应只返回任务与阶段进度，不暴露
  DataFrame、模型对象或完整实验结果。
- 调度器 snapshot 增加单调递增的 `revision`，阶段事件或任务状态变化都会推进 revision。
- 前端把当前 `task_id` 存入 `sessionStorage`。实验页卸载后后台任务不受影响；同一浏览器会话
  返回实验页时，从后端恢复同一任务并继续轮询。
- 旧 `launch_batch`、`graph_suite` 和排序参数不再被当成 v0.24 运行身份；新导航只在进入实验页
  时恢复 `experiment_task`。

## 2. 已完成：WP3.6.1

- 新增浏览器会话草稿结构，可表达一个 Asset Pool、多个 Signal、多个 Model、多个 Strategy，
  并允许同一 Strategy 同时选择 weekly/monthly。草稿只存在 `sessionStorage`，不写数据库。
- 浏览器只能提交高层选择和选择项之间的临时引用；不能提交 Asset Pool revision、Dataset revision、
  日期、模型成员身份、策略成员身份、运行 ID 或成本分支。
- `POST /api/v2/current/experiment-window-choices` 从当前通过质量门的研究 Asset Pool、冻结 Registry
  和实际交易日历生成唯一 opaque window choice。任何年份都不是固定边界；暖机起点、Factor
  ready、Model prediction、首末决策/执行日和结果终点全部由后端解析。
- `POST /api/v2/current/experiment-compilations` 会重新解析当前 Asset Pool 和窗口；Pool head、选择或
  窗口发生变化时，旧 choice 直接以 stale conflict 拒绝，不静默平移日期。
- 编译器校验 Factor 输入角色、Signal 变换、Model 输入/Target/训练预设、Strategy/Preset/Schedule、
  资产类型和 Defense formal eligibility；随后生成唯一成员身份和 `ExperimentPlan`。
- `GET /api/v2/current/research-methods` 必须携带一个 `activation_channel`。API 从当前数据库发布解析
  市场、资产类型、币种、日历、Universe 和唯一实验环境，只返回与该资产池相容的 Strategy、Preset
  与 Defense。前端不再从资产池或策略名称猜测类型；编译器仍会独立复核并拒绝跨池证券与错配方法。
- 10bps 主成本与 20bps 压力成本由后端自动展开。weekly/monthly 只在 Schedule 后分支，二者共享
  同一个 Factor、Signal 和日频 Model 请求；Ridge 不会因为选择两个频率而训练两次。
- 编译完成后直接注册到 `ExperimentTaskControl`，API 只把 `compiled_experiment_id` 和精简摘要返回
  浏览器，完整 Plan 不离开服务端进程。

## 3. 已完成：WP3.6.2

- Workspace 实验确认页已经停止调用旧 Graph Suite launch batch。启动动作现在严格按
  `browser draft -> backend window choice -> backend compilation -> idempotent task submission` 执行，
  成功后只保存并导航到新的 `experiment_task`。
- 监督模型沿用用户选择的有序 Factor Schema，并用显式 `signed_view(+1)` 建立不改变数值的 Signal
  输入；确定性模型沿用用户已经保存的 Signal transform document。Context Factor 必须显式
  broadcast。hierarchical model 的 dimension 只从 Factor taxonomy 读取，taxonomy 缺失时 fail closed。
- 所选 Target 与训练 Preset 会生成精确 Model 成员，所选 Model 与 Strategy/Preset 生成精确 Strategy
  成员；weekly/monthly 保持同一 Strategy 的 Schedule 轴，不回到旧的频率独立 Suite 编排。
- 提交幂等键按 `compiled_experiment_id` 保存在当前 `sessionStorage`，网络重试不会创建第二个任务。
  页面导航后继续通过原 task ID 恢复后端阶段进度。
- 新增 `GET /api/v2/current/experiment-tasks/{task_id}/result`。它只允许 owner 读取已完成任务，返回
  各 Schedule/Cost 分支的四窗口指标、执行统计和最多 2,000 个抽样净值点；模型对象、DataFrame、
  Factor/Signal 中间值与完整运行缓存不会跨 API 边界。
- 实验页在任务完成后自动读取上述只读结果，显示 weekly/monthly、10/20 bps、CAGR、SPY CAGR、
  超额 CAGR、Sharpe、最大回撤、期末净值与执行统计。用户显式 release 后，任务与结果一起从后端
  会话内存删除。

## 4. 当前边界

旧 Graph Draft、Graph Suite、launch batch、旧结果 publication、旧 Workspace 页面和对应 API
路由已经从当前代码与可达闭包删除。生产 API 现只装配 v0.24 Asset Pool、Factor、Signal、Model、
Strategy、Experiment 和会话任务控制；当前 API/CLI 导入闭包均无旧版本标记或兼容适配器。

产品页只显示 planned 状态，产品运行不可启动。隔离的旧产品模块不在当前入口闭包，本工作包没有为它们
打 v0.24 标签；它们将在 WP4 数据与因子流水线之后的独立产品工作包中，依据产品契约重建、替换或删除。

进程重启会清除编译计划、任务、进度和结果；这符合 v0.24 当前浏览器会话约束。普通页面导航、
React 组件卸载和重新挂载不会释放任务。只有用户对终态任务执行 release 才清除任务状态。

## 5. 后续顺序

WP3 已封板。WP4 固定为数据与因子流水线，不再向本运行框架补兼容入口；若发现契约语义错误，必须显式
重新开启契约治理。产品运行属于 WP4 之后的独立工作包。

## 6. 最终验收

- WP3.6 API 定向测试覆盖编译、提交、状态、取消、结果读取与释放；进行中任务读取结果返回明确
  conflict，完成结果的首尾净值点与抽样上限均有回归。
- 当前 Python 单元测试：322 passed；PostgreSQL v0.24 数据库基线集成测试：1 passed。
- 在当时的 PostgreSQL v0.24 基线上实测解析
  `research_us_stock_sp500_historical + Ridge + weekly/monthly`：解析到 Asset Pool
  `8184efa5-3deb-5461-8e5a-8c560ea65873`；该次验收显式选择 2007-01-03 至 2026-06-30（不是运行时
  固定边界），生成 1 个
  Signal、1 个共享日频 Model、weekly/monthly 与 10/20 bps 共 4 个结果分支，并成功读取结果和
  release 会话任务。完整证据见 `reports/v0.24/wp3-research-runtime-acceptance.v0.24.json`。
- 前端 TypeScript、ESLint、production build 通过；当前最小前端测试 2 files / 6 tests passed，覆盖
  草稿 session scope、提交身份以及离开实验页再返回后的 task ID 恢复。
- Ruff 全树通过；当前 v0.24 活跃运行闭包和验收脚本的 strict mypy 通过。完整入口清单见
  `reports/v0.24/wp3-current-runtime-inventory.v0.24.json`。
