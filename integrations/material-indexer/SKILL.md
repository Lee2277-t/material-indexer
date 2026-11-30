---
name: material-indexer
description: 在当前项目绑定的本地素材库里找已有图片、音频、视频和源文件，查找可复用镜头、配乐、角色素材、参考图，或把已完成的媒体素材按规则命名入库。用户提到要复用以前的素材或查素材路径时使用；用于当前项目资料，公网搜图任务照常处理。
---

# 素材索引器

如果 `material_indexer` MCP 已接入，优先使用它。没有 MCP 时使用以下 PowerShell 命令前缀，将下面的子命令追加在末尾。

```powershell
__COMMAND__
```

__SCOPE__

- 查找已有素材时，用用户提供的项目名、角色名、用途或原文件名中的一两个明确关键词调用 `search_assets`，或运行 `search '检索词' --kind image`。根据需求也可省略 `--kind`，或选 `video`、`audio`。检索按元数据匹配。短词没命中可换原文件名、同义词或去掉类别筛选。
- 从命中结果取得 `id`，调用 `get_asset`，或运行 `info ID`，确认文件仍然存在。交付本地路径使用详情里的 `fullPath`。判断图像内容时可用 MCP `preview_image`。
- 用户明确要求将已完成的文件入库时，从授权的来源目录选文件。MCP 使用 `plan_asset_import` 后接 `apply_asset_import`。CLI 用 `import --file '文件名.png' --prefix '项目前缀'` 查看预览，再用 `apply-import PLAN_ID` 提交同一份方案，`PLAN_ID` 取自预览返回的 `planId`。用户只要预览时停在预览结果。导入原文件会保留。
- 导入结果按文件报告成功与失败。连接中断时先按原文件名检索核对已落盘的项目，再处理缺失项。缺少读取或导入权限时说明当前限制。
