# MigratoryBird v0.25 开发边界

> 2026-09-18 正式冻结：发布、完整回归及数据迁移已完成。当前状态以 [RELEASE_FREEZE.md](RELEASE_FREEZE.md) 为准；以下开发时间线中的“候选/未发布/实施中”和旧路径均为历史阶段记录，不是当前运行指令。
当前主任务（2026-09-16）：保留双策略上游结构，结合 v0.24 补齐聚合、执行、评价、任务和产品下游；本轮不动因子库。唯一活动计划见 [STRATEGY_FRAMEWORK_PLAN.md](STRATEGY_FRAMEWORK_PLAN.md)，验收与产品限制见 [DOWNSTREAM_ACCEPTANCE.md](DOWNSTREAM_ACCEPTANCE.md)。最新发布路线为归档核验后前端退役不支持产品，再由前端重建 8 CN+3 US；择时因子不支持时允许显式替代并记录血缘。下文及旧报告均为历史阶段记录，不代表本轮已完成；正式版本未统一切换。

## 基线与工作区

- 基线：`5729269`（MigratoryBird v0.24 封板提交）。
- 开发分支：`codex/v0.25-cn-etf-timing`。
- 独立 Git worktree：`../.codex_work/worktrees/signalanalysis-v025`，相对原主工作区。
- 当前主工作区继续保持 v0.24，不在其中进行 v0.25 源码开发。
- 开发工作区不得复用主实例的可写数据库、生产 head、调度器、服务端口或输出目录。历史行情通过精确 revision 原位只读消费，不复制或重新标记为 v0.25 数据。
- 构建、校验、激活、清退依次执行；开发目录的存在不代表新契约已经生效。

## 用户确认的因子边界

所有新增 OHLCV 因子均为资产无关的 security-panel 定义，使用当前被计算 Security 自身的行情。不得在公式、适用范围或公式 fingerprint 中写入 510300、CN ETF 池或其他固定 Security。

- `core.normalized_atr.w20`：20 日 TR 简单均值除以当日调整收盘；TR 使用调整 H/L 和前一调整 C，不使用 Wilder 平滑。
- `core.realized_volatility.w126`：126 日对数收益样本标准差（ddof=1）乘 sqrt(252)。
- `core.amihud_illiquidity.w20`：复用既有定义及其 provider split-normalized 成交金额坐标。

计算和落库继续使用现有因子 Series / immutable revision 机制，逐 Security 保存因子日值；缺字段或历史不足沿用统一缺失和 readiness 规则，不保证每一资产每一天均可计算。

`MARKET`、`anchor_security=cn:xshg:510300`、`risk_map=+1`、阈值及状态资格属于择时方法/策略输入绑定。择时读取锚资产的普通因子序列，不创建一套绑定 510300 的同公式因子，也不修改原因子的中性方向。

## 产品与研究结构

冻结产品共 8 条：产业 EW3 Top1 Base；产业 EW5 Top2 NATR20 floor0/floor0.5；产业 EW5 Top3 NATR20 floor0；风格 Ridge Top1 NATR20 floor0/floor0.5、AMIHUD20 floor0、RV126 floor0。

仅产业 EW5 Top2 NATR20 floor0 为 P1 验收候选，其余为 P2 影子/模拟。注册和回放不等于实盘授权。

通用链路：父目标来源 -> 择时输入绑定 -> 日频状态机 -> scalar overlay -> 统一执行和评价。父目标支持现有横截面分配器，以及独立择时研究的固定资产/固定权重篮子；后者不是新增冻结产品。

状态规则：past-only expanding ECDF，至少 252 个历史有效值，80% 进入防御、60% 退出，ready 前 neutral、ready 后缺值沿用状态，下一合法 session 生效。研究源代码另规定首次有效 percentile 强制 neutral；冻结产品显式采用此初始化规则，独立研究可选择首次即应用阈值，两者形成不同方法身份。状态计算身份包含输入 revision 和方法语义，不包含父策略周/月频或 floor；产品账本仍独立。

模型复用 `expanding_daily_ridge_alpha1_standardized_v2` 和 `forward_rank_h5`；新增组合预设，不新增模型算法。保持训练折标准化、成熟标签与 OOF 约束。

## 工作包和验收门

1. WP0：五组件契约变更、依赖闭包及迁移设计；版本中立实现不能通过全局字符串替换伪造新身份。
2. WP1：两个正式因子定义、现有算子复用及跨资产数值/缺失验证。
3. WP2：择时输入、状态机、组合目标、独立择时研究入口；复用执行引擎。
4. WP3：产品日频事件调度、状态持久化、推荐和模拟账本；幂等与失败 head 保留。
5. WP4：研究源证据校验、三个 raw state hash、8 条父路径/经济结果、10/20bps、交易限制和净额成本。
6. WP5：原有美股/A股回归、空库迁移、API/前端及五组件依赖审计，统一激活后按实际引用清退。

