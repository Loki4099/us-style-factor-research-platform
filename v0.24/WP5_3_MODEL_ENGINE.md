# MigratoryBird v0.24 — WP5.3 模型运行引擎优化

状态：**完成。** 本工作包优化 Model 的训练上下文装配、Target 面板、
walk-forward fold、fit/validation/prediction、日频评分与精确复用生命周期。
没有修改因子公式、模型参数、Target 定义、样本成熟/隔离规则、Strategy、
Backtest、Evaluation 或 v0.24 数据契约。

## 1. 真实瓶颈

冻结的 `full_cycle_2007` Ridge 任务含 1,937,606 个训练上下文行、
224 个 walk-forward folds，各 fold 累计处理 198,522,844 个训练行。
优化前的 Model 阶段主要有四类重复工作：

- 为近 194 万行构造 Pandas `MultiIndex`，再对已经和资产池网格对齐的
  Security Signal 重新 `reindex`；
- 把 session-grain 上下文 Signal 先扩展成百万行日期索引再对齐，
  而不是按 session ordinal 一次广播；
- fold 计划使用 Python 日期循环，并且 224 个完全独立的 fold 全部串行；
- Score 行已是 session-major canonical 顺序，却在主键验证后再完整排序一次。

另外，完成的实验任务在用户释放后只清理 Run Input，没有清理 Model
持有的百万行数组和结果缓存，长时间会话会造成进程内存滞留。

## 2. 实现

- Security Signal 的正常路径直接验证 canonical eligible grid 后提取列数组；
  非标准输入仍进入带重复键检查的 fail-closed 对齐路径。
- 上下文 Signal 只在 session 轴上对齐一次，再使用已有
  `row_session_ordinals` 广播；Target 也复用同一 ordinal 数组。
- 样本成熟、validation 隔离与 prediction block 构造改为 NumPy 向量布尔计算；
  `[effective_from, effective_to)`、target maturity 和不偷看未来的边界没变。
- 一个任务内最多并行执行 2 个独立 fold；每个 fold 拥有新的 adapter
  实例，RF/LightGBM/XGBoost adapter 内部仍为单线程，避免过度订阅 CPU
  和内存。结果按原 fold 顺序合并，不以完成时间决定输出顺序。
- 保留 Score XOR missing-reason、行身份 lineage 和主键唯一性门禁，
  只删除对已验证 canonical 顺序的第二次排序。
- Model 缓存现在绑定 `run_context_id`；用户释放实验任务时，
  result、bound context、shared feature/target batch 与 Run Input 一起清理。
- 统计中新增 fold planning、batch preparation、validation、ranking、score frame
  和 fold wall time，后续优化可以直接定位，无需再猜测。

## 3. 验收

同一 PostgreSQL、同一 `full_cycle_2007` Ridge、weekly/monthly、10/20 bps 四分支：

| Model 阶段 | WP5.2 冻结基线 | WP5.3 | 改善 |
|---|---:|---:|---:|
| 训练上下文装配 | 7.285 s | 3.593 s | 50.68% |
| Ridge 训练与日频评分 | 10.219 s | 6.912 s | 32.36% |
| Model 引擎合计 | 17.504 s | 10.505 s | 39.99% |
| exact repeat 整任务 | 3.981 s（WP5.2） | 4.171 s | 低于 5 s 门槛 |

- Plan fingerprint 仍为
  `e522d6b6623954ed7badb0fe18aa850ec00da64b1cdf28290dd06fffb270d7fa`。
- Result fingerprint 仍为
  `7d91d9d8021df26675854d36b30e9cf2496b868097dd2ddde71a43690fbafbe1`。
- 13 组冻结模型/预设全部执行，包括 OLS、Ridge、Random Forest、
  LightGBM、XGBoost 和 3 个确定性聚合家族；合并输出校验和优化前后均为
  `ac993ca6f821960251581828389987524c415ae3bb92ce05c1c32af47463f29d`。
- 专项测试证明 1-worker 和 2-worker 的 fold、model state、逐行 Score、
  Dataset ID 和 fingerprint 精确一致；并证明任务释放后缓存已清理。
- 358 个 unit tests 通过；PostgreSQL v0.24 baseline integration 1 个通过；
  Ruff、本轮源码 mypy 和 current contract release 验证通过。

权威机器证据位于 `reports/v0.24/wp5-3-model-engine.v0.24.json`，可通过
`scripts/accept_v024_model_engine.py` 重现。原始真实运行的函数级前/后剖析仅作观测证据，
不是新的业务契约。

## 4. WP5.3 边界

WP5.3 已将 Model 引擎从 17.50 秒降至 10.51 秒。当前冷运行更大的剩余成本
是 Strategy target 约 28.60 秒、Backtest 约 40.43 秒和 Evaluation 约 17.62 秒。
它们不属于 Model 引擎，本轮没有跨边界修改。
