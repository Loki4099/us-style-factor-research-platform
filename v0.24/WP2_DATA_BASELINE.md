# MigratoryBird v0.24 — WP2 数据基线

WP2 的唯一当前成果是 PostgreSQL `style_rotation_v024`、`data/v024` 下由活跃 Asset Pool 精确绑定的不可变 Dataset revisions，以及八个按 profile 隔离的 Asset Pool heads。资产数量、成员名单和覆盖日期都是 revision 数据，不是契约常量。

## 当前入口

| Profile | Activation channel | Membership semantics |
| --- | --- | --- |
| `research_backtest` | `research_us_stock_sp500_historical` | evidence-backed reconstructed historical membership |
| `research_backtest` | `research_us_etf_exact20` | fixed research selection with per-listing entry dates |
| `research_backtest` | `research_cn_etf_style9_plus_star1` | reviewed style 9 plus optional STAR 1 selection |
| `research_backtest` | `research_cn_etf_industry6` | reviewed industry 6 selection |
| `production_current` | `production_us_stock_sp500_current` | current public proxy with official listing cross-check |
| `production_current` | `production_us_etf_exact20` | current eligibility over the fixed ETF research selection |
| `production_current` | `production_cn_etf_style9_plus_star1` | current style ETF eligibility from exact Sina evidence |
| `production_current` | `production_cn_etf_industry6` | current industry ETF eligibility from exact Sina evidence |

每个入口只通过 `AssetPoolService` 读取，并精确绑定其所需的 Dataset roles。研究与生产的隔离发生在质量评估、资产状态、release/head 和消费权限上，不发生在不可变数据载荷上：同一份通过各自 profile 评估的 Dataset revision 可以被两边引用，生产数据也可在通过研究门后发布为新的研究 release，但运行时禁止跨 profile 偷换 head。美股生产池的 SPY、RSP 与 DGS3MO 参考角色因此复用已存在的不可变 revision，同时持有独立 `production_current` 评估。A 股以 510300 作为当前研究与生产基准，同时保留 XSHG/XSHE 两套 Listing 日历身份；实验模型和调仓只使用入选资产日历的共同交易日。原 WP2 的固定暖机资格语义已经由后续契约纠错替代：资产层不再决定具体实验 readiness。

A 股历史研究基线来自用户已人工清理并做过有限 Wind 收盘价核验的数据；Wind 核验仅覆盖大小盘、成长和红利四条代表序列，不能扩大解释为全池验证。生产刷新通过 AkShare 提供的已审阅解码逻辑读取并精确保留 Sina 历史与复权行动响应，系统自行从原始 OHLCV、拆分比例和现金分配生成唯一总回报坐标，既不发布 Yahoo A 股数据，也不把供应商后复权价格作为系统价格。

`scripts/refresh_v024_cn_etf_production.py` 是 A 股每日调度的唯一入口：先刷新包含 510300 基准的风格池，再刷新行业池。每条 lane 使用最新安全完成交易日、1,262 个交易日保留窗口、10 日重叠复核和不可变原始快照；通过质量门后才以 compare-and-swap 推进 production head。失败、缺数或部分下载只留下审计记录，上一份合格 head 继续供未来 Product 使用。

## WP2.5 验收

```powershell
.\.venv\Scripts\python.exe scripts\accept_v024_asset_pools.py
```

验收是只读、fail-closed 的，并在全部检查通过后原子写入 `data/v024/wp2.5-asset-pool-acceptance.json`。它检查：

- 唯一 v0.24 契约发布与唯一 v0.24 数据库 schema/table 基线；
- 八个且仅八个预期 active heads，以及 pinned revision 可重放和跨 profile 隔离；
- 每个 Asset Pool gate、Dataset profile assessment、binding 和 lineage input 的精确一致性；
- 所有绑定 Parquet partition 的字节数、SHA-256、行数、主体范围和日期范围；
- 客观资产状态过滤后没有逸出冻结成员修订的 Security；
- 下游价格只有系统按现金分红、资本利得分配和拆股计算的 total-return coordinate，且 OHLC 几何合法；
- 不使用固定股票数量、固定回测起点或下游最长 warmup 宣告资产数据合格；2007-01-03 只允许作为实验层参考日期。

## WP2 收尾结果

2026-09-03，WP2.5 在 legacy 数据库存在时首次通过，并在 legacy 数据库及旧文件全部删除后再次执行。收尾永久删除：

- legacy PostgreSQL `style_rotation` 数据库；
- `data/v022_sp500_input` 迁移输入副本；
- `artifacts` 历史运行结果与备份；
- `.codex_work` 临时审计和恢复副本；
- `build` 与 `cache` 生成目录。

`data/v024`、`style_rotation_v024`、v0.24 契约发布、迁移、实现、测试和 WP2.5 验收证据继续保留。最终验收必须在上述旧产物均不存在时通过。

仍被后续 WP3–WP6 替换的旧因子、实验、产品运行代码不属于 WP2 数据产物；不得为了目录名称整齐而在本阶段误删。它们必须在对应模块完成 v0.24 替换并通过验收后清退。
