# MigratoryBird v0.24 — WP5.2 运行数据平面优化

状态：**完成。** 本工作包只优化冻结 Dataset revision 到 Run Input bundle 的读取、
PIT 资产池投影和精确上下文复用；没有修改因子公式、Model、Strategy、Backtest、
Evaluation 或任何 v0.24 数据契约。

## 1. 根因

冷运行的 `resolve_inputs` 之所以需要约 101–105 秒，不是 Ridge 训练，也不是数据契约
验证项数过多。真实 2007–2026 估值修订的分解观测为：

| 子步骤 | 输入规模 | 修改前 |
|---|---:|---:|
| Parquet 读取 + revision/object 验真 | 2,827,085 行 | 14.771 s |
| 资产池总体投影 | 2,827,085 行 | 0.057 s |
| PIT selection 资格过滤 | 640 个区间 | 78.685 s |

旧 PIT 过滤对 640 个资格区间逐个扫描 282.7 万行市场表，复杂度接近
`rows × intervals`。这些重复全表比较没有增加任何 revision identity 或数据质量保证。

## 2. 实现

- 估值表只按 `security_sid` 分组一次，每个 PIT 区间只比较该 Security 的行。
  复杂度收敛为一次全表分组加各 Security 自身行的区间比较。
- session 轴使用 NumPy `datetime64[D]` 并保留 `[effective_from, effective_to)` 半开区间；
  `selection_eligible` 的 member、warm-up、selectable 和 eligible 门禁未改。
- Run Context 的窗口复验改为 Pandas Timestamp 向量比较，避免将百万行日期转成
  Python `date` 对象；窗口边界、非空、Asset Pool 逃逸检查和 canonical sort 均保留。
- `valuation_market` selection 和 `execution_market` 仍源于同一次、同一不可变
  Dataset revision 读取；没有新增第二读取路径。

真实数据上，新 PIT 过滤产生同样的 1,943,381 行，耗时 0.617 秒，该子步骤约
127 倍加速。

## 3. 未放宽的质量门

以下冷读取成本仍然存在，且没有为换取速度而删除：

- PostgreSQL Dataset revision、当前 Data Contract attestation 和 object locator 的一致性；
- manifest SHA-256、每个选中 Parquet object SHA-256、字节数和行数；
- PostgreSQL partition metadata 与 manifest partition 的双向一致性；
- subject/year 物理分区边界、业务主键唯一性和请求窗口；
- Asset Pool exact revision 重解析、quality gate、membership、bindings 和 lifecycle 重绑定。

因此冷输入仍需约 19 秒，其中主体是对本地不可变数据对象的真实读取和首次字节
验真，不应该冒充为“可删掉的契约开销”。同一进程内只对完整 revision identity 一致的
Run Input bundle 复用，不做日期或频率的模糊命中。

## 4. 验收

同一 PostgreSQL、同一 `full_cycle_2007` Ridge、weekly/monthly、10/20 bps 四分支：

| 指标 | WP5.0 冻结基线 | WP5.1 | WP5.2 | 相对 WP5.0 |
|---|---:|---:|---:|---:|
| `resolve_inputs` | 100.777 s | 105.396 s | 19.331 s | -80.82% |
| 冷运行总计 | 201.885 s | 210.302 s | 122.283 s | -39.43% |
| exact repeat | 3.429 s | 3.833 s | 3.981 s | 低于 5 s 门槛 |

- Plan fingerprint 仍为
  `e522d6b6623954ed7badb0fe18aa850ec00da64b1cdf28290dd06fffb270d7fa`。
- Result fingerprint 仍为
  `7d91d9d8021df26675854d36b30e9cf2496b868097dd2ddde71a43690fbafbe1`。
- weekly/monthly 和两个双边成本分支全部完成；精确复跑的输入、Plan 和 Result 身份全部一致。
- 356 个 unit tests 通过；PostgreSQL v0.24 baseline integration 1 个通过；Ruff、本轮修改源码的
  mypy 和 current contract release 验证通过。

机器证据位于 `reports/v0.24/wp5-2-run-data-plane.v0.24.json`，可通过
`scripts/accept_v024_run_data_plane.py` 重现。

WP5.2 已把最大的运行数据平面异常清除。剩余主要冷运行成本不在输入层，而在
`build_strategy_targets`、`simulate_backtest` 和 `evaluate_results`；它们应当在后续工作包
按各自业务语义优化，不在 WP5.2 跨边界修改。
