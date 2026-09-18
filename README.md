# MigratoryBird · v0.25

## Current formal release: v0.25

v0.25 已正式发布并冻结。唯一正式入口是 http://127.0.0.1:8000，唯一版本指针是 `src/style_rotation/config/current_release.json`；运行位置由 `deployment/active-runtime.json` 绑定。

## 启动与数据

先启动现有 PostgreSQL 容器 `migratorybird-v025-p1-postgres`，再运行 `scripts/start-services.ps1`；停止使用 `scripts/stop-services.ps1`。旧候选端口18525及其独立启动脚本已退役。不要并行启动第二套系统。

运行数据在 `%LOCALAPPDATA%/MigratoryBird/data/v025`，历史归档与本机恢复包在同级 `archive`、`backups`。生产数据不再放入 OneDrive。代码本轮仍在原工作区；AWS 与 safecapitai 中央数据库同步尚未实施。

## 已验收能力

投资资产 → 策略框架 → 各框架独立的信号来源、因子、聚合模型 → 实验 → 产品。横截面 Top-K 与排名缓冲、组合总暴露择时可以独立或组合运行；日/周/月频率组合分别回测，包含10/20bps成本。完整回测指标、图表、任务配置、产品晋级及推荐链路已验收。8个A股、3个美股产品保持活动状态；因子替代不是原研究的完全复现。

普通实验任务保存在进程中，重启后不恢复计算；已归档实验记录和产品证据保持持久。多输入相对因子、市场信号广播等限制见冻结记录。

## 正式依据

- [冻结记录](v0.25/RELEASE_FREEZE.md)
- [最终业务契约](v0.25/FINAL_CONTRACT.md)
- [机器契约清单](v0.25/contract_release.v0.25.0.json)
- [完整回归记录](reports/v0.25/formal-regression-summary.md)
- [清理与数据迁移记录](reports/v0.25/cleanup-progress.md)
- [数据管理与恢复](docs/data-storage-and-recovery-v025.md)

v0.24机器契约仅作为冻结历史与兼容测试依赖保留，不是第二份当前契约。旧版说明与退役代码可在Git历史及本机归档找回。数据库迁移历史、兼容实现和测试记录不能仅因版本号旧而删除。

## 验证

PowerShell 中设置 `$env:PYTHONPATH='src;scripts'` 后运行 `.venv/Scripts/python.exe -m pytest tests/unit`。前端在 `frontend` 目录按 package.json 中的 test、lint、build 脚本执行。数据库集成测试使用独立测试库，不对正式数据库重置。

后续功能改动进入下一版本。远程Git保存代码、契约与验收摘要，不包含生产数据库及大体量行情。当前本机恢复包不等于异地备份。
