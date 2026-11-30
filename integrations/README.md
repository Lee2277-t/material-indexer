# Agent 接入说明

素材索引器提供面向 Agent 的 JSON 命令行和 MCP stdio。Agent 从索引找文件，详情会检查文件是否仍然存在。MCP 适用于能启动本机进程的客户端，素材库路径适用于能访问本机文件的 Agent。

## 项目级安装

```powershell
.\Agent.bat --library-root 'D:\素材库' connect --project 'D:\项目'
```

如果希望 Agent 能归档自己的成品，增加 `--source-root 'D:\项目\输出'`，放在 `connect` 前。命令输出项目技能的路径和 MCP 配置。数据默认保存在应用的 `work` 目录。加 `--data-dir 'D:\项目\素材索引数据'` 可绑定另一素材库；普通浏览界面也可通过 `python .\server.py --data-dir 'D:\项目\素材索引数据'` 打开这套索引。

### Codex

项目技能已接入时，新会话可以走 CLI。要在新项目启用原生 MCP，给 `connect` 加 `--codex`。命令会在 `.codex/config.toml` 缺失时创建配置，并返回 `codexConfig.status=created`。已有文件会保留，输出 `present` 或 `matches`。原生 MCP 需要项目已受信任。

已有配置时，可只读取 `codexToml`，再将片段加入项目设置。

```powershell
$binding = .\Agent.bat --library-root 'D:\素材库' connect --project 'D:\项目' | ConvertFrom-Json
$binding.codexToml
```

生成的表结构如下，实际的值以命令输出为准。

```toml
[mcp_servers.material_indexer]
command = 'C:\Python311\python.exe'
args = ['D:\素材索引器\agent.py', '--library-root', 'D:\素材库', 'mcp']
```

### DSH NEXT

在同一个项目开新会话。项目技能通过 JSON CLI 查询素材，常规检索不需要在任务里点名技能。客户端需要允许运行本机 Python 命令。项目已有自己的 `AGENTS.md` 时，接入命令只会写入 `material-indexer` 项目技能。

## 常用 JSON CLI

```powershell
.\Agent.bat --library-root 'D:\素材库' search '冬夜 片头' --kind image --limit 5
.\Agent.bat --library-root 'D:\素材库' info 42
.\Agent.bat --library-root 'D:\素材库' --source-root 'D:\项目\输出' import --file '镜头.png' --prefix '冬夜-试片'
```

`search` 返回 `items`、`total` 和分页用的 `nextOffset`。`info` 提供 `fullPath`、原名、大小、标签和完整备注。`import` 默认预览并返回 `planId`。保持相同的授权目录，用 `apply-import PLAN_ID` 提交会使用预览中的名字。也可在 `import` 后加 `--apply`，一次完成预览和复制。批次结果逐文件报告，部分失败时退出码为 `2`。

## MCP 工具

| 工具 | 用途 |
| --- | --- |
| `search_assets` | 按原名、新名、目录、标签和备注查找，支持类别筛选与分页 |
| `get_asset` | 查阅指定资产，并检查文件是否还在 |
| `preview_image` | 得到 2 MiB 以内的 PNG、JPEG、WebP、GIF 图像内容 |
| `plan_asset_import` | 给授权目录里的已完成文件生成确定的新文件名 |
| `apply_asset_import` | 提交此会话的方案，逐文件报告入库结果 |

省略 `--source-root` 时只列出前三项。CLI 和 MCP 的方案有效期为 10 分钟且只可使用一次。服务重启后需要重新预览。源文件发生变化，或授权的素材库被切换时，提交会中止。目标名被占用时会报告对应失败。MCP 不提供删除、移动原文件、修改监看设置或切换素材库的工具。
