# 候鸟 v0.22 Catalog

本目录是 v0.22.0 Catalog 的唯一机器可读源。Release Manifest 只引用明确进入发布的
JSON 文件；目录中未来出现的研究草稿不会自动变成可见或可执行组件。

当前 `catalog_release.v0.22.0.json` 发布：

- 5 个共享 Payload Contract 和 1 个 Physical Encoding；
- 9 个 Raw Input；
- 0 个 Processing Node（代表链从 M3 开始发布）；
- 4 个确定性 Aggregation Family 及 6 个 legacy Preset；
- 1 个横截面排名策略；
- 2 个 v0.21 parity Defense；`none` 仍以不选择 Defense 表示。

## 命令

```text
.venv/Scripts/python.exe -m style_rotation.cli.v022_catalog lint <release-manifest>
.venv/Scripts/python.exe -m style_rotation.cli.v022_catalog diff <old> <new>
.venv/Scripts/python.exe -m style_rotation.cli.v022_catalog plan <release-manifest>
.venv/Scripts/python.exe -m style_rotation.cli.v022_catalog publish <release-manifest>
.venv/Scripts/python.exe -m style_rotation.cli.v022_catalog verify <release-artifact-id>
```

`lint/diff/plan` 不写数据库。`publish/verify` 使用应用配置中的数据库；开发与测试只允许
指向 `style_rotation_test`。Publisher/Reviewer 来自本地认证配置
`STYLE_ROTATION_CATALOG_PUBLISHER_ACTOR`，不能由请求或临时参数自报。Catalog 文件中的
actor 是预期发布政策，两者必须一致。

已发布的组件、Release membership 与 Evidence 均为 append-only。同一身份、同一语义的
重复发布必须完整复用；同一身份对应不同语义必须失败，不能自动修复或覆盖。
