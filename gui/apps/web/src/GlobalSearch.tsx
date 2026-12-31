import { useState, type ReactNode } from 'react'
import { api, err, type Workspace } from './api'
import { Dialog } from './Panels'
import { tr, useLocale } from './locale'
export type Result = {
  workspace: string
  kind: string
  excerpt: string
  source?: string
  page?: number
  run?: string
  session?: string
  note?: string
  version?: number
}
type Results = { items: Result[]; limited: boolean; skipped: number; pages: number }
export function GlobalSearch({
  projects,
  initial = '',
  headerExtra,
  close,
  go,
}: {
  projects: Workspace[]
  initial?: string
  headerExtra?: ReactNode
  close: () => void
  go: (r: Result) => void
}) {
  const [term, type] = useState(initial),
    [privateNotes, include] = useState(false),
    [fullText, full] = useState(true),
    [archives, all] = useState(false)
  const [hits, set] = useState<Results>(),
    [busy, wait] = useState(false),
    [error, warn] = useState('')
  useLocale()
  return (
    <Dialog title={tr('跨项目搜索')} headerExtra={headerExtra} close={close} wide>
      <form
        className="issue-form"
        onSubmit={async (e) => {
          e.preventDefault()
          if (busy || !term.trim()) return
          wait(true)
          warn('')
          set(undefined)
          try {
            set(await api.post<Results>('/search', { term, privateNotes, fullText, archives }))
          } catch (e) {
            warn(err(e))
          } finally {
            wait(false)
          }
        }}
      >
        <div className="desk-line">
          <input
            type="search"
            autoFocus
            disabled={busy}
            aria-label={tr('关键词')}
            maxLength={128}
            value={term}
            onChange={(e) => type(e.target.value)}
          />
          <button className="primary" disabled={busy || !term.trim()}>
            {tr('本机查找')}
          </button>
        </div>
        <div className="desk-line">
          <label>
            <input
              type="checkbox"
              checked={fullText}
              disabled={busy}
              onChange={(e) => full(e.target.checked)}
            />
            {tr('材料全文')}
          </label>
          <label>
            <input
              type="checkbox"
              checked={privateNotes}
              disabled={busy}
              onChange={(e) => {
                set(undefined)
                include(e.target.checked)
              }}
            />
            {tr('包含我的私注')}
          </label>
          <label>
            <input
              type="checkbox"
              checked={archives}
              disabled={busy}
              onChange={(e) => {
                set(undefined)
                all(e.target.checked)
              }}
            />
            {tr('已归档项目')}
          </label>
        </div>
      </form>
      {error && <p role="alert">{error}</p>}
      {hits && (
        <>
          <p>
            {tr('{count} 条结果 · {pages} 页')
              .replace('{count}', String(hits.items.length))
              .replace('{pages}', String(hits.pages))}
            {hits.skipped > 0 && ' ' + tr('· {count} 个项目不完整').replace('{count}', String(hits.skipped))}
            {hits.limited && ' ' + tr('· 达到检索上限，请缩小范围')}
          </p>
          <div className="doclist">
            {hits.items.map((r, i) => (
              <button key={i} className="result" onClick={() => go(r)}>
                <small>
                  {projects.find((p) => p.id === r.workspace)?.name} · {r.kind}
                  {r.page ? ' · p.' + r.page : ''}
                  {r.version ? ' · v' + r.version : ''}
                </small>
                <span>{r.excerpt}</span>
              </button>
            ))}
          </div>
        </>
      )}
    </Dialog>
  )
}
