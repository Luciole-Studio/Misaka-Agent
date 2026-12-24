import {
  BookOpen,
  ChevronDown,
  ChevronRight,
  Compass,
  Ellipsis,
  FolderPlus,
  HelpCircle,
  History,
  Inbox,
  LibraryBig,
  MessageCircle,
  Moon,
  NotebookPen,
  Plus,
  Search,
  Settings as Cog,
  SquarePen,
  Sun,
  Target,
  Workflow,
} from 'lucide-react'
import type { Row, Study, Workspace } from './api'
import type { DeskRun } from './desk/service'
import { statuses } from './desk/service'
import { Tool } from './Chrome'
import { ProjectFolder, examplesIcons } from './NavigationIcons'
import { ResearchStatusBadge } from './community/ResearchStatusBadge'
import { examples } from './examples'
import { tr } from './locale'

export interface SideNavProps {
  workspaceId: string
  projectName: string
  emptyWorkspace: Workspace
  projects: Array<Workspace & { archived?: boolean }>
  recentChats: Row[]
  sessionsCount: number
  deskRuns: DeskRun[]
  studies: Study[]
  focusedId: string
  current: 'home' | 'session' | 'study' | 'example' | 'desk'
  inExample: boolean
  sampleIndex: number
  pending: number
  canProjectSearch: boolean
  canGoals: boolean
  supportsDesk: boolean
  isPinned: (id: string) => boolean
  setOutline: (el: HTMLDivElement | null) => void
  onNewSession: () => void
  onOpenGlobalSearch: () => void
  onOpenSearch: () => void
  onOpenLibrary: () => void
  onNewProject: () => void
  onSwitchProject: (p: Workspace) => void
  onOpenGoals: () => void
  onOpenDesk: (launch?: { runId?: string }) => void
  onOpenSession: (id: string) => void
  onOpenInbox: () => void
  onOpenRun: (id: string) => void
  onOpenExample: (index: number) => void
  onOpenSettings: () => void
  onOpenStudies: () => void
  onOpenTips: () => void
  themeMode?: 'dark' | 'light'
  onToggleTheme?: () => void
}

