# MigratoryBird v0.24 — WP3.3 唯一 Signal / Model 运行层

状态：**Signal 与 Model 代码闭环、旧 publication/engine 已清退；研究 API 仍保持 fail closed，等待
WP3.4 的 schedule/strategy/backtest 接入。**

本工作包实现冻结的 v0.24 Data Contracts 与 Research Methods，不引入第二套契约。

## 1. 唯一运行链

运行路径固定为：

`FactorMaterializationResult -> SignalMaterializationService -> ModelRuntime -> daily model scores`

- Signal 只能绑定一个已发布且写回 `ResolvedRunContext` 的精确 Factor revision 集合；Asset Pool、
  quality gate、Factor 表达式、变换顺序或物化区间不同，都会形成不同身份。
- Signal 仅接受冻结的 `cs_rank`、`cs_zscore`、`signed_view`、`threshold_state`、`cross_event`
  变换。Security 信号保持 Security 日频长表；Context 信号保持每个 definition/session 一行，
  只在模型矩阵组装时显式广播。
- Model 只生成日频 score。`frequency`、weekly、monthly、schedule 与 evaluation cohort 均不在
  Signal manifest、`ModelRunRequest`、training-context 或 score 身份中；它们只能从 WP3.4 的
  decision-schedule 阶段开始分支。
- 监督目标统一从系统 `open_adj` 计算 H5/H10/H21：决策日后的下一共同交易日开盘进入，经过
  精确完整 session 数后在开盘退出，再做横截面 average rank 并中心化到 `[-1, 1]`。
- OLS、Ridge、Random Forest、LightGBM、XGBoost 的全部 10 个冻结训练预设均使用唯一
  `daily_expanding_126_21_21_v1` 折叠策略；预测严格 out-of-fold，训练标签必须在验证/预测
  截止前成熟。
- `single_signal_identity`、`flat_equal_weight_mean`、`hierarchical_weighted_mean` 三个确定性
  family 使用同一列式路径；hierarchical recipe 必须明确每个输入所属 dimension。

## 2. 性能重建

- 同一 Signal schema、target、Asset Pool 与窗口只组装一份连续 `float64` feature/target batch；
  不同模型 member 保持各自合法 training-context identity，但共享只读数值数组。
- 删除旧运行编排中按行构造 Python dataclass/UUID/Decimal 再转回 NumPy 的主路径。Decimal 兼容
  接口只留给尚未清退的旧调用者；v0.24 训练与预测直接使用 NumPy 数组。
- known-at 与 missing-reason 在组装时直接归约为每行最大已知时间和最高优先级原因，不再保存
  两个 `rows × features` 辅助矩阵；Security ID 使用对象字典引用，避免固定宽 Unicode 数组。
- 折叠准备从“每个 session 扫描整张面板”改为对 session-major 行一次分组归约，消除了在
  2007 至今大股票池上近似 `session_count × panel_rows` 的扫描。
- 每个 tree/boosting adapter 在 fit 后立即用内存中的原生 estimator/Booster 批量预测；只有从
  已保存状态恢复时才解析 JSON/text state。运行结果仅长期持有紧凑的 fold state lineage，不把
  所有树对象永久挂在实验会话缓存中。
- 同一精确 Model 请求再次出现时直接复用完整 daily-score result；weekly/monthly 后续消费者
  因此不会重复 Factor、Signal、矩阵、fold 或模型训练。

## 3. 性能证据

`scripts/benchmark_v024_model_runtime.py` 在同一进程、单线程确定性设置下运行全部 10 个监督预设
和 3 个确定性 family。长基准使用 1,260 sessions、40 assets、8 signals，共 50,400 个原始面板
位置和 46 个 OOF folds：

