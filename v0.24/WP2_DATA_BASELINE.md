# MigratoryBird v0.24 — WP2 数据基线

WP2 的唯一当前成果是 PostgreSQL `style_rotation_v024`、`data/v024` 下由活跃 Asset Pool 精确绑定的不可变 Dataset revisions，以及四个按 profile 隔离的 Asset Pool heads。资产数量、成员名单和覆盖日期都是 revision 数据，不是契约常量。

## 当前入口

| Profile | Activation channel | Membership semantics |
| --- | --- | --- |
| `research_backtest` | `research_us_stock_sp500_historical` | evidence-backed reconstructed historical membership |
| `research_backtest` | `research_us_etf_exact20` | fixed research selection with per-listing entry dates |
| `production_current` | `production_us_stock_sp500_current` | current public proxy with official listing cross-check |
| `production_current` | `production_us_etf_exact20` | current eligibility over the fixed ETF research selection |

每个入口只通过 `AssetPoolService` 读取，并精确绑定 `calendar`、`valuation_market`、`benchmark_market` 三个 Dataset roles。研究和生产具有独立的质量评估、eligibility 和 head；不能跨 profile 解析。

## WP2.5 验收

```powershell
.\.venv\Scripts\python.exe scripts\accept_v024_asset_pools.py
```

验收是只读、fail-closed 的，并在全部检查通过后原子写入 `data/v024/wp2.5-asset-pool-acceptance.json`。它检查：

- 唯一 v0.24 契约发布与唯一 v0.24 数据库 schema/table 基线；
- 四个且仅四个预期 active heads，以及 pinned revision 可重放和跨 profile 隔离；
- 每个 Asset Pool gate、Dataset profile assessment、binding 和 lineage input 的精确一致性；
- 所有绑定 Parquet partition 的字节数、SHA-256、行数、主体范围和日期范围；
- eligibility 过滤后没有多余或缺失的 Security；
- 下游价格只有系统按现金分红、资本利得分配和拆股计算的 total-return coordinate，且 OHLC 几何合法；
- 不使用固定股票数量或固定覆盖日期宣告数据合格；研究股票只验证当前验收标准要求覆盖 2007-01-03。

## WP2 收尾结果

2026-09-03，WP2.5 在 legacy 数据库存在时首次通过，并在 legacy 数据库及旧文件全部删除后再次执行。收尾永久删除：

- legacy PostgreSQL `style_rotation` 数据库；
- `data/v022_sp500_input` 迁移输入副本；
- `artifacts` 历史运行结果与备份；
- `.codex_work` 临时审计和恢复副本；
- `build` 与 `cache` 生成目录。

`data/v024`、`style_rotation_v024`、v0.24 契约发布、迁移、实现、测试和 WP2.5 验收证据继续保留。最终验收必须在上述旧产物均不存在时通过。

仍被后续 WP3–WP6 替换的旧因子、实验、产品运行代码不属于 WP2 数据产物；不得为了目录名称整齐而在本阶段误删。它们必须在对应模块完成 v0.24 替换并通过验收后清退。
