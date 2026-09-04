# MigratoryBird v0.24 — WP4.1 可裁剪 Dataset Reader

状态：**实现并在真实 PostgreSQL/Parquet 基线上验收通过。**

WP4.1 只建设上游 Dataset 的高效读取与定位基线。逐因子 Series、Revision 和 Head 属于
WP4.2；本阶段没有把旧请求组合 Factor cache 伪装成新产物。

## 1. 修复的问题

旧 `AssetPoolService` 会在每个进程中递归搜索 manifest，读取并校验一个 Dataset revision 的
全部 Parquet 分区，拼成完整 DataFrame 后才按实验窗口裁剪。短窗口、单资产或少列请求仍承担
整库 I/O、解码和内存成本；全量 DataFrame cache 还会长期占用内存。

此外，`data.dataset_definition.contract_release_sha256` 保存的是 WP2 创建时的完整发布身份。
Factor 契约修正会改变完整 release hash，但没有改变市场数据契约；要求两者相等会迫使系统在
“错误拒绝合法旧数据”和“篡改旧身份”之间二选一。

## 2. 唯一读取路径

`DatasetRevisionReader` 的顺序固定为：

1. 要求 Dataset definition 拥有当前 Data Contract component 的符合性证明；
2. 由 PostgreSQL 中的唯一 locator 解析 root-relative manifest 与 object root；
3. 校验 manifest hash、revision fingerprint，以及数据库与 manifest 的分区元数据；
4. 用 revision、事件时间覆盖和主体范围只选择相交分区；
5. 每个命中对象在首次读取时校验大小与 SHA-256，同进程后续读取复用校验结果；
6. 只解码请求列，并在返回前执行日期、主体、`as_of`、主键和排序校验。

实验 `input_history_start -> result_end_session` 已下推到该 Reader。默认的无界读取仍可用于
正式全库验收，因此验收和普通运行不会混用性能/完整性语义。

## 3. 数据库结构

- `data.dataset_contract_attestation`：以 `dataset_key + data_contract_sha256` 为主键，保存当前
  Data Contract 中单个 Dataset 的指纹、原始 definition 指纹和符合性指纹；记录不可变。
- `data.dataset_object_locator`：每个 Dataset revision 只有一个本地对象定位，manifest 与对象根
  都相对配置的 `data_root` 保存；manifest hash 和 locator fingerprint 均受约束；记录不可变。
- `ix_dataset_revision_partition_window`：按 revision 和覆盖窗口裁剪候选分区。
- `ix_dataset_revision_partition_subject_scope`：GIN 索引支持主体集合定位。

迁移 `20260904_002_wp41_reader` 只增加表、索引和不可变触发器。WP2 的
`ops.database_baseline.contract_release_sha256`、Dataset definition、revision、分区、质量结果和
数据对象都没有更新或重写。当前真实库中的 15 个 Dataset definitions 已全部获得组件级证明，
同时仍保留其 WP2 创建时的 release hash。

## 4. 真实基准

在 `research_us_stock_sp500_historical` 的 valuation revision 上，本机实测：

- revision 共 690 个分区；
- 查询 2025 年、623 个历史 Listing、仅 `security_sid/close_adj` 时命中 30 个分区、约
  20,119,605 bytes、154,221 行；
- 首次读取约 2.59 秒，同一 Reader 中重复读取约 1.21 秒；
- 查询同年度单个 Listing 时只命中 1 个分区并返回 250 行。

这些数值是当前机器上的诊断证据，不是写入契约的固定性能阈值。完整研究期仍可能读取大量原始
数据；跨实验复用主要由 WP4.2 的逐因子长期 Series 解决。

## 5. 验收红线

- 窗口越界、未知主体、非规范请求、路径逃逸、manifest/数据库元数据不一致全部 fail closed；
- 未命中的损坏对象不阻断合法裁剪读取，命中的损坏对象必须阻断；
- availability 数据按 `available_date` 执行 `as_of`，其他数据按事件时间执行；
- 旧 full-release hash 不作为当前数据符合性的判据，也不得被新 hash 覆盖；
- 数据库迁移、15 个 definition attestations、对象 locator、两个分区索引和四个资产池的全量
  验收都必须通过；
- WP4.1 不创建 Factor Series，也不删除旧 Factor cache。

下一步 WP4.2 将在这条 Reader 之上建立逐因子 Series/Revision/Head，解决跨实验重复计算。
