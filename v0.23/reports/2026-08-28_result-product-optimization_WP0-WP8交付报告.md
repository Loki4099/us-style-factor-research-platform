# 候鸟 v0.23 分区间诊断与 Product 持续建议 WP0–WP8 交付报告

> 日期：2026-08-28  
> 对应冻结计划：`候鸟v0.23_分区间回测诊断与Product持续推荐排名优化冻结计划.md`  
> 数据库 revision：`20260828_171_product_reco`

## 1. 交付结论

- WP0–WP8 已完成开发、迁移、历史诊断回填、真实 API 与浏览器验收。
- 40 份 current Result Evidence 已幂等发布四窗口诊断；代表性 Result 的全历史为
  `2007-01-03 → 2026-06-30`，共 4,903 个日线观测。
- Product 页面已经把 Current Recommendation、最新成功 OOS、当前 Pipeline 与 Raw Pricing
  分离；失败、等待或定价过期不再清空 Last-known-good 权重。
- Ranking 支持 ETF 20/20、股票前 50 与游标翻页、搜索以及 CSV/JSON 导出，且全部绑定同一
  Recommendation fingerprint。
- Product Worker 已进入默认启动和独立 Readiness，不再依赖隐藏 opt-in。

## 2. 当前运行依赖图

```text
冻结 Result Evidence
  ├─ 完整 Strategy / SPY NAV
  ├─ Portfolio Evaluation Context
  └─ 冻结 Reserve Dataset Artifact
       ↓ 只切片，不重跑策略
v023_result_interval_diagnostic（append-only）
       ↓
Current Result API ──→ FrozenBacktestPanel
                         ├─ 全历史
                         ├─ 近 10 年
                         ├─ 近 4 年
                         └─ 近 1 年

Product-consumable Dataset Head
       ↓
Product Input → Product Runtime
       ↓
Recommendation Work Item / Attempt Ledger
       ↓
v023_product_recommendation + immutable members
       ↓ 原子 Head Activation
Current Recommendation API
  ├─ 建议权重与完整排名
  ├─ Latest completed OOS
  ├─ Latest attempt / next pipeline
  └─ Product-specific Raw Pricing coverage
       ↓
Current Product 页面
```

GET 请求只读取已发布证据；不会在页面访问时运行模型、重新排序或写数据库。

## 3. 真实环境发现并修复的问题

1. `171` 初版 revision ID 超过 PostgreSQL `alembic_version.version_num VARCHAR(32)`。
   已缩短为 `20260828_171_product_reco`，并增加全迁移链 revision 长度回归测试。
2. 区间发布服务错误引用不存在的 `dataset_publication.dataset_fingerprint`。
   已统一使用冻结 Dataset Artifact 的 `semantic_fingerprint`，并增加合同测试。
3. Docker Desktop 在 Windows 11 25H2 Build 26200 上命中已知 AF_UNIX stale socket 缺陷。
   已在完全退出后同时隔离 `Docker/run` 与 `docker-secrets-engine`，保留可恢复备份；Engine、
   原容器与全部 volumes 均验证存在，未执行 Factory Reset。

## 4. 当前 Product 数据边界

当前唯一 Product 是股票策略，但数据库的 current `product_consumable` Head 目前只有
`us_etf_daily_market_exact20`；股票研究数据截至 2026-06-30，不能冒充 2026-08-21/28 的
当前股票成员与行情。因此真实 Product Recommendation 当前诚实返回 `unavailable`，页面明确说明
不会拿回测末期持仓伪造本期建议。Product Worker 与恢复机制本身已在线；待股票 current 数据
完成合法发布和激活后会自动创建并恢复 Recommendation 工作。

## 5. 验收证据

- Alembic：生产库从 `20260827_169_current_worker` 升级至
  `20260828_171_product_reco (head)`。
- 历史回填：40/40 Result Evidence 成功生成四窗口诊断。
- 代表性窗口：全历史 4,903 点；近 10 年 2,513 点；近 4 年 1,003 点；近 1 年 252 点。
- API Health：`system_version=0.23.0`、数据库 head 正确。
- Product Readiness：`ready=true`、worker key 为 `current-product-worker-local`。
- 浏览器：唯一 8000 前端显示 v0.23；四窗口切换成功；Product 三状态分离；控制台 0 error/warn。
- Python：1,354 passed，118 个需独立测试库环境的集成用例 skipped，1 条第三方弃用 warning。
- Ruff：通过；Mypy：406 个 source files 通过。
- Frontend：ESLint 通过；Vitest 68/68；TypeScript 与 Vite production build 通过。
- OpenAPI 与生成的 TypeScript schema 已同步。

## 6. Docker 恢复副本

本次仅移动 socket 运行目录，未删除 Docker 数据：

- `C:\Users\17866\AppData\Local\Docker\run.recovery-20260828-090833`
- `C:\Users\17866\AppData\Local\docker-secrets-engine.recovery-20260828-090833`

这些目录不是镜像、容器或 volume 数据。为保留可恢复性，本轮不删除。
