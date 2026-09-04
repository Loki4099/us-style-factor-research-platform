# MigratoryBird v0.24 — WP3.4 唯一 Strategy / Experiment 运行层

状态：**核心运行闭环已建立；旧 API、worker 与前端尚未切换到本闭环，研究运行激活门继续
fail closed。**

本工作包实现冻结的 v0.24 Research Methods。没有新增一套业务契约，也没有把旧实验产物改名
为 v0.24。

## 1. 职责边界

唯一执行方向为：

`Run Context -> Factor -> Signal -> Model daily score -> Decision Schedule -> Strategy target -> Backtest -> Evaluation`

- `ExperimentRuntime` 是唯一编排入口。Strategy 不启动实验，也不自行查询 Asset、Factor、Signal
  或 Model 数据库。
- 每层只消费上一步返回的精确结果对象和 lineage。数据库/对象存储只在 Run Context、Factor 与
  Signal 已声明的边界访问；Strategy 和 Backtest 不重新解释上游身份。
- Factor、Signal 和日频 Model 对一个计划只运行一次。weekly/monthly 直到 Decision Schedule
  才分支，不允许因为频率重新训练模型。
- Strategy 缓存日频 score 的日期轴及 schedule 切片；10/20 bps 成本分支不再反复复制和解析完整
  score panel。Backtest 同样按 Run Context 缓存规范化后的 execution/benchmark panel，并只模拟
  一次与成本无关的持仓/gross path；10/20 bps 结果从该路径分别派生，不再重复整个日频循环。
- 一个实验 cell 必须同时包含主场景 `10 bps/side` 和压力场景 `20 bps/side`；缺少任一场景，
  `ExperimentPlan` 在启动前拒绝。

## 2. Decision Schedule

`DecisionScheduleService` 只绑定 calendar revision、frequency、决策范围和执行规则。weekly 取每个
ISO 周的最后共同交易 session，monthly 取每个自然月的最后共同交易 session；两者都在下一共同
交易日 `open_adj` 执行。相同身份在内存中精确复用。

frequency 不进入 Run Context、Factor、Signal、training context 或 daily score 身份。这样修复了
旧 monthly 路径单独创建 target/训练工作的结构性错误；monthly 与 weekly 的差别只剩较稀疏的
采样日。

## 3. Strategy

`StrategyRuntime` 从指定 decision session 的现成 daily model score 构造目标权重：

- ETF 支持冻结的 Top 1/2/3；large-cap 支持 Top 10/20 与 half-K 留存缓冲；
- 只在当日 eligibility interval 内选股；低于 90% rankable coverage、证券数不足或输入晚于
  cutoff 一律 fail closed；
- 按永久 `security_sid` 确定性排序，处理边界同分，并保存完整的决策时点候选顺序；执行时新入选
  证券若不可交易，只能沿这份既定顺序向下递补，禁止用执行日信息重排；
- 已持有但暂时不可交易的证券冻结在最后合法收盘估值并占用一个横截面名额；恢复交易后，若已
  离开资产池，则在下一次正常策略调仓卖出，若仍在池内则重新参与正常排名；
- 不含止盈、止损、trailing stop 或隐式 Defense 字段。

v0.24 唯一防御变体为 `rsp_spy63_relative_strength_defense`，显示名为
`RSP/SPY 63日相对强弱防御`：

- 直接消费因子层已经物化的 `context.RSP_SPY_REL_LOGRET_63`，不在策略或实验层重复读取、拼接、
  计算 RSP/SPY；风险分数是该因子值的相反数；
- 在独立 weekly schedule 上执行，阈值为每个执行年度开始前、剔除 13 个计划周后的历史扩展
  75% 分位数；高风险周把风险预算降到 50%，否则为 100%；
- weekly 防御事件只按比例缩放当时可交易的持仓，不重新做 monthly/weekly 选股；冻结持仓原样
  保留。若冻结敞口已超过 50%，实际风险权重可以高于目标，但必须留下约束原因；
- 研究 Asset Pool 已固定 RSP 与 DGS3MO 精确 revisions。现金储备按区间起点可获得的最新
  DGS3MO、ACT/365 单利计息；陈旧超过 5 个自然日告警，超过 10 日阻断，不允许零利率回退。

