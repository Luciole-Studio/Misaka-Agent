import {
  createContext,
  useContext,
  useState,
  useRef,
  useEffect,
  type ReactNode,
  type SetStateAction,
} from 'react'
import { cache, api, url, useGet, err } from '../api'
import { credentialInDraft } from '../recovery'
import { tr, useLocale } from '../locale'

type Row = { revision: number; value: string; conflict?: boolean }
type Snapshot = Record<string, Row>
type Collision = { slot: string; remote: Row; reason: string; fork?: string }
export const copiesPath = (w: string) => '/workspaces/' + url(w) + '/drafts'

// A navigation can unmount the editor while a write is in flight.
const outstanding = new Map<string, Copies>()
if (typeof window !== 'undefined') {
  window.addEventListener('beforeunload', (event) => {
    if (outstanding.size) {
      event.preventDefault()
      event.returnValue = true
    }
  })
}
// Each open editor has a base revision. Switching views must not cancel its
// pending write, or permit a second editor to replace a newer working copy.
export class Copies {
  rows: Snapshot
  private busy = new Set<string>()
  private dirty = new Set<string>()
  private conflicts = new Map<string, Collision>()
  constructor(
    private path: string,
    snapshot: Snapshot,
    private report: (list: Collision[]) => void,
  ) {
    this.rows = structuredClone(snapshot)
  }
  subscribe(report: (list: Collision[]) => void) {
    this.report = report
    report([...this.conflicts.values()])
    return () => {
      this.report = () => {}
    }
  }
  get<T>(key: string, fallback: T): T {
    const raw = this.rows[key]?.value
    if (raw)
      try {
        return JSON.parse(raw) as T
      } catch {
        return fallback
      }
    return fallback
  }
  put(key: string, value: unknown) {
    if (!this.path) return
    const text = value === undefined ? '' : JSON.stringify(value)
    const row = (this.rows[key] ??= { revision: 0, value: '' })
    if (row.value === text) return
    row.value = text
    outstanding.set(this.path, this)
    const issue = this.conflicts.get(key)
    if (issue?.fork && text) this.put(issue.fork, value)
    if (issue && !issue.remote.conflict) {
      this.conflicts.delete(key)
      this.report([...this.conflicts.values()])
    }
    this.dirty.add(key)
    void this.flush(key)
  }
  retry(slot: string, accept: boolean) {
    const collision = this.conflicts.get(slot)
    if (!collision) return
    this.conflicts.delete(slot)
    if (accept) this.rows[slot].revision = collision.remote.revision
    this.report([...this.conflicts.values()])
    void this.flush(slot)
  }
  private async flush(key: string) {
    if (this.busy.has(key) || this.conflicts.has(key) || !this.dirty.has(key)) return
    const row = this.rows[key]
    const sent = row.value
    this.busy.add(key)
    this.dirty.delete(key)
    try {
      if (credentialInDraft(sent)) throw Error(tr('可能含有密钥，移除后重试。'))
      const response = await api.post<Row & { retained?: Snapshot }>(this.path, {
        slot: key,
        base: row.revision,
        value: sent,
      })
      if (response.conflict && key === 'position') {
        row.revision = response.revision
        if (!this.dirty.has(key)) row.value = response.value
      } else if (response.conflict) {
        const saved = response.retained
        const fork = saved ? 'fork:' + key + ':' + crypto.randomUUID() : undefined
        if (saved) {
          Object.assign(this.rows, saved)
          cache.setQueryData<Snapshot>([this.path], (prior) => ({ ...prior, ...saved }))
          if (fork && row.value && row.value !== sent) this.put(fork, JSON.parse(row.value))
        }
        this.conflicts.set(key, {
          slot: key,
          remote: response,
          fork,
          reason:
            saved && Object.keys(saved).length === 2
              ? tr('另一窗口已更改此项。已分别保留两份稿件，可在正文中取回冲突副本。')
              : tr('另一窗口已更改此项。你的修改保留在当前窗口。'),
        })
        this.dirty.add(key)
      } else {
        row.revision = response.revision
        cache.setQueryData<Snapshot>([this.path], (prior) => ({
          ...prior,
          [key]: { revision: response.revision, value: response.value },
        }))
      }
    } catch (e) {
      this.conflicts.set(key, { slot: key, remote: { revision: row.revision, value: '' }, reason: err(e) })
      this.dirty.add(key)
    } finally {
      this.busy.delete(key)
      if (!this.pending()) outstanding.delete(this.path)
      if (this.conflicts.size) this.report([...this.conflicts.values()])
      void this.flush(key)
    }
  }
  pending() {
    return this.dirty.size > 0 || this.busy.size > 0
  }
}

