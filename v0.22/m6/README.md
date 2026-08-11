# M6：Workspace 全量前端

M6 将 M3 的代表性 Graph Workspace 扩展为可承载完整 Catalog、资源准入与完整研究分支 Review
的正式工作台。本目录记录各个可独立验收的纵向检查点；在所有检查点完成前不宣称 M6 Gate 通过。

当前检查点：

- `M6_CATALOG_PAGING_CHECKPOINT.md`：服务端 Family 搜索、cursor pagination、统一 view token、
  Pinned 独立区，以及前端一致分页接入。
- `M6_CHECKPOINT_REBASE_CHECKPOINT.md`：不可变 revision checkpoint、固定来源 clone、
  Catalog rebase 影响预览与 fail-closed 确认。
- `M6_RESOURCE_ADMISSION_CHECKPOINT.md`：冻结结构资源预估、准入 blocker、分支轴指纹，
  以及 Review 资源摘要。

后续仍需批量命令队列、多标签页并发、
Aggregation/Strategy/Defense 完整 Review 和大列表性能验收。
