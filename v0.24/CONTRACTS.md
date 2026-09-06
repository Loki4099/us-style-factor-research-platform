# MigratoryBird v0.24 总数据契约

v0.24 只有一个有效契约发布。机器可执行的定义只来自发布清单列出的五个 JSON 组件；本文档只解释它们的边界，不创建第二份字段或公式定义。

WP0.6 已完成跨模块审计，该发布现已冻结为后续数据库和模块实现的唯一基线。冻结不意味永不修改：只有发现可复现的契约错误或明确无法实现的语义矛盾时，才重新打开契约；修改后必须重新校验五个组件及整张依赖图。单个模块不得通过本地 overlay、兼容别名或另一份隐藏字段表绕过冻结发布。

每个组件必须在文件顶层声明 `contract_kind` 和 `contract_version`，且文件名必须包含完整版本号，例如 `assets.v0.24.0.json`。发布清单、清单槽位、文件名和文件内身份四者必须一致；无版本文件、未列入清单的文件以及重复的 `catalog_version` / `registry_version` 根字段均拒绝加载。`schema_version` 只描述该 JSON 的结构，数据修订号和方法自身版本仍保留各自独立语义。

## 五个契约组件

1. `data_contracts`：定义数据集的颗粒度、字段、主键、可用时间、上游依赖、缺失语义和存储策略。
2. `assets`：定义资产身份、上市关系、标识有效期、研究人群、生命周期、资格区间、质量门和资产池发布结构；不保存当前证券清单、数量或覆盖率。
3. `factors`：定义因子公式、输入字段、算子与因子包。
4. `research_methods`：定义目标、训练方法、模型、决策日程、策略和防守方法。
5. `products`：定义产品身份、版本、晋升、部署、模型状态、当前推荐、失败续接与彻底清除语义。

依赖方向固定为：`data_contracts -> assets -> factors -> research_methods -> products`；因子同时引用数据集字段和通过质量门的资产池，产品必须引用其上游四个组件的精确身份。禁止继承、overlay、兼容别名和运行时字符串改写。发布清单用 SHA-256 锁定五个组件的字节内容；v0.24 目录中出现未列入清单的 JSON 会直接校验失败。

语义身份的权威也只保留一份：数据组件负责 Dataset Revision，因子组件负责 Factor Materialization，研究组件负责 Training Context、Model Score、Decision Schedule 和 Experiment，产品组件负责 Product Version、Model State 和 Recommendation。数据集可以携带这些外部身份，但不得再定义一套不同的哈希字段。

## 资产契约边界

资产契约只规定什么样的资产数据可以存储和交给因子层，不描述“当前有多少只股票”或“当前有哪些 ETF”。具体成员、证券数量、起止日期和覆盖率属于数据库中的不可变数据修订；它们只能从已激活的资产池发布派生，不能写回契约常量。

资产处理链固定为：`Security -> Listing -> Provider Identifier Interval -> Universe Membership Interval -> Lifecycle Event -> Data Revision Qualification -> Asset Pool Data Binding -> Profile Eligibility -> Quality Gate -> Asset Pool Release`。股票与 ETF 使用同一套 Listing 日线 OHLCV 类别和质量规则，不再存在 ETF 专用的法定行情入口。

v0.24 只声明当前实际治理的日线 OHLCV 及其日历、参考序列和下游研究结构，不提前虚构 Level 2、新闻等尚未实现的数据字段。将来增加新的数据类别时发布新的契约修订，但不因此改变 Security / Listing 身份结构。

质量门只有 `passed` 与 `blocked` 两种准入结果。警告只能披露覆盖范围、来源与回溯数据限制；它本身既不赋予准入，也不构成第三种状态，只有 `passed` 的精确 profile 评估可以激活数据。身份冲突、有效期重叠、交易日内缺失、非法价格或成交量、币种冲突、公司行动重复应用、历史预热不足、生命周期或结算证据缺失以及 lineage 不闭合，都会阻断受影响资产进入下游。

因子层收到的唯一合法研究边界是：规范市场行与精确研究资格区间的交集，并携带 `asset_pool_revision_id`、`data_binding_set_id` 和 `quality_gate_id`。超出人群的行应当不存在，而不是伪装成缺失值；因子层不重新清洗资产数据，只固定已通过的研究资产池发布。

同一个不可变数据 revision 本身不带研究或生产身份。它必须分别接受 `research_backtest` 与 `production_current` 质量评估，一个 profile 通过不代表另一个也通过。研究资产池进入不可变的 pinned release；生产资产池通过 compare-and-swap 更新 current head，刷新失败或部分完成时继续使用上一份通过版本。