const Context = createContext(new Copies('', {}, () => {}))
export const useCopies = () => useContext(Context)

function bodyOf(value: string) {
  if (credentialInDraft(value)) return tr('可能含有密钥，已隐藏。')
  try {
    const copy = JSON.parse(value)
    if (typeof copy === 'string') return copy
    if (typeof copy?.input?.body === 'string') return copy.input.body
  } catch {}
  return value
}

export function VersionChanges({
  before,
  after,
  conflict = false,
}: {
  before: string
  after: string
  conflict?: boolean
}) {
  useLocale()
  const left = before.split('\n'),
    right = after.split('\n')
  let start = 0,
    tail = 0
  while (start < left.length && left[start] === right[start]) start++
  while (tail < Math.min(left.length, right.length) - start && left.at(-1 - tail) === right.at(-1 - tail))
    tail++
  return (
    <details>
      <summary>{conflict ? tr('只看稿件差异') : tr('与上一版对照')}</summary>
      {before === after && conflict ? (
        <p>{tr('正文相同，请对照核对意见和所选版本。')}</p>
      ) : (
        <>
          <h4>{conflict ? tr('另一份稿件') : tr('修改前')}</h4>
          <p className="desk-quote">{left.slice(start, left.length - tail).join('\n') || tr('（空）')}</p>
          <h4>{conflict ? tr('本窗口修改') : tr('修改后')}</h4>
          <p className="desk-quote">{right.slice(start, right.length - tail).join('\n') || tr('（空）')}</p>
        </>
      )}
    </details>
  )
}
export function useCopy<T>(key: string, initial: T) {
  const copies = useCopies()
  const [value, setValue] = useState<T>(() => copies.get(key, initial))
  const ref = useRef(value)
  const change = (action: SetStateAction<T>) => {
    const next = typeof action === 'function' ? (action as (current: T) => T)(ref.current) : action
    ref.current = next
    setValue(next)
    copies.put(key, next)
  }
  return [value, change] as const
}
function Store({ path, data, children }: { path: string; data: Snapshot; children: ReactNode }) {
  useLocale()
  const [problems, report] = useState<Collision[]>([])
  const [store] = useState(() => outstanding.get(path) ?? new Copies(path, data, report))
  useEffect(() => store.subscribe(report), [store])
  return (
    <Context.Provider value={store}>
      {problems.map(({ slot, reason, remote }) => (
        <div role="alert" className="desk-warning" key={slot}>
          {tr('暂存未完成 · {reason}').replace('{reason}', reason)}
          {remote.conflict && slot.startsWith('writing:') && (
            <VersionChanges before={bodyOf(remote.value)} after={bodyOf(store.rows[slot].value)} conflict />
          )}
          <details>
            <summary>{tr('查看本窗口的修改')}</summary>
            <pre style={{ whiteSpace: 'pre-wrap' }}>
              {credentialInDraft(store.rows[slot].value) ? tr('可能含有密钥，已隐藏。') : store.rows[slot].value}
            </pre>
          </details>
          {remote.value && (
            <details>
              <summary>{tr('对照其他窗口的内容')}</summary>
              <pre style={{ whiteSpace: 'pre-wrap' }}>
                {credentialInDraft(remote.value) ? tr('可能含有密钥，已隐藏。') : remote.value}
              </pre>
            </details>
          )}
          <button className="secondary" onClick={() => store.retry(slot, true)}>
            {remote.conflict ? tr('用我的修改替换暂存') : tr('重试暂存')}
          </button>
        </div>
      ))}
      {children}
    </Context.Provider>
  )
}
export function PrivateCopies({
  w,
  enabled,
  children,
}: {
  w: string
  enabled: boolean
  children: ReactNode
}) {
  useLocale()
  const path = copiesPath(w)
  const q = useGet<Snapshot>(path, enabled)
  if (!enabled) return <>{children}</>
  if (!q.data && outstanding.has(path))
    return (
      <Store key={w} path={path} data={{}}>
        {children}
      </Store>
    )
  if (!q.data)
    return q.error ? (
      <button className="secondary" onClick={() => q.refetch()}>
        {tr('暂存读取失败，重新连接')}
      </button>
    ) : (
      <p>{tr('正在恢复本机草稿…')}</p>
    )
  return (
    <Store key={w} path={path} data={q.data}>
      {children}
    </Store>
  )
}