发布仍只有 data_contracts、assets、factors、research_methods、products 五个机器权威组件；本说明不是第六份机器契约。新发布完整构建并验证前，现有 current_release 不提前标记 v0.25。禁止局部契约补丁、兼容别名和双主线运行。

## 冻结证据待核对事项

- ECDF 同值处理已确认：bisect_right，即历史小于等于当日值的占比；只纳入有限历史值。交接 hash 是 date/sid/state 三列字符串矩阵的 JSON hash，不是单独 state 数组 hash；未有效状态以 -1.0 表示。运行状态仍按 neutral/carry 处理，证据格式不进入运行身份算法。
- 指标精度和复现容差须根据冻结原始产物确定，不能用报告四舍五入值作逐位断言。
- floor 单调性区分目标风险标量与受交易限制后的实际仓位，实际路径以研究冻结结果核对。
- 独立开发数据库、数据只读路径和服务端口须在启动服务前显式配置；不复制主实例 .env。

研究输入：`FactorMachineLearning/CrosssectionalTimingResearch/A股ETF轮动研究/05_候鸟部署交接/HOUNIAO_CN_ETF_ROTATION_DEPLOYMENT_HANDOFF_v1.md`。其中因子与资产绑定的建议按本次用户明确要求修正，其余按确认的部署范围实施。

## 当前实现与待完成项

- 因子候选组件：218 个定义（原有 216 个完整保持），54 个算子。新增 TrueRange 的 previous-close 缺失语义与研究相同：当前 H/L 有效时用 H-L；完整价格缺口仍由现有因子连续历史规则治理。
- 因子候选组件保留结构 schema `v0.24.factor_registry.v4`，因为结构未变；其 contract_version 是 `0.25.0`。原有表达式的语义 fingerprint 和来源身份未改名，避免将来源历史伪装成新数据。
- 因子落盘测试使用临时目录和测试 publisher，证明现有物化链路可以逐资产保存和精确复用；没有向主数据库注册或推进生产 head。
- 择时核心含显式策略输入绑定、past-only 状态机、可序列化 checkpoint、冲突重跑拒绝、固定篮子或父目标的风险缩放及下一合法 session 目标合成。
- 三个因子在 STYLE/INDUSTRY 共六组、每组 5,230 个观察上的交接状态 hash 全部匹配。证据：`reports/v0.25/timing-state-parity.json`。本验收从冻结 raw values 重放，不代表已完成行情到因子的真实数值复现，更不代表经济结果复现。
- 第一阶段完整单元测试 386 项通过（`reports/v0.25/unit-tests.xml`）；第二阶段完整单元测试 392 项通过，114 个源码文件 strict mypy、Ruff 和 git diff --check 通过。第二阶段记录见 `reports/v0.25/timing-integration-validation.json`，不覆盖第一阶段的测试记录。
- 已修复 Git worktree 审计和 byte-bound JSON 换行转换问题；恢复的旧契约/证据均先验证封板 hash，再原字节保存。旧文件保留真实 v0.24 身份，待统一版本激活后清退。
- 第二阶段五组件依赖闭包和字节 hash 校验通过，候选清单显式标记 `candidate_not_active`；current_release 继续指向 v0.24。8 条产品完整声明固定资产池、因子顺序、模型/训练预设、floor 和 10/20bps；基线不附加择时。Ridge 复用现有预设，无新增算法参数。
- 原生 ExperimentPlan 支持显式 method/stream 绑定，择时流按原始输入 revision 和规则确定身份；组合目标按父目标、floor、日历及执行日期独立确定身份。不同 floor 隔离实验和回测缓存，相同策略两档成本复用 gross path。
- 原回测引擎消费下一合法开盘的净额目标；阻塞卖单保留持仓、占用资本，买单仅使用剩余资金，原目标后续开盘重试。新增合成数据集成测试覆盖日频择时叠加月频父策略、费用按实际净额计提、资金约束、状态伪造及绑定篡改拒绝。既有 CN 涨跌停/T+1 测试随全量回归通过；新的择时 CN 真实交易限制全链路回放仍待完成。
- 产品晋级在任何数据库/证据写入前拒绝携带择时的实验，直到产品持久化能完整保存及重构择时配置；测试证明不会静默晋级为无择时产品。
- 下一阶段仍须完成注册表/API/编译器连接、择时研究前端、固定篮子研究的公开入口、产品日频调度及持久化、8 条产品两档成本真实回放、隔离数据库迁移和统一发布切换。当前新增能力仅可通过程序化实验配置调用，尚不可从产品界面启动。旧产物在统一验收与切换成功后按引用清退。

## 第三阶段：日频产品运行与持久化核心

