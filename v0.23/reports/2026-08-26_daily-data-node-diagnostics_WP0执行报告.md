# 候鸟 v0.23 每日数据与算子诊断 WP0 执行报告

日期：2026-08-26  
结论：WP0 停机门通过，可以进入 WP-D1 与 WP-N1。

## 已冻结合同

- 每日数据可得性策略已版本化，指纹为 `4b3c45192624c5274da1d36a020488d24d3a3d095244cac50615c3314bdc6dc4`。
- 算子诊断范围、状态、存储与性能策略已版本化，指纹为 `11656286647efa7451be365bad89a359990c51f665a320b8fe22fd1645527d55`。
- Refresh cycle 与 generation 分离：正常重试复用 generation，晚到修订和 reconciliation 创建唯一 successor。
- 诊断 Job 状态与 API availability 状态分离；诊断是 accepted Result 的只读旁路。
- 每日 logical revision、consumer materialization 与 Dataset Gate 保持三种不同身份。

## 只读基线

- 当前 Alembic head：`20260826_161_v023_p00_defense`。
- exact20 ETF canonical v3：2004-12-31 至 2026-06-30，共 108,140 行。
- stock canonical v5：2004-12-31 至 2026-06-30，共 3,034,078 行。
- 两个正式 Dataset Gate 的观测截止日均为 2026-06-30。
- Product 当前有 2 个 enrollment、0 个 decision，schedule 截止 2026-12-31。
- 旧 element diagnostic 共 170 条，只作为数学口径参考，不复用为节点诊断存储。

## 因子构造基线

- 215 个定义、53 个算子全部能够构造图。
- 按定义投影共有 1,336 个节点和 1,358 条边；去重后为 527 个 semantic node。
- 453 个 unique node 具备某类诊断资格，415 个属于 meaningful checkpoint。

## 验证结果

- 原有 Python 代表测试：47 passed。
- 前端测试：77 passed、21 skipped。
- 新 WP0 合同测试：7 passed。
- 全仓 `src/style_rotation` Mypy：368 个源文件、0 error。
- 本轮相关 Ruff：0 error。

完整机器可读证据见 `v0.23/evidence/daily_data_node_diagnostics_wp0_baseline.20260826.json`。
