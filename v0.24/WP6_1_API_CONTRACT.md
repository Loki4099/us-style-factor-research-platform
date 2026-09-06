# WP6.1 API 契约、错误与静态边界

## 唯一前端契约来源

前端的服务端类型现在只来自 `frontend/src/api/openapi.generated.json` 及其生成的 `schema.generated.ts`。`client.ts` 中手写的 Research model、preset、strategy、defense 和 catalog 接口已删除。单元测试直接对比当前 FastAPI OpenAPI 与保存文件，任何修改 API 但忘记重新生成前端契约的改动都会失败。

`research-methods` 不再将完整内部研究注册表作为 `dict[str, Any]` 原样发给浏览器。新的公开视图只含当前页面选择模型、策略、策略预设和防御所需的强类型字段；内部 v0.24 Research Method Registry 仍是唯一方法权威。响应从 WP6.0 的 42,630 字节降到约 4,068 字节，减少约 90%。

## 服务端身份与稳定错误

实验窗口、编译和任务提交请求中的 `researcher_id` 已删除。浏览器不再能声明或伪造执行者；所有操作只使用服务端已配置的 trusted actor 及其角色。

每个 HTTP 响应都带有服务端生成的 `X-Request-ID`。公开错误体固定为 `code`、`message`、`request_id` 和 `details`，并在 OpenAPI 中作为 400/403/404/409/422/423/500/503 的统一契约。验证错误只暴露字段位置和类型，LookupError、ValueError 与未捕获异常不再把内部 exception text 返回给浏览器。实验运行和编译错误保留稳定机器码，但公开 message 与内部文本解耦。

## 静态资源与 Product 边界

不存在的 favicon 从 500 修正为带稳定错误体的 404。静态 asset 路径现在验证目录边界和文件存在性；未知 `/api/v2/*` 不再被 SPA fallback 误返为 HTML 200，普通前端深层路由仍可返回 `index.html`。

Product 运行状态仍是不可用且 fail-closed。API 说明和前端占位页已删除 `outside WP3` / `Post-WP4` 这类过时里程碑描述，但 WP6.1 没有实现任何 Product 操作。

## 验收边界

WP6.1 已绑定并关闭 WP6.0 冻结的四个案例：稳定且可追踪的公开错误、OpenAPI 唯一前端契约来源、静态 shell/favicon 不返回服务器错误，以及 Product 继续 fail-closed。实验任务恢复、轻量轮询和 maintenance cancel/release 属于 WP6.2，本阶段未越界修改。

当前 API 闭包、WP6.1 验收脚本和新增合同测试已通过 strict mypy。全仓库 mypy 仍能观测到 18 个未连入当前 API 的旧 Product/延后运行模块产生 41 个错误，主要是它们引用已删除的旧运行文件。这不影响当前 API 运行闭包，也不在 WP6.1 内伪装成已修复；按已冻结的边界留给 WP6.7 做旧代码最终清退。
