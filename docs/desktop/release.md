# 桌面安装包与命令行

桌面安装包自带网页工作台、原生命令行和 Python 运行环境。用户不需要再装一套 Python。到 [Misaka 发行页](https://github.com/Luciole-Studio/Misaka-Agent/releases)查找与平台匹配的桌面资产。只有单独的 CLI 归档时，说明该版本未提供桌面安装包。正式签名与版本清单的要求见[发行流程](../../release/desktop/README.md)。

## 使用随包 CLI

Windows x64 安装完成后，在开始菜单的 Misaka 文件夹中打开 Misaka CLI，快捷方式名称包含桌面版本与构建编号。程序从当前用户的个人目录启动。需要从指定项目目录启动，或在终端中执行命令时，进入项目目录，在 PowerShell 中运行以下命令。

```powershell
$install = Get-ItemProperty -LiteralPath 'HKCU:\Software\Luciole Studio\Misaka'
$cli = Join-Path $install.InstallBase "$($install.Current)\resources\agent\bin\misaka.exe"
& $cli --version
& $cli --help
```

macOS Apple Silicon 版放到应用程序目录后，终端运行以下命令。若应用安装在其他位置，相应调整路径。

```sh
"/Applications/Misaka.app/Contents/Resources/agent/bin/misaka" --version
```

Linux x64 安装 deb 后，可由系统查询随包 CLI 的位置。

```sh
cli="$(dpkg-query -L misaka-desktop | grep -E '^/opt/[^/]+/resources/agent/bin/misaka$')"
"$cli" --version
```

Linux AppImage 为便携版本。需要经常使用 CLI 时可选 deb 或独立 CLI 包。也可在空目录执行已验证 AppImage 的 `--appimage-extract` 选项，运行 `./squashfs-root/resources/agent/bin/misaka --version`。

安装程序保留系统的 PATH 和已有的 `misaka` 命令。随包 CLI 与独立 CLI 默认遵循同一套命令行资料目录约定，桌面工作台使用自己的资料目录。需要协作时，在工作台打开项目连接，使用 CLI 的 `/goal connect` 输入本机端口和配对码，按[项目连接说明](local.md)选择项目。不要手动把两个应用的数据目录合并。命令行输出的是 Agent 版本，桌面版本单独维护。

## 构建范围

[配套表](../../release/desktop/versions.json)记录目标架构、版本、默认候选签名状态和运行时布局。Windows x64 产出 Setup.exe，Linux x64 产出 deb 和 AppImage，macOS Apple Silicon 产出 DMG。单仓使用根目录下同一提交的 `gui/`。默认候选没有正式发行签名，macOS 的临时签名只用于内测。原 CLI 归档与包管理器清单仍由[独立发布流程](../../release/README.md)生成。

## 本地检查

以下命令在 Agent 源码根目录执行，使用同一提交的 GUI。应使用独立测试账户、临时用户目录和虚构语料。开发依赖位于 `dev` 组。本机服务是可选的 `serve` 扩展。

```sh
python scripts/build_desktop.py --verify-only
python scripts/build_desktop.py --verify-only --gui-dir gui
uv sync --locked --group dev --extra serve
uv run --frozen --group dev --extra serve python scripts/export_gui_contract.py --check
uv run --frozen --group dev --extra serve python -m pytest -q tests/serve tests/test_packaging.py tests/test_release_packaging.py
git diff --check
```

第一条命令检查 Agent 和配套表，不下载 GUI，不读取个人凭据，也不生成文件。第二条再检查 GUI 版本、锁文件、协议和提交。若要核对已有制品，还需要传入下文的 `--output-dir`。使用 `--existing-assets` 传入已存在资产名称组成的 JSON 数组时，任何同名桌面资产都会阻止本次操作。

## 原生构建

使用干净的 Windows x64 构建机，准备 Git、Python 3.13、uv 0.12.22、Windows x64 C 编译环境、Node 24.24.0、pnpm 11.25.0、npm 和 NSIS 3.11，确保能找到 `makensis`。具体 CPython 和工具版本见[工具表](../../release/tool-versions.json)。下载和安装依赖需要网络，首次构建可能耗时较长。

在 GUI 根目录检查两层锁文件和桌面端测试。

```sh
pnpm install --frozen-lockfile
npm --prefix apps/desktop ci --no-audit --no-fund
pnpm run check
pnpm run build
npm --prefix apps/desktop test
```

回到 Agent 根目录，选用未使用过的输出路径。

```sh
python scripts/build_release.py --desktop --target windows-x86_64
python scripts/build_desktop.py --gui-dir gui --runtime-dir dist/desktop/runtime --output-dir ../candidate
python scripts/build_desktop.py --verify-only --gui-dir gui --output-dir ../candidate
```

第一步独立暂存 `dist/desktop/runtime`，锁定 `providers` 和 `serve`，校验依赖哈希，再由随包 Python 隔离导入服务。锁文件导出失败即中止。已有运行目录需先另存，脚本不会用新的 CLI 归档覆盖它。也可省略第一步和第二步中的 `--runtime-dir`，由组装脚本在 Windows x64 上执行暂存。

第二步在 GUI 根目录构建网页，再从 `gui/apps/desktop` 运行已锁定的编译器和打包器。构建过程禁用自动签名发现和远程发布。离线缓存可通过 `MISAKA_ELECTRON_ZIP` 指向与锁定 Electron 名称及 SHA-256 完全一致的 Windows x64 压缩包。交叉构建必须显式传入预先组装好的 Windows 运行目录，并另存其来源、依赖与补丁记录。交叉构建结果仍需在 Windows 原生环境中测试。

若独立 GUI 流程已生成安装包、`bundle.json` 和 `win-unpacked`，可运行一次以下命令，核对运行目录、网页、实际嵌入应用的清单和两个源码提交，再补全发行清单与校验文件。

```sh
python scripts/build_desktop.py --collect-only --gui-dir gui --output-dir ../candidate
```

## 检查结果与交付范围

| 文件 | 用途 |
| --- | --- |
| `Misaka-Desktop-<桌面版本>-windows-x64-Setup.exe` | 每用户安装程序，含服务及其运行环境 |
| `desktop-manifest.json` | [清单格式](../../release/desktop/manifest.schema.json)规定版本、平台、源码、摘要、随附许可文件索引及签名状态 |
| `Desktop-SHA256SUMS` | 最终安装程序和发行清单的 SHA-256 |
| `bundle.json` 与 `win-unpacked` | 本地审核和重复验证使用，保留在暂存目录 |

只有前三项是候选发行资产。校验时会重新计算各项摘要，逐字节比对清单与校验文件。网页和 Agent 的目录摘要与桌面端相同。按 UTF-16 文件名在每级目录排序，依次拼入相对路径的 UTF-8 字节、零字节及文件 SHA-256 原始字节，再整体计算 SHA-256。遇到链接、私密配置、协议或源码漂移均应停止。程序包内的许可证索引涵盖 Agent、GUI、Python、Electron 和 Chromium。还需审阅工具包中的 `LICENSES`、`tools/LICENSES` 和各依赖的授权条款。

## 原生验收与发布边界

[日常检查](../../.github/workflows/desktop-check.yml)仅有读取权限。[手动候选预演](../../.github/workflows/desktop-release.yml)使用指定的单仓桌面标签与对应预发布。Windows 托管运行器核对安装、CLI 快捷方式、损坏升级回退、程序自检及卸载后的测试资料。工作流只保留短期内部构建产物。请勿在个人电脑上直接运行原生回归脚本。

每次候选应另附以下实测记录。未完成的项目写明“未验证”。

- 在无开发工具的 Windows x64 普通用户机器上，使用中文用户名和含空格路径。确认首次离线启动、同名 PDF、逐页定位、Markdown 保存、托盘和重启。记录安装大小、磁盘用量及十次冷启动耗时。
- 区分浏览器、开发态 Electron 和安装后程序。留存无隐私信息的截图或操作录像，检查 150% 缩放和纯键盘操作。
- 通过模拟服务复核断线重连、过期审批、写入者冲突、停止与恢复。真实模型测试需要另行授权、专用凭据和费用上限。
- 测试失效密钥、升级中断、并存版本与卸载保留项目。按[恢复说明](troubleshooting.md)从备份演练回退。

正式发行仍需维护者确认原生记录，授权独立的签名与发布流程。签名完成后重新计算最终摘要并认证清单。当前构建器的 `--require-signed` 会拒绝未签名候选，修改状态字段无法使其通过。候选工作流不会自动发布资产，手动发布时遇到同名文件应中止。保持原 CLI 资产和最近验证过的桌面下载入口不变。