研究门要求 PIT 或有证据的历史成分、逐 Listing 的有效期与覆盖区间、最长研究 warmup、完整生命周期以及精确可重放 lineage。生产门不仅要求最新已完成交易日，还要求每个当前可用 Listing 拥有最长因子、信号与模型回看期加 warmup；“尾部很新但历史不足”必须阻止该 Listing 或整个发布进入生产。生产数据不得代替冻结的研究数据执行历史回测。

## 两条合法消费流

```text
供应商原始响应（不可变证据）
  -> 用途中立的日线 OHLCV DatasetRevision
     -> research_backtest 独立质量评估
        -> 冻结 Asset Pool / Dataset release
        -> 因子 -> 信号 -> 模型 -> 日频分数
        -> 决策日程（weekly / monthly 只在这里分叉）
        -> 策略目标 -> 按日回测路径
        -> 用户确认后原子晋升为 Product-owned Research Evidence
     -> production_current 独立质量评估
        -> 原子更新 production head
        -> 当前因子 / 信号
        -> 仅在 Product weekly / monthly 决策日训练监督模型
        -> 完整推荐快照落库后 CAS 更新 current head
```

产品页面可以同时固定一个生产 head 用于当前推荐，并固定一个研究 release 用于展示回测表现，但两者的身份和质量凭证不能混用。实验草稿与普通实验输出不永久保存；产品定义、部署、推荐及产品展示需要的回测快照属于可持久化产品记录。

## 产品持久化边界

v0.24 Product 只提供建议目标资产配置，不连接券商，不产生订单、成交、买卖数量或真实账户仓位。Product Definition 是稳定产品身份；Product Version 冻结契约发布、精确的研究资产池 revision、因子、信号、模型、策略、防守、日程、成本和刷新策略。名称与说明可修改但不进入方法身份；任一计算语义变化都必须生成新的不可变 Product Version，同一产品最多一个活跃版本。

实验晋升必须由用户确认，并在一次原子操作中创建 Product Version 与 Product-owned Research Evidence。产品证据复制已校验的双成本回测路径、SPY 基准、评价窗口、方法身份、精确研究数据 lineage 和全部警告。来源实验身份只是无外键的审计值；实验会话删除后，产品回测必须仍能从产品自有证据独立读取，禁止临时重算替代。

经研究质量门判定为 `passed` 的证据型历史成分重建允许晋升，但必须无损携带上游警告。至少 `historical_membership_retrospective` 与 `retrospective_price_snapshot` 在适用时必须永久出现在产品证据和页面披露中，不得将其宣称为供应商原生 PIT。

监督模型仅在所绑定的 weekly 或 monthly 决策日到来时重新训练。训练矩阵只在当次尝试中存在；发布的模型状态必须保存特征顺序、预处理状态、系数或估计器状态、超参数、训练窗口、截止时间和精确输入修订。训练或后续计算失败时不发布新模型或推荐，不静默复用旧模型；上一份成功推荐继续可见但标记 `carried_forward_degraded`。没有任何成功推荐时显示 unavailable，禁止用回测终点持仓伪造当前建议。

推荐是包含完整候选人群、缺失原因、分数、排名、入选状态、缓冲保留、风险/防守/储备目标权重和精确生产数据身份的不可变快照。只有快照完整落库后才能用 compare-and-swap 替换 current head。as-traded 当前价可在读取时仅用于展示，不进入推荐身份也不改变目标权重。

Product 持久存在时保留定义、版本、产品自有研究证据、已发布模型状态、已发布推荐、部署状态与 current head。`retired` 不是持久生命周期状态，而是彻底清除命令：必须删除整个产品及其所有版本、证据、模型状态、推荐、指针和产品专属运行记录，并验证数据库行与对象载荷都不再存在。共享的上游资产、因子和其他产品引用的修订不属于清除范围；恢复已清除产品必须从新的实验晋升重新建立。

数据集之间传递不要求“每一层都通过 PostgreSQL 全表读写”。PostgreSQL 只保存身份、版本、质量、lineage 与激活元数据；大型面板使用按稳定 `listing_sid` 哈希桶和交易年分区的不可变列式 revision。增量更新只重写受影响分区，未变化分区引用父 revision，避免全历史重复计算和巨大重复 manifest。

## 价格坐标

