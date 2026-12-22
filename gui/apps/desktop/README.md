# Misaka Desktop

桌面端运行同一份网页构建。开发需要 Node.js 24、npm、已构建的 `apps/web/dist` 和已在仓库根目录安装 `serve` 依赖的 `.venv`。开发时可用 `MISAKA_DEV_PYTHON` 指定其他 Python 解释器的绝对路径。仅开发与验证需要这些工具。用户安装包自带 Electron 和 CPython。

## 本地验证

在 GUI 根目录运行 `pnpm install --frozen-lockfile` 和 `pnpm build`。以下命令在 `apps/desktop` 目录执行。

```bash
npm ci
npm test
export MISAKA_DEV_AGENT_DIR="$(cd ../../.. && pwd)"
export MISAKA_HOME="$(mktemp -d)"
npm run test:e2e
npm start
```

端到端用例使用临时配置、临时项目与本机模拟模型。Linux 无桌面时可用 Xvfb。在禁止 AF_UNIX 的 Linux 开发环境设置 `MISAKA_DEV_FILE_LOCK=1` 可使用测试配置内的单实例文件锁。安装版总是使用 Electron 原生单实例锁。开发时可显式设置 `MISAKA_DEV_ORIGIN=http://127.0.0.1:端口` 连接已有服务，手工配对，不注入桌面接口，退出时保留该进程。

## 生成三端内测包

在对应的原生主机上使用包含 `gui/` 的干净工作目录。版本、发行工具及平台目标以 Agent 仓库的 release/desktop/versions.json 为准。安装锁定的网页及桌面依赖后，从 Agent 根目录运行下列命令，输出路径须为空。每个系统单独执行，命令默认识别当前平台。

~~~bash
python scripts/build_desktop.py --verify-only --gui-dir gui
python scripts/build_desktop.py --gui-dir gui --output-dir ../candidate
python scripts/build_desktop.py --verify-only --gui-dir gui --output-dir ../candidate
~~~

| 原生环境 | 构建目标 | 输出 | 默认桌面数据目录 |
| --- | --- | --- | --- |
| Windows x64 | windows-x86_64 | win-unpacked、当前用户 NSIS | %APPDATA%\Misaka\MisakaHome |
| Ubuntu 24.04 x64 | linux-x86_64 | linux-unpacked、deb、AppImage | ~/.config/Misaka/MisakaHome 或 XDG_CONFIG_HOME 下的同名目录 |
| macOS Apple Silicon | darwin-arm64 | mac-arm64/Misaka.app、DMG | ~/Library/Application Support/Misaka/MisakaHome |

Windows 需要 NSIS 3.11。Linux 需要 deb 与 AppImage 的构建、安装及显示环境。macOS 使用本机 codesign 进行临时签名。正式签名、Developer ID、公证与发布均未启用。离线配置检查不代表安装验收通过。三平台的安装自检都接受 --misaka-verify-install 参数，会在临时配置下核对文件摘要、工具版本、服务和页面。还需在每个平台验证中文路径、选取项目、重开草稿、导出、卸载和真实用户首次启动。

清单固定双仓提交、版本、API 主版本、系统与架构、解释器入口和工具目录。桌面壳按本机目标核对文件和摘要，拒绝错误组合或缺失工具。Windows 使用 python/python.exe，另外两端使用 python/bin/python3。Linux 和 macOS 暂存时先解析运行包内部链接，运行包外部的链接会中止组装。

## 单独验证桌面组装

使用主仓库的桌面构建流程提供运行包和版本号。直接验证 GUI 组装时，先构建网页并在 GUI 根目录准备 LICENSE、NOTICE、THIRD_PARTY_NOTICES.md 和 docs/provenance.md。设置以下环境变量后运行 npm run dist:native。该步骤不生成最终校验报告，完整验收请用主仓库命令。

| 变量 | 值 |
| --- | --- |
| MISAKA_BUNDLE_DIR | 含 python、tools、opt 的 Agent 运行包绝对路径 |
| MISAKA_AGENT_VERSION | 对应的 Agent 版本 |
| MISAKA_AGENT_COMMIT | Agent 源码的完整 40 位提交号 |
| MISAKA_OUTPUT_DIR | 独立空目录的绝对路径 |
| MISAKA_GUI_COMMIT | 可选，若提供则必须与本仓库 HEAD 相符 |
| MISAKA_ELECTRON_ZIP | 可选，本机平台的离线 Electron 官方归档。按锁定的 npm 包校验摘要 |
| MISAKA_COMPRESSION | 可选，默认 zlib，设为 lzma 可缩小归档 |

electron-builder 生成带 ASAR 完整性校验的应用目录。NSIS 以当前用户身份安装。运行包位于应用归档外，直接用随包解释器和固定参数启动服务，复用发行启动器的 Git 与 Poppler 路径。启动器通过私有管道完成握手，主进程校验服务实例、协议和配套版本。调用文件夹选择器时，网页只拿到服务发放的短期授权码。

安装器先在同一磁盘的独立目录中解压并执行 `Misaka.exe --misaka-verify-install`。临时配置中会验证文件树摘要、启动服务、检查页面可访问并退出。成功后切换快捷方式。每次构建安装到独立目录，可从开始菜单的「Misaka 历史版本」打开兼容的旧版。旧版本卸载时保留当前版本的快捷方式。配置和项目存放在安装目录外，卸载前请先退出运行中的程序。内测安装版固定使用独立配置 `%APPDATA%\Misaka\MisakaHome`，忽略外部 `MISAKA_HOME`，也不会打开或迁移命令行版 `~/.misaka`。命令行版已有的凭据需要在桌面版重新配置。

桌面设置只通过本地服务解析用户已选择的 Step 网关凭据引用。模型凭据只允许 STEP_5_API 从父进程传给该服务。安装探测、升级验证和构建进程不会获得该值。请勿在配置、资料、诊断或命令参数中填写密钥。

## 草稿与恢复

安装版通过系统密钥存储加密草稿、队列、已选材料、归档会话、视图与待核对的请求号。密钥存储不可用时会明确提示本次只能暂存于内存，已有加密文件继续保留。状态缓存限制为 512 项、总计 4 MiB，每份草稿最多 32,000 个字符。未决编号只用来核对服务回执，不能触发自动重发。

首次打开另一构建时，会先复制当前桌面数据，在副本上检查数据库、升级表结构、核对内置项目的目录身份，并离线试启服务。通过后切换到新副本。旧数据保留在 MisakaHome 同级的 profile-backups，包含本机配置和研究材料，请按原数据的保密要求保管。已授权的外部项目不复制、不改写其目录身份。切换中断时，下次启动先恢复旧目录。安装前请确保磁盘可容纳一份完整副本。

启动已存有配套备份的历史构建时，会要求确认是否先备份当前数据并恢复对应历史副本。两个版本各自保留，不会自动合并。升级失败时请退出并重开之前可用的程序。早于本机制的历史版本无法识别新备份，不能用它直接读取已经成功迁移的目录。
