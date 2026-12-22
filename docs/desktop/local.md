# 在同一份源码中运行终端和桌面

开发仓库根目录包含 Python 包 `misaka/`、桌面源码 `gui/` 和唯一的协议定义 `contracts/gui/v1/`。启动两个客户端时使用同一版本的 Agent。桌面进程通过本机接口操作项目。项目数据、研究授权和稿件由 Agent 保存。

## Windows 本地开发

在仓库根目录执行以下命令。使用锁文件给独立的 Python 环境安装依赖。

```powershell
uv sync --frozen --group dev --extra serve --inexact
.\.venv\Scripts\python.exe -m misaka --version
.\.venv\Scripts\python.exe -m misaka --help
```

仅用终端时无需安装桌面依赖。根目录的 Start-Misaka.cmd 直接运行本仓 Python 入口。显式设置的 MISAKA_HOME 优先，其次沿用已有的 .runtime\home 资料目录。旧的 .runtime\launch.py 保留供手动使用。启动器不再自动读取其他软件的密钥，请在模型设置或相应的环境变量中配置凭据。开发桌面需要 Node、pnpm 和 Electron。按照 [GUI 说明](../../gui/README.md) 安装锁定的依赖，再执行以下命令。

```powershell
pnpm --dir gui install --frozen-lockfile
.\Start-Misaka-Desktop.cmd -Rebuild -Verify
.\Start-Misaka-Desktop.cmd
.\Start-Misaka-Research.cmd --check
```

`-Verify` 使用独立的临时资料目录并在检查后退出。正常开发启动在根目录的 `.work/desktop-dev` 下保存资料。原有 CLI 配置保留。桌面首次连接模型通过设置界面完成。可使用项目连接功能显式接续已有研究。交互终端中用 `/goal connect` 连接本机服务，用 `/goal list` 核对当前项目的目标。普通配对码不要放在命令行参数里。

浏览器入口 Start-Misaka-Research.cmd 沿用当前 Windows 用户已有的 Misaka-Research-Pilot 资料目录。使用 --check 时只进行一次隔离的本地连接测试。

## 研究与导出

仅用 CLI 时，在一个终端运行 `misaka serve`，保留这个本机服务进程。另开终端执行 `misaka goal --port PORT --interactive`，将 PORT 换成服务显示的端口，再按提示输入一次性配对码。选择已有项目或新建项目。此模式无需开启聊天或桌面程序。

输入 `materials import`，在单独的路径提示中选择本机 PDF、Markdown 或文本文件。使用 `materials list` 查看项目材料，使用 `materials read` 查看原文页段。输入 `project` 切换项目。直接输入研究问题，随后用 `confirm` 核对授权。用 `exit` 退出客户端。保持服务进程运行即可让活动任务继续。聊天模式下可以使用同名的 `/goal materials import`、`/goal materials read` 和 `/goal project`。

在工作台中导入材料。用终端的 `/goal connect` 连接项目，项目编号留空即可从列表选择。输入 `/goal 核对校史中开学和接办的年代` 创建目标。输入 `/goal confirm` 选择单人研究，或用 `/goal confirm native` 选择原生研究和已配置的协作者。终端列出可选交的材料，按提示选择页段和调用上限，核对模型接收地址、目标和收尾预留后批准。项目中标为仅本机阅读的材料不会列入选交范围。

进入研究时默认由一名研究员处理，选择原生调度或指定成员后才启用相应分工。使用 `/goal graph` 查看原生研究的计划、任务与异议。仍可用 `misaka goal --port PORT --workspace ID --grant FILE confirm` 执行已有的脚本授权流程。

| 操作 | 终端命令 |
|---|---|
| 查看当前正文和用量，尚未交稿时可预览已保存的工作片段 | `/goal research` |
| 查看第 2 版的待核事项 | `/goal pending 2` |
| 采用第 2 版并保留待核附注 | `/goal adopt 2` |
| 将当前稿导出为 Word，保存在终端当前目录 | `/goal export` |
| 导出指定一轮研究第 1 版的来源包 | `/goal export sources 研究编号 1` |

查看正文、待核事项和导出时，可以在版次前指定本目标下的研究编号。省略编号时使用最近一轮。省略版次时优先使用该轮已采用稿，否则使用最新一版。采用必须明确版次。工作台允许作者直接采用有待核事项的完整稿件；待核事项集中在核对侧栏和导出附注，采用不会改变证据核实状态。编辑另存后仍显示新稿，重新打开时优先显示已采用稿。授权撤回后不能继续取证或导出。

预算按模型调用次数管理。用量明细中的输入包含缓存命中，输出包含推理。已确认 token 和未知请求暂留额度分别显示，只有取得完整的计价依据后才显示估算费用。

### 终稿被截断时

首次确认有收尾预留的普通目标时，授权页会显示是否允许原总管用一次预留断点续写。工作台可以取消勾选。终端用 `confirm basic` 关闭，用 `confirm closeout` 明确开启。旧目标重新授权时默认关闭。脚本授权使用 `authScope.allowCloseout`，未填写即关闭。原生研究图继续由原生工作流负责收尾。

只有已结算的终稿确实因长度截断且保存了可读正文时，服务才会执行这一步。它复用同一总管和材料范围，提供断点前的文字供定位，把续写内容与先前保存的正文合并，保留原稿。作者已改稿或采用、授权已撤回、尚有未知回执或只返回了推理时，不会触发。每个目标最多使用一次预留续写，完成后仍由作者决定采用哪一版。

输入当前需要的成果即可创建目标。首次确认材料、工具、模型和调用额度后开始。需要作者核对时打开原文和对应稿件，验收当前版本。采用稿件仍由作者操作。

用 `misaka trace analyze <研究编号> --csv` 查看逐次请求。输入包含缓存读取，输出包含推理。空白数据表示当时没有相应回执。

大型项目内的原生研究分支可以共享历史数据块。迁移单个分支前，用 `misaka --export <源会话.jsonl> <新的导出文件.jsonl>` 输出包含全部历史的会话。导出到 HTML 的命令保持原样。整库备份时保留会话目录下的隐藏历史目录。
