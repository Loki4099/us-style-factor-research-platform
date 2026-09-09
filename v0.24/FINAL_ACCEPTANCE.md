# MigratoryBird v0.24 — 最终验收

状态：**通过并封板**。

机器可读验收报告：
`reports/v0.24/migratorybird-v0.24-final-acceptance.json`
最终报告 SHA-256：`fcec565c173b6c64b995a0130bf718c0d7d84ad431610b34ec46120cc5879caa`

## 验收范围

本次总验收覆盖 WP0–WP7A、Product、资产资料与因子资料。v0.24 的唯一契约发布由以下五个组件组成：

- Data Contracts
- Asset Registry
- Factor Registry
- Research Method Registry
- Product Registry

`v0.24/contract_release.v0.24.0.json` 与五个组件的字节哈希全部通过，当前发布身份为
`MigratoryBird-v0.24 / 0.24.0`。仓库中不存在 v0.1、v0.2、v0.21、v0.22、v0.23
并行契约目录。

## 旧主线清退

本轮直接删除了已经被 v0.24 取代、且无法从当前 API/CLI/注册表到达的旧代码链：

- 旧 `asset_id` ORM Catalog/Data/Lineage 表模型与 publication service；
- 旧 exact20 专用采集器、构建器和质量流水线；
- 旧 forward-return engine、独立 accounting/cost/performance/metrics 引擎；
- 旧 v0.2 Factor/Signal calculator 与只验证旧实现的测试；
- 重复 CLI Web 启动器、无引用状态模块和运行时辅助文件。

Yahoo 原始抓取、透明总收益复权解析、XNYS/XSHG 日历等当前共用能力保留，并移除了其中
绑定旧 publication 或固定资产数量的分支。治理测试现会阻止上述旧模块重新进入主线。

磁盘数据按真实依赖清理：缓存或目录名不是删除依据。仍被当前标普历史成分 membership
引用的不可变导入证据继续保留，并以原始 SHA-256 复核；没有把 v0.23 来源证据伪装成
v0.24 原生数据。当前数据库没有旧表簇，只有 v0.24 的 42 张业务表。

## 自动化门禁结果

- Python 单元测试：`374 passed`
- PostgreSQL 空库迁移与集成：`1 passed`
- Ruff：通过
- strict mypy：120 个当前源码文件，0 问题
- 前端：8 个测试文件、34 条测试全部通过
- TypeScript、ESLint、Vite 生产构建：通过
- FastAPI 运行时与前端 OpenAPI：33 条路径完全一致
- 注册表动态实现：12 个全部可导入
- 主库迁移版本：`20260909_015_asset_information`

## 真实运行验收

- 标普500历史成分全池：周频/月频 × 10/20 bps 共 4 个分支全部完成，耗时约 56.2 秒；
- 美股 ETF 全池：20 个动态资产，4 个分支全部完成；
- A 股 ETF：风格动态10、严格人工9、行业动态6三种配置全部完成；
- 非法跨市场子集：API 正确返回 422
  `experiment_asset_subset_escapes_asset_pool`；
- 三种市场均由资产身份解析唯一实验环境，ETF 不会启用仅限
  `us_sp500_pit` 的 RSP/SPY63 防御策略。

## API 与前端

- 资产池、自由资产选择、动态合法窗口、实验进度与结果页通过；
- 资产资料 1,013 条全部可由 API 读取，其中 539 条为策展资料；
- 因子目录 50 条，详情、公式、历史、限制与资料弹窗通过；
- Product 列表与详情可读取当前 3 个产品，版本、研究证据、区间回测、推荐历史、
  暂停/激活和彻底退役均纳入测试；
- 前端刷新、跨页面返回和 Product 详情路由由自动化测试覆盖。

券商连接、真实账户仓位/下单，以及 SafeCapital 风格的单资产多维分析不属于 v0.24；
后者留给下一次大版本开发。
