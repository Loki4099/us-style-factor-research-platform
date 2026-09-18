# WP2：独立信号来源解析与模型输入边界

> 2026-09-16 统一说明：本文件为阶段设计记录；当前契约以 [FINAL_CONTRACT.md](FINAL_CONTRACT.md) 及唯一五组件 JSON 为准，历史迁移路线不再作为活动指令。

日期：2026-09-14。范围：程序接口及真实输入链路；尚未连接前端新实验或策略组合执行。

## 实现

- experiment/framework_inputs.py 直接消费 WP1 的 FrameworkExperimentSelection。投资池和各分支显式来源分别调用现有 AssetPoolService / RunContextService，按 profile/channel/revision 解析；同一请求共享一次 head 解析，再精确 pin。不存在缺来源时回退投资池的分支。
- 每来源保留独立 RunContext、subject 集合、因子请求、信号定义和绑定。来源/投资选择不同不会串改；模型标签上下文指向投资对象，不能使用来源资产收益替代投资标签。
- 只接受真实存在的 valuation_market role 及 market_daily_bar 类型。Dataset key 与 role 不混用。因子存在性、原始轴、依赖角色、资产类型、模型输入数量与训练轴均校验。隐藏的额外数据角色必须明确扩展来源适配后才能使用。
- 继续使用原 FactorMaterializationService 和 SignalMaterializationService 的存储/缓存，不新建另一份因子目录。单次请求相同 context/request/views 复用同一结果；跨请求复用已有持久化 revision。缓存不以 UI 标签或频率区分。
- SignalViewCompileRequest 允许显式空转换表示原始因子直通；旧实验入口仍有其原有转换校验。模型校验从私有函数改为唯一公共 validate_model_request，原 ModelRuntime 自己也使用它，没有复制第二套验证。
- signal/alignment.py 按带时区的 known_at 对投资 cutoff 做 backward as-of；要求调用方显式提供 maximum_age。最新缺失值保留，不跳过缺失去找旧有效值；未到可用时间、超过陈旧限制分别输出缺失原因。保留原来源日期/known_at/因子 revision 等列，不用下载日期或同一天字符串替代时间判断。
- align_framework_features 将该对齐实际接到物化结果；核对来源上下文、因子/信号关系及来源集合，提供 native-subject 特征给模型组装。输出向投资资产映射在声明的模型输出边界完成，不能在因子公式内改 subject。

## 验证证据

真实输入报告：reports/v0.25/wp2-real-inputs.json；可重跑脚本 scripts/accept_v025_framework_inputs.py。

- 投资：research_cn_etf_industry6，6 个投资资产；来源：research_cn_etf_style9_plus_star1 中 cn:xshg:510300，1 个来源资产。
- 普通 core.total_return.w5 走原物化路径，原始信号与直接 OHLCV 计算的 19 个有效观察逐点一致，最大绝对误差 0。
- 第二次调用复用相同 Signal Dataset；仅在原候选派生缓存/发布通道产生必要因子/信号结果，未修改产品、推荐或 release。
- 单元测试使用真实 RunContext、因子与信号服务，仅数据访问/发布边界使用测试夹具；覆盖来源缺失、错误角色/因子、两分支隔离、相同输入复用、错误物化上下文、训练轴，以及跨市场时差/最新缺失/过期/无时区和冲突观察。
- 此次短窗口只验证输入数值，未运行择时状态，也未满足 ECDF 252 日预热。不能当成择时回测验收。

## 显式能力边界和后续接入

当前来源适配器是已有量价源，不开放新闻/宏观。旧 RunContext 仍要求源池有 calendar/valuation/benchmark 边界；benchmark 不取自投资池，未用它作来源因子。后续统一契约时移除不属于通用来源的执行环境依赖，不能靠伪造 benchmark 支持新来源。

多个来源可以分别供给模型输入，但现有模型的 security-panel 输入必须有相同 subject 集合。不同集合不会静默取交集或广播；需要声明具体对齐适配器后再开放。单一组合信号的 supervised 标签语义尚未定义，所以拒绝该组合，不能默认用锚资产标签。独立模型超参数覆盖和 context 隐藏依赖也不会被静默忽略。现有训练预设、同轴聚合和普通量价因子保持原有能力。

WP3 使用本解析及对齐接口组装每日模型特征和投资标签，落实输出映射、来源成员时点资格、共同 readiness 窗口及三频率策略执行。当前返回的投资标签 context 是输入契约，不代表已训练模型。WP4 才替换前端单输入会话；WP5 才迁移产品和统一发布。本轮没有提前开放新 API 或改写现有候选 manifest。
