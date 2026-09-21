# MigratoryBird · v0.26

当前唯一正式版本为 v0.26，入口 http://127.0.0.1:8000 。版本指针为 `src/style_rotation/config/current_release.json`，本机数据库和文件位置由 `deployment/active-runtime.json` 绑定。

活跃工作区：`C:\Dev\MigratoryBird`。OneDrive 原目录仅保留最新源码压缩包与迁移说明，不再作为开发或运行入口。详见 [工作区迁移](docs/workspace-migration-v026.md)。

## 启动与数据

启动现有 PostgreSQL 容器 `migratorybird-v025-p1-postgres` 后运行 `scripts/start-services.ps1`；停止使用 `scripts/stop-services.ps1`。容器名为沿用名称，当前数据库是 `style_rotation_v026_s6`，并非仍运行 v0.25。候选端口 8026 已退役，不再并行启动。

正式文件位于 `%LOCALAPPDATA%/MigratoryBird/data/v026`，不在 OneDrive；旧数据库及 v025 文件仅保留作回退。AWS 与 SafeCapitAI 中央数据接入尚未实施。

## 本版能力与边界

因子直接选择、中文名称与中英文搜索；资产技术因子和市场技术因子分类；经典与 Qlib Alpha158 来源分组；多输入计算、市场信号向资产面板对齐；Ridge、LightGBM 与组合择时消费。共 220 个可选因子，15 条活动产品（8 条 A 股、7 条美股）。原研究因子已恢复，执行规则沿用已确认的 v0.25 规则，不宣称完全复现原研究。

产品目录默认显示活动产品。2 条停用内部父策略保留历史依赖；另 1 条无引用父策略已归档退役。最新推荐和固定研究回测是不同输出：持续净值尚未接通，图表明确显示截止日。普通实验任务仍为进程内状态，重启后不恢复计算；已保存产品和研究证据持久化。

## 发布依据

- [发布冻结与恢复](v0.26/RELEASE_FREEZE.md)
- [最终业务契约](v0.26/FINAL_CONTRACT.md)
- [机器契约清单](v0.26/contracts/contract_release.v0.26.0.json)
- [S6 验收记录](v0.26/S6_ACCEPTANCE_AND_RELEASE.md)

历史 v0.24/v0.25 契约、迁移和兼容读取仅为追溯与恢复保留，不是另一套当前系统。不要改写已发布证据的哈希或仅因版本号旧而删除数据库迁移。

## 验证

设置 `PYTHONPATH=src;scripts` 后运行 `.venv/Scripts/python.exe -m pytest tests/unit`；前端运行 test、lint、build。正式运行核验使用 `scripts/verify_v026_frontend_products.py --port 8000`。数据库集成测试只使用独立测试库。

后续统一数据接入与持续净值进入下一阶段，不在 v0.26 冻结范围内。本机备份不等于异地备份。
