# MigratoryBird v0.24 — WP4.2 逐因子 Series Revision

状态：**实现完成，并通过空库迁移、真实数据库与完整研究任务验收。**

WP4.2 替换了 WP3 的“请求因子组合 = 一个长期 revision”实现。旧请求组合对象没有被改名或
重打 v0.24 Series 标签，仍留到 WP4.6 在新旧逐行等价审计后清退。

## 1. 唯一身份与复用

一个长期 Factor Series 只由以下字段标识：

1. `usage_profile`；
2. `universe_definition_id`；
3. `factor_definition_id`；
4. `factor_definition_semantic_fingerprint`。

语义指纹包含定义轴、适用资产、存储终点、数值与可用时间规则、历史需求、表达式、达到的
派生输入及算子语义版本；不包含全局 Registry 指纹、Feature Pack、请求因子集合、日期范围或
weekly/monthly。

每个不可变 revision 另行固定 Asset Pool、binding set、quality gate、该定义实际读取的 Dataset
revision 闭包、覆盖范围、分区哈希及 lineage。纯 OHLCV 因子只绑定 `calendar` 和
`valuation_market`，不会把 SPY、RSP、VIX 或利率的无关 revision 写进依赖闭包。

请求 A 后再请求 A+B 时，A 的 Series ID、Series revision ID、Dataset revision ID 和 payload
hash 均保持不变，只计算并发布 B。较短区间直接选取覆盖它的长期 revision，并在交给下游前按
请求窗口裁剪，不创建平行身份。

## 2. 数据库与发布门禁

迁移 `20260904_003_wp42_factor_series` 新增：

- `data.factor_series`：稳定逐因子身份；
- `data.factor_series_revision`：不可变内容与 manifest 定位；
- `data.factor_series_revision_input`：真实 Dataset 依赖闭包；
- `data.factor_series_head`：按 profile、activation channel、definition 定位的可变 CAS 指针。

兼容 revision 通过复合索引直接查找，不再扫描 manifest 目录。数据库触发器要求 Series revision
引用同 profile、同 universe、同 binding/gate 的 passed Asset Pool，因子 Dataset 的类型与覆盖
必须一致，依赖指纹必须等于真实 Dataset revision。Series、revision 和依赖行禁止更新或删除；
Head 只能单代推进。

发布顺序为 `stage Parquet -> validate manifest/payload -> publish Dataset revision -> publish Factor
Series revision and inputs -> atomic Head advance`。Dataset 发布前或 Series 事务内的任何失败都不会
推进 Head。

## 3. 下游兼容

运行上下文现在显式携带稳定 `universe_definition_id`。Factor 结果保留一次请求的临时 assembly
ID，但它不再承担持久化身份。信号层按 `factor_definition_id` 绑定独立 Dataset revision；需要整张
因子表时，适配器验证每个 manifest 后合并并裁剪，因此模型、策略和实验层无需恢复旧组合身份。

API 的 `data_root` 默认值同时由旧的 `data` 修正为唯一 v0.24 根 `data/v024`。否则 WP4.1 locator
会被错误地相对于父目录解析，真实实验会在编译阶段报 manifest 内容校验失败。

## 4. 验收证据

- 328 个 unit tests 通过（加入 WP4.2 最终门禁后为 329 个）；
- PostgreSQL 测试库从空库迁移到 WP4.2，集成测试通过；
- 本地正式库无损升级，四条 Asset Pool 全量验收通过；
- A -> A+B 只产生两个逐因子 manifest，A 的三层身份完全复用；
- 长区间 -> 短区间不执行公式，返回行严格裁剪到短窗口；
- 注入 Dataset publication 失败时 Factor Head 不存在；
- 真实 S&P 500 研究任务覆盖 2007-01-03 至 2026-06-30、623 个 Security、Ridge、weekly 与
  monthly、10/20 bps 四分支，首次与复用运行均完成，monthly 不再失败。

本机真实首跑耗时约 269 秒，第二次相同运行约 221 秒。首次 Factor+Signal 阶段约 58 秒，复用后
约 14 秒；Ridge 日频训练约 11 秒。当前剩余最大瓶颈是每次重复解析完整上游输入（约 105 秒），
以及策略/回测/评价仍重复运行。这些属于 WP4.3—WP4.5 的增量读取、执行图与调度优化，不再是
Ridge 本身卡死或 monthly 契约失败。

## 5. WP4.3 边界

WP4.2 对同一精确依赖与覆盖进行跨请求复用；当数据尾部追加或历史分区修订时，尚未实现按 DAG
传播范围制定最小重算计划。该能力由 WP4.3 建设，不能通过放宽当前 exact-lineage 门禁实现。
