# MigratoryBird v0.24 — WP5.1 实验共享执行流程

状态：**完成。** 本工作包只重建日程分叉前的共享模型主线：Signal 读取、训练矩阵、Target、fold、
validation 诊断、监督模型训练与日频评分。weekly/monthly 的策略目标和回测循环仍属于后续工作包，
本轮没有提前修改。

## 1. Target 与退池语义

- 观察人群只来自观察日的 `selection` 资格。退池之后不会继续产生 feature、观察行或可选资产。
- Target 的 entry/exit 价格改为读取同一冻结 Dataset revision 的 `execution` 投影。因此，一只股票在
  观察日合法、但在 H5/H10/H21 到期前退出标普 500 时，仍可使用精确 horizon 的合法价格完成标签。
- 若精确终点价不存在，只允许使用已绑定 Run Context 的完整生命周期结算。现金结算按每源股票现金额
  换算；换股结算按源证券最后合法 as-traded 收盘、结算日继承证券市场价值及 horizon 终点复权价格
  衔接。此处读取 as-traded 价格只为执行完整结算条款，不进入普通收益计算。
- 生命周期证据、源/继承证券价格或结算腿任一不完整时，不填充、不顺延、不改变 horizon。该行 Target
  保持缺失，并发布 `target_entry_price_missing`、`target_outcome_incomplete`、
  `target_horizon_incomplete` 或 `target_cross_section_too_small`。
- 每行严格满足 Target 数值与缺失原因 XOR。生命周期结局的 maturity 取 exact exit、settlement 与
  evidence `known_at` 的最晚时点；fold purge 使用 maturity，而不再把所有标签简单视为 exit 当日可知。

## 2. 身份与验证集

- `training_context_id` 的实际哈希载荷现在与冻结契约逐字段相等，并增加 valuation Dataset revision、
  valuation revision fingerprint 与生命周期 evidence fingerprints。`frequency`、`schedule_id` 和
  evaluation cohort 继续被拒绝。
- runtime 在执行前核对训练预设声明的 adapter family/version；注册表与实现漂移时 fail closed。
- validation 只用已拟合的 train state 生成 fold 外 MSE、行数与耗时诊断。它不选择 preset、不修改
  state、不进入 refit；prediction 仍使用同一个训练 state。

## 3. 执行效率

- Model 一次装配同时读取 Security 与 Context Signal axis，只做一次 manifest 和 payload 字节哈希；
  独立公共读取 API 仍各自 fail closed。
- Target 从 session × Security 矩阵直接 NumPy gather 到合法观察行，删除三个大规模 long-form 展开；
  生命周期只处理精确终点缺失的少量候选。
- expanding folds 的 train/validation/prediction 使用有序 session row slice，validation 与 prediction
  不再为每个 fold 扫描整段历史面板。
- 标准化 Ridge 使用数学等价的中心化闭式解。截距直接取训练 Target 均值，不再为每个 fold 创建与
  训练行数等长的全 1 设计矩阵；显式设计矩阵参考测试在 `rtol=atol=1e-12` 下等价。

## 4. 真实验收

同一 PostgreSQL、同一 `full_cycle_2007`、同一 Ridge 标准化预设，运行 weekly/monthly 与 10/20
bps 四分支：

| 指标 | WP5.0 冻结基线 | WP5.1 | 变化 |
|---|---:|---:|---:|
| 训练上下文装配 | 7.143 s | 7.576 s | +6.07% |
| Ridge 训练与日频评分 | 10.008 s | 9.903 s | -1.05% |
| 两阶段合计 | 17.151 s | 17.479 s | +1.91% |
| 冷运行总计 | 201.885 s | 210.302 s | +4.17% |
| exact repeat | 3.429 s | 3.833 s | 仍低于 5 s 门槛 |

冷运行的 `resolve_inputs` 本次为 105.396 秒，较基线的 100.777 秒存在正常 I/O 波动；不能把这部分
计作 Ridge 回退或通过绕过质量门压低。最终 run 的四个分支全部完成，monthly/weekly 共享模型，
exact repeat 的结果指纹完全一致。机器证据位于
`reports/v0.24/wp5-1-experiment-flow.v0.24.json`。

代码门禁为 354 个 unit tests 全部通过、PostgreSQL v0.24 database baseline integration 1 个通过，
修改源文件的 Ruff、mypy 以及当前契约发布哈希校验全部通过。

WP5.1 达成的是：加入正确 Target、证据成熟和 validation 语义后，共享模型两阶段只增加 1.91%，
低于 WP5.0 的 10% 回退门；Ridge 训练本身略有加速。WP5 总体的 20% 冷运行改善目标尚未达到；
策略目标、回测和评价的主要耗时必须由后续工作包继续处理，不能在本轮冒充已完成。