研究、因子计算和回测只使用系统计算的 total-return adjusted OHLC。Yahoo/yfinance 的 `Adj Close` 只是源证据与对账依据，不是法定输入。

对已经做过拆股归一的供应商 OHLC，系统使用现金分红与资本利得分配构建前向累积的总回报坐标：

```text
r_t = (C_t + D_t + G_t) / C_(t-1) - 1
TRI_base = 1
TRI_t = TRI_(t-1) * (1 + r_t)
factor_t = TRI_t / C_t
OHLC_adj_t = OHLC_provider_split_normalized_t * factor_t
```

供应商已归一的 OHLCV 只用于成交额、流动性、容量和市场冲击计算，不用于收益、趋势或回测收益。反推的 as-traded 收盘价只能在产品页面读取当前推荐时作为市场价展示，不代表真实账户仓位，也禁止进入因子、信号、模型、策略和回测。

坐标的第一个已发布交易日固定为基点。追加新数据不会重缩放旧历史；如果要向基点之前回填，必须发布新的价格坐标版本。

## 身份与时间

- 市场行的主体是 Listing SID，因为交易场、币种和 ticker 属于上市关系。
- 因子及之后的证券输出在研究和生产 profile 中都使用 Security SID，禁止使用旧 `asset_id` 或 Listing SID 作为下游主体。
- VIX 等不可交易市场参考序列使用 `series_key`；交易日历使用 `calendar_key`。
- 每个数据集同时声明事件时间和可用时间。利率观测的 `available_date` 与 `observation_date` 分离，不得使用未声明的填充来伪造当时可知性。

## 因子契约边界

因子注册表是 v0.24 唯一的公式权威，统一定义 216 个因子、53 个算子和 9 个因子包。数量只从实际列表计算，不再在同一文件中保存一份容易漂移的 `count_attestation`；发布清单负责锁定文件字节，注册表本身不再重复保存另一套组件哈希。

因子公式是用途无关的：研究与生产使用完全相同的公式、算子版本和输入语义，区别只在所绑定的 `research_backtest` 或 `production_current` 资产池发布及其质量凭证。因子层不得重新清洗数据、扩大人群或用另一 profile 的数据替代。定义中的 `research_status` 只表达研究成熟度；旧的 `research_only` 部署标签已删除，尚未正式验证的定义统一标作 `exploratory`，能否进入某个产品由后续方法和产品准入决定。

长期持久化的最小单位是“一个因子定义的日频序列 revision”，不是一次实验选中的因子组合。稳定 Series 身份固定 usage profile、`universe_definition_id`、因子定义及其完整语义指纹；每个不可变 Series revision 再固定 `asset_pool_revision_id`、`data_binding_set_id`、`quality_gate_id` 以及该因子实际依赖的 Dataset revisions。这样普通数据刷新只推进同一 Series 的 revision，资产池方法或因子语义真正变化才创建新 Series。完整语义指纹覆盖表达式、分数变换、算子语义版本、派生输入、数值与可用时间语义、相对历史要求、实体轴和适用资产类型。全局 Factor Registry 指纹只是发布 lineage；新增或修改一个无关因子不得使其他因子序列失效。

因子包、本次选中的定义集合和实验请求区间只是计算与读取计划，不进入 Series 或 revision 身份。请求区间只声明最小覆盖需求；更长的兼容 revision 可直接裁剪读取。输入 lineage 只绑定该定义通过字段和派生输入闭包真正达到的数据，但必须始终包含资产池人群与交易日历；无关利率或参考市场修订不得使纯 OHLCV 因子失效。

每个公式输入都显式绑定到 `data_contracts` 中的某个数据集字段，并声明主体解析和可用时间规则。因子定义只保存相对历史要求，例如 252 个可用交易日或 60 个日历月；“最早可计算日期”和“2007-01-01 是否可用”必须在绑定具体资产池发布后计算，禁止写进公式契约。任一 Security 出现不允许的历史缺口时，其连续可用历史重新计数；人群外的行直接不存在。

证券面板因子写入 `factor_value_daily`，主键是因子、Security 与交易日；市场参考和横截面上下文写入 `factor_context_value_daily`，每个因子和交易日只存一行。上下文只在模型矩阵装配时按 Security 广播，数据库不得永久保存重复副本。两类结果均长期保存为分区列式 revision，revision 级 lineage 只写一次 manifest，不在每一行重复。物理时间块大小由性能基准决定，不写死“每块32只证券”或当前资产数量。发布必须遵循 staging、校验、不可变 revision、原子推进 head 的顺序；失败或取消不得改变 head。因子永远按已完成日线交易日计算，weekly/monthly 不属于因子身份。

