# MigratoryBird v0.24 WP4.6 最终验收与清退

## 1. 唯一活动主线

研究通道通过 PostgreSQL `factor_series_head` 唯一解析日频 Factor Series。当前 Head 使用固定 8 个
Security 哈希桶；weekly 与 monthly 只对同一份日频模型分数进行调度采样，不再建立频率专属因子
缓存。同覆盖区间查询以最近发布 revision 作为稳定的最终选择，并在命中旧物理分桶时执行一次
`physical_partition_policy_changed` 全量迁移，而不是永久复用旧格式。

活动 revision 的父 revision 只作为 PostgreSQL 索引可达的不可变 lineage 保留。运行时不扫描父目录，
也不按请求组合或目录名称寻找缓存。删除这条 lineage 会同时破坏 Factor Series 父子关系和通用
Dataset parent 证据，因此它不属于可清退的歧义入口。

## 2. 新旧结果审计

WP3 请求组合基准、WP4.2 初始 Series 与新的 8 桶 Series 都覆盖 2007-02-01 至 2026-06-30，共
1,937,606 行。逐主键、逐业务列比较发现：

- 1,937,346 行完全一致；不存在 value-to-value 数值漂移；
- 13 只证券各有 20 行从旧值变为 `insufficient_history`，合计 260 行；
- 这些行精确位于证券进入合法 eligibility interval 后的前 20 个交易日；
- `core.total_return.w20` 声明需要 20 个连续历史交易日，而冻结的资产契约规定可选区间开始或内部
  缺口必须重新暖机。因此旧缓存中的值违反契约，不能为了表面逐行一致而恢复；新结果是明确的
  契约纠错，不是未声明的公式漂移；
- 信号层只出现同样的 260 行纠错；身份列之外没有其他变化。

机器可读证据保存在 `reports/v0.24/wp4-final-acceptance.v0.24.json`。验收脚本拒绝任何
value-to-value 差异、主键差异、known-at 差异、其他缺失原因变化或不等于声明暖机长度的纠错。

## 3. 永久清退范围

在新 Head、对象校验和上述逐行比较通过后，永久删除：

- `factor-cache/manifests` 下的 WP3 请求组合 manifest；
- 只由请求组合身份发布、且数据库引用计数为零的 Factor Dataset revision 及 lineage artifact；
- 所有仍绑定旧 Factor Dataset revision 的 signal cache；
- 不再被任何保留 Series manifest 引用的 Factor Parquet 对象和空 shard 目录。

数据库清退在事务中先检查 Dataset child、Asset Pool binding、locator、quality assessment、Factor
输入/输出和 artifact 下游依赖。任一引用非零即停止，不做文件删除。只有已通过该零引用检查的精确
Dataset ID 才进入一次性管理员事务；事务临时关闭相关表的 immutable DELETE trigger，删除目标后在
提交前恢复 trigger。日常发布、读取和维护路径不获得绕过 immutable 门禁的能力。

## 4. 最终门禁

- 完整 unit suite 与 PostgreSQL integration suite；
- Ruff、目标运行包 strict mypy；
- 前端 Vitest、TypeScript、ESLint 与生产构建；
- 当前 v0.24 contract release hash 与 schema 校验；
- 真实数据库同一计划连续运行两次：weekly/monthly × 0/10 bps 四分支必须完成，plan 与 result
  fingerprint 必须相同；第二次必须命中输入、Factor、Signal、模型与回测复用路径；
- 最终缓存中请求组合 manifest 和旧 signal cache 数量必须为零。
