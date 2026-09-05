# MigratoryBird v0.24 — WP4.4 因子流水线规模优化

状态：**实现完成；业务行契约、因子公式、缺失语义与 weekly/monthly 日频共享语义均未改变。**

WP4.4 消费 WP4.3 的影响计划，把真实 S&P 500 历史身份和 ETF 规模下的计算范围、全局网格、
表达式 DAG、物理分区与下游读取收敛为一条可测量的执行路径。它没有新增业务 Dataset，也没有把
运行参数写成新的数据契约。

## 1. 计算网格与范围

- 一次 Factor 请求只创建一个 `FactorInputWorkspace`。Calendar 与 valuation market 只规范化、
  去重和建索引一次；不同适用资产类型的运行组从同一 workspace 建立合法资格网格。
- 证券 × 交易日网格改为数组一次拼接，不再逐证券反复执行 `MultiIndex.append`。
- WP4.3 的 `computation_start/end` 现在实际约束输入与公式运行。有限窗口因子只额外读取声明的
  warm-up sessions，而不是对短窗口或增量修订重新计算整个 Run Context。
- 超过五个自然年的冷回填按五年输出块执行有限窗口因子并立即写入年度物理分区，限制临时长表；
  五年以内继续在一个共享 DAG 中计算，避免为了分块增加重复工作。
- `EMAWithSMASeed` 与 `WilderRSI` 是递推状态，不伪装成有限窗口。它们的冷计算保留完整输入历史，
  历史上游修订的影响范围传播到 revision 末尾。没有状态 checkpoint 时不做不安全的尾部截断。

## 2. 共享 DAG

派生输入与最终因子定义现在使用同一个 `ExpressionRuntime`。派生字段通过 `bind_input` 加入运行时，
不会为了每个派生输入重新验证全部 Series 或丢弃已经计算的表达式节点。节点语义哈希在同一运行时
按表达式对象缓存；相同子表达式仍以内容哈希共享。

运行统计新增 `evaluated_rows` 和 `input_series`，用来区分“公式节点很多”与“输入网格很大”。正式规模
基准中的 8 个典型因子只执行 24 个唯一节点，并发生 20 次 DAG cache hit。

## 3. 固定物理分区

`factor_value_daily` 固定使用 8 个 SHA-256 Security 哈希桶，年度仍是有界时间分区。桶号只由
`security_sid` 和固定桶数决定，不依赖一次请求选择了多少 Security，也不因资产池增加或减少身份而
移动已有 Security。

WP4.2/WP4.3 已生成的 29 桶 Series revision 仍可按原不可变 manifest 精确读取；若它成为需要追加或
历史修订的父 revision，系统检测到物理策略不同后执行一次带 lineage 的 `full_rebuild`，不会把 29 桶
和 8 桶混入同一个 child manifest。之后所有 child revision 沿用固定 8 桶主线。

在 623 个历史股票身份 + 20 个 ETF、756 个交易日、8 个因子的观测基准中，8 桶产生 192 个 Parquet
分区；中间 29 桶方案会产生 696 个分区，因此没有保留。物理桶数属于 v0.24 运行策略，不改变两个
Factor Dataset 的业务主键或字段。

## 4. 验证与读取缓存

兼容 Series 查找不再为了证明 manifest 身份而完整解码所有 Parquet。服务使用有界、线程安全、
包含路径/大小/mtime/payload hash 的对象验证缓存；新 revision 在 Dataset/Series/Head 发布前仍完整
验证所有对象，失败不会推进 Head。

下游 `load_factor_dataset`：

1. 先按请求日期裁剪 manifest 分区；
2. 每个选中 Parquet 在同一 Factor 结果会话内只解码一次；
3. 同一 Dataset grain 的第二次装配直接复用已验证 DataFrame；
4. 返回前继续检查定义身份、主键唯一性、行契约和请求窗口。

因此 Signal 与防御策略在同一研究任务中再次请求相同 Context/Factor 数据时，不会重复解码相同文件。

## 5. 验收证据

`scripts/benchmark_v024_factor_pipeline.py` 的正式证据位于
`reports/v0.24/wp4-factor-pipeline.v0.24.json`：

- 输入：623 个 stock 身份、20 个 ETF、756 sessions，共 486,108 条全局网格；
- 输出：8 个典型因子、3,271,584 行、192 个不可变分区；
- 冷计算并发布：96.56 秒（开启 `tracemalloc`）；峰值 277.14 MiB；
- 完全兼容复用：0.23 秒，且 `evaluation_stats` 为 `None`，证明没有执行公式；
- 首次完整装配：6.18 秒；同一会话第二次装配：0.00018 秒；
- 行校验和 `90c28c7b6cd837c8fa9b5e52534fc474e744a8b71db7492bf527269702b94391`，
  与优化前的同一 8 桶未分块结果一致。

Docker/PostgreSQL 与真实研究验收：

- PostgreSQL v0.24 baseline 集成测试：1 passed；
- 全量 unit tests：340 passed；
- 真实 2007-01-03 至 2026-06-30 S&P 500 研究数据、Ridge、weekly/monthly、10/20 bps 四分支：
  10/10 阶段完成，总耗时 209.58 秒；WP3 对照证据为 265.54 秒；
- 旧 29 桶兼容缓存在真实任务中正常读取，monthly 没有失败。

真实任务仍约有 102 秒用于 `resolve_inputs`。这已经与因子公式、Ridge 卡死和 monthly 契约错误明确
分离，是重复实验继续降时延时的最大剩余输入装载成本。WP4.5 将在不放宽 exact-lineage 的前提下，
把该证据接入调度、进度、取消、重试与诊断，并决定可复用 Run Input 的生命周期。
