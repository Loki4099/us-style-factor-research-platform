# M5：Model、Strategy 与 Defense parity

M5 按冻结计划完成 86 个 v0.21 Model Specification、Strategy/Defense 运行约束以及
历史与 active Product 引用链迁移。

本目录当前已冻结第一项输入台账：

- `model-migration-registry.v0.22.0.json`：86 个 Model Specification 的精确配方、
  v0.22 Aggregation Family/Preset 映射、输入 Signal Variant 与 172 个 M0 Oracle 输出；
- `M5_MODEL_REGISTRY_CHECKPOINT.md`：抽取边界、验证结果和下一步工作。
- `model-parity-evidence.v0.22.0.json`：86 个配方在两个冻结 bundle 下的 172 次逐点比较；
- `M5_MODEL_PARITY_CHECKPOINT.md`：确定性 Aggregation Runtime 和零差异验收结果。
- `strategy-product-migration-registry.v0.22.0.json`：14 个历史 Strategy、三种 Defense
  baseline 和全部 Product Version 的精确映射及 active Product 血缘闭包；
- `M5_STRATEGY_PRODUCT_REGISTRY_CHECKPOINT.md`：Strategy Family/Variant、MA200
  append-only 修正、运行适配器和 Product 引用结果。

Model parity 及 Strategy/Defense/Product Registry 已完成，但不代表 M5 Gate 已通过。
完成 M5 仍需形成 Strategy/Defense 固定回归 Evidence、验证 active Product 连续运行，并统一
形成 M5 Gate Evidence。
