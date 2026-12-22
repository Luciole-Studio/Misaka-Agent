import { tr } from './locale'
import { useState } from 'react'
import { Bookmark, BookOpen, CirclePlay, Files, LayoutGrid, Pin, Puzzle } from 'lucide-react'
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
}: {
  projects: Project[]
  w: string
  open: (p: Project, run?: string) => void
  close: () => void
  notice: Notify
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
  return (
    <Dialog title={tr('项目与待办')} close={close} wide>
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
  const pending =
    desk?.runs.filter(
      (r) =>
        ['planned', 'interrupted', 'stopped'].includes(r.status) ||
        (r.status !== 'revoked' && r.pending.length),
    ) ?? []

  return (
    <>
      <div className="start-links">
        <button onClick={tutorial}>
          <CirclePlay />
          {tr('互动教程')}
          <small>{tr('约 10 分钟 · 离线')}</small>
        </button>
        <button onClick={upload}>
          <Files />
          {tr('导入文献')}
          <small>PDF、Markdown、TXT</small>
        </button>
        {market && (
          <button onClick={() => market()}>
            <Puzzle />
            {tr('插件市场')}
            <small>{tr('研究方法与资料连接')}</small>
          </button>
        )}
      </div>
      {last.tab && (
        <button className="recent-work" onClick={() => open()}>
          <Bookmark />
          <b>{tr('继续上次工作')}</b>
          <span>
            {last.tab === 'run' && run
              ? run.question
              : (last.tab === 'plan' ? tr('拟定计划 ·') + ' ' : '') +
                (doc?.name ?? tr('原文')) +
                ' ' +
                tr('· 第 {page} 页').replace('{page}', String(last.page ?? 1))}
          </span>
        </button>
      )}
      {manage && w && (
        <button className="recent-work" onClick={manage}>
          <LayoutGrid />
          <b>{tr('项目与待办')}</b>
          <span>
            {pending.length
              ? tr('本项目 {count} 项需要处理').replace('{count}', String(pending.length))
              : tr('查看其他项目、置顶与归档')}
          </span>
        </button>
      )}
      {!!docs.length && (
        <div className="recent-docs">
          <small>{tr('最近材料')}</small>
          {docs
            .slice(-3)
            .reverse()
            .map((d) => (
              <button key={d.id} onClick={() => open({ sourceId: d.id })}>
                {d.name}
              </button>
            ))}
        </div>
      )}
    </>
  )
}
