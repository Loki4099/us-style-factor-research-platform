# v0.26 开发前代码与系统清点

清点日期：2026-09-18。方法：本地源码/契约读取、正式 API GET、只读就绪验证、定向单元测试。未修改运行代码、启动或停止服务、刷新行情、提交实验、迁移数据库或部署产品。

## 1. 正式基线与运行状态

| 项目 | 本次观察 |
| --- | --- |
| Git | codex/v0.25-release；HEAD 2c391af；精确标签 v0.25.0 |
| 初始工作区 | 只有本轮 v0.26 规划文件未跟踪，无已有源码改动 |
| 当前发布 | v0.25 / 0.25.0；current_release.json 与 active-runtime.json |
| 发布机器契约 | 五组件校验通过；发布 SHA 6128f7c2ebd9e5da983fc79d51a020fbebce552326a89549dca9b2ecab98b343 |
| 正式服务 | 127.0.0.1:8000；health quality=ok，system_version=0.25.0 |
| 数据库 | 激活记录指定 55525/style_rotation_v025_p1；API 报告 revision=v025_p1_candidate_001，名称是保留的存储身份 |
| 数据路径 | %LOCALAPPDATA%/MigratoryBird/data/v025，目录存在 |
| 产品目录 | 14 个条目：11 active、2 suspended、1 not_activated；11 个活动产品详情读取成功 |
| 依赖环境 | 仓库 .venv 可运行验证与测试；后端 Python/FastAPI/Pandas，前端 React/TypeScript/Vite |

正式冻结记录应优先于旧计划中“尚未发布”“原工作区数据待迁移”等过程文字。仍有代码/接口遗留旧版本标识，例如 factor-library 的 catalog_version 硬编码为 0.24.0；不能据此判断正式服务回退到了 v0.24。

Docker CLI 在当前权限下无法读取容器状态；没有取得容器层快照。服务/API、就绪检查与目录存在性已独立核实。本次不声称完成数据库恢复或全部行情内容审计。

## 2. 数据范围

| 研究池 | 可用资产数 | API 报告范围 | 就绪验证 |
| --- | ---: | --- | --- |
| A股行业 ETF | 6 | 2010-11-01—2026-08-27 | ready |
| A股风格 ETF 9+1 | 10 | 2005-02-23—2026-08-27 | ready |
| 美国 ETF | 20 | 1993-01-29—2026-08-27 | ready |
| 标普500历史股票池 | 637 | 2004-12-31—2026-06-30 | ready |

这是池级报告范围，不是每只资产共同覆盖范围，也不等于每个因子扣除预热后的可回测区间。新增因子需逐输入核实时间范围、质量、available_at 和修订身份。当前数据尾部早于清点日期，不能以“API健康”代替行情已更新的证明。

## 3. 因子清单与实际限制

完整逐项清单见 inventory/factor-definitions.csv，包含公式、输出轴、输入字段、依赖角色、历史要求及静态准入结论。

| 现有分组 | 数量 | 整理方向 |
| --- | ---: | --- |
| core | 30 | 经典技术因子 |
| xs | 11 | 经典技术因子；不再作为用户分组 |
| Qlib Alpha158 去 VWAP 版本 | 157 | 资产技术因子下保留来源分组，披露实际实现差异 |
| context | 20 | 18 个市场技术候选；2 个利率曲线暂不展示 |
| 合计 | 218 | 198 个资产输出定义、20 个上下文定义 |

当前 v0.25 FrameworkInputResolver 静态限制下：

- 195 个定义满足 security_panel + valuation_market/calendar 依赖约束；仅证明通过这两项静态限制，未逐因子运行验证。
- 3 个资产输出定义被外部基准依赖阻断：XS008 同月季节性、XS013 低 Beta、XS019 价格延迟。它们仍属于资产因子，后端自动补齐基准即可，不应为了依赖基准改成市场输出。
- 20 个上下文定义被输出轴限制阻断。18 个非利率定义包括 SPY 系列13个、VIX相关2个、RSP/SPY 1个、资产池离散度/相关性2个。
- YC_10Y3M_SLOPE、YC_10Y2Y_SLOPE 保留定义和历史兼容，本轮新目录隐藏，后续归入宏观因子/利率与收益率曲线（用户已确认）。