| family / preset | 首次完整 Model 时间 | 精确结果复用 |
|---|---:|---:|
| OLS / raw | 1.004 s（含首次 batch 组装 0.712 s） | 0.174 ms |
| OLS / standardized | 0.401 s | 0.184 ms |
| Ridge / raw | 0.218 s | 0.176 ms |
| Ridge / standardized | 0.382 s | 0.149 ms |
| Random Forest / balanced | 22.742 s | 0.113 ms |
| Random Forest / feature subsample | 16.302 s | 0.343 ms |
| LightGBM / balanced | 2.694 s | 0.145 ms |
| LightGBM / feature subsample | 4.059 s | 0.135 ms |
| XGBoost / balanced | 4.064 s | 0.130 ms |
| XGBoost / feature subsample | 5.933 s | 0.110 ms |

新 raw Ridge 即使使用 8 个 signals，也只运行一次 0.218 s，第二个 schedule 的同一结果复用约
0.00018 s。完整机器、参数与 checksum 见：

- `reports/v0.24/wp3-model-runtime.v0.24.json`（504 × 40，全模型快速基准）；
- `reports/v0.24/wp3-model-runtime-1260x40.v0.24.json`（1,260 × 40，全模型长基准）；
- `reports/v0.24/wp3-research-runtime-acceptance.v0.24.json`（2007–2026、真实研究资产池的全链验收）。

这表明 Ridge 不是长时间实验的合理瓶颈；过去的异常主要来自共享边界错误和重复编排。目前冷
运行最慢的是 Random Forest 的 46 次真实拟合，属于显式算法成本；精确重跑同样已降为亚毫秒。
本证据不是 500 股、2007 至今的最终发布预算，完整规模预算应在 WP3 全链接通后另行验收。

## 4. 已清退与暂留边界

已删除无人引用、已被新路径完整替代的旧 Signal/Model engine、publication、diagnostics、ORM
model、旧 trainable work/publication/checkpoint 编排与对应旧测试。新 `model` package 只公开 v0.24
runtime；保留的 linear/tree/boosting 文件只是冻结 family 的数值 adapter，不再拥有实验编排权。

`signal.calculator` 仅被隔离、待产品阶段替换的旧产品代码引用；它不在 API/CLI 当前导入闭包，
也不是新 Signal publication/materialization 入口。产品运行继续 fail closed，后续产品工作包应将
它与旧产品依赖一起替换或删除，不得重新接入研究主线。

## 5. 验收

- Signal cache 首次发布、逐文件 SHA-256 校验、相同身份复用、损坏 fail closed；
- Security/Context 粒度隔离，Context 只在 Model batch 中广播；
- 三个确定性 family 与 10 个监督预设全部产生契约列、唯一主键、`score xor missing_reason`
  且 lineage 完整的 daily score；
- 不同模型共享只读列式 batch，但 training-context identity 不混用；
- 所有 adapter 的 dense fit/native batch predict 与保存状态恢复路径回归通过；
- Docker 恢复后，主库与测试库均 healthy、1 GiB shared-memory 与命名卷契约通过；测试库从空库
  执行唯一 migration，真实 Factor revision 发布/复用及数据库基线集成测试通过。

WP3.3 不宣称已修复前端进度恢复或 monthly 最终回测；它修复的是两者共同依赖的唯一日频
Signal/Model 上游。下一步 WP3.4 应只从这里的 daily score 建立 weekly/monthly schedule、策略
目标和回测，不允许重新进入训练层。

## 6. 仓库级遗留门禁

WP3.3 范围的 ruff、mypy、120 项契约/架构/运行/数据库基础单测和真实 PostgreSQL
集成用例均通过。仓库全量 `tests/unit` 仍会收集大量已失去源 migration 的 v0.22/v0.23 测试，
本次观测为 1,008 passed / 158 failed；全量 mypy 也仍在 legacy parity、旧 aggregation、延后重建的
Product/API 以及少量 WP2 文件中报告 38 项既有错误。这些结果不能被写成“全仓发布门已通过”。

本轮仅删除已经由 Signal/Model 新链替代且依赖已解除的旧测试与实现；Strategy、Suite、Workspace、
API 和 Product 的旧测试/闭包应在各自工作包建立替代路径时逐批删除，不能为追求全绿而提前改写成
伪 v0.24 测试。