- 验收：402 项完整单元测试通过，116 个源码文件 strict mypy、Ruff、diff 检查通过；本阶段新增 10 项测试。证据为 `reports/v0.25/product-timing-unit-tests.xml` 和 `reports/v0.25/product-timing-validation.json`。
- `product/timing.py` 提供不可变择时配置、父目标身份、日状态/推荐记录和事务存储。配置绑定完整父策略语义 fingerprint，因此同一版本不能由 EW5 Top2 静默改成 EW5 Top3。候选配置注册不创建 active deployment。
- `product/timing_inputs.py` 从经过五组件校验的候选清单恢复原始方法参数，并读取现有 `factor_value_daily` 物化结果。根据 Security key/SID 双重核对锚资产，绑定已发布 Dataset revision；不新增资产绑定公式，不重算或复制市场数据。缺少行与显式 null 区分处理，后知数据不允许越过决策 cutoff。
- 日频运行复用最近合法父目标。周/月调仓日必须提供新的合法父目标；固定篮子只要求初始目标。择时变化和父策略调仓在同一收盘发生时，只形成一个下一交易日目标。无变化日持久化观察，复用原 target identity，并明确 `emit_target=false`，不重置漂移仓位。
- `run_pending` 按完整合法日历依次补跑，缺父目标或输入失败时停在首个失败日；重启由数据库恢复 head 和父目标。普通新因子 revision 可以追加日值；历史观察的顺序、数值、缺失和已知时间全部通过前缀 hash 核对，历史修正需显式重建，不能覆盖已消费历史。
- `product.timing_configuration` 和 `product.timing_daily_state` 在独立候选 metadata 中声明。发布通过行锁及 compare-and-swap，把日记录与 head 更新纳入同一事务；配置不可变、日记录重放冲突拒绝、旧任务不能回退 head。测试覆盖真实临时 SQLite 事务、失败注入回滚和重启恢复，不等同于 PostgreSQL 并发验收。
- 产品契约新增 `timing_runtime`，数据契约新增 `product_timing_daily_state`，五组件依赖和 manifest hashes 同步更新。`v0.25/migrations/timing_storage.sql` 是由 metadata 生成的 PostgreSQL DDL 审阅件，没有加入或运行现行 v0.24 Alembic 链。
- 本阶段没有连接主服务定时轮询、API/前端、正式 Product 晋级或模拟账本。现有择时晋级保护继续生效。下一步需将通过质量校验的生产刷新结果、父推荐与本模块接线，再完成 PostgreSQL 事务并发/迁移验收、公开研究入口及 8 产品经济结果复现；不能把本阶段临时数据库验收视为上线完成。

## 第四阶段：刷新、父推荐与运行 API

- `product/timing_service.py` 将 production refresh、通过质量门的精确 RunContext、普通 Factor materialization、父产品推荐读取和日频补跑串为一个可显式装配的服务；重复扫描不重复物化，单产品失败不阻断其他产品。没有自动启动后台线程或采用主实例配置。
- 择时请求仅选择锚资产；父轮动池保持独立。配置新增不可变 `history_start_session`，禁止以滚动窗口起点替代历史原点。请求来源必须匹配 production_current、刷新目标日期、head generation、release checksum；因子物化和下一交易日投影复用现有实现。
- `SqlTimingParentSource` 从 Product-owned 不可变推荐和成员表读取父目标，核对内容 fingerprint；要求父版本有经过类型校验的 `rotation_parent` 配置。缺该配置的旧产品不会通过名称或当前默认参数猜测身份，也不允许把择时产品自己的推荐作为父输入。
- 服务验证父版本、完整父配置身份、唯一日期及下一合法开盘后再发布。生产日记录新增输入 lineage，包括资产池 revision、质量门、日历和因子 Dataset revision、head generation。同日 head generation 变化需显式重建，保留原发布结果。
- 查询 `GET /api/v2/current/products/{product_key}/timing` 与运行 `POST /api/v2/current/products/{product_key}/timing/run` 只有在 create_app 显式注入候选服务时注册；默认 v0.24 API 路由集合没有新增择时入口。读取沿用 researcher 权限，运行沿用 operator 和 maintenance_read_only 限制。响应只包含状态、仓位、父决策日期及本次补跑日期，不发送完整 checkpoint 历史。
- 全量单元测试 415 项通过；新增 13 项服务/API 测试，在同日源修订和自引用保护补齐后再次通过。118 个源码文件 strict mypy、Ruff 通过。证据：`reports/v0.25/timing-service-unit-tests.xml`、`timing-service-focused-tests.xml`、`timing-service-validation.json`。
- 测试使用临时 SQLite 和输入边界替身，未执行真实生产刷新，也未执行 PostgreSQL 推荐仓库联调。生产 composition root 仍须在统一发布时提供精确锚资产 plan_factory、父产品部署绑定及迁移后的存储；正式晋级需保留 `rotation_parent` 元数据。前端、独立择时公开研究入口、模拟账本、8 产品经济回放、PostgreSQL 并发/迁移验收及最终激活清退仍待完成。现有晋级保护继续保留。

## 第五阶段：产品详情择时界面

