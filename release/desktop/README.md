# Misaka Desktop 发行与更新

桌面版本来自 versions.json 的 desktop_version，必须与 GUI 和 Electron 包版本一致。Agent 单独版本化。0.5.0 及更早版本的安装包沿用 Agent 版本号，旧版用户需要从桌面项目的发行页首次手动升级。不要把 CLI 安装器用于桌面更新。

桌面包自动带上与本机服务版本匹配的 CLI，保留独立 CLI 的配置和命令。Windows 安装会额外添加分版本的开始菜单入口。参考[桌面与命令行使用说明](../../docs/desktop/release.md)。

## 核对来源与构建

1. 在干净的单仓根目录构建。Agent 与 GUI 的 40 位提交编号必须相同。版本表中的外部 GUI 来源字段保留为空。旧双仓快照仍可显式传入单独检出目录验证。
2. 使用本机目标 windows-x86_64、linux-x86_64、darwin-arm64，先执行 `python scripts/build_desktop.py --verify-only --gui-dir gui`。构建机安装对应锁文件中的 Python、Node、pnpm 与 Electron 依赖。Windows 需要 NSIS 3.11。
3. 离线内测使用 `python scripts/build_desktop.py --gui-dir gui --output-dir ../candidate`。未签名和 macOS 临时签名不构成正式发行。输出目录需为空。内测签名清单的密钥须与正式通道独立。
4. 正式构建需要在可信原生主机中设置 MISAKA_RELEASE_AGENT_COMMIT、MISAKA_RELEASE_GUI_COMMIT 和 MISAKA_UPDATE_PUBLIC_KEY。公钥采用 Ed25519 SPKI DER 的 Base64 文本。应用只信任构建期固定的公钥。没有公钥的内测包只报告可用版本，不从网络执行安装程序。不能用下载的清单替换本机公钥。
5. Windows 使用安装在系统证书库的签名证书，设置 MISAKA_WINDOWS_CERT_SHA1，把 Windows SDK 的 signtool 放入 PATH。桌面程序、内置 CLI 启动器、安装器和卸载器均需 Authenticode 和时间戳。macOS 需要已授权的开发者签名身份 MISAKA_APPLE_IDENTITY 和已配置的公证档案名 MISAKA_NOTARY_PROFILE。先在独立副本签署运行环境，再签名和公证应用与 DMG。Linux 的 deb 和 AppImage 由最终清单共同验签。
6. 在各主机执行 `python scripts/build_desktop.py --distribution --gui-dir gui --output-dir ../candidate`。这一步只准备候选，Linux 仍待签名。每个目标必须另行运行系统原生检查。正式构建与内测不共用目标目录。

## 签名与复验

当前优先提供 Linux x64 或 Windows x64 与 Linux x64 的组合。原有完整三平台清单仍可验证。桌面预演只接受 desktop-pilot-vX.Y.Z，正式发行只接受 desktop-vX.Y.Z。独立 CLI 使用 vX.Y.Z。

1. 从已审查的发行提交核对 [Ed25519 更新公钥](update-public-key.txt)，再将其内容设置为 MISAKA_UPDATE_PUBLIC_KEY。首次信任须通过项目维护者独立确认指纹。不要从待验证的更新包中取公钥。当前公钥的 DER SHA-256 为 `f65e0f8dd402164bb0329a2c90892720da4eda2eee7ee87f064b32b342ea1f38`。签名私钥只保留在发行者的受保护环境，不放入仓库、CI、安装包或日志。
2. [Linux 候选构建](../../.github/workflows/desktop-linux.yml)只使用公钥。它检查随包 CLI、桌面启动、deb 版本和 AppImage，上传临时构建产物供发行者核对。下载后比对工作流实际执行的提交、版本及各文件摘要。构建成功后仍须在受控签名机上为实际文件签署更新清单。
3. Windows 使用 Windows SDK 的 SignTool、已安装的受信代码签名证书和可信时间戳。配置 MISAKA_WINDOWS_CERT_SHA1 和 MISAKA_SIGNTOOL，确认主程序、随包 CLI、安装器和卸载器均签署。联合清单签署还要在 Windows x64 上验证实际安装器签名、证书指纹、时间戳及 SHA-256。签名证书不可用时只能将 Windows 构建留作内部验证。
4. 将本次选定的安装包和对应 desktop-manifest 文件放到同一空目录，检查版本和提交一致。使用该提交的签名程序，设置 MISAKA_RELEASE_KEY_FILE 指向受保护的密钥文件，或设为 `-` 并从本地非交互管道提供 PKCS8 DER。每个目录仅生成一次 desktop-update.json。选择下列一条命令执行。

```sh
node gui/apps/desktop/build/attest.mjs sign artifacts stable linux
node gui/apps/desktop/build/attest.mjs sign artifacts stable windows-linux
```

Linux 组合必须同时包含 deb 和 AppImage。联合组合还必须包含 Windows Setup.exe。客户端拒绝未选择的平台、缺件、无效签名和降级。保留各平台本机的完整构建目录，将 desktop-update.json 放回对应目录，按平台执行 `python scripts/build_desktop.py --verify-only --require-signed --gui-dir gui --output-dir ../candidate`。签名或校验失败即停止正式发行。内测密钥与正式密钥应独立保管。检查脚本不会发布文件。

更新客户端只查询 [Luciole-Studio/Misaka-Agent 的 GitHub Releases](https://github.com/Luciole-Studio/Misaka-Agent/releases)，签名清单也必须绑定该仓库。正式通道使用 desktop-vX.Y.Z，内测使用 desktop-pilot-vX.Y.Z 且标为预发行。发布文件名沿用校验后的文件名，不应覆盖同名发布。每次正式发布保留上一可用版本。更新前确认所有稿件已保存并完成当前任务。Windows 打开自选路径安装程序，macOS 打开已核对的 DMG，Linux deb 交给系统安装工具，AppImage 在现有版本旁放置已验证的新文件。平台权限与系统确认仍由用户处理。

## 原生验收

工作流验证 Windows 当前用户安装、中文和日文自定义路径、损坏升级拦截、卸载保留用户文件，Linux deb 安装和移除、X11、Wayland 与 AppImage，macOS Apple Silicon 复制、签名和启动。另需以同一版本的正式签名产物在干净账户验证真实登录、密钥存储、断网、非 ASCII 路径、N−1 与 N 各自的启动器、失败恢复、备份恢复和最终卸载。旧版启动器的行为须单独核查。仅通过自检或工作流语法检查不可替代这些结果。
