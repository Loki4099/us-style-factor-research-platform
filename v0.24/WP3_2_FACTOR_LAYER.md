# MigratoryBird v0.24 — WP3.2 唯一因子运行层

状态：**WP3 正确性回归基准。WP4.0 已替代本文的请求组合物化身份与物理分区设计。**

本文件只记录 WP3 完成时的实现和验收结果，不再是长期 Factor Series 身份或存储规则的说明。唯一
机器权威是 `v0.24/contract_release.v0.24.0.json` 引用的 Factor 与 Data Contracts；修正理由和后续顺序见
`v0.24/WP4_0_DATA_FACTOR_PIPELINE.md`。WP3 公式、输入、缺失和输出主键验收仍有效。

## 1. 唯一执行路径

运行路径固定为：

`ResolvedRunInputs -> Factor input binding -> ExpressionRuntime -> Factor revision -> bound ResolvedRunContext`

- Factor 层只能读取 WP3.1 已经通过 `AssetPoolService` 装载的输入副本；没有 Engine、SQL、旧表名
  或自行扩大资产集合的入口。
- 公式和资产适用范围只来自冻结的 v0.24 Factor registry；请求只提交 definition IDs 与可选
  物化区间。`asset_type` 不在冻结 revision identity 中，因此运行请求也不再携带这个隐式筛选
  字段；同一 Asset Pool 内不同工具类型按每个 definition 的 `applicable_asset_types` 自动分组。
- 物化身份只使用契约列出的 profile、registry/表达式、Asset Pool、data-binding set、quality gate、
  输入 Dataset revisions、日频区间和最大相对历史要求；不含 weekly/monthly。
- 首次物化将标准长表写为内容寻址 Parquet，通过 `V024BaselineRepository` 进入同一
  `data.dataset_revision` / lineage 发布通道。重复身份先逐分区校验哈希，再直接复用。
- 扩展同一输入 revision 与定义集合的时间区间时，前代中早于受影响年份的分区直接沿用；末端
  年份重新计算，避免把不完整年度误认为可复用。

## 2. 两个标准输出

- `factor_value_daily`：`factor_definition_id + security_sid + session_date` 唯一；按稳定 Security
  bucket 和年份分区。
- `factor_context_value_daily`：`factor_definition_id + session_date` 唯一；按年份分区，绝不按
  Security 永久广播。

每一行严格满足 `value xor missing_reason`。内部行情缺口会在规范交易日网格上显式成为
`missing_input`，并使该 Security 的连续可用历史重新计数；暖机不足写
`insufficient_history`，非有限或算子无法计算的终值写 `not_computable`。Asset Pool 外的行不会
进入网格。证券网格由 Run Context 固定的逐证券 eligibility intervals 生成，不以“数据库里刚好
有价格的首尾日期”冒充在池区间；同一 Asset Pool 中的 stock、ADR、ETF、ETP 按冻结定义的适用
范围分组执行，不会由请求层另造一个未进入 revision identity 的资产筛选条件。

## 3. 已删除的旧路径

- v0.23 Factor cache/materialization 实现已由当前 `factor.materialization` 完整替换；
- 删除旧 Factor graph materialization、market/context/reference input adapters；
- 删除旧 Factor definition/construction/diagnostic publications 和 Factor engine publication；
- 删除 `LogicalDailyBarReader` 与 `DatasetConsumerResolver`；
- 删除只验证上述旧路径的 v0.23 单元/集成测试。

仍未进入自身 v0.24 重建阶段的 Product、旧 trainable orchestration、representative runtime 和
processing diagnostics 已去除对这些路径的静态导入，并在调用旧读取动作时明确 fail closed；它们
不会被伪装成新实现，也不会阻断 API、CLI 与冻结契约入口的导入。

旧 suite/product 防御实现仍处于未迁移隔离区，不属于 v0.24 研究运行闭包；v0.24 防御只通过
`strategy.defense` 消费当前 Factor materialization。

## 4. 当前数据基线的显式限制

现有研究 Asset Pool 已绑定 `valuation_market`、`benchmark_market`、`calendar`、
`equal_weight_benchmark` 和 `treasury_3mo`。因此：

- stock/ETF 的全部证券面板因子可以从 `valuation_market` 计算；
- 仅依赖单一 SPY benchmark 的 Context 因子在 benchmark revision 能唯一解析为 SPY 时可计算；
- RSP/SPY63 与 DGS3MO Context 输入已经能通过精确 revision 运行；VIX、DGS10、DGS2 仍会因为
  对应 Dataset role 未绑定而 fail closed，不会回退到旧数据库 reader 或猜测 Security/Series。

这不是给旧 reader 留兼容口。未来启用其他 Context 定义时，必须先由资产数据工作包把对应
reference role 作为通过该 profile 质量门的精确 revision 发布；Factor 代码无需增加第二套读取
逻辑。

## 5. 验收

- 同一输入和定义重复请求得到同一 materialization 与 Dataset revision IDs；第二次不执行公式；
- 冻结 registry 的 216 个 definition 在同一日频运行中全部完成表达式求值；需要至少 200 个成员
  的两个市场广度 Context 定义在小型 fixture 上按契约输出缺失，不被误报成实现失败；
- 252 日等长窗口的 readiness 在完整暖机输入上计算后才裁剪输出，weekly/monthly 不会各自重新
  暖机；多来源 Context 序列统一对齐到 Context session 轴，利率曲线等运算不再因实体标签错位；
- revision manifest 精确固定 Asset Pool、quality gate、binding set、输入 revisions 与表达式；
- manifest、Parquet 大小、行数和 SHA-256 在每次读取时验证；
- 内部缺口、暖机不足、主键重复、非法缺失原因、身份冲突与未绑定 reference role 均 fail closed；
- Context 输出没有 `security_sid`，每个 definition/session 只存一行；
- pre-Factor context 保持不变，发布结果返回绑定真实 Factor revision IDs 的新 context；
- 2 个证券、1,400 个 session、216 个 definition 的诊断基准冷运行约 5.5 秒，精确 revision 复用
  约 0.2 秒，共执行 539 个唯一表达式节点并命中 470 次公共子表达式缓存；该结果只验证执行图与
  复用机制，不冒充 500 股真实规模性能预算；
- Docker 恢复后已补跑独立 PostgreSQL 测试库：从空库执行唯一 v0.24 migration，发布输入
  Dataset revision，再通过 `FactorMaterializationService.from_engine` 首次发布 Factor revision
  并精确复用，全部通过。补测同时发现并修复了“同一 Dataset revision 合法承担多个 role 时，
  manifest 重复 revision/fingerprint 后被自身 canonical 门禁拒绝”的问题：manifest 身份集合
  现在去重，按 role 的完整 lineage 仍逐项保留。