`research_backtest` 对精确固定的资产池惰性计算或预计算同一条不可变 Series，后续实验长期复用。`production_current` 在资产池 head 推进后只更新已声明的生产因子依赖；新因子 revision 通过质量门后才能原子推进，否则继续服务上一份通过的 head。Factor head 以 `usage_profile + activation_channel + factor_definition_id` 查询并指向最新通过的兼容 Series revision，本身不参与 Series 身份。

## weekly 与 monthly 的边界

weekly/monthly 不是因子、训练矩阵或模型的身份。同一模型、特征、目标、人群、上游数据修订、折叠策略和训练窗口，必须生成同一 `training_context_id` 和同一份按日分数。频率只属于 `decision_schedule`：两个实验仅抽取不同的决策日，再分别生成权重与回测路径。

身份哈希与语义 payload 必须使用完全相同的字段；数据内容哈希不再充当语义身份。这会直接消除“weekly 先发布后，monthly 用相同内容身份却带不同频率语义”的冲突。

## 研究运行与合法窗口

研究开始时间不是自由文本，也不是资产或因子契约中的永久常量。后端根据冻结的资产池、所选因子历史、信号变换、目标成熟期、训练折叠、模型预测、决策日程、SPY 基准和执行价格的公共可用区间生成不可伪造的选择；前端只提交该选择身份。过期或不合法的选择直接拒绝，禁止悄悄把开始时间向后移动。

v0.24 暂时发布 `full_cycle_2007` 选择，requested start 为 2007-01-03。它只是当前数据条件下用于覆盖完整市场周期的研究基线，不把“2007”写成上游数据的固有起点。某组因子或模型在该日尚未准备好时，该选择对该实验不可用；以后获得更早且更好的历史证据时，可以由新契约替代此临时基线。

`reconstructed_2007_research_v1` 不规定成分证券数量。它要求绑定的 `research_backtest` 资产门为 `passed`、blocker 为零、成分变化是 confirmed 或明确披露且有证据的历史重建、成员能唯一解析到 Security、可选及可能持有区间的复权 OHLCV 完整且无合成填充；静默未知的成分变化必须阻断。警告只有在来源与偏差完整披露时才允许随 passed 结果存在。覆盖日期或成分数量永远不能推导 PIT 声明；未独立证明 PIT 的当前结果统一标记为 `research_grade_reconstructed`。

窗口解析必须显式返回 requested/input-history/factor-ready/model-prediction/first-decision/first-execution/last-decision/last-execution/result-end 等边界。这样可以区分“用户希望从何时评价”“上游从何时读取暖机数据”“何时首次实际持仓”，避免同一个 `start` 字段承担相互矛盾的含义。

## 信号、训练折叠与运行主线

信号层只保留一套通用变换管线：`cs_rank`、`cs_zscore`、`signed_view`、`threshold_state` 与 `cross_event`。每个变换键都显式绑定因子算子表中的唯一算子。信号既可以读取 Security 面板因子，也可以读取只存一份的市场上下文因子；上下文必须在模型矩阵装配时明确广播，禁止在数据库中按 Security 永久复制。每个实例绑定源因子表达式、资产池、因子数据 revision 和有序变换文档；不再为每个因子复制一份近似相同的静态信号契约。连续横截面排名使用 average ties 和 [-1, 1] 坐标，方向在归一化后应用。

所有监督模型引用唯一的 `daily_expanding_126_21_21_v1` 折叠策略：按完成交易日分组，最少 126 个训练组、21 个验证组、21 个预测组，扩展窗口、无随机切分，并以 `target_known_at <= fold_cutoff` 判断标签成熟。标签的人群资格固定在观察日，但结果价格可以在同一冻结市场 revision 内跨越退池日继续投影；这只用于标签，不得把未来成分、价格或生命周期证据泄漏给特征。若合法的退池后价格不存在，只能使用完整生命周期结算证据；证据仍不完整时显式排除该标签，禁止填充或改动 horizon。验证集只发布诊断，绝不选择预设、修改模型状态或在验证/预测行上 refit。Ridge、OLS、Random Forest、LightGBM 和 XGBoost 的预设必须与该定义逐字段一致，未知或漂移的 `fold_policy_key` 会拒绝加载。

