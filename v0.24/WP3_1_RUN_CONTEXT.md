# MigratoryBird v0.24 — WP3.1 唯一运行上下文与资产池入口

状态：**实现完成；新路径通过验收；研究运行时继续 fail closed。**

本文件记录实现结果，不是新的数据契约。冻结契约仍以
`v0.24/contract_release.v0.24.0.json` 为唯一依据。

## 1. 唯一上下文

`style_rotation.experiment.run_context.ResolvedRunContext` 是后续研究运行的新输入根。它固定：

- `MigratoryBird-v0.24` release、contract version 和 contract release SHA-256；
- Factor contract 与 Research Method contract 的精确 component SHA-256；
- research/production profile 和 activation channel；
- `asset_pool_revision_id`、Asset Pool release fingerprint、quality gate、membership revision、
  data-binding set 和 knowledge cutoff；
- calendar、valuation market、benchmark market 的 Dataset revision、revision fingerprint 和
  quality assessment；
- 因子物化前为空、物化后由 `bind_factor_dataset_ids()` 原子绑定的 Factor Dataset revision ID；
- eligible Security、逐证券类型与 eligibility intervals、calendar 和完整的 backend-resolved
  window。

`run_context_id` 直接由 `identity_document()` 的全部且仅有字段计算。对象初始化时会反向验证该
哈希，避免“身份字段”和“语义字段”再次出现两套定义。

frequency、schedule ID 和 evaluation cohort 不存在于 `RunContextRequest`、
`ResolvedRunContext` 或其身份文档中。weekly/monthly 因而只能在共享上下文之后分支。

## 2. 唯一资产池入口

`RunContextService` 只依赖 WP2 的 `AssetPoolService`，不导入 SQLAlchemy，不知道任何物理表名，
也不读取旧 `data.daily_bar`、`data.dataset_publication` 或 catalog 表。

解析时：

1. 校验当前 release 和完整冻结契约；
2. 通过 `AssetPoolService.resolve()` 取得 active head 或用户明确 pin 的 release；
3. 要求 profile/channel、质量门、coverage、eligible Securities 和三个必要 Dataset role 完整；
4. 把所有 revision 与哈希写入不可变上下文。

装载时：

1. 使用上下文中的 `asset_pool_revision_id` 再次精确 resolve，不再跟随可变化的 head；
2. 比较 release fingerprint、quality gate、membership、bindings、knowledge cutoff、逐证券
   eligibility intervals 和 calendars；
3. 任一字段漂移时，在读取数据前 fail closed；
4. calendar 与 benchmark 通过 `AssetPoolService.load_dataset()` 装载；valuation revision 只读取
   一次，再由 `load_valuation_views()` 投影为“逐日可选”和“执行估值”两个视图；
5. 只返回 resolved window 内的运行局部副本。两个 valuation 视图都不能逃出该 Asset Pool 曾经
   合格的 Security 集合；上游只能看到逐日 eligibility 交集，Backtest 才能看到已持仓证券退出
   成分后的合法价格，以便继续估值并在下一调仓日卖出。

## 3. 本轮刻意没有完成的内容

- `ResolvedRunWindow` 当前负责绑定和检查完整解析结果；具体“可选择起止日期”的后端 resolver
  属于后续运行编排工作。
- 输入解析必然先于 Factor 物化，因此 pre-Factor context 允许 Factor Dataset ID 为空；WP3.2
  发布真实 revision 后返回新的 bound context。模型及之后阶段只允许消费 bound context，不能把
  待计算的 revision ID 伪造成输入。
- 旧因子、模型、策略、实验模块仍有 44 处 Asset Pool 绕行。本轮建立了替代入口，没有提前
  修改这些下游模块；它们将在自上而下迁移时逐批失去可达性并删除。
- 本轮没有启用 research worker，也没有修改前端或旧 suite API。

## 4. 验收结果

- 同一输入重复解析得到相同 `run_context_id`；
- identity document 不含 frequency、schedule 或 evaluation cohort；
- Asset Pool 在装载前按精确 revision 二次 pin；
- gate、membership、binding、release 或 eligible universe 漂移会 fail closed；
- Dataset 缺失、coverage 越界、重复 Factor revision 和非法 window 会 fail closed；
- 返回 frame 为运行局部副本，调用方修改不会污染 bundle；
- 当前运行审计已识别 `style_rotation.experiment.run_context` 为第一个真实
  Asset Pool 下游消费者，且该模块无旧表绕行。

当前 v0.24 激活门继续保持关闭是预期结果：WP3.1 只建立了入口，旧运行闭包尚未迁移。
