# WP0 代码基线整理验收

日期：2026-09-14。范围：框架重构前的基线整理，不修改策略行为、产品、数据库 head 或服务。

- 开发分支 codex/v0.25-cn-etf-timing；原封板基线 5729269。当前计划唯一入口：v0.25/STRATEGY_FRAMEWORK_PLAN.md。
- 上次修复清单共 101 个文件逐字节复核，只有 DEVELOPMENT.md 因当前计划入口更新而不同。原有 483 后端 / 43 前端验收记录仅作为旧行为基线。
- v0.24 的两份契约文件和两份报告差异均只有换行，语义相同。发布按字节锁定，保留其当前匹配字节，不恢复为 Git HEAD 后破坏哈希。v0.24 和 v0.25 各五组件哈希全部匹配。
- 候选 API 18525 正常，候选 DB style_rotation_v025_p1。两个 Python 进程属于同一候选启动器/解释器链；未发现撤回的 paper watcher。正式实例未修改。
- DB 13 个定义：10 个可见产品（7 CN、3 US）和 3 个内部父组合。Top3 择时研究仍在注册表及冻结证据内，但当前 DB 无该产品定义；删除原因无证据，不推断，也不自动补建。
- 移除 mypy-deployment-cache、timing-mypy-cache 与 paper-concurrency-artifacts，共 75,753,603 字节。它们没有活动源码引用，类型缓存可重建，最后一个是撤回功能测试产物。
- 11 个 ZIP 研究导出保留原位，SHA256 与长度见 baseline-inventory.json；不将大型数据打包进代码 Git，不创建额外数据副本。数据、产品证据与模型 revision 未删除。
- 撤回的四份 paper 源码文本先进入基线 Git 历史，随后从工作树清退。PAPER_RUNTIME_ACCEPTANCE.md 已明确标为撤回历史，不再构成发布门。

## 必须保留到后续重构完成的依赖

候选启动器真实读取 reports/v0.25/deployment-products.json 和 deployment-daily.json，并从 accept_v025_p1_product.py 导入运行常量。这些不是可直接删掉的报告。WP1/WP5 再将运行配置归入唯一治理入口并去掉报告依赖。

主 OpenAPI 与 timing 附加 schema、旧 v0.24 默认 release 读取路径仍有消费者，不能在 WP0 删掉；在 WP1/WP4 原位统一后清退。其他 worktree 与历史数据的归属尚不属于本轮已确认可删除对象，保持原状。

## 整洁规则

代码检查点只包含源码、测试、受控契约、计划及可审计报告；.env、行情、缓存、运行日志、node_modules、dist 和本地 ZIP 不入 Git。每个工作包完结都必须检查 status/diff 和待清退引用。正式切换仍按 build -> validate -> activate -> delete 执行。

## 本次验证

15 项针对性契约、真实链路修复和 API 测试通过。既有 Starlette 弃用提示及 pytest 缓存写权限提示未影响测试结果；没有修改系统权限。旧 SQL 尾随空格及文档尾部空行已清理，机器契约 JSON 字节保持不变。冻结 Parquet 路径保留本地并记录哈希，与 ZIP 一样不作为 Git 数据载荷。

## 检查点与清退完成

源码及历史审计检查点：19f0055。四份撤回的 paper 源码文本已从工作树删除，必要追溯仅从该 Git 提交读取。重复缓存/测试产物及撤回源码文本共清理 75,783,537 字节。后续 WP1 从本次清退提交继续，不另建复制工作区。