export function SideNav({
  workspaceId,
  projectName,
  emptyWorkspace,
  projects,
  recentChats,
  sessionsCount,
  deskRuns,
  studies,
  focusedId,
  current,
  inExample,
  sampleIndex,
  pending,
  canProjectSearch,
  canGoals,
  supportsDesk,
  isPinned,
  setOutline,
  onNewSession,
  onOpenGlobalSearch,
  onOpenSearch,
  onOpenLibrary,
  onNewProject,
  onSwitchProject,
  onOpenGoals,
  onOpenDesk,
  onOpenSession,
  onOpenInbox,
  onOpenRun,
  onOpenExample,
  onOpenSettings,
  onOpenStudies,
  onOpenTips,
  themeMode,
  onToggleTheme,
}: SideNavProps) {
  return (
    <nav className="side" aria-label={tr('项目与对话')}>
      <div className="side-head">
        <button className="new" onClick={onNewSession} title="Ctrl/⌘ + Shift + N">
          <SquarePen />
          {tr('新对话')}
        </button>
        <div className="grow" />
        {canProjectSearch && (
          <Tool icon={Compass} label={tr('跨项目搜索')} action={onOpenGlobalSearch} />
        )}
        <Tool icon={Search} label={tr('搜索 (Ctrl K)')} action={onOpenSearch} />
        <Tool icon={LibraryBig} label={tr('材料库')} action={onOpenLibrary} />
      </div>
      <div className="navscroll" key={workspaceId}>
        <div className="label">
          {tr('项目')}
          <div className="grow" />
          <button onClick={onNewProject}>
            <FolderPlus />
            {tr('新建项目')}
          </button>
        </div>
        {(projects.length ? projects.filter((p) => !p.archived || p.id === workspaceId) : [emptyWorkspace]).map(
          (p) => (
            <button
              key={p.id}
              className="navrow project"
              onClick={() => onSwitchProject(p)}
              aria-current={workspaceId === p.id}
            >
              {p.id === workspaceId ? <ChevronDown /> : <ChevronRight />}
              <ProjectFolder />
              <span>{p === emptyWorkspace ? projectName : p.name}</span>
            </button>
          ),
        )}
        {canGoals && (
          <button className="navrow" onClick={onOpenGoals} title="Ctrl/⌘ + G">
            <Target />
            {tr('持续目标')}
          </button>
        )}
        {supportsDesk && current !== 'home' && current !== 'desk' && (
          <button className="navrow" onClick={() => onOpenDesk()}>
            <BookOpen />
            {tr('共读与研究')}
          </button>
        )}
        <div className="label">
          {tr('最近')}
          <div className="grow" />
          <Tool label={tr('新建对话')} icon={Plus} action={onNewSession} />
          <Tool label={tr('全部对话')} icon={Ellipsis} action={onOpenSearch} />
        </div>
        {recentChats.slice(0, 18).map((s) => (
          <button
            className="navrow"
            key={s.id}
            aria-current={s.id === focusedId}
            title={s.title}
            onClick={() => onOpenSession(s.id)}
          >
            <MessageCircle />
            <span>
              {isPinned(s.id) ? tr('置顶 ·') + ' ' : ''}
              {s.title}
            </span>
          </button>
        ))}
        {!recentChats.length && (
          <p className="empty-nav">{tr(sessionsCount ? '最近的对话已归档' : '还没有会话')}</p>
        )}
        {!!pending && (
          <button className="navrow pending" onClick={onOpenInbox}>
            <Inbox />
            {tr('待处理')} <small>{pending}</small>
          </button>
        )}
        {current === 'study' && <div ref={setOutline} />}
        {(deskRuns.length > 0 || studies.length > 0) && current !== 'study' && (
          <>
            <div className="label">{tr('最近研究')}</div>
            {deskRuns.slice(0, 4).map((run) => (
              <button
                key={run.id}
                className="navrow"
                title={run.question}
                onClick={() => onOpenDesk({ runId: run.id })}
              >
                <NotebookPen />
                <span>{run.question}</span>
                <small>{tr(statuses[run.status])}</small>
              </button>
            ))}
            {studies.slice(0, 4).map((run) => (
              <button key={run.id} className="navrow" title={run.question} onClick={() => onOpenRun(run.id)}>
                <Workflow />
                <span>{run.question}</span>
                <ResearchStatusBadge status={run.status} />
              </button>
            ))}
          </>
        )}
        <details
          className="samples"
          open={
            inExample || (!recentChats.length && !studies.length && !deskRuns.length && current === 'home')
          }
        >
          <summary>
            <ChevronRight />
            {tr('探索示例')}
          </summary>
          {examples.map((ex, i) => {
            const ExampleIcon = examplesIcons[i] || BookOpen
            return (
              <button
                className="navrow"
                key={i}
                aria-current={inExample && sampleIndex === i}
                onClick={() => onOpenExample(i)}
              >
                <ExampleIcon />
                <span>{tr(ex.title)}</span>
              </button>
            )
          })}
        </details>
      </div>
      <div className="navfoot">
        <button onClick={onOpenSettings} title="Ctrl/⌘ + ,">
          <Cog />
          {tr('设置')}
        </button>
        <div className="grow" />
        <button onClick={onOpenStudies}>
          <History />
          {tr('研究历史')}
        </button>
        {onToggleTheme && (
          <Tool
            icon={themeMode === 'dark' ? Sun : Moon}
            label={themeMode === 'dark' ? tr('切换为浅色') : tr('切换为深色')}
            action={onToggleTheme}
          />
        )}
        <Tool icon={HelpCircle} label={tr('使用指南')} action={onOpenTips} />
      </div>
    </nav>
  )
}
