# MigratoryBird v0.24 — WP3 最终验收

状态：**通过。唯一研究运行框架已建立，旧研究运行产物已清退，产品运行继续隔离。**

## 唯一当前主线

当前研究执行图固定为：

`AssetPoolService -> ResolvedRunInputs -> Factor -> Signal -> shared daily Model -> Schedule -> Strategy -> Backtest -> Evaluation`

- API 与 CLI 当前导入闭包合计 51 个模块；API 可达 50 个，CLI 可达 16 个。
- 两个入口的旧版本标记均为 0，兼容适配器为 0。
- API 只保留 25 个 v0.24 系统、研究目录、编译、会话任务和静态前端路由；Graph、Suite、旧
  publication 和产品运行路由均不存在。
- 前端只保留研究上下文、因子、模型、策略、启动、实验、planned 产品页和 API 页面。旧页面路径、
  Graph Workspace、Suite 结果页以及兼容重定向均已删除。
- 实验草稿、编译计划、任务进度和结果保持会话级；页面切换不会清除 task ID，显式 release 或进程
  结束才清除后端会话状态。

机器可读清单：`reports/v0.24/wp3-current-runtime-inventory.v0.24.json`。

## 真实 Ridge 验收

验收使用当前 PostgreSQL v0.24 基线和正式生产 App factory，而不是 synthetic shortcut：

- Asset Pool：`research_us_stock_sp500_historical`，revision
  `8184efa5-3deb-5461-8e5a-8c560ea65873`；
- 窗口：2007-01-03 至 2026-06-30；
- Signal：`core.total_return.w20`；
- Model：标准化 expanding daily Ridge，H21 forward-rank target；
- Strategy：large-cap Top 10；
- 分支：weekly/monthly × 单边 10/20 bps，共 4 个结果。

四个分支全部完成，monthly 未报错，结果接口可读，终态任务可 release。冷进程总耗时 265.5 秒：

| 阶段 | 观测耗时 |
|---|---:|
| 冷数据解析与装载 | 135.2 秒 |
| Factor/Signal 缓存解析 | 9.4 秒 |
| 训练上下文组装 | 7.4 秒 |
| Ridge 训练与日频评分 | 13.2 秒 |
| 双 Schedule 生成 | 3.1 秒 |
| 双频 Strategy 目标 | 33.1 秒 |
| 四分支 Backtest | 45.4 秒 |
| 四分支 Evaluation | 16.6 秒 |

原回测在进入 `simulate_backtest` 后超过 580 秒仍未完成。根因不是 Ridge 求解，而是每个交易日、
每个持仓都全量扫描资格和 lifecycle 区间，并使用高开销对象日期索引；Strategy 也会为仅成本不同的
分支重复扫描完整分数面板。修复后：

- 资格、停牌/退市和结算证据按 Security/Session 建立运行内索引；
- 行情保持原生时间索引并使用快速标量读取；
- 分数按决策日索引；同一 Schedule 的 10/20 bps 分支复用成本无关 Strategy target；
- Backtest 复用成本中性的 gross path，只在净值阶段应用成本；
- Asset Pool 按不可变 dataset revision 做进程内只读缓存；公开取数仍返回隔离副本，内部阶段使用
  run-owned 只读视图，避免重复整表深拷贝。

冷文件装载仍是当前最大单项成本。这不是 Ridge 计算，也不会在同一长期运行 API 进程里为相同
revision 重复读取；它保留为后续专门的存储格式/I/O 优化对象，不阻塞 WP3 唯一运行框架验收。

机器可读结果：`reports/v0.24/wp3-research-runtime-acceptance.v0.24.json`。

## 清退结果

已删除旧 Aggregation、Graph/Suite/Workspace、旧实验 orchestrator/worker/publication、旧 Signal/
Factor/Model publication、旧 API schema/client、旧前端页面和对应测试；同时删除会把已退役模块重新
列为候选的 WP3.0 旧审计脚本、旧基线报告和重复运行清单。旧数据库表和旧数据迁移产物已在 WP2
授权清理中完成，本轮未触碰当前 v0.24 数据库基线、canonical 数据、Factor/Signal cache 或模型基准。

隔离的产品模块不属于当前可达入口，仍保留旧标记并 fail closed；它属于 WP4
数据与因子流水线之后的独立产品工作包，不能被当前研究 API 调用。运行清单中的
`unreachable_candidates` 只是后续审查候选，不构成当前运行主线。

## 验证结果

- Python unit：322 passed；
- PostgreSQL v0.24 integration：1 passed；
- 前端：TypeScript、ESLint、2 files / 6 tests、production build 全部通过；
- Ruff 全树：通过；
- strict mypy（当前 v0.24 活跃闭包及验收脚本）：通过；
- 当前契约 release：校验通过；
- PostgreSQL 主库与测试库容器：healthy；
- OpenAPI JSON 与 TypeScript schema：已从当前 App 重新生成。

## 封板边界

WP3 后不允许新增旧路由别名、Graph/Suite 兼容层、旧 publication 或绕过 Asset Pool 的研究读数
路径。新增功能应从后续工作包沿唯一执行图扩展；若需要改变业务语义或冻结契约，必须显式重新
开启契约治理。
