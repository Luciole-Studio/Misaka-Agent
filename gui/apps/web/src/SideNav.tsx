import {
  BookOpen,
  ChevronRight,
  Ellipsis,
  Inbox,
  Layers,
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
import type { Notify, Row, Study, Workspace } from './api'
import type { DeskRun } from './desk/service'
import { statuses } from './desk/service'
import { Tool } from './Chrome'
import { MisakaLogo } from './community/MisakaLogo'
import { examplesIcons } from './NavigationIcons'
import { ResearchStatusBadge } from './community/ResearchStatusBadge'
import { ProjectSwitcher } from './ProjectSwitcher'
import { examples } from './examples'
import { tr } from './locale'

export interface SideNavProps {
  workspaceId: string
  projectName: string
  emptyWorkspace: Workspace
  projects: Array<Workspace & { archived?: boolean; pinned?: boolean }>
  recentChats: Row[]
  sessionsCount: number
  deskRuns: DeskRun[]
  studies: Study[]
  focusedId: string
  current: 'home' | 'session' | 'study' | 'example' | 'desk' | 'market'
  inExample: boolean
  sampleIndex: number
  pending: number
  materialsCount?: number
  activeDrawer?: string | null
  canGoals: boolean
  canMarket?: boolean
  canDrafts?: boolean
  canLinks?: boolean
  supportsDesk: boolean
  railMode?: 'collapsed' | 'expanded'
  onToggleRail?: () => void
  isPinned: (id: string) => boolean
  setOutline: (el: HTMLDivElement | null) => void
  onNewSession: () => void
  onOpenSearch: () => void
  onOpenLibrary: () => void
  onNewProject: () => void
  onSwitchProject: (p: Workspace) => void
  onOpenManage?: () => void
  onOpenLinks?: () => void
  onOpenGoals: () => void
  onOpenDesk: (launch?: { runId?: string }) => void
  onOpenSession: (id: string) => void
  onOpenInbox: () => void
  onOpenRun: (id: string) => void
  onOpenExample: (index: number) => void
  onOpenMarket?: () => void
  onOpenSettings: () => void
  notice?: Notify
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
  materialsCount = 0,
  activeDrawer,
  canGoals,
  canMarket = false,
  canDrafts = false,
  canLinks = false,
  supportsDesk,
  railMode = 'expanded',
  onToggleRail,
  isPinned,
  setOutline,
  onNewSession,
  onOpenSearch,
  onOpenLibrary,
  onNewProject,
  onSwitchProject,
  onOpenManage,
  onOpenLinks,
  onOpenGoals,
  onOpenDesk,
  onOpenSession,
  onOpenInbox,
  onOpenRun,
  onOpenExample,
  onOpenMarket,
  onOpenSettings,
  notice,
  themeMode,
  onToggleTheme,
}: SideNavProps) {
  return (
    <nav className="side" data-rail={railMode} aria-label={tr('项目与对话')}>
      <div className="side-brand">
        <button
          type="button"
          className="side-brand-btn"
          aria-label={railMode === 'collapsed' ? tr('展开侧栏') : tr('收起侧栏')}
          title={(railMode === 'collapsed' ? tr('展开侧栏') : tr('收起侧栏')) + ' (Ctrl/⌘ + B)'}
          onClick={onToggleRail}
        >
          <MisakaLogo size={24} />
        </button>
        <span className="side-brand-name">Misaka</span>
      </div>

      <div className="side-rail-group">
        <button
          type="button"
          className="side-rail-item"
          aria-current={current === 'home' ? 'page' : undefined}
          title={tr('新对话') + ' (Ctrl/⌘ + Shift + N)'}
          aria-label={tr('新对话')}
          onClick={onNewSession}
        >
          <SquarePen />
          <span className="side-rail-label">{tr('新对话')}</span>
        </button>
        <button
          type="button"
          className="side-rail-item"
          title={tr('搜索 (Ctrl K)')}
          aria-label={tr('搜索')}
          onClick={onOpenSearch}
        >
          <Search />
          <span className="side-rail-label">{tr('搜索')}</span>
        </button>
        <button
          type="button"
          className="side-rail-item"
          aria-current={activeDrawer === 'library' ? 'true' : undefined}
          title={tr('材料库') + ' (Ctrl/⌘ + O)'}
          aria-label={tr('材料库')}
          onClick={onOpenLibrary}
        >
          <LibraryBig />
          <span className="side-rail-label">{tr('材料库')}</span>
          {materialsCount > 0 && <span className="side-rail-badge">{materialsCount}</span>}
        </button>
        {supportsDesk && (
          <button
            type="button"
            className="side-rail-item"
            aria-current={current === 'desk' ? 'page' : undefined}
            title={tr('共读与研究')}
            aria-label={tr('共读与研究')}
            onClick={() => onOpenDesk()}
          >
            <BookOpen />
            <span className="side-rail-label">{tr('共读与研究')}</span>
          </button>
        )}
        {canGoals && (
          <button
            type="button"
            className="side-rail-item"
            aria-current={activeDrawer === 'goals' ? 'true' : undefined}
            title={tr('持续目标') + ' (Ctrl/⌘ + G)'}
            aria-label={tr('持续目标')}
            onClick={onOpenGoals}
          >
            <Target />
            <span className="side-rail-label">{tr('持续目标')}</span>
          </button>
        )}
        {!!pending && (
          <button
            type="button"
            className="side-rail-item pending"
            aria-current={activeDrawer === 'inbox' ? 'true' : undefined}
            title={tr('待处理')}
            aria-label={tr('待处理')}
            onClick={onOpenInbox}
          >
            <Inbox />
            <span className="side-rail-label">{tr('待处理')}</span>
            <span className="side-rail-badge">{pending}</span>
          </button>
        )}
      </div>

      <div className="side-expanded-body" key={workspaceId}>
        <ProjectSwitcher
          workspaceId={workspaceId}
          projectName={projectName}
          emptyWorkspace={emptyWorkspace}
          projects={projects}
          canManage={canDrafts}
          canLinkCli={canLinks}
          onSwitch={onSwitchProject}
          onNewProject={onNewProject}
          onOpenManage={onOpenManage}
          onOpenLinks={onOpenLinks}
          notice={notice}
        />

        <div className="label">
          {tr('最近')}
          <div className="grow" />
          <Tool label={tr('新建对话')} icon={Plus} action={onNewSession} />
          <Tool label={tr('全部对话')} icon={Ellipsis} action={onOpenSearch} />
        </div>
        {recentChats.slice(0, 14).map((s) => (
          <button
            type="button"
            className="navrow"
            key={s.id}
            aria-current={s.id === focusedId && current === 'session'}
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
        {current === 'study' && <div ref={setOutline} />}
        {(deskRuns.length > 0 || studies.length > 0) && current !== 'study' && (
          <>
            <div className="label">{tr('最近研究')}</div>
            {deskRuns.slice(0, 4).map((run) => (
              <button
                type="button"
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
            {studies.slice(0, 3).map((run) => (
              <button
                type="button"
                key={run.id}
                className="navrow"
                title={run.question}
                onClick={() => onOpenRun(run.id)}
              >
                <Workflow />
                <span>{run.question}</span>
                <ResearchStatusBadge status={run.status} />
              </button>
            ))}
          </>
        )}
        <details
          className="samples"
          open={inExample}
        >
          <summary>
            <ChevronRight />
            {tr('探索示例')}
          </summary>
          {examples.map((ex, i) => {
            const ExampleIcon = examplesIcons[i] || BookOpen
            return (
              <button
                type="button"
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
        {canMarket && onOpenMarket && (
          <button
            type="button"
            className="side-rail-item"
            aria-current={current === 'market' ? 'page' : undefined}
            title={tr('插件市场')}
            aria-label={tr('插件市场')}
            onClick={onOpenMarket}
          >
            <Layers />
            <span className="side-rail-label">{tr('插件市场')}</span>
          </button>
        )}
        <button
          type="button"
          className="side-rail-item"
          title={tr('设置') + ' (Ctrl/⌘ + ,)'}
          aria-label={tr('设置')}
          onClick={onOpenSettings}
        >
          <Cog />
          <span className="side-rail-label">{tr('设置')}</span>
        </button>
        {onToggleTheme && (
          <button
            type="button"
            className="side-rail-item"
            title={themeMode === 'dark' ? tr('切换为浅色') : tr('切换为深色')}
            aria-label={themeMode === 'dark' ? tr('切换为浅色') : tr('切换为深色')}
            onClick={onToggleTheme}
          >
            {themeMode === 'dark' ? <Sun /> : <Moon />}
            <span className="side-rail-label">
              {themeMode === 'dark' ? tr('切换为浅色') : tr('切换为深色')}
            </span>
          </button>
        )}
      </div>
    </nav>
  )
}
