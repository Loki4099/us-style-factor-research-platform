# MigratoryBird · v0.30

当前正式版本为 **v0.30.0**（v0.30首个正式版，2026-10-09）。第一阶段功能与正确性验收已在披露限制内通过；性能优化进入下一轮。运行入口 http://127.0.0.1:8000 。版本指针为 `src/style_rotation/config/current_release.json`，本机运行绑定在 `deployment/v030-runtime.json`，由 `deployment/active-runtime.json` 指定。

活跃代码仅位于 `C:/Dev/MigratoryBird`。OneDrive 原目录仅为源码交付快照，不作为开发或运行入口。

## 启动与存储

启动 Docker Desktop 中现有 PostgreSQL 和原始湖容器后，运行 `scripts/start-services.ps1`；停止使用 `scripts/stop-services.ps1`。沿用 `migratorybird-v025-p1-postgres` 容器，唯一工作数据库为 `style_rotation_v030_candidate`，原始湖为 `migratorybird-data-lake`，文件位于 `C:/ProgramData/MigratoryBird/v030`。不要创建第二套数据库栈、定时 PowerShell 或新端口实例。

客户端服务管理一个隐藏更新器：按交易日历补追缺口，发布质量合格的资产事实，再推进产品推荐和滚动回测。关闭浏览器页面不会停止服务；关机、休眠或 Docker 停止期间不采集，恢复后补追。更新状态见 `/api/v2/data-freshness`。

## 当前数据与消费者

资产行情、历史成员、状态及参考序列各有唯一权威入口。实验与产品共用资产历史，采集和历史整理仅由维护侧执行。15条在用产品（8条A股、7条美股）采用当前发行的显式执行输入绑定；2条暂停父产品保持暂停。历史签署证据不回写，不得冒充按新数据计算的最新结果。

推荐信号日和最新估值日独立判断。实验临时存在，不承诺重启后恢复；永久产品及证据持久化。成员来源缺漏、上市前未核实前身数据和资产状态缺口必须披露，不能伪造价格或默认为退市。

## 唯一计划与契约

- 本机唯一主实施计划和恢复点：`docs/v0.30/IMPLEMENTATION_PLAN.md`（详细本机过程记录不随公开源码发行）
- [统一资产数据契约](docs/v0.30/UNIFIED_DATA_CONTRACT.md)
- [当前五组件机器契约](v0.30/contracts/contract_release.v0.30.0.json)
- [正式版范围与验收摘要](docs/v0.30/RELEASE_v0.30.0.md)

旧独立worker入口、旧工作库及工作目录按正式发行清单归档退役。保留的历史契约、迁移和产品签署证据是当前回归/审计依赖，不是另一套在线行情；禁止作为输入自动回退。SafeCapitAI及AWS数据库不属于本轮清退范围。

## 开发检查

设置 `PYTHONPATH=.;src;scripts`，使用 `.venv/Scripts/python.exe -B -m pytest tests/unit`。前端使用 `npm --prefix frontend test` 和 `npm --prefix frontend run build`。开发回归、API冒烟与正式全面验收分别记录，不能用单元通过代替15产品及中美实验的端到端验收。

## 正式发行记录

见 [v0.30.0 发布说明](docs/v0.30/RELEASE_v0.30.0.md)。内部数据库名 `style_rotation_v030_candidate` 和组合函数的 candidate 命名沿用已验收实现，不代表另有第二套工作库。