资产池离散度/相关性不是固定指数序列，必须给出稳定的参考资产池及历史成员口径；MKT_XS_DISP21 公式声明最低200个时点成员，不能直接作用于6只ETF后假装等价。

## 4. 架构需要修改的位置

| 环节 | 现状/风险 | v0.26 改造 |
| --- | --- | --- |
| catalog/strategy_framework.py | FactorSelection 单 source_key，用户显式选择来源 | 用户只选因子；服务端生成具名、可审计依赖计划 |
| catalog/framework_contract.py、五组件 | 固定“每分支显式来源”“多输入延期”政策及选择 schema | 新版本同步升级，保持闭包校验；冻结 v0.25 原字节 |
| factor/input.py | 引用缓存按 role/field/日期；每个引用 role 假设只有一个对象 | 输入身份包含主体、版本及可用性，防止多个预设共用角色串线 |
| factor/library_contracts.py、series.py | 已有输入绑定、输出轴、依赖与缓存机制 | 复用并补强固定预设、可见性、双语元数据和身份分层 |
| experiment/framework_inputs.py | 按来源分组物化，只读取 security_panel | 按因子依赖闭包解析，支持上下文及模型混合输入 |
| signal/views.py、model/runtime.py | 已有上下文广播基础，但新框架入口没有完整接通 | 复用并验证；择时原生序列消费需明确适配，不通过假资产绕过 |
| framework_session.py/runtime.py | 就绪窗口、任务身份和证据仍依赖 sources | 从服务端依赖计划推导；提交固定快照 |
| product/framework_promotion.py、framework_runtime.py | 保存并运行旧来源配置 | 兼容旧版本/证据，提供可核对转换；不静默替代 |
| factor/documentation.py | 非Qlib分类依赖模糊子串 | 建立逐项显式分类，不再猜测 |
| factor/library_api.py、factorSearchAliases.ts | 别名分别硬编码；接口 catalog_version 遗留固定值 | 单一双语元数据与搜索，明确版本含义 |
| FrameworkExperimentsPage、frameworkState、FactorCatalog、摘要/结果/产品页 | 当前主流程强制来源，显示旧命名空间/ID | 同步移除来源步骤，贯通显示名、类型筛选和新契约 |

## 5. 实际产品绑定与兼容范围

读取全部11活动产品，发现以下固定参考资产配置必须保留计算语义：

| 旧因子 + 固定参考资产 | 使用产品数 | 所需内置预设 |
| --- | ---: | --- |
| normalized_atr.w20 + 510300 | 5 | 沪深300 ETF 20日标准化真实波幅 |
| amihud_illiquidity.w20 + 510300 | 1 | 沪深300 ETF 20日非流动性 |
| realized_volatility.w126 + 510300 | 1 | 沪深300 ETF 126日收益率波动率 |
| realized_volatility.w60 + SPY | 3 | SPY 60日收益率波动率 |

其余1个活动产品无独立择时。以上是旧计算能力在新界面的固定配方，不应计为4种全新数学公式。不得把SPY日收益标准差预设与年化波动率预设混用。

新目录分类还参与 hierarchical_weighted_mean 的模型维度和模型身份。需要将展示分类与冻结的模型分组解耦：历史产品保持原分组；新实验把所用分组和版本固定在提交配置中。仅改目录标题不应改变旧组合权重。

## 6. 本次验证与证据

- 五组件加载校验：本次通过。
- 4池 source-readiness、11活动产品详情、health、因子 facets：本次通过。
- 因子目录、框架输入、框架契约、统一契约4个测试文件：本次63项通过；1项已有 Starlette 弃用警告。
- v0.25 冻结记录中的634后端、78前端及30条浏览器实验路径属于此前验收，本次未重跑，不计作本次结果。
- 本次未做浏览器操作、全库数值验证、完整回归、恢复演练或性能基准；这些进入后续实施验收。

证据：inventory/system-snapshot.json、inventory/factor-definitions.csv、inventory/active-product-details.json、inventory/baseline-focused-tests.xml。采集脚本 inventory.py 只读访问系统，并只在本目录写入清点产物；产品证据只保存身份/配置摘要，不复制净值和交易大表。
