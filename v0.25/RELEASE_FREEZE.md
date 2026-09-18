# v0.25 正式冻结

冻结日期：2026-09-18。发布标签：`v0.25.0`。标签绑定本次最终代码提交，不移动标签；后续功能开发进入下一版本。缺陷修复如有必要，应单独记录补丁版本并回归。

## 唯一正式身份

- 正式分支：`codex/v0.25-release`；远程 `origin` 为 `Loki4099/MigratoryBirdQuantiveProject`。
- 当前指针：`src/style_rotation/config/current_release.json`；正式激活：`deployment/active-runtime.json`。
- 机器契约SHA：`6128f7c2ebd9e5da983fc79d51a020fbebce552326a89549dca9b2ecab98b343`。五组件原字节不变；清单内 candidate_not_active 仅表示构建时状态。
- 唯一启动入口：`scripts/start-services.ps1`，服务端口8000。两个候选serve脚本和过时证据权限修复脚本已归档移除。
- 正式数据库仍为 `style_rotation_v025_p1`；数据根目录为 `%LOCALAPPDATA%/MigratoryBird/data/v025`。

## 验收与保留边界

完整回归已通过：634后端单元测试、78前端测试、独立数据库集成测试、30条真实前端实验路径；记录见 `../reports/v0.25/formal-regression-summary.md`。迁移后11活动产品、70证据分区、4资产池行情和数据库恢复已核验。测试、实验、产品证据保留。

v0.24机器契约、兼容实现、数据库迁移历史与测试驱动保留为历史依赖，不能以“旧版”名义删除。v0.24说明文档已归档；它们不再出现在当前工作区充当另一份权威。当前业务规则见 FINAL_CONTRACT.md，其余开发计划保留为已结束的过程记录。

多输入相对因子、LightGBM市场信号广播等尚未支持；现有替代因子已记录。普通实验任务重启后失效，已有导出及产品证据持久保存。上述已知边界不作为本轮追加功能。

## 运维收尾

代码、契约和记录推送正式分支及冻结标签，不强推或覆盖远程main。生产数据、大型备份不上传Git。AWS异地备份暂缓；safecapitai中央数据库同步属于v0.3规划，目前不声称已接通。

旧开发工作区已注销、旧代码已清除；仍有43个约2.1 MiB的旧证据副本与缓存文件被Windows账号ACL限制。副本已校验并归档，重复删除尝试失败；不能把这部分写成清理完成，也不自动扩大访问权限。残留不包含可运行代码或契约。路径与失败原因见 `../reports/v0.25/freeze-residual-delete-errors.json`。