- 最终验收：415 项后端单元测试和 40 项前端测试通过，118 个源码文件 strict mypy、Ruff、TypeScript、ESLint、生产构建和差异检查通过。记录：`reports/v0.25/frontend-timing-validation.json`、`frontend-api-unit-tests.xml`、`frontend-timing-tests.json`。
- 后端新增只读能力目录 `/api/v2/current/product-timing`，返回服务实际注册的产品、版本和当前运行权限；目录仍只在显式装配候选服务时注册。研究员可以读取但不能运行，维护只读模式返回 `can_run=false`。运行接口接受 `expected_product_version_id` 并在执行前核对版本。
- 产品详情根据后端能力显示择时面板；已绑定择时的产品隐藏原无择时运行按钮和未缩放目标区。旧产品和默认 v0.24 API 没有候选目录时沿用原流程；能力读取异常时禁止盲目退回无择时运行。所选版本不匹配时禁止发起择时运行。
- 中英文界面显示状态、目标风险比例、现金目标、历史分位数、父策略最近调仓日和下一生效日。无有效 percentile 显示缺失/预热状态，不显示成零分位数。无新调仓沿用原目标，失败后保留上一次成功推荐。资产名称复用产品已有成员元数据，缺少映射明确显示“名称待同步”，不将内部 SID 当作名称。
- 本阶段曾使用独立择时 API 类型；该临时拆分已在 WP4 清退，当前唯一生成入口见 FRAMEWORK_UI.md。
- 前端完整 40 项测试通过（本阶段新增 6 项），TypeScript、ESLint、Vite production build 通过。浏览器已检查使用生产构建与合成数据的产品详情，修正按钮样式和旧推荐生效日误导；临时 18525 端口预览已停止，预览数据已删除。
- 正式晋级路径已核对：现有 promotion 尚未在同一事务内保存完整 `rotation_parent` 和择时配置/证据，数据库发布迁移与真实经济回放也未完成，因此未删除其禁止择时晋级的保护。下一阶段优先完成此闭环及 PostgreSQL 联调；独立择时研究入口、模拟账本和真实 8 产品回放仍待完成。本阶段 UI 验收不等于部署验收。

## 第六阶段：晋级成本配对与独立择时证据

- 验收：426 项后端单元测试全部通过（1 项既有 Starlette 弃用警告），119 个源码文件 strict mypy、Ruff 和 diff 检查通过。证据为 `reports/v0.25/timing-evidence-unit-tests.xml` 与 `reports/v0.25/timing-evidence-validation.json`。本轮没有修改前端，因此未重复前端构建。
- 修复 promotion 成本 cohort 仅按父策略 fingerprint 分组的问题。择时分支现在使用完整 overlay fingerprint 配对，包含 floor、输入流、父目标、日历和执行目标；无择时分支继续使用原目标身份。相同父策略的 F0、F50 与基线不会被拼成一个成本 cohort，单档成本仍不能通过。
- `product/timing_evidence.py` 提供 `capture_timing_evidence` 与 `TimingEvidenceStore`。从完成的实验复制一组 10/20bps 路径、模型请求和来源、信号转换绑定、因子 revision、完整原始观察与状态、父目标、方法和交易日历。先按原始输入重建两档成本各自的 overlay，再允许归档；选择标准或压力分支产生同一个证据身份。
- 文件以内容 fingerprint 命名，包含完整可回放内容，加载必须提供预期 fingerprint。重启读取不依赖实验文件、缓存或当前默认方法；读取时重新运行 past-only 状态机与父目标缩放，核对 stream/overlay 身份、日历、成本网格和路径。保留 canonical-json-v2 类型标记来核对 RunContext，避免把日期/UUID/浮点降为普通 JSON 后错误重算身份。
- 发布使用同目录临时文件、flush/fsync 和不覆盖的原子 hard-link，重复发布复用，冲突或损坏拒绝，异常清理未发布文件。并发测试发现并修复 Windows resolve 在文件创建期间返回扩展路径命名空间导致的错误越界判断。
- 新增 11 项测试，覆盖成本隔离、清除实验信号清单后的重启恢复、不同成本入口的稳定身份、floor/观察/父目标/日历/成本篡改、文件损坏、路径越界、并发发布和注入失败清理。此次归档是程序化的研究证据保存能力，状态明确为 `research_evidence_only`，不是候选产品正式晋级。
- 未完成的晋级闭环仍是：按冻结候选逐项验证实际资产池和模型/因子组合，生产父版本 `rotation_parent` 与择时配置同事务保存、部署绑定的重启恢复、PostgreSQL 联调。归档保存父研究目标以重放择时，不能冒充已注册的生产父产品，也不证明从真实 OHLCV 到经济路径的复现；正式晋级保护继续保留。当前主版本与旧产物清理时点不变。

## 第七阶段：候选晋级事务与版本恢复

