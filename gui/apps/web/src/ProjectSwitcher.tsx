import { useEffect, useRef, useState } from 'react'
import { Archive, Check, ChevronDown, FolderOpen, FolderPlus, Pin } from 'lucide-react'
import { api, err, refresh, url, type Notify, type Workspace } from './api'
import { labelsPath, type Project } from './Home'
import { ProjectFolder } from './NavigationIcons'
import { tr, useLocale } from './locale'

export interface ProjectSwitcherProps {
  workspaceId: string
  projectName: string
  emptyWorkspace: Workspace
  projects: Project[]
  canManage?: boolean
  canLinkCli?: boolean
  onSwitch: (p: Workspace) => void
  onNewProject: () => void
  onOpenManage?: () => void
  onOpenLinks?: () => void
  notice?: Notify
}

export function ProjectSwitcher({
  workspaceId,
  projectName,
  emptyWorkspace,
  projects,
  canManage,
  canLinkCli,
  onSwitch,
  onNewProject,
  onOpenManage,
  onOpenLinks,
  notice,
}: ProjectSwitcherProps) {
  useLocale()
  const [open, setOpen] = useState(false)
  const [showArchived, setShowArchived] = useState(false)
  const [query, setQuery] = useState('')
  const anchor = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!open) return
    const onPointer = (e: Event) => {
      if (!anchor.current?.contains(e.target as Node)) setOpen(false)
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        e.stopPropagation()
        setOpen(false)
      }
    }
    document.addEventListener('pointerdown', onPointer)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('pointerdown', onPointer)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  const list: Project[] = projects.length ? projects : [emptyWorkspace]
  const filtered = list.filter((p) => {
    const matchesArchive = showArchived ? !!p.archived : !p.archived || p.id === workspaceId
    const label = p === emptyWorkspace ? projectName : p.name
    return matchesArchive && (!query.trim() || label.toLowerCase().includes(query.trim().toLowerCase()))
  })

  async function toggleFlag(p: Project, change: { pinned?: boolean; archived?: boolean }) {
    if (!p.id) return
    try {
      await api.post('/workspaces/' + url(p.id) + '/label', {
        name: p.name,
        pinned: !!p.pinned,
        archived: !!p.archived,
        ...change,
      })
      await refresh(labelsPath)
    } catch (e) {
      notice?.(err(e), true)
    }
  }

  return (
    <div className="project-switcher" ref={anchor}>
      <button
        type="button"
        className="project-switcher-btn"
        aria-expanded={open}
        aria-label={tr('切换项目') + ' · ' + projectName}
        onClick={() => setOpen((v) => !v)}
      >
        <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7, minWidth: 0 }}>
          <ProjectFolder />
          <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
            {projectName}
          </span>
        </span>
        <ChevronDown size={14} />
      </button>
      {open && (
        <div className="project-switcher-pop" role="menu" aria-label={tr('项目列表')}>
          <input
            type="search"
            aria-label={tr('搜索项目')}
            placeholder={tr('搜索项目')}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
          />
          {filtered.map((p) => {
            const name = p === emptyWorkspace ? projectName : p.name
            return (
              <div className="project-switcher-row" key={p.id || 'empty'}>
                <button
                  type="button"
                  onClick={() => {
                    onSwitch(p)
                    setOpen(false)
                  }}
                >
                  {p.pinned ? <Pin size={13} /> : <ProjectFolder />}
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {name}
                  </span>
                  {p.id === workspaceId && <Check size={14} />}
                </button>
                {canManage && p.id && (
                  <>
                    <button
                      type="button"
                      className="icon"
                      title={p.pinned ? tr('取消置顶') : tr('置顶')}
                      aria-label={p.pinned ? tr('取消置顶') : tr('置顶')}
                      onClick={() => void toggleFlag(p, { pinned: !p.pinned })}
                    >
                      <Pin size={13} />
                    </button>
                    <button
                      type="button"
                      className="icon"
                      title={p.archived ? tr('恢复') : tr('归档')}
                      aria-label={p.archived ? tr('恢复') : tr('归档')}
                      onClick={() => void toggleFlag(p, { archived: !p.archived })}
                    >
                      <Archive size={13} />
                    </button>
                  </>
                )}
              </div>
            )
          })}
          <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6, paddingTop: 6, borderTop: '1px solid var(--hairline)' }}>
            <button
              type="button"
              className="secondary"
              style={{ flex: 1, justifyContent: 'center', padding: '5px 8px', fontSize: 12.5 }}
              onClick={() => {
                setOpen(false)
                onNewProject()
              }}
            >
              <FolderPlus size={14} />
              {tr('新建项目')}
            </button>
            {canManage && (
              <button
                type="button"
                className="text-btn"
                style={{ fontSize: 12 }}
                onClick={() => setShowArchived((v) => !v)}
              >
                {showArchived ? tr('返回项目') : tr('查看归档')}
              </button>
            )}
          </div>
          {(canLinkCli || onOpenManage) && (
            <div style={{ display: 'flex', gap: 8, justifyContent: 'space-between', paddingTop: 4 }}>
              {canLinkCli && onOpenLinks && (
                <button
                  type="button"
                  className="text-btn"
                  style={{ fontSize: 12 }}
                  onClick={() => {
                    setOpen(false)
                    onOpenLinks()
                  }}
                >
                  <FolderOpen size={13} />
                  {tr('连接已有 CLI 项目')}
                </button>
              )}
              {onOpenManage && (
                <button
                  type="button"
                  className="text-btn"
                  style={{ fontSize: 12 }}
                  onClick={() => {
                    setOpen(false)
                    onOpenManage()
                  }}
                >
                  {tr('项目与待办')}
                </button>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
