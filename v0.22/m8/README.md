# M8：v0.22.0 Shadow、切换与回退

M8 以数据库 Release Control 为权威完成 v0.21/v0.22 双跑、N/N-1 Worker capability、代表性
Shadow Enrollment、SLO/告警、restore/rollback drill 和最终 cutover。所有 Gate 完成前不切换默认入口。

当前检查点：

- `M8_RELEASE_CONTROL_CHECKPOINT.md`：不可变发布状态机、Gate Evidence 和
  `maintenance_read_only` 恢复边界。

后续仍需 shadow enrollment/差异证据、worker capability、运维/恢复演练、API mutation guard 和
cutover Gate。