- 新增显式程序入口 `ProductPromotionService.promote_rotation`，使用 `RotationPromotionRequest` 指定经过五组件校验的 v0.25 manifest、冻结候选、parent/overlay 角色及父版本。原 `promote` 入口继续拒绝择时分支；默认 API 未放开候选晋级。候选入口要求实验 RunContext 的 release checksum 精确匹配，不能把 v0.24 结果改名后当作 v0.25 结果。
- 晋级核对固定 CN ETF Security 集合、subset 选择、因子顺序、security_panel 轴、raw 或正向 cs_rank 变换、模型族/训练预设/目标、周月频、Top K 和无旧防御。父产品仅接受未缩放的成本 cohort，保存 `rotation_parent`。择时产品按候选大写 key 的小写形式使用现有 Product stable key，原冻结 key 保留在 provenance；择时配置不再依赖产品名称推断。
- 择时分支还要求完整方法相同、已发布 UUID Dataset revision、锚资产普通 FactorMaterializationResult，以及按原 cutoff 从因子物化恢复的流逐项相同。Security key/SID 由既有 adapter 双重核对；资产选择仍属于策略绑定，因子公式和落库仍可跨资产复用。保存方法、锚 SID、历史起点、父配置 fingerprint、独立证据 fingerprint 与因子质量门来源。
- 正式 Product 版本与双成本证据沿用现有 Product-owned 存储；`ProductTimingStore.register_on_connection` 加入同一事务。父版本须存在、未经择时、配置完全相同，且 release、生产通道和资产选择匹配。失败回滚本次产品定义、版本、证据索引和择时配置；文件证据采用已有内容寻址语义，可在失败后用于重试。该事务不会创建 deployment、推荐 head 或生产日状态。
- `restore_timing_product_binding` 从显式指定的不可变版本恢复运行绑定，校验父版本、配置表和独立归档。版本指纹通过 ProductResearchEvidence 间接绑定 resolved_configuration，因此恢复同时重建证据 fingerprint 并核对版本与证据中的配置，不能只比较版本表 fingerprint。原晋级复用路径也补充了配置一致性核对。
- 重复晋级已有版本时，择时配置必须已经存在且一致；缺失配置不允许静默重建为空 head。原无择时推荐编译入口遇到 `market_timing` 明确拒绝，防止候选服务未装配时误运行未缩放策略。
- 验收：完整后端回归 439 项通过；之后新增缺失配置保护，最终相关 24 项测试通过（含本阶段全部 14 项新测试）。120 个源码文件 strict mypy、Ruff、diff 检查通过。记录为 `reports/v0.25/rotation-promotion-unit-tests.xml`、`rotation-promotion-focused-tests.xml` 与 `rotation-promotion-validation.json`。SQLite 使用 Product 表的可移植测试副本执行真实事务，未验证 PostgreSQL 原始 DDL、外键或锁竞争，不能将其称为 PostgreSQL 联调。
- 仍待：独立候选运行环境的实际装配、晋级 API/界面接线、父产品部署与日频任务装配、PostgreSQL 迁移/并发与真实数据联调、8 产品 10/20bps 经济路径验收、独立择时研究公开入口和模拟账本。当前未实际晋级或激活任何真实产品；主工作区保持 MigratoryBird-v0.24，只有原先未跟踪 exports/。统一切换验收后再按引用清理旧产物。

## 第八阶段：独立锚通道与父产品依赖调度