运行阶段固定为：解析输入与窗口 -> 复用或增量物化因子 -> 生成信号 -> 组装训练上下文 -> 一次训练并生成日频模型分数 -> 按 weekly/monthly 日程分叉 -> 策略目标 -> 回测 -> 结果评价。前六步不拥有频率轴；同一训练上下文不得因 weekly/monthly 重训。共享上游节点只执行一次，日程与成本分支必须引用精确父节点身份。单个分支失败时继续运行无依赖的兄弟分支并阻断其后代；任务最终标记 incomplete，成功分支仍可查看，但整项任务禁止晋升 Product。进度来自后端 run state，并按阶段报告 completed/total units；切换前端页面不能删除运行状态。

## 回测与成本

回测是日频、自融资、以 1 为初始财富的连续路径。第一行固定在首次决策收盘，策略 gross/net 与基准 NAV 都精确为 1；首次成交成本和开盘到收盘收益从随后的首次执行日开始。决策在已完成交易日收盘后形成，下一公共交易日按 `open_adj` 执行，持仓按系统 `close_adj` 估值。策略层声明的 positions、边界并列 fractional slot share 和候选顺序是回测的输入，回测不得从 candidates 重新执行一次 Top-K。half-K buffer 只能根据实际执行后仍持有的 pre-trade 仓位判断，不能根据上一期意图权重判断。复权坐标已经包含公司行动，回测不得再次添加分红或拆股。缺少持仓估值或终止结算证据时 fail closed。

主基准为冻结输入中唯一解析的 SPY，以系统总回报复权收盘价构建无摩擦 buy-and-hold NAV。策略同时输出 gross 与 net NAV；每个正式比较必须包含 `standard_10bps_per_side` 主成本结果和 `stress_20bps_per_side` 敏感性结果。

每边成本对买入成交额和卖出成交额各扣一次：`cost = (buy_notional + sell_notional) * bps / 10000`。10 bps/side 的完整买入卖出约为 20 bps，20 bps/side 约为 40 bps；禁止再乘一个“双边”系数。one-way turnover 单独定义为目标权重变化绝对值之和的一半，不与 gross traded notional 混用。经纪商最低佣金和换汇属于未来产品执行模型，不塞进当前标准研究 bps。

编译阶段只生成 `cell_request_id`，它不是实验结果身份。成本无关的 `strategy_target_id` 在精确日频分数、策略预设、日程、窗口、资产池和契约发布都解析后生成，并由 10/20 bps 分支共同复用；其中禁止包含 cell、experiment run 或 cost profile。`experiment_run_id` 只能在全部上游与执行绑定完成后生成，必须冻结契约发布哈希、资产池、因子数据、信号指纹、训练上下文、日频模型分数、模型与策略预设、策略目标、决策日程、解析窗口、回测策略、SPY 数据绑定、成本 profile、现金利率绑定和生命周期证据。少一个字段都不能复用已有结果。

结果评价的 Sharpe 使用与现金 reserve 完全相同的区间语义：取区间开始时已可知的最新 DGS3MO，以 ACT/365 单利换算该日历间隔收益，再从同一日频 net-NAV 收益中扣除；禁止为每个交易日扫描整张利率表后使用另一套复利近似。

## 保留与删除

长期保留因子结果，信号可重建，模型训练数据和分数只在当前实验范围保留。实验草稿、运行输入和结果只服务当前浏览器会话，会话失效后清理；可以长期保留不含研究内容的运行耗时、资源和错误遥测。只有通过产品契约原子复制的研究证据可以跨会话保留，普通实验结果不得冒充产品快照。源快照是内容寻址的不可变证据，仅在活跃修订 lineage 引用时保留。已确定淘汰且无引用的修订、契约、数据和代码直接删除，不设兼容层。

旧数据库表、旧 artifact 类型、旧身份哈希盐和旧文件在被替换以前必须保留其真实旧身份；禁止仅修改版本字段、名称或标签把它们伪装成 v0.24。替换严格遵循 `build -> validate -> activate -> delete`：以当前五个契约重新生成新结构与新产物，验证数据语义、lineage 和身份后切换唯一活跃指针，最后删除旧表、旧产物、旧哈希实现和旧文件。只有这一条重建链生成的对象可以标记 `0.24.0`。

Git 保存旧实现的历史，不允许在运行目录、发布目录或数据库中再保留一套“备用旧契约”。若早期代码仍是唯一正确实现，应先去掉旧发布身份并迁入当前版本中立模块；它的输出只有在通过 v0.24 输入、输出和身份校验后才属于 v0.24。
