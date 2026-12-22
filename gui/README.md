# Misaka · 研究工作台

在一个窗口中导入 PDF、Markdown 和纯文本，对照原文，管理对话和多步研究。桌面版只连接随包的 Misaka Agent。用户从主项目获取经过验证的完整安装包。内测试用包未签名。

## 第一次体验

从首页打开「互动教程」。用六页虚构县志练习私注、研究、原句核对、作者改稿和 Word 导出。无需连接模型。三个只读案例仍在侧栏。

使用自己的文献时，可在材料库中多选，从输入框切换至「新建研究」。按材料核对授权页段、所选问题、成员和调用上限，再批准计划。模型可能收费，首次验证服务不携带项目内容。全文查找、书签和私人批注可在本机使用。

设置中心提供应用和项目偏好。插件市场提供八种精选方法、Zotero 本机只读接入和本地文件夹导入。从研究问题到实际交稿的演练见配套 Agent 的 `docs/joint-pilot.md`。

## 社区版界面 · GUI 0.2.1

- 内置 Geist 与 Noto Sans SC 可变字体。界面文字、图标及八套主题的颜色在本机呈现，无需联网加载字体。正文使用无衬线体，史料原文优先使用系统宋体。
- 默认采用社区版的经典深色布局。点右上方的调色板可以改用浅色，或切换到天空、羊皮纸、森林绿。主题和文字大小在本机记住。
- 从输入框的加号导入材料或选择材料库，旁边的菜单切换检索、对话或深入研究。项目名在输入框上方。
- 研究示例中点“多窗”，对照两份来源。在有引用的真实会话中点“多窗”，查看最近一条有来源的回答所引用的原文。研究任务中，左侧列出分工，点节点可定位进度，多窗可将报告和进度分开看。
- 菜单和快捷键都可使用。小窗口可用左上角按钮展开项目。设计来源及上游许可见[组件来源](docs/provenance.md)。

## 工程边界

| 目录 | 职责 |
| --- | --- |
| apps/web | React 研究工作台、引文、阅读器、设置与操作确认 |
| packages/client | v1 接口、快照修订、配对、能力协商、事件订阅与回执 |
| apps/desktop | Electron 主进程、窗口、原生文件框、托盘、受限预加载接口、安装器 |
| e2e | 离线例子、真实本机服务及确定性模拟模型 |
| 主仓库 misaka/serve | Python 侧适配、项目授权、会话、阅读、审批、任务及其恢复 |
| 主仓库 release/desktop | 版本、兼容性校验和组装主入口 |

GUI 不导入 Misaka 的 Python 包，不书写 Agent 私有存储。模型、工具、协作者、上下文与权限规则由主项目管理。当前实现只处理 Misaka 的协议。

## 单独开发前端

使用 Node 24.24.0 和 pnpm 11.25.0。以下命令从单仓的 `gui/` 目录运行。

```sh
pnpm install --frozen-lockfile
pnpm run check
pnpm run build
node scripts/preview.mjs Misaka_Preview.html
pnpm run dev
```

本地开发地址加上 `/?preview=1` 可看示例。单文件 HTML 能离线打开。浏览器版真实服务始终由 Agent 提供同源页面。只允许本机访问。

## 连接配套服务与测试

在仓库根目录运行以下命令。服务使用独立的测试目录。

```sh
uv sync --locked --group dev --extra serve
export MISAKA_HOME="$(mktemp -d)"
uv run --frozen --extra serve misaka serve --ui-dir "$(cd gui/apps/web/dist && pwd)"
```

浏览器打开本机服务提供的地址并输入一次性配对码。开发者回到 `gui/` 目录运行以下检查时，端到端测试自行启动另一个临时服务。自动测试不需要真实密钥。

```sh
pnpm exec playwright install chromium
pnpm exec playwright test e2e/live.spec.ts
MISAKA_TEST_URL="file://$PWD/Misaka_Preview.html" pnpm exec playwright test e2e/user.spec.ts
npm --prefix apps/desktop ci
npm --prefix apps/desktop test
node scripts/notices.mjs --check
```

桌面启动、端到端测试和安装说明见[桌面开发文档](apps/desktop/README.md)。正式安装包的构建入口在主仓库 `scripts/build_desktop.py`，桌面与 Agent 取自同一次干净检出。主仓库 `docs/desktop/` 提供入门、升级、备份及故障处理说明。

## 延续开发

1. 先在 Agent 侧修改适配与测试。在仓库根目录运行 `python scripts/export_gui_contract.py`，协议文件只保存在 `contracts/gui/v1/`。
2. 在 `gui/` 运行 `node scripts/contracts.mjs` 重新生成类型，补充新能力的运行时检查和回归用例。扩展字段保持可选。不兼容的操作需协商新主版本。
3. 运行双方测试和集成检查。尽量让同一份 GUI 兼容多个 Agent 版本，出包时记录两端共同的提交。只在主项目提供面向用户的完整制品。
4. 依赖变更后运行 `node scripts/notices.mjs` 并复核许可证。参阅[社区代码来源及改动](docs/provenance.md)。

## 当前边界

Windows 内测包使用独立配置。CLI 历史不会自动合并。服务与界面通过 v1 握手协商能力。离线检索提供可追溯的原文片段，模型生成的论证和页码需人工核实。扫描件需有可用文字层才能全文检索。