- 完整后端回归 451 项通过（1 项既有 Starlette 弃用警告），121 个源码文件 strict mypy、Ruff、diff 检查通过。证据为 `reports/v0.25/rotation-scheduler-unit-tests.xml` 与 `rotation-scheduler-validation.json`。本轮未修改前端界面或 API 响应模型，未重复前端构建。
- 修复行业产品的运行阻断：行业六只 ETF 池不含 510300，因此不能把父产品生产通道直接当作择时输入通道。`TimingProductBinding` 现在区分父产品 `activation_channel` 与 `input_activation_channel`；刷新、锚资产 RunContext 和 head generation 校验使用后者。底层通用服务保留同通道绑定方式，正式候选版本恢复则必须有明确、已注册的 CN ETF 输入通道，缺字段不猜测。
- `RotationPromotionRequest.timing_input_activation_channel` 显式绑定锚输入通道，并校验它与实际普通因子物化的 research/production 来源通道一致。该字段保存进 Product resolved_configuration 并通过研究证据进入版本身份；不能重启时改用当前默认池。行业产品可使用含 510300 的 style9_plus_star1 池作为择时源，父轮动池仍是 industry6；因子公式未与任何资产绑定。
- `RotationParentCoordinator` 在运行前查询父产品和择时产品的 active deployment，核对指定版本，随后调用父产品推荐运行。`ProductRecommendationService.run_due` 新增可选 expected_product_version_id，在编译和刷新前检查；失败或未产生父推荐时不读取锚输入、不推进择时 head。现有合法父目标仍由 SqlTimingParentSource 按指定版本读取。
- `assemble_rotation_timing_service` 从 Product-owned 证据和配置恢复指定版本，组装父协调器、SQL 父推荐源、普通因子源与日频服务；拒绝同一产品同时装配多个版本。调用方仍必须提供候选环境的精确锚历史 plan_factory、数据库和运行服务，本函数不推断数据库、不迁移、不刷新也不启动线程。
- `ProductTimingScheduler` 可显式启动轮询，单产品失败不会阻断其他产品；复用与操作 API 相同的 ProductTimingService。create_app 仅在 enable_product_timing_scheduler=True 且显式提供服务时随 lifespan 启停择时轮询，默认关闭；每次后台运行先经过产品维护只读门。当前开发会话没有启动真实轮询或生产刷新。
- 新增 11 项测试：跨池刷新顺序、父失败保留旧 head、锚通道与因子来源核对、父运行版本前置检查、active deployment 检查、后台失败隔离、停止、只读门及应用显式生命周期。既有 CanonicalProductionTimingSource 测试改为父 industry6 / 锚 style9_plus_star1 两通道，验证实际读取边界不再错误要求同通道。
- 尚未完成：具体候选锚历史 plan_factory 与隔离候选环境实例配置、PostgreSQL 原始 DDL/锁并发联调、晋级 UI/API、真实 8 产品经济回放、独立择时研究入口和模拟账本。父运行目前沿用最近到期推荐；长期停机期间若缺失中间周/月父目标，日频补跑仍按原规则停止，不能用最新父目标倒填历史，历史父目标补齐入口仍待实现。最终统一发布与旧产物清理条件不变。

## 第九阶段：历史父推荐补齐与 head 单调性

- 验收：完整后端 455 项测试通过（1 项既有 Starlette 弃用警告），121 个源码文件 strict mypy、Ruff、diff 检查通过。记录为 `reports/v0.25/parent-history-unit-tests.xml` 和 `parent-history-validation.json`。
- `ProductRecommendationService.run_history` 接受明确、升序且不重复的历史决策日，以及固定父产品版本。使用同一生产编译器选择能覆盖最早缺失日期的合法窗口，再复用因子、模型、日程和策略执行链路；不接受任意外部目标。编译器新增 required_start_session，不能以最近窗口替代缺失的旧窗口；未来日期或实际日程缺失在创建 Product run 前拒绝。
- 发布入口可按指定历史日期选取策略决策、schedule point、当日 scores 和对应 fitted state。模型状态的 decision_session 与实际补跑日一致，不再固定取最后一个决策日。历史记录 published_at 是本次补跑时间，data_known_at/cutoff/effective_session 仍属于原决策日；不会声称当年已发布。
- 逐日沿用现有 Product run 身份，已完成日期复用，失败日期登记失败并停止后续发布；之前成功记录保留。每次新日期发布前重新核对部署版本，避免长补跑期间切换到另一版本。
- 推荐 head 更新只允许前进。较早记录可以补写，但不会替换较新 head 或增加其 generation；相同决策日产生不同推荐时拒绝覆盖。模型/推荐/成员/运行状态继续使用原事务边界。测试使用真实 SQLite 事务与可移植表副本，不代表 PostgreSQL 锁并发已验收。
- `RotationParentCoordinator.recover_missing` 根据择时最后成功日期与锚日历识别遗漏的周/月调仓日，排除已有父推荐，调用历史入口；结果必须逐日完整。CanonicalProductionTimingSource 在恢复后重新读取 Product-owned 父快照，才把数据交给日频择时。首次部署没有择时 head 时保持原 bootstrap 规则，不自动回填部署前历史；长停机若超出合法编译窗口，仍会明确停止并保留旧结果。
- 新增 4 项测试覆盖：使用旧日分数/权重/已知时间发布且保持新 head、失败停止并保留前序成功、历史窗口缺失拒绝替代、仅恢复择时 head 后遗漏的到期父目标以及不完整恢复拒绝。
- 剩余部署门：精确锚历史 plan_factory、隔离候选实例、PostgreSQL 迁移和锁并发、晋级 UI/API、真实 8 产品经济路径、公开择时研究入口和模拟账本。没有向主实例执行补跑、迁移、晋级或激活；统一验收后的旧产物清理约定不变。


## 第十阶段：真实 P1 完整链路

独立 PostgreSQL、真实 OHLCV 因子与双成本回测、实际日行情刷新、Product 晋级和日频推荐、重启/API 复用及现有产品界面已贯通。验收详情以 `reports/v0.25/P1_REAL_PRODUCT_ACCEPTANCE.md` 和 `p1-real-chain.json` 为准。NATR 预热和分块历史契约已纠正并重新验证五组件；API schema/types 已同步。459 项后端、40 项前端测试通过。当前正式版本仍为 v0.24；本次仅验收一个候选产品，2022 年之前完整经济路径与其余七产品尚未验收，不能把上述旧阶段的模拟测试结论当成已部署。

