# WP6.6 API 与前端整体验收

## 验收边界

WP6.6 检查 WP6.1—WP6.5 已完成的 API、浏览器会话、研究配置、运行进度和结果阅读是否能组成一条连续主线。本阶段不清退 WP6.7 负责的旧样式、旧文案或未连入当前 API 的延后 Product 代码，也不重复执行 WP5.7 已冻结的真实数据库实验性能基准。

机器可读证据位于 `reports/v0.24/wp6-6-api-frontend-acceptance.v0.24.json`。验收脚本首先核对 WP6.0 冻结的 16 条案例，要求每条案例在 WP6.1—WP6.5 中恰好出现一次且绑定可执行测试；删除案例、重复认领或使用不同 fixture 的旧报告都会导致验收失败。

## 本轮补齐与修复

此前已有资产池、因子目录、窗口确认、任务恢复和结果页面的分段挂载测试，但缺少一条连续穿过所有研究页面的主流程。新增挂载测试从 `/research-context` 开始，依次进入 Factors、Model、Strategy 和 Launch，确认股票资产池、因子、Ridge、stock top-k、weekly/monthly 调度与合法窗口，再验证系统只编译一次、只提交一次，并把同一 task id 交接给 `/experiments` 的排队状态和进度条。

strict mypy 在结果曲线抽样中发现一个 NumPy `int64` 循环变量与 Python `int` 循环变量复用的问题。运行语义未改变；现在使用独立变量并在加入位置集合前显式转换为 Python `int`，相应结果接口测试和全量测试均已通过。

## 验收结果

- WP6.0 冻结案例：16/16 全部通过，且每条只有一个责任阶段与一份可执行证据。
- Python 单元测试：362 passed。
- 前端测试：7 个文件、24 passed；其中 4 个文件是真实组件挂载与路由交互测试。
- Python 静态检查：当前 API 闭包 strict mypy 通过；WP6 相关 Python 源码与脚本 Ruff 通过。
- 前端静态检查：TypeScript、ESLint 与 Vite production build 全部通过。
- OpenAPI：运行时契约与保存的 OpenAPI JSON 完全一致；当前有 25 个 path、26 个 operation 和 78 个 schema。
- HTTP 冒烟：health、runtime-status、capabilities、research-methods 与应用 shell 返回 200；不存在的 favicon 明确返回 404，不再产生 500。
- Product：`product_operations_allowed=false`，能力状态为 `planned`，里程碑为 `not_scheduled`，继续显式 fail-closed。
- 生产构建 gzip 合计 150,000 字节；WP6.0 基线为 140,518 字节，增长 6.748%，低于冻结的 10% 上限。

## 缺陷闭合结论

WP6.0 记录的 11 项缺陷中，WP6.1—WP6.6 负责的 10 项已经闭合。本轮直接关闭 `frontend_has_no_mounted_flow_coverage`。唯一仍开放的是 `frontend_contains_retired_ui_assets_and_copy`，它按冻结计划属于 WP6.7；因此本报告不把旧前端资产清退伪装为已经完成。

WP6.6 结论为 `passed`。可以进入 WP6.7 做旧 UI 资产、旧文案和未接入当前主线代码的最终清退，然后执行 WP6 总封板。
