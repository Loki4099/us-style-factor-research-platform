# M5：Model、Strategy 与 Defense parity

M5 按冻结计划完成 86 个 v0.21 Model Specification、Strategy/Defense 运行约束以及
历史与 active Product 引用链迁移。

本目录当前已冻结第一项输入台账：

- `model-migration-registry.v0.22.0.json`：86 个 Model Specification 的精确配方、
  v0.22 Aggregation Family/Preset 映射、输入 Signal Variant 与 172 个 M0 Oracle 输出；
- `M5_MODEL_REGISTRY_CHECKPOINT.md`：抽取边界、验证结果和下一步工作。
- `model-parity-evidence.v0.22.0.json`：86 个配方在两个冻结 bundle 下的 172 次逐点比较；
- `M5_MODEL_PARITY_CHECKPOINT.md`：确定性 Aggregation Runtime 和零差异验收结果。

Model parity 已完成，但不代表 M5 Gate 已通过。完成 M5 仍需迁移 Strategy、Defense 与
Product 引用链，并统一形成 M5 Gate Evidence。