## 第十一阶段：八产品全历史回测及经用户确认的重新冻结

- 最终报告：`reports/v0.25/full-history/ACCEPTANCE.md`；逐项验收和文件 SHA256：`acceptance.json`；16 条成本路径成绩：`scorecard.csv`。风格经济窗口 2018-04-17 至 2026-08-27，行业 2018-11-14 至 2026-08-27。风格原始训练/运行历史保留到 2012/2013 年；未使用 2022 年短窗口替代。
- 四个父策略从候选数据库的实际 OHLCV 冷算，因子、模型分数、父目标、双成本净值/费用/现金均逐项匹配原冻结 ZIP，最大误差为零。保留原共享研究批次窗口及训练起点；不把归档因子、分数或目标输入候鸟运行时。候选快照缺少部分旧缓存物理文件，验收使用普通因子服务冷算、落盘并通过 Dataset 发布，不将旧 SQL 引用视为缓存可用。
- 修正两项候选契约错误：Ridge 原冻结输入实际为正向 cs_rank，不能声明为 raw；固定 CN 池使用 all_pool 时点资格，不能改成 strict subset。产品推荐新增完整 allowlist 核验，池增加或删除 Security 时明确拒绝自动改变产品范围。
- 发现冻结 Overlay 程序与交接文档存在差异：择时日使用漂移父组合权重，并使用事后 NAV reconciliation。用户在本轮明确选择交接文档、自融资执行，授权重新冻结有差异的四条经济结果。因此保留最近父目标缩放，不引入该补差。旧研究来源保持原字节。
- 4 条产品复现旧冻结经济路径；4 条重新冻结。P1 新 Sharpe 为 10bps 1.101830 / 20bps 1.014667，仍过双门槛。行业 EW5 Top3 NATR20 F0 新 10bps Sharpe 0.997547，未过原 >1 门槛，注册表标为 RESEARCH_ONLY；最终保留 1 P1、6 P2、1 研究记录，全部八条仍有完整回测。
- 三个择时因子的共同有效数值通过 1e-12 容差，所有实际回放日的操作状态匹配原冻结研究。Amihud 原研究零基序号预热多屏蔽了 2012-06-26 一个值；保留通用因子库正确结果，单独记录原始 missing mask 差异，不宣称原始序列全字节相同。该差异不影响此次经济窗口的状态/交易/NAV。
- 16 条路径通过现金非负、自融资、非负持仓、下一时段成交、不可交易状态无成交、实际净额费用核验；同因子 floor 对的状态相同、目标标量有序。原冻结年化口径分别保留：Overlay 252 sessions；Base CAGR 365.2425 calendar days、turnover 365.25 calendar days，避免把统计约定差异误判成路径差异。
- 最终五组件 release SHA256 为 `99c0b3ecce6e8b103aa872657a2a136ead937bf10332ba836490cd9ac13c7a73`。独立 PostgreSQL 已通过显式旧 hash 迁移和五组件 attestation。462 项后端测试、123 文件 strict mypy、Ruff 通过；本轮未改变前端行为，无需重复前端构建。新测试覆盖候选归档输入约束和运行时禁止隐式扩池。
- 本阶段完成的是八产品研究验收，不是正式版本激活或八产品日频模拟运行。旧 P1 候选 HTTP 服务已停止，旧 P1 产品证据保留其真实旧 release 身份。主工作区、正式 current_release 仍为 v0.24；正式晋级/激活和统一切换后的引用清理仍按原版本契约执行。

## 第十二阶段：八产品晋级、日频运行及候选网页

参见 reports/v0.25/DEPLOYMENT_STAGE_ACCEPTANCE.md。八产品晋级至隔离数据库，七条可运行、Top3 研究级禁激活。真实日频与服务重启/API 复用验收通过。修复 Ridge 历史分配阻断和产品目录遗漏择时状态。全量复核 463 passed；123 source files 类型检查通过。候选网页端口 18525，正式端口 8000 保持 v0.24。模拟成交账本、持续调度部署验收及统一切换尚未完成，不能标记正式发布。

## 第十三阶段：模拟账本与候选持续运行

参见 reports/v0.25/PAPER_RUNTIME_ACCEPTANCE.md。七产品双成本 14 个模拟账户已初始化并通过跨进程重建复用；模拟入口直接复用原自融资执行循环。实现历史前缀核验、原子发布、PostgreSQL 并发/部署锁、真实开盘截止、显式故障状态和单实例定时进程。候选只读模拟页位于 /candidate-paper；原产品页保持八条。468 项测试及 125 个源码文件类型检查通过。当前仍在首次开盘前，未发生模拟成交；首次完成日估值、正式服务监督与五组件统一切换仍为后续验收门。没有把当前状态标记为正式发布。

## 用户纠正：保留原产品，筛选交由前端

