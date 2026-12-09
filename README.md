# 素材索引器 0.4.2

[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE) [![Latest release](https://img.shields.io/github/v/release/Lee2277-t/material-indexer?display_name=tag)](https://github.com/Lee2277-t/material-indexer/releases)

**[下载 v0.4.2 · Windows x64 便携版](https://github.com/Lee2277-t/material-indexer/releases/download/v0.4.2/Material-Indexer-v0.4.2-Windows-x64.zip)**　·　[查看版本说明](https://github.com/Lee2277-t/material-indexer/releases/tag/v0.4.2)　·　[提交反馈](https://github.com/Lee2277-t/material-indexer/issues/new)

A local media catalog that Codex and DSH NEXT can search, preview, and use to archive new outputs. Windows x64 public preview.

**给 Codex 和 DSH NEXT 用的本地素材库。** 在新对话问「给这支短片找以前用过的冬夜底图」，Agent 可以自己查找到原图、路径和备注。做完新镜头，也可以让 Agent 预览文件名后归档副本。

支持 Windows 10/11。Windows x64 便携版自带 Python，解压即可使用。仅源码版本需要 Python 3.10 或更新版本。

## 第一次使用

1. 解压整个文件夹，双击 `Start.bat`。应用会在默认浏览器中打开本地页面。
2. 点击「添加目录」，粘贴素材文件夹的完整路径，例如 `D:\你的素材库`。应用会递归建立索引。
3. 按文件名、原文件名、标签或备注搜索。点击卡片打开详情，或筛选图片、视频与音频。浏览器无法预览的格式仍可索引，可从详情复制路径。
4. 查询时会检查目录变化，新增文件通常可以直接搜到。同一卷内移动或改名时，文件身份可用且匹配唯一的素材会保留标签和备注。必要时可手动点「刷新索引」。元数据保存在应用目录的 `work\library.sqlite3`。

## 文件创建时自动命名

- **导入并命名**。选择一个或多个源文件，可以给这一批填同一个前缀。确认前会显示每个原文件名和实际拟用的新名字。确认后应用把副本写到 `收件箱`。源文件保留，原文件名也能搜索。若预览中的目标名随后被占用，重新预览即可核对新的可用名称。
- **收件箱监看**。在侧栏开启后，可以把文件保存、复制或移动到显示的收件箱路径。应用会等大小和修改时间稳定，并在 Windows 上检查文件没有活动写入，再给新素材改名。已在收件箱的文件会保留原名。监看范围是收件箱当前一层，应用退出时监看停止，重新启动后可再次开启。

命名示例为 `冬夜-片头_20261130_153025.png`。前缀留空时，先使用你在监看设置里保存的默认前缀，再按「图片」「视频」「音频」命名。同名时会增加 `-02` 等序号。每个文件保留原扩展名的格式，扩展名字母统一小写。

## 命名记录与恢复

- 「命名记录」保存此版本执行的导入和监看改名。可按页查看原名、新名和操作时间。收件箱监看改过的文件可点击「恢复原名」。
- 原名被占用，或改名后的文件已被修改、移动或删除时，应用会阻止恢复并显示原因。恢复成功的文件会保留标签和备注，在本次监看中保留恢复后的名称。

## 从旧版升级

先在旧版点「退出应用」。把新版解压到新目录，然后把旧版 `work\library.sqlite3` 复制到新版的 `work` 文件夹，再启动新版。新版首次读取会迁移数据库。在原位置且文件属性仍与旧记录吻合的素材会保留标签和备注，已有命名记录也会保留。旧版数据库建议留一份副本。

## 让项目里的 Agent 自行使用

在素材索引器目录打开 PowerShell，把两个路径换成你的素材库和 Agent 实际打开的项目。执行后，新会话可以按任务发现项目技能。

```powershell
.\Agent.bat --library-root 'D:\你的素材库' connect --project 'D:\你的项目' --codex
```

- **Codex 和 DSH NEXT** 可从项目的 `.agents/skills/material-indexer/SKILL.md` 找到检索步骤和命令。命令返回 JSON，服务会按需在本机无界面启动。安装生成的是本机路径，适合留在本地项目。
- **Codex 原生 MCP**。`--codex` 可为尚无 `.codex/config.toml` 的项目生成配置。项目已有配置时，可以按返回的 `codexToml` 添加片段。在 Codex 中确认信任该项目后再开新会话，便可使用搜索、详细记录和小图预览。完整示例见 [Agent 接入说明](integrations/README.md)。
- **授权导入**。接入时增加 `--source-root 'D:\你的项目\输出'`。Agent 只会从这个目录读取要导入的文件，副本按预览后的名称进入素材库的收件箱，源文件保留。

默认只给 Agent 读取权限。已有项目技能内容不同，或者同一个数据目录已绑定另一素材库时，接入命令会保留原配置并提示。需要隔离多个项目的数据时，可指定各自的 `--data-dir`。

## 使用范围

- 服务只监听 `127.0.0.1`，素材、索引与备注在本地保存。点击「退出应用」可关闭本地服务。
- 相同目录下的目录联接与符号链接不会纳入索引。索引和命名按文件名、目录和格式工作，不会分析画面或声轨生成标题。
- 浏览器通常能预览 PNG、JPG、WebP、MP4、WebM、MP3 和 WAV。视频和音频是否能播放也取决于编码。PSD、TIFF、MKV 等格式只索引。
- 单个导入文件最大 4 GiB。直接放进收件箱的素材没有这个导入大小上限。
- 命令行启动可运行 `python server.py`。测试时可用 `python server.py --no-browser --data-dir <临时目录>`，启动地址写到所选数据目录的 `runtime.json`。
- 要复验 Agent 接入，便携版运行 `.\runtime\python.exe -X utf8 .\tests\smoke_agent.py`。源码版可使用 `python -X utf8 .\tests\smoke_agent.py`。测试使用临时素材和独立数据库，结束后关闭测试服务。

本项目以 **MIT** 发布，全文见 [LICENSE](LICENSE)。便携包内附带的 Python 运行时按其自身许可证分发，见 [第三方声明](THIRD-PARTY.md)。
