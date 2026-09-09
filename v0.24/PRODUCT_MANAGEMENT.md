# MigratoryBird v0.24 — Product 管理与推荐运行

Product 是实验之外唯一长期保存研究成果和生产建议的边界。一个完整实验经用户确认后，
会复制两档交易成本回测、评价指标、方法配置和质量提示，形成不可变 Product 版本；普通
实验会话仍可过期。

## 当前功能

- 目录与详情：查看所有 Product、版本、生命周期、生产通道和质量提示。
- 研究证据：读取 Product 自有的 10/20 bps 回测路径、指标和评价窗口，不重新依赖实验结果。
- 方法说明：展示所用因子及公式、信号变换、模型、策略参数和可选防御方法。
- 生命周期：显式激活某个不可变版本或暂停 Product；质量提示只披露，不阻止操作。
- 目标推荐：对激活版本使用绑定的 `production_current` Asset Pool，复用同一 Factor、Signal、
  Model、Schedule 和 Strategy 主线，生成完整候选集及风险/储备目标权重。
- 历史与失败续接：推荐、模型状态和运行记录长期保存。新一轮失败时不移动 current head，
  上一份完整推荐继续显示并标记为降级沿用。
- 永久退役：要求输入精确 Product key，随后清除定义、全部版本、证据、状态、推荐、运行记录
  和 Product 专属文件；共享上游数据不受影响。

## 固定频率语义

调度器默认每 300 秒扫描一次激活 Product。扫描频率不是交易频率：weekly/monthly 来自已
晋升版本的唯一决策日程。系统先从最新生产数据解析最后一个合法决策日，再以
`product_version_id + decision_session` 识别本期运行；同一期重复扫描直接复用完成结果。

生成目标仓位时不会重新运行历史回测。普通策略只读取自身方法所需输入；RSP/SPY63 防御
同时绑定生产 SPY、RSP 与 DGS3MO 参考角色。它们可以与研究流共享同一不可变 Dataset
revision，但必须拥有独立通过的 `production_current` 质量评估。任何必需生产输入、训练或
策略目标失败，都不会发布部分结果。

## Current API

- `GET /api/v2/current/products`
- `GET /api/v2/current/products/{product_key}`
- `PATCH /api/v2/current/products/{product_key}`
- `POST /api/v2/current/products/{product_key}/activate`
- `POST /api/v2/current/products/{product_key}/suspend`
- `POST /api/v2/current/products/{product_key}/run`
- `DELETE /api/v2/current/products/{product_key}`

所有写操作要求服务端配置的 operator 身份，并在维护只读状态下统一拒绝。系统只提供建议
目标比例，不连接券商，不保存真实账户仓位，也不生成交易数量。