2026-09-14 用户明确指出不能隐藏原美股三个产品，并未要求单独模拟账户页面。已停止擅自增加的 paper watcher、撤下独立页面，并将 paper.py、paper_scheduler.py、run_v025_paper.py 和对应测试移出活动代码，存为 reports/v0.25/withdrawn-paper-code 下的停用审计文本。新增 published-target 模拟入口已从回测引擎撤回，原择时回测实现保留。本条覆盖上一阶段将独立模拟页/账户作为发布必需功能的范围解释；不继续要求等待该账户成交作为产品发布门。

候选目录现保留既有美股三个产品与 A 股八个产品，共 11 条；仅内部父策略依赖不作为独立产品卡片。市场与资产类别从正式 production lane 元数据提供 API 字段；在现有产品页使用两个下拉框，默认显示全部，支持组合条件、清除筛选、URL 保留和详情返回。后端不按用户筛选隐藏产品。前端 41 项、后端 463 项测试通过，前端 build/lint 与 123 source files mypy 通过。

遗留问题：候选快照未带入美股物理研究证据文件，尝试从正式目录读取时被 Windows 系统拒绝；正式 8000 的美股详情同样返回 500。没有重算、伪造或改写原美股证据，没有修改主目录 ACL。列表和分类恢复已验证，但美股证据读取/详情恢复仍未完成，不能声称 11 条详情全部验收通过。


## 第十四阶段：策略择时与美股前端修复（2026-09-14）

本轮以 `reports/v0.25/FRONTEND_REPAIR_ACCEPTANCE.md` 为准。前端择时结构、EW3/F0/F50 实验及美股三产品前端复现/晋级/激活已完成；旧阶段关于美股证据无法读取的限制已解决。研究零误差对账见 `frontend-us-parity.json`。生产推荐验收单独记录，不能用历史回测替代。模拟账户页面与后台调度已由用户撤回，不作为本轮后续开发任务；正式统一切换仍待单独验收。

最终验收：三个美股新版本已通过前端发布当前推荐，重启后逐条内容与身份不变；483 项后端与 43 项前端测试通过。最终机器清单 `reports/v0.25/frontend-repair-acceptance.json`。

## WP0：框架重构前基线整理（2026-09-14）

见 reports/v0.25/BASELINE_ACCEPTANCE.md 与 baseline-inventory.json。基线源码检查点 19f0055；已撤回源码文本移出工作树，仅 Git 历史留档。15 项针对性检查通过，现有产品/数据与服务未变更。下一阶段为 STRATEGY_FRAMEWORK_PLAN.md 的 WP1 契约重构。

## WP1：契约设计与严格配置类型（2026-09-14）

详见 FRAMEWORK_CONTRACT_DESIGN.md。新增 catalog/strategy_framework.py 作为后续分支配置的单一类型定义；来源显式、投资独立、参数/频率/输出映射严格校验。当前 manifest/API/数据库不变；五组件原位替换必须等新引擎与迁移校验就绪，避免新契约配旧运行代码。此阶段不代表新实验或产品迁移已完成。

## WP2：独立来源解析与输入物化（2026-09-14）

详见 FRAMEWORK_INPUTS.md。新解析器连接已有 AssetPool/RunContext/Factor/Signal 服务，加入按 known_at 的模型特征对齐和来源证据校验。真实行业 6 资产投资池与沪深300单来源验证通过；下一阶段 WP3 接入模型组装与策略执行。当前产品和发布身份未变更，不宣称新前端实验已可用。

## WP3：策略目标与统一执行（2026-09-14）

详见 FRAMEWORK_EXECUTION.md。独立横截面、独立择时和组合模式经独立来源、模型、输出映射后进入原成交引擎；真实 30 条双成本路径通过。监督特征以投资资产收益为标签，复用原训练器。修复 WP2 OpenAPI 空转换遗留。当前网页和产品入口尚未迁移，下一阶段 WP4 接入前端/实验生命周期，随后 WP5 统一产品与旧路径清退。

## WP4：独立框架前端与实验生命周期（2026-09-14）

详见 FRAMEWORK_UI.md。真实网页完成横截面 6、择时 6、组合 18 条路径；显式来源、手动参数、独立配置、日期预检和重启恢复通过。因子目录及资产资料保留，择时附加 API 类型已并入主 schema 并删除重复文件。沿用原调度通道与执行引擎，产品/数据库发布身份未变。下一阶段 WP5 完成产品持久化、显式迁移和旧路径清退，不能将 WP4 视为产品部署或 v0.25 正式发布完成。

## WP4 前端修订与 WP5 暂停（2026-09-14）

用户暂停 WP5 后，本轮只修订 WP4，详见 FRAMEWORK_UI.md 的前端修订验收。恢复资产卡片、增加本地市场数据与简介详情、自动合法窗口及明确字段错误；真实组合 18 条路径完成。后端 551 / 前端 52 项测试通过。WP5 不自动续启，产品迁移和统一发布仍未完成。