## 4. 动态成分与回测

本轮发现旧读取语义违反已有资产契约：它把 valuation 数据裁到“当日可选成分”，导致上次调仓
已经持有、随后退出标普成分的证券在卖出前丢失价格。v0.24 已将同一份 quality-passed valuation
revision 一次装载后投影成：

1. `selection`：逐日与 eligibility interval 相交，仅供 Factor/Signal/Model/Strategy 使用；
2. `execution`：只限该 Asset Pool 曾经合格的 Securities，但不在成分退出日截断，仅供 Backtest
   对已有持仓估值、成交和退出。

这不是新增 Dataset role，也没有第二份修订身份。Docker 主库实测历史标普池含 640 个 eligibility
interval、623 个 Securities；selection 为 1,943,381 行，execution 为 3,075,635 行，二者来自同一
revision。原始修订中不属于该池的 Securities 仍被排除。

`BacktestRuntime` 只要求当日实际持有或成交的证券有合法 `open_adj`/`close_adj`，不再要求所有
历史成分每天都有行情。可选且可交易的证券缺价属于上游数据缺陷，必须补数，或从受影响的
eligibility interval 中剔除并披露 PIT 完整度损失，绝不静默跳过。只有存在明确停牌/生命周期证据
时，已持仓证券才能按最后合法收盘冻结估值。

完整 lifecycle settlement 会在证据声明的实际结算日执行，不等待策略调仓：现金腿进入储备，
证券腿转换成继承证券；该转换不是主动交易，不收交易成本。普通收益始终只用系统 total-return
adjusted price；as-traded close 仅在这个逐股结算条款换算以及 Product 当前价格显示中使用。

组合按日自融资，下一共同 session 开盘调仓、收盘估值；交易成本对买入与卖出名义金额各收一次，
不再额外乘“双边”系数；SPY 使用系统 total-return adjusted price 做无摩擦 buy-and-hold 基准。

## 5. Evaluation 与任务状态

Evaluation 只生成冻结的 full-history、10y、4y、1y 窗口以及 CAGR、相对 CAGR、Sharpe 和最大
回撤。短历史窗口明确 excluded。储备收益使用已绑定的 DGS3MO；评价层尚未声明独立无风险
收益 revision 时，Sharpe 仍明确返回 `risk_free_dataset_not_bound`，不会把储备代理悄悄兼作
绩效无风险基准。

`ExperimentTaskScheduler` 使用进程内队列保存 task、阶段事件、失败原因与最终结果：

- v0.24 只开放一条串行执行 lane，先消除旧 worker 并发写 publication/queue 所造成的后冲突；
- 页面组件卸载不会取消任务；同一 task ID 返回同一状态；
- 只有明确 cancel 才在安全阶段边界终止；只有终态任务可以 release；
- 研究任务、进度和结果不写入永久数据库，进程重启后不会恢复，符合 browser-session-only 的
  当前产品约束；
- `assemble_training_context` 与 `train_and_score_daily_model` 现在是真实分离的工作阶段，不再用
  空阶段制造虚假进度。

## 6. 验收与边界

已覆盖：weekly/monthly 共用一个 Model 结果；monthly 正常完成；10/20 bps gross path 一致且
20 bps net 更低；动态成分退出后可估值并卖出；未持有证券缺一日价格不阻断；持仓证券缺价阻断；
冻结持仓占位、执行时候选递补、候选耗尽留现金；RSP/SPY63 年度因果阈值与 50% 风险预算；
DGS3MO availability/staleness；现金与继承证券生命周期结算；非法旧防御名与止损字段拒绝；
Factor/Signal/Model 只执行一次；成本敏感性缺失时拒绝启动；任务切页语义下保持并可显式释放。

WP3.4 没有宣称用户当前页面已经切到新运行时。旧 API/suite worker/前端仍是 v0.22/v0.23 闭包，
因此继续保持研究 worker 不激活。下一工作包必须以薄 v0.24 API 接上本调度器，迁移浏览器
session store 和路由运行身份，再删除旧 Strategy/Experiment queue、publication、suite 和前端
兼容路径。只有切换完成后，“离开页面再返回进度仍存在”才算用户可见地修复。
