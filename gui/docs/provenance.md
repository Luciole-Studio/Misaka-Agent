# Misaka GUI 组件来源

社区版来自 [xinmo114514/Misaka-Agent](https://github.com/xinmo114514/Misaka-Agent/tree/654dedfe9d7873ca163c57c432fb70be540d2e2b/desktop/src)，保留原 LICENSE 与 NOTICE，感谢 xinmo114514 和 Luciole Studio。项目基于 Apache-2.0 许可。

| 上游 desktop/src | 本地 apps/web/src/community | 改动 |
| --- | --- | --- |
| components/MisakaLogo.tsx | MisakaLogo.tsx | 保留原组件，以默认深色主题的填充色导出网页和桌面图标 |
| theme/tokens.ts、builtins.ts、types.ts、themes/*.ts | theme/ | 保留四组深浅配色，使用本客户端的外观设置和本机状态存储 |
| components/ResearchWorkspace/ResearchStatusBadge.tsx | ResearchStatusBadge.tsx | 保留接口，样式独立定义 |
| components/ResearchWorkspace/researchPresentation.ts | researchPresentation.ts | 提取状态标签、色彩和停止判据 |
| components/Timeline/CodeBlock.tsx | CodeBlock.tsx | 替换 Tailwind 样式、剪贴板引用和图标尺寸 |
| lib/clipboard.ts | clipboard.ts | 保留原方法 |

原分支的输入队列、设置状态、Python 桥接代码没有随 GUI 分发。当前服务输出为完整受限消息快照，不需要旧版的工具参数解析与工程路径缓存。旧流程的重连、停止判定、中文和表格渲染纳入新实现的测试。

格式统一使用 Prettier。数学排版插件的两个 npm 包引用上层仓库的共同许可证，其[原文](https://github.com/remarkjs/remark-math/blob/76c14978ff6805011b8c56727c54104a511b9055/license)保存在 docs/licenses/remark-math.txt。前端运行依赖的声明由 scripts/notices.mjs 汇总。


0.2.0 的菜单栏、项目侧栏、居中欢迎页、组合输入框和专注／多窗布局参考同一版社区客户端。由本项目重新接入 v1 服务，研究分工来自实际节点和任务卡。多窗中展示原文、报告或研究进度，未引入旧客户端的进程管理、终端或模型调用逻辑。桌面和网页图标是原标志的静态导出。

## 0.2.1 视觉调整

- 界面拉丁字母和数字使用 Geist Variable，中文使用 Noto Sans SC Variable，日文优先使用 Noto Sans JP Variable（界面语言为 `ja` 时排在 SC 之前，其余语言列在 SC 之后作为 CJK 回退）。Fontsource 的三个包由 pnpm 锁定。Vite 将字体文件打包为本地资源，预览脚本在独立 HTML 内嵌入字体。授权文字收录在 THIRD_PARTY_NOTICES.md。
- community/theme 保留原始社区配色。palettes.ts 调整经典主题的中性色、强调色和其他主题的文字对比度。NavigationIcons.tsx 提供按项目、史料、论文、天文和模型绘制的图形，沿用 Lucide 的尺寸与接口。
