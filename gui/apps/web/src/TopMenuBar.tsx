import {
  BookOpen,
  Download,
  FilePlus2,
  FolderPlus,
  Globe,
  HelpCircle,
  History,
  Inbox,
  Keyboard,
  LibraryBig,
  Palette,
  Settings as Cog,
  SlidersHorizontal,
  SquarePen,
  Target,
  Workflow,
} from 'lucide-react'
import { tr } from './locale'
import { AppBar, Menu } from './Chrome'

export interface TopMenuBarProps {
  projectName: string
  workTitle: string
  folded: boolean
  demo: boolean
  hasMessages: boolean
  canGoals: boolean
  canMarket: boolean
  canDrafts: boolean
  supportsDesk: boolean
  pending: number
  layout: boolean
  comparing: boolean
  onToggleSidebar: () => void
  onBack?: () => void
  onForward?: () => void
  onNewSession: () => void
  onNewProject: () => void
  onAddFiles: () => void
  onOpenLibrary: () => void
  onExportNote: () => void
  onOpenGoals: () => void
  onOpenDesk: () => void
  onOpenStudies: () => void
  onOpenInbox: () => void
  onOpenExample: () => void
  onOpenAppearance: () => void
  onSelectLayout: (comparing: boolean) => void
  onOpenBrowser: () => void
  onOpenMarket: () => void
  onOpenManage: () => void
  onOpenTutorial: () => void
  onOpenSettings: () => void
  onOpenTips: () => void
  onOpenShortcuts?: () => void
}

export function TopMenuBar({
  projectName,
  workTitle,
  folded,
  demo,
  hasMessages,
  canGoals,
  canMarket,
  canDrafts,
  supportsDesk,
  pending,
  layout,
  comparing,
  onToggleSidebar,
  onBack,
  onForward,
  onNewSession,
  onNewProject,
  onAddFiles,
  onOpenLibrary,
  onExportNote,
  onOpenGoals,
  onOpenDesk,
  onOpenStudies,
  onOpenInbox,
  onOpenExample,
  onOpenAppearance,
  onSelectLayout,
  onOpenBrowser,
  onOpenMarket,
  onOpenManage,
  onOpenTutorial,
  onOpenSettings,
  onOpenTips,
  onOpenShortcuts,
}: TopMenuBarProps) {
  return (
    <AppBar
      project={projectName}
      work={workTitle}
      folded={folded}
      toggle={onToggleSidebar}
      back={onBack}
      forward={onForward}
    >
      <Menu label={tr('文件')}>
        <button onClick={onNewSession} title="Ctrl/⌘ + Shift + N">
          <SquarePen />
          {tr('新对话')}
        </button>
        <button onClick={onNewProject}>
          <FolderPlus />
          {tr('新建项目')}
        </button>
        <button onClick={onAddFiles}>
          <FilePlus2 />
          {tr('导入材料')}
        </button>
        <button onClick={onOpenLibrary} title="Ctrl/⌘ + O">
          <LibraryBig />
          {tr('材料库')}
        </button>
        {hasMessages && (
          <button onClick={onExportNote}>
            <Download />
            {tr('导出笔记')}
          </button>
        )}
      </Menu>
      <Menu label={tr('研究')}>
        {canGoals && (
          <button onClick={onOpenGoals} title="Ctrl/⌘ + G">
            <Target />
            {tr('持续目标')}
          </button>
        )}
        {supportsDesk && (
          <button onClick={onOpenDesk}>
            <BookOpen />
            {tr('共读与研究')}
          </button>
        )}
        <button onClick={onOpenStudies}>
          <History />
          {tr('研究历史')}
        </button>
        <button onClick={onOpenInbox}>
          <Inbox />
          {tr('待处理')} {pending || ''}
        </button>
        <button onClick={onOpenExample}>
          <BookOpen />
          {tr('探索示例')}
        </button>
      </Menu>
      <Menu label={tr('视图')}>
        <button onClick={onOpenAppearance}>
          <Palette />
          {tr('外观与主题')}
        </button>
        <button onClick={onToggleSidebar} title="Ctrl/⌘ + B">
          <SlidersHorizontal />
          {tr('切换侧栏')}
        </button>
        {layout && (
          <button onClick={() => onSelectLayout(!comparing)}>
            <Workflow />
            {comparing ? tr('专注') : tr('多窗')}
          </button>
        )}
        {!demo && (
          <button onClick={onOpenBrowser}>
            <Globe />
            {tr('在浏览器中打开')}
          </button>
        )}
      </Menu>
      <Menu label={tr('设置')}>
        {canMarket && <button onClick={onOpenMarket}>{tr('插件市场')}</button>}
        {canDrafts && <button onClick={onOpenManage}>{tr('项目与待办')}</button>}
        {supportsDesk && <button onClick={onOpenTutorial}>{tr('互动教程')}</button>}
        <button onClick={onOpenSettings} title="Ctrl/⌘ + ,">
          <Cog />
          {tr('模型设置')}
        </button>
        <button onClick={onOpenAppearance}>
          <Palette />
          {tr('外观与主题')}
        </button>
        {onOpenShortcuts && (
          <button onClick={onOpenShortcuts} title="Ctrl/⌘ + ?">
            <Keyboard />
            {tr('快捷键速查')}
          </button>
        )}
        <button onClick={onOpenTips}>
          <HelpCircle />
          {tr('使用指南')}
        </button>
      </Menu>
    </AppBar>
  )
}
