# 候鸟工作区迁出 OneDrive

2026-09-21。唯一活跃工作区 C:\Dev\MigratoryBird；服务仍使用 http://127.0.0.1:8000。

原工作区完整复制后，48052个普通文件共5321679463字节逐文件SHA256校验一致。690个内部依赖目录链接重建至新工作区。5个原开发环境创建的权限异常缓存目录，通过原环境导出13个文件补齐；原始导出保存在本机迁移备份。

Git主仓库完整保留，已修复现存附属worktree的.git关联；未删除外部工作树的未提交工作。Python环境重建入口并重新安装本项目0.26.0，前端依赖链接指向新路径。部署配置checkout更新为新工作区，正式数据仍位于%LOCALAPPDATA%/MigratoryBird/data/v026。

候选数据快照已迁入%LOCALAPPDATA%/MigratoryBird/backups/v026-release-20260921/file-snapshot；该目录的RECOVERY-INDEX.json已更新。历史回退配置保留原字节，恢复时须将checkout绑定新工作区，不能照搬旧OneDrive路径。

OneDrive原目录仅保存最新开发源码压缩包、迁移说明和AGENTS.md指引；不含.git、依赖、虚拟环境、运行数据、验收大文件或本机部署凭据。后续在新工作区运行 scripts/export_source_snapshot.py --destination <原OneDrive目录> 可原子替换最新源码包。源码包不是运行数据备份，也不替代远程Git推送。

项目和新任务应选择 C:\Dev\MigratoryBird；旧任务的目录指引转向新工作区。此次不调整SafeCapitAI。
