import { tr } from './locale'
import { useState } from 'react'
import { Bookmark, BookOpen, CirclePlay, Files, Pin, Puzzle } from 'lucide-react'
import { api, refresh, useGet, err, url, type Notify, type Material, type Workspace } from './api'
import { type DeskState } from './desk/service'
import { Dialog } from './Panels'
import type { DeskLaunch } from './desk/ResearchDesk'
import { copiesPath } from './desk/Copies'
import './home.css'

type Label = { name: string; pinned: boolean; archived: boolean }
export type Project = Workspace & Partial<Label>
export const labelsPath = '/workspace-labels'
export function useProjects(list: Workspace[], enabled: boolean) {
  const labels = useGet<Record<string, Label>>(labelsPath, enabled)
  return list
    .map((p) => ({ ...p, ...labels.data?.[p.id] }))
    .sort((a, b) => Number(!!b.pinned) - Number(!!a.pinned))
}
type Task = { id: string; workspace: string; reason: string; question: string }
export function Projects({
  projects,
  w,
  open,
  close,
  notice,
  inline = false,
}: {
  projects: Project[]
  w: string
  open: (p: Project, run?: string) => void
  close: () => void
  notice: Notify
  inline?: boolean
}) {
  const [q, set] = useState('')
  const [archived, archive] = useState(false)
  const [editing, edit] = useState('')
  const [name, rename] = useState('')
  const tasks = useGet<{ items: Task[] }>('/workspace-inbox', true, 10000)
  async function save(p: Project, change: Partial<Label>) {
    try {
      await api.post('/workspaces/' + url(p.id) + '/label', {
        name: p.name,
        pinned: !!p.pinned,
        archived: !!p.archived,
        ...change,
      })
      await refresh(labelsPath)
      edit('')
    } catch (e) {
      notice(err(e), true)
    }
  }
  const content = (
    <>
      <div className="desk-line">
        <input
          placeholder={tr('搜索项目或待办')}
          type="search"
          value={q}
          onChange={(e) => set(e.target.value)}
        />
        <button className="secondary" onClick={() => archive(!archived)}>
          {archived ? tr('返回项目') : tr('查看归档')}
        </button>
      </div>
      <div className="doclist">
        {projects
          .filter((p) => !!p.archived === archived && p.name.toLowerCase().includes(q.trim().toLowerCase()))
          .map((p) => (
            <div key={p.id} className="desk-line project-line">
              {editing === p.id ? (
                <>
                  <input
                    aria-label={tr('新项目名称')}
                    maxLength={120}
                    value={name}
                    onChange={(e) => rename(e.target.value)}
                  />
                  <button className="secondary" onClick={() => save(p, { name })}>
                    {tr('保存')}
                  </button>
                  <button onClick={() => edit('')}>{tr('取消')}</button>
                </>
              ) : (
                <>
                  <button onClick={() => open(p)}>
                    {p.pinned ? <Pin /> : <BookOpen />}
                    {p.name}
                    {p.id === w ? ' ' + tr('· 当前') : ''}
                  </button>
                  <span className="grow" />
                  <button
                    onClick={() => {
                      rename(p.name)
                      edit(p.id)
                    }}
                  >
                    {tr('改名')}
                  </button>
                  <button onClick={() => save(p, { pinned: !p.pinned })}>
                    {p.pinned ? tr('取消置顶') : tr('置顶')}
                  </button>
                  <button onClick={() => save(p, { archived: !p.archived })}>
                    {p.archived ? tr('恢复') : tr('归档')}
                  </button>
                </>
              )}
            </div>
          ))}
        <p className="hint">{tr('归档只收起项目入口。原目录、研究和执行状态保持不变。')}</p>
        <h3>{tr('各项目待办')}</h3>
        {tasks.error && <p>{err(tasks.error)}</p>}
        {tasks.data?.items.length === 0 && <p className="hint">{tr('暂无待处理研究。')}</p>}
        {tasks.data?.items.map((t) => {
          const p = projects.find((x) => x.id === t.workspace)
          return p && (p.name + t.question + t.reason).includes(q.trim()) ? (
            <button className="result" key={t.id} onClick={() => open(p, t.id)}>
              {p.name} · {t.reason}　{t.question}
            </button>
          ) : null
        })}
      </div>
    </>
  )
  if (inline) return <div className="drawer-stack">{content}</div>
  return (
    <Dialog title={tr('项目与待办')} close={close} wide>
      {content}
    </Dialog>
  )
}

export function StartHere({
  w,
  docs,
  desk,
  open,
  upload,
  tutorial,
  market,
  manage,
}: {
  w: string
  docs: Material[]
  desk?: DeskState
  open: (launch?: DeskLaunch) => void
  upload: () => void
  tutorial: () => void
  market?: () => void
  manage?: () => void
}) {
  const saved = useGet<Record<string, { value: string }>>(copiesPath(w), !!w && !!manage)
  let last: { tab?: string; page?: number; sourceId?: string; runId?: string } = {}
  try {
    last = JSON.parse(saved.data?.position?.value || '{}')
  } catch {}
  const doc = docs.find((d) => d.id === last.sourceId)
  const run = desk?.runs.find((r) => r.id === last.runId)

  return (
    <div className="home-quick-row" aria-label={tr('快捷入口')}>
      <button type="button" className="home-quick-pill" onClick={() => open()}>
        <BookOpen size={14} />
        {tr('共读与研究')}
      </button>
      <button type="button" className="home-quick-pill" onClick={upload}>
        <Files size={14} />
        {tr('导入文献')}
      </button>
      {market ? (
        <button type="button" className="home-quick-pill" onClick={() => market()}>
          <Puzzle size={14} />
          {tr('插件市场')}
        </button>
      ) : (
        <button type="button" className="home-quick-pill" onClick={tutorial}>
          <CirclePlay size={14} />
          {tr('互动教程')}
        </button>
      )}
      {last.tab && (
        <button
          type="button"
          className="home-quick-pill resume"
          onClick={() => open()}
          title={
            last.tab === 'run' && run
              ? run.question
              : (doc?.name ?? tr('原文')) + ' · ' + tr('第 {page} 页').replace('{page}', String(last.page ?? 1))
          }
        >
          <Bookmark size={14} />
          {tr('继续上次工作')}
        </button>
      )}
    </div>
  )
}
