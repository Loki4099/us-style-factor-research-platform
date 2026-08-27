# 候鸟 v0.23 每日数据与算子诊断 RC 执行报告

> 执行日期：2026-08-26  
> 对应计划：`v0.23.daily-data-node-diagnostics.v1`  
> 结论：**exact20 ETF 与完整算子诊断 RC 通过；股票 Product RC 因缺少真实 current-membership evidence 保持阻断。**

## 1. 已完成范围

- 建立 DB-backed 日更 cycle、generation、lease、retry、状态与启动补跑合同。
- exact20 ETF 使用 Yahoo 原始响应留存、增量 overlap、后复权重建、内容寻址 revision、Logical Quality、Gate 与原子 channel activation。
- 同一通过 Gate 的精确物化同时激活 `research_consumable`、`product_consumable`、`export_consumable`，`logical_current` 不直接泄漏给研究消费者。
- current raw pricing 独立发布，不进入因子、回测或历史收益。
- DGS3MO 原始证据、canonical rate、截至目标交易日的 XNYS 日历切片和 reserve return 已纳入正常日更；同一目标可精确复用。
- 日更激活后自动运行 `ProductInputRefreshService.prepare_pending`；Product worker 以正式服务脚本启用。
- Construction snapshot、ProcessingNodeBundle、诊断队列、节点/边指标、API、因子页 overlay 与 ZIP 导出完成。
- 诊断为 accepted Result 的旁路；诊断失败不会改变实验状态。
- 修复跨 Dataset/Cohort 复用旧 aggregation work 与旧 OOF 的身份缺陷；复用必须匹配预测区间和当前 Factor 祖先。
- 修复 Ranking publication 在旧 `tainted` Artifact 后重复使用相同版本号的问题；successor 版本会同时考虑 lineage 中所有历史状态。
- Suite worker 的结构化错误序列化支持 `date` 等运行时值，不再因记录错误本身崩溃。

## 2. 正式数据身份

- logical current manifest：`ade3...`（134,325 行，目标 2026-08-25）。
- exact20 canonical Dataset：`2a97d3e5-4530-555f-82b0-b577aad1c9bf`。
- Dataset Gate：`c5d6d0f7-1116-5773-90d3-743919ec2624`。
- current Data Bundle v10：`63323031-01ea-5df0-b857-e907307fbee3`。
- DGS3MO canonical v5：Dataset `dce9d3f9-f17e-4d9c-9038-60ca620064bc`，Artifact `5eb1449e-025c-4c74-86ff-afb457d9b14d`。
- reserve return v6：Dataset `fc73d1ce-d828-45dc-9960-816803455cd4`，Artifact `10460bbe-383c-43b0-850f-dab74c157dba`。
- current pricing：20/20 exact20 资产在 2026-08-25 有新鲜 raw close。

## 3. 真实双频实验 RC

- launch batch：`9a2c0fd3-8f07-5375-801d-07e4e320c954`，状态 `completed`。
- weekly Suite：`56f9e4e1-306c-5efb-8c58-480ac7165a9f`，4/4 工作项完成。
- monthly Suite：`79849e11-9805-586b-a5e6-4ccb79ab004c`，4/4 工作项完成。
- weekly 首次新鲜 supervised aggregation：356.975 秒，峰值 RSS 481,464,320 bytes，输出 39,536 行。
- monthly 正确复用共享闭包；没有重复运行 weekly 的新鲜训练。
- 旧的 `aggregation_decision_date_coverage_mismatch` 未复现，weekly/monthly 均覆盖到 2026-08-25。

## 4. 算子诊断 RC

- 新双频结果共自动排入 12 个诊断任务，12/12 `completed`。
- 抽样 `qlib.v0_9_7.ROC60`：`availability=available`，3 个节点、3 条边，覆盖 2007-01-03 至 2026-08-25。
- 抽样 DiagnosticSet：`469aa17f-db7e-55ec-881d-b3c0389ea8f7`。
- ZIP 为 96,516 bytes，包含：
  - `manifest.json`
  - `node_summaries.json`
  - `edge_diagnostics.json`
  - `periodic_metrics.parquet`
- ZIP CRC 校验通过（`testzip=None`）。

## 5. 自动化验证

- 后端完整 unit suite：**1300 passed**，78.49 秒。
- 前端 Vitest：**77 passed，21 skipped**；11 个测试文件全部通过。
- 前端 TypeScript 与 Vite production build：通过。
- 本轮修改文件 ruff：通过。
- 本轮修改文件 mypy：通过。
- DGS3MO/reserve 同目标幂等复用：通过。
- migration 唯一 head：`20260826_165_v023_cohort_bounds`。

## 6. 未伪造完成的阻断项

### 股票 current-membership evidence

当前没有一份真实留存、包含 `source/as_of/available_at/fetched_at/reviewer` 的 SP500 current-membership snapshot。冻结计划明确禁止把 Yahoo 行情、当前可交易代码或前端勾选状态冒充历史/当前成员证据。因此：

- stock daily lane 与两个现有 stock Product 不宣称正式 RC 通过；
- 现有 Product schedule 仍止于 2026-12-31；
- successor schedule/enrollment 的生产激活必须与真实 membership successor、同 methodology Universe Ledger/History 一起验收；
- 在证据导入前保持 `stale_membership/awaiting_published_input` 比生成不可审计的仓位更安全。

该阻断不影响 exact20 ETF 日更、研究/导出、双频实验或算子诊断的已完成结论。计划总状态继续保持 frozen/partially delivered，不能按 Definition of Done 标记全量 completed。
