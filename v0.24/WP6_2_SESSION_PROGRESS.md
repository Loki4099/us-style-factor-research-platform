# WP6.2 浏览器会话与实验进度

## 会话唯一所有者

v0.24 前端只保留 `MigratoryBird-v0.24:browser-session` 一个 `sessionStorage` 对象。它以 schema version 2 统一持有研究配置、实验草稿、编译提交幂等键、多个任务摘要和当前选中任务。原来三套分散 key 只用于首次读取时清退，不进行隐式迁移。

运行状态中的 `workspace_compatibility_epoch` 现在是会话兼容性边界：epoch 相同时恢复原会话，epoch 改变时将整个不兼容客户端状态 fail-closed 失效。新实验任务追加到会话列表，不再覆盖旧任务；释放或忘记某个任务只删除该任务，并选中下一个仍然存在的任务。

## 路由、刷新与多任务

实验页的 URL 仍显式携带 `experiment_task`，但会话存储是恢复权威。离开实验页后再返回，或者刷新整个 React 应用，都会恢复同一 task id，然后向后端继续查询最新 revision，不会重新编译或提交。当前会话有多个任务时，实验页显示任务切换器，早先的运行任务不再因为后续提交而丢失入口。

## 轻量轮询与按需诊断

`GET /api/v2/current/experiment-tasks/{task_id}` 只返回状态、revision、当前阶段单元、总阶段进度和结果可用性等轮询必需摘要。响应带 `ETag: "revision-N"`；浏览器在 `If-None-Match` 中回传已知 revision，未变更时后端返回无 body 的 304。完整 stage diagnostics、attempts、events 和 branch failures 移到 `GET /api/v2/current/experiment-tasks/{task_id}/detail`，只在用户展开阶段诊断时请求。

## 维护模式

维护只读模式继续禁止编译、新任务提交和重试，但允许任务所有者观察、安全取消或释放已有的临时任务。维护状态导航也保留实验页入口，避免任务无法收尾。

## 验收

WP6.0 冻结给 WP6.2 的七个案例已全部绑定到可执行证据：挂载路由往返、整页重挂载、多任务保留、选择性清退、workspace epoch 失效、maintenance 非对称权限和 ETag/304 轻量轮询。验收结果写入 `reports/v0.24/wp6-2-session-progress.v0.24.json`。
