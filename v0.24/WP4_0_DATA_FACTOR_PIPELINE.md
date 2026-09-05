# MigratoryBird v0.24 — WP4.0 数据与因子流水线封板

状态：**契约错误已定向修正；WP4 实现边界已冻结。**

WP4 固定为数据读取与因子长期流水线。产品运行不属于 WP4，继续 fail closed，并在
WP4 之后使用独立工作包重建。

## 1. 可复现的契约错误

WP3 证明了因子公式、输入边界、缺失语义和研究执行图可以正确运行，但当时的
Factor Materialization 契约把“一次请求选中的因子组合”当成长期持久化身份。这会导致：

- 请求 A 与请求 A+B 生成两份不同的 A；
- 相同因子的不同实验时间区间生成不同身份；
- 新增一个无关定义时，全局 Registry 指纹使已存因子全部失效；
- 资产池中一个未被该因子读取的 Dataset revision 变化时，该因子仍被无效化；
- 请求组合的最大历史长度进入共享身份，单个短窗口因子无法独立复用。

这是可复现的契约错误，符合 v0.24 `change_control` 规定的重开条件，不是为了优化代码
而任意改变数据语义。

## 2. 修正后的唯一身份

持久化单位固定为一个 Factor Definition 的长期日频 Series。Series 身份只包含：

1. usage profile；
2. 稳定的 `universe_definition_id`；
3. `factor_definition_id`；
4. 该定义的完整语义指纹。

每个不可变 Series revision 再固定 `asset_pool_revision_id`、`data_binding_set_id`、
`quality_gate_id`，以及通过该定义的字段与派生输入闭包实际达到的 Dataset revision IDs。
因此日常数据刷新只推进同一 Series 的 revision；资产池方法或因子语义真正变化时才创建新 Series。

因子语义指纹必须包含定义身份、实体轴、适用资产类型、持久化终点、相对历史要求、原始
表达式、分数变换、数值规则、可用时间规则、所有已达到的派生输入定义与算子语义版本。

以下内容明确不是 Series 身份：

- Factor Registry 全局指纹；
- 本次选中的定义集合；
- Feature Pack；
- 请求日期范围；
- 组合内最大历史需求；
- weekly/monthly 决策日程。

日期范围只是最小覆盖需求。同一 Series 以不可变 revision 向前扩展，每个 revision 通过 parent、
coverage、partition payload hashes 和 lineage fingerprint 区分。

Head 是部署查询指针，不参与 Series 身份。它以
`usage_profile + activation_channel + factor_definition_id` 定位，成功发布后原子指向兼容的最新
Series revision；失败时保留原 head。

## 3. 逻辑数据契约与物理存储分开

`factor_value_daily` 和 `factor_context_value_daily` 仍是唯一两个因子行契约，它们的主键、
`value xor missing_reason`、`known_at` 和上下文不广播规则均不变。

业务契约只规定“一个因子定义与有界时间块”是逻辑分区范围。一年、五年或目标文件大小属于
WP4 基准测试后的运行存储策略，不得把“每块最多32只证券”、当前证券数或一次请求组合写回契约。

## 4. 发布与两个 profile

- `research_backtest`：对精确 pinned Asset Pool 惰性计算或预计算同一 Series，长期保存并跨实验复用。
- `production_current`：Asset Pool head 推进后只计算已声明的生产因子依赖；新 revision 通过质量门后才
  原子推进 Factor head，失败或取消时继续服务上一份 passed head。

发布顺序固定为 `stage -> validate -> immutable revision -> atomic head advance`。未完成工作不得更改 head。

## 5. WP4 实现顺序

1. **WP4.1**：可裁剪 Dataset Reader 与可验证对象定位；
2. **WP4.2**：逐因子 Series Revision、数据库索引与 Head；
3. **WP4.3**：追加和历史修订的增量影响规划；
4. **WP4.4**：真实 SP500/ETF 规模下的网格、DAG、分块与内存优化；
5. **WP4.5**：调度、进度、取消、重试和诊断接口；
6. **WP4.6**：新旧结果对比、激活、清退旧缓存与最终验收。

## 6. 过渡边界

WP3 的请求组合物化是正确性回归基准，不再是 WP4 合法的长期存储实现。当前
`data/v024/factor-cache` 和 PostgreSQL 中已发布的请求组合 Factor revision 保持原身份，不得改标签为新
Series。WP4.2 会构建新产物，WP4.6 在逐行等价验证和唯一引用审计后永久删除旧产物。

现有 WP2 PostgreSQL baseline 记录的 contract-release hash 是其创建时的不可变来源证据，不因本次 Factor
组件修正而重标签。WP4.1 必须将“数据组件符合性”与“整个系统契约发布身份”分开：保留已通过质量门的
数据 revision 及真实来源，不修改不可变旧行，也不因下游 Factor 契约变化而重复导入完全相同的市场数据。

## 7. WP4 最终验收红线

- A 后再请求 A+B，A 的 Series revision 和 payload hash 必须不变；
- 更短实验区间必须裁剪兼容长期 Series，不得重算或新建平行身份；
- 无关 Registry 定义、利率或参考市场 revision 变化不得使纯 OHLCV 因子失效；
- weekly/monthly 必须共享相同日频 Factor Series；
- 缓存命中不执行公式，同一次下游组装不重复解码相同 Parquet；
- 追加日数据时未受影响分区哈希不变，历史修订时不得少算应传播范围；
- 发布失败不改变研究或生产 head；
- 新旧实现在典型因子、长历史因子、横截面因子、Context 因子、缺口、暖机和资格变更上逐行等价；
- 旧 manifest、小文件、父 revision 目录扫描与请求组合身份实现最终为零。

## 8. 完成状态

WP4.1-WP4.6 已完成。最终激活、逐行差异分类、旧请求组合清退、真实 weekly/monthly 四分支复跑和
机器可读证据见 `WP4_6_FINAL_ACCEPTANCE.md` 与
`reports/v0.24/wp4-final-acceptance.v0.24.json`。

最终比较发现旧请求组合基准本身有 260 行违反冻结暖机规则：13 只证券在 eligibility interval 开始
后的前 20 个交易日被提前赋予 `core.total_return.w20` 值。活动结果将这些行纠正为
`insufficient_history`；其余 1,937,346 行完全一致且 value-to-value 漂移为零。该差异按已有契约纠错
处理，不把错误旧值恢复为兼容行为。
