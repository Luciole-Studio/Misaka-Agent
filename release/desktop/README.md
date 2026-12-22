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

把三个原生主机产出的 desktop-manifest 系列清单、安装程序和 AppImage 放在同一目录，保留各主机完整的构建目录用于复验。使用固定 GUI 提交的 build/attest.mjs，在独立发行环境中设置 MISAKA_RELEASE_KEY_FILE 指向受保护的 Ed25519 签名文件。密钥不得进入源码、日志或构建产物。将命令中的 artifacts 替换为上述汇总目录。

```sh
node gui/apps/desktop/build/attest.mjs sign artifacts stable
```

把 desktop-update.json 放回每台主机同一版本的构建目录。分别运行 `python scripts/build_desktop.py --verify-only --require-signed --gui-dir gui --output-dir ../candidate`。此检查同时要求原生签名和三端清单。签名或校验失败则停止发行。内测使用独立的 pilot 参数与对应密钥。检查脚本不发布任何文件。

更新客户端只查询 [Luciole-Studio/Misaka-Agent 的 GitHub Releases](https://github.com/Luciole-Studio/Misaka-Agent/releases)，签名清单也必须绑定该仓库。正式通道使用 desktop-vX.Y.Z，内测使用 desktop-pilot-vX.Y.Z 且标为预发行。发布文件名沿用校验后的文件名，不应覆盖同名发布。每次正式发布保留上一可用版本。更新前确认所有稿件已保存并完成当前任务。Windows 打开自选路径安装程序，macOS 打开已核对的 DMG，Linux deb 交给系统安装工具，AppImage 在现有版本旁放置已验证的新文件。平台权限与系统确认仍由用户处理。

## 原生验收

工作流验证 Windows 当前用户安装、中文和日文自定义路径、损坏升级拦截、卸载保留用户文件，Linux deb 安装和移除、X11、Wayland 与 AppImage，macOS Apple Silicon 复制、签名和启动。另需以同一版本的正式签名产物在干净账户验证真实登录、密钥存储、断网、非 ASCII 路径、N−1 与 N 各自的启动器、失败恢复、备份恢复和最终卸载。旧版启动器的行为须单独核查。仅通过自检或工作流语法检查不可替代这些结果。
