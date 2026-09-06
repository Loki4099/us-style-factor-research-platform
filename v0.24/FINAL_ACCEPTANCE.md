# MigratoryBird v0.24 — 最终验收

状态：**通过**。

本次最终验收在 WP5.7 实验引擎验收和 WP6.6 API/前端验收之上，完成 WP6.7 旧产物清退，
并重新验证整个当前源码、数据库基线、OpenAPI 绑定和生产前端构建。机器可读结果位于
`reports/v0.24/migratorybird-v0.24-final-acceptance.json`。

## 清退边界

- 删除仓库根目录的 `v0.1`、`v0.2`、`v0.21`、`v0.22`、`v0.23` 历史版本目录；Git 历史仍可追溯。
- 删除已由 v0.24 取代且不再可达的 Product、storage、consumer、旧 ops/worker、旧实验
  payload、旧多市场 v0.23、旧 Domain/Product 状态机和迁移专用代码。
- 保留注册表仍精确引用的确定性 Aggregation 与 Top-K Strategy 实现；所有注册实现均重新
  导入验证，不能把“旧文件名观感”当成删除依据。
- 删除旧页面成组 CSS 和膨胀翻译文案；Product 页面在 v0.24 明确显示不可用，不展示模拟数据。
- `data/v024`、当前 PostgreSQL 数据库、Factor/Signal cache、WP5 性能证据和 WP6 会话结果
  证据均保留。

## 最终门禁

- 唯一 v0.24 契约发布及五个字节绑定组件通过校验；
- 全量 Python 单元测试、strict mypy、Ruff 通过；
- 独立 PostgreSQL v0.24 基线集成测试通过；
- 7 个前端测试文件共 24 条测试、TypeScript、ESLint 与 Vite 生产构建通过；
- 浏览器 OpenAPI 文件与当前 FastAPI 运行时完全一致；
- WP5.7 和 WP6.6 的验收报告仍绑定同一 `MigratoryBird-v0.24` 发布。

产品持久化、实时推荐与券商连接不属于 v0.24 的已实现能力；它们保持显式 unavailable /
fail-closed，不能调用已经清退的旧 Product 运行时。
