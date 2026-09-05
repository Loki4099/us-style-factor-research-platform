# MigratoryBird v0.24 — WP4.3 增量影响规划

状态：**实现完成；未改变 WP4.0 已冻结的数据与因子业务语义。**

WP4.3 只解决一个问题：当上游 Dataset 尾部追加或历史修订后，确定一个 Factor Series child
revision 必须替换哪些物理时间分区，哪些父分区可以按原 payload hash 复用。它不放宽 WP4.2 的
exact-lineage 读取门禁，也不提前承担 WP4.4 的全局网格、DAG 分块和内存优化。

## 1. 唯一规划输入

每个计划固定：

1. Factor Series ID 与父 revision ID；
2. 父、子 Asset Pool revision 和逐角色 Dataset revision；
3. 因子的 `required_history_sessions`；
4. 当前已完成交易日序列；
5. 请求覆盖、父 Factor manifest 分区及上游 Dataset revision 的 parent 链和分区哈希。

计划本身有确定性 SHA-256 身份，并写入
`factor-cache/impact-plans/<factor_series_id>/<plan_fingerprint>.json`。Factor manifest 的 generation
fingerprint 同时绑定该 plan fingerprint，所以一个已发布 child revision 可以追溯到实际使用的影响
决定，而不是依靠运行日志猜测。

## 2. 四种计划

- `full_rebuild`：没有父 revision、Asset Pool 人群变化、依赖角色变化或 Dataset parent 链无法证明时，
  不复用任何父分区；
- `append`：精确依赖下扩大 Factor 覆盖，或已证明的 Dataset 子 revision 只增加父覆盖末尾之后的
  分区；
- `historical_revision`：上游已有分区被修改、删除，或在历史覆盖内补入分区；
- `metadata_only`：Asset Pool 人群与行内容均已证明不变，只推进不可变 lineage 元数据。

这四种模式都生成新的精确依赖 revision；只有 WP4.2 的完整 compatible 命中才直接返回原 revision，
不会伪装成增量发布。

## 3. 安全传播规则

- 有界窗口算子的普通数据修订从受影响上游时间段开始，向后传播该因子的
  `required_history_sessions` 个已完成交易日；`EMAWithSMASeed`、`WilderRSI` 等递推算子没有
  有限影响终点，WP4.4 已补充为从受影响点传播到 revision 末尾；
- Calendar 修订可能改变窗口的 session ordinal，因此从最早受影响时间一直传播到 revision 末尾；
- 当前 Dataset 的年分区只提供年级别的不可变差异证据，所以一个年分区变化会重建对应完整 Factor
  年分区；不会用日级猜测缩短范围；
- 跨年追加时，已经闭合的父年份全部复用；同一年内延长会替换仍打开的当年分区；
- 多代 Dataset parent 链逐代审计并合并影响范围；分叉、缺失祖先、同 UUID 不同 fingerprint 一律
  fail closed 到 `full_rebuild`；
- Membership revision 或资格行发生变化时，由于证券桶和横截面人口都可能变化，当前版本完整重建。
  只有同 universe、同 membership revision 且资格语义逐行相同，才允许跨 Asset Pool release 复用。

## 4. 发布与失败边界

实际顺序为：生成影响计划 → 计算计划范围 → 写入新/替换分区 → 校验所有受影响父分区均已被替换、
覆盖达到计划末端 → 发布 immutable Dataset revision → 发布 Factor Series revision → CAS 推进 Head。

任何 ancestry、覆盖或替换校验失败都会在 Head 更新前终止。未受影响分区直接携带父 manifest 中的
原 object URI、payload hash 和分区来源指纹；不会复制文件或重写 hash。

WP4.3 复用 WP4.1/WP4.2 已有的 `dataset_revision.parent_revision_id`、Dataset partition、Asset Pool
eligibility、Factor Series revision 与 Head 表，因此不需要新增数据库表或迁移。影响计划是可重建、
内容寻址的执行证据，不是新的业务实体。

## 5. 验收范围

- 精确依赖跨年扩展复用所有闭合年份；
- 历史价格修订按因子历史长度跨年传播，前后未受影响年份保持可复用；
- Calendar 历史修订传播到末尾；
- 未证明的 Asset Pool 人群变化完整重建；
- 计划身份确定且 sidecar 与 Factor generation 绑定；
- 受影响父分区缺少替换或新 revision 未达到末端时拒绝发布；
- 既有 A → A+B、长覆盖 → 短窗口、缓存命中和失败不推进 Head 行为保持不变。

WP4.4 将消费这些 `computation_start/end` 与分区集合，对真实 S&P 500/ETF 全局网格做切片、共享 DAG、
固定物理块及内存优化；WP4.3 不通过改变因子值语义换取性能。
