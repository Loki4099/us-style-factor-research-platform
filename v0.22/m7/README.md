# M7：Experiment/Product 身份与连续运行

M7 实现 DB-8，并把 M6 编译结果推进为不可漂移的 Experiment、Comparison 与 Product 连续决策。
所有切片完成前不宣称 M7 Gate 通过，也不切换 v0.22 默认入口。

当前检查点：

- `M7_EXPERIMENT_IDENTITY_EXPAND_CHECKPOINT.md`：Research Configuration、Result Evidence 与
  Common Evaluation Panel 的 append-only 数据库身份和 fail-closed 约束。
- `M7_CONFIGURATION_SNAPSHOT_PUBLICATION_CHECKPOINT.md`：从精确 Compiled Branch 发布三类文档、
  有序 direct inputs、Artifact lineage 与语义幂等性。

后续仍需 Result Evidence/Common Panel 发布、Comparison/matched baseline、Product 三类版本、
Enrollment/Decision、OOS/monitoring、API 与第一屏。
