# 候鸟 v0.22 冻结后修订记录

本目录只登记 `bird-migration-v0.22.0` 冻结后的实现进度、产品信息架构决策和后续契约候选项。
它不修改、解释或覆盖冻结契约；任何 Graph、Catalog、编译或运行语义变化仍须新 Contract Version。

## 当前工程状态

- M0—M8 工程实现与运维闭环已完成；
- 可信 actor、operator-only 运维、backup/restore、Object Store 强根回读、自动 rollback probe、
  只读 release preflight 与显式 transition CLI 已落地；
- 真实生产 Gate Evidence 尚未授权进入 `default`，当前不得为 UI 展示伪造切换；
- M8 操作顺序见 [`../m8/M8_RELEASE_RUNBOOK.md`](../m8/M8_RELEASE_RUNBOOK.md)。

## 已接受实现决策

1. [`AMENDMENT-001：恢复冻结规范索引完整性`](AMENDMENT-001-normative-index-integrity.md)
   - 恢复 Freeze Manifest 冻结的 README 精确字节与 SHA-256；
   - 将工程进度和后续 ADR 迁到本未冻结索引。
2. [`ADR-001：把 v0.22 Graph Draft 并回候鸟主研究选择链`](../adr/ADR-001-main-navigation-processing-layers.md)
   - 最终前端不保留独立“三层加工工作台”；
   - 原 Factor / Signal / Model 主流程替换为加工层 1 / 2 / 3 与唯一聚合层；
   - v0.21 回退界面与 v0.22 Graph Draft 严格隔离；
   - 发布状态失败、维护或不允许对应契约写入时，前端失败关闭。
3. [`ADR-002：检查与编译是策略工作流动作，不是加工层`](../adr/ADR-002-review-compile-is-workflow-action.md)
   - 从主导航移除独立“检查并编译”；
   - 将完整配置检查与显式编译嵌入策略页底部。
