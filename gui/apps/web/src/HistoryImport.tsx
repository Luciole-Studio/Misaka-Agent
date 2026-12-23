import { tr, useLocale } from './locale'
import { useRef, useState } from 'react'
import { api, err, url } from './api'
import { credentialInDraft } from './recovery'

type Line = { role: 'user' | 'assistant' | 'report'; text: string }
type HistorySource = { name: string; kind: 'research' | 'session'; title: string; messages: Line[] }
type Saved = HistorySource & { id: string }
type Preview = { record: HistorySource; row: Saved }
type List = { items: (Omit<Saved, 'messages'> & { count: number })[]; more: boolean }
const roleLabel = (role: Line['role']) =>
  role === 'user' ? tr('我') : role === 'assistant' ? tr('助手') : tr('研究报告')
const visible = (value: unknown): value is Record<string, unknown> =>
  !!value &&
  typeof value === 'object' &&
  !('hidden' in value && value.hidden) &&
  !('private' in value && value.private) &&
  !('display' in value && value.display === false)
function safe(value: unknown) {
  return typeof value === 'string' && !credentialInDraft(value) ? value.trim() : ''
}
function branch(rows: unknown[]) {
  const entries = rows.filter(visible)
  const ids = new Map(entries.filter((row) => typeof row.id === 'string').map((row) => [row.id, row]))
  const leaf = entries.at(-1)
  if (!leaf || !('parentId' in leaf)) return entries
  const path = []
  let current: Record<string, unknown> | undefined = leaf
  while (current) {
    if (path.length >= ids.size) throw Error(tr('会话分支记录有误。'))
    path.push(current)
    const parent = current.parentId
    current = ids.get(parent)
    if (parent != null && !current) throw Error(tr('会话分支不完整。'))
  }
  return path.reverse()
}

// Project selected files locally. No original path, hidden blocks or tool output crosses the API.
export function projectHistory(name: string, raw: string): HistorySource {
  let title = name,
    kind: HistorySource['kind'] = 'session'
  const messages: Line[] = []
  if (/\.md$/i.test(name)) {
    const body = safe(raw)
    if (!body || /<\/?(?:think|thinking|tool_call)\b/i.test(raw))
      throw Error(tr('报告含私有标记或疑似密钥。'))
    kind = 'research'
    title = safe(raw.match(/^#\s+(.+)/m)?.[1]) || name
    messages.push({ role: 'report', text: body })
  } else {
    const lines = /\.jsonl$/i.test(name)
    const json: unknown = lines
      ? raw
          .split(/\r?\n/)
          .filter((s) => s.trim())
          .map((s) => JSON.parse(s))
      : JSON.parse(raw)
    if (Array.isArray(json) && visible(json[0]) && json[0].type === 'session') {
      let original: string | undefined
      for (const entry of branch(json.slice(1))) {
        if (entry.type === 'session_info') title = safe(entry.name) || title
        if (entry.type === 'custom' && entry.customType === 'desktop.question' && visible(entry.data))
          original = safe(entry.data.text)
        if (entry.type !== 'message' || !visible(entry.message)) continue
        const m = entry.message
        if ((m.role !== 'user' && m.role !== 'assistant') || m.stopReason === 'error') continue
        const content = Array.isArray(m.content)
          ? m.content
              .filter(visible)
              .filter((b) => b.type === 'text')
              .map((b) => safe(b.text))
              .join('\n')
          : safe(m.content)
        const text = m.role === 'user' ? (original ?? content) : content
        if (m.role === 'user') original = undefined
        if (text && !/<\/?(?:think|thinking|tool_call)\b/i.test(text)) messages.push({ role: m.role, text })
      }
    } else if (
      visible(json) &&
      json.status !== 'revoked' &&
      typeof json.question === 'string' &&
      Array.isArray(json.versions)
    ) {
      const versions = json.versions.filter(visible)
      const version = versions.find((v) => v.number && v.number === json.adopted) ?? versions.at(-1)
      const body = safe(version?.body)
      if (body && !/<\/?(?:think|thinking|tool_call)\b/i.test(body)) {
        title = safe(json.question) || title
        kind = 'research'
        messages.push({ role: 'report', text: body })
      }
    }
  }
  if (!messages.length || credentialInDraft(name)) throw Error(tr('没有可导入的公开正文。'))
  const record = { name, kind, title: title.slice(0, 240), messages }
  if (new TextEncoder().encode(JSON.stringify(record)).length > 950000)
    throw Error(tr('可见记录太大，请按会话分开导入。'))
  return record
}

function Detail({ row }: { row: Saved }) {
  return (
    <div className="prefs-info">
      <strong>{row.title}</strong>
      <p>
        {row.kind === 'research' ? tr('研究报告') : tr('会话')} · {row.name} ·{' '}
        {tr('副本 {id}').replace('{id}', row.id.slice(0, 10))}
      </p>
      <div style={{ maxHeight: 300, overflowY: 'auto', whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
        {row.messages.map((m, i) => (
          <p key={i}>
            <b>{roleLabel(m.role)}</b>　{m.text}
          </p>
        ))}
      </div>
    </div>
  )
}

export function HistoryImport({ workspace }: { workspace: string }) {
  useLocale()
  const base = '/workspaces/' + url(workspace) + '/migration'
  const file = useRef<HTMLInputElement>(null),
    folder = useRef<HTMLInputElement>(null)
  const [previews, set] = useState<Preview[]>([])
  const [busy, wait] = useState(false)
  const [message, note] = useState('')
  const [saved, open] = useState<Saved>()
  const [list, show] = useState<List>()
  const [query, type] = useState('')
  const [offset, move] = useState(0)
  function act<T>(action: string, data: Record<string, unknown> = {}) {
    return api.post<T>(base, { action, ...data })
  }
  async function run(job: () => Promise<void>) {
    if (busy) return
    wait(true)
    note('')
    try {
      await job()
    } catch (e) {
      note(err(e))
    } finally {
      wait(false)
    }
  }
  async function preview(files: File[], directory: boolean) {
    set([])
    open(undefined)
    const rows: Preview[] = []
    const candidates = files.filter(
      (f) =>
        /\.jsonl?$|\.md$/i.test(f.name) &&
        (!directory ||
          /\.jsonl$|(?:^|[-_])(?:final|report|partial)(?:-\d+)?\.md$|^(?:run|research)\.json$/i.test(f.name)),
    )
    let missed = 0
    if (candidates.length > 100 || candidates.reduce((n, f) => n + f.size, 0) > 64 * 1024 * 1024)
      throw Error(tr('一次最多选择 100 个候选文件，共 64 MiB。请缩小选择范围。'))
    for (const source of candidates) {
      let record: HistorySource
      try {
        if (source.size > 16 * 1024 * 1024) throw Error(tr('单个文件不能超过 16 MiB。'))
        record = projectHistory(source.name, await source.text())
      } catch (e) {
        if (!directory && candidates.length === 1)
          throw Error(e instanceof SyntaxError ? tr('文件格式错误，请检查记录是否完整。') : err(e))
        missed++
        continue
      }
      rows.push({ record, row: await act<Saved>('preview', { record }) })
    }
    set(rows)
    note(
      tr('可预览 {count} 份，跳过 {skipped} 份不支持、含敏感标记或过大的文件。请逐份确认。')
        .replace('{count}', String(rows.length))
        .replace('{skipped}', String(files.length - candidates.length + missed)),
    )
  }
  async function search(start = 0, term = query) {
    show(await act<List>('search', { query: term, offset: start }))
    move(start)
  }
  if (!workspace) return <p>{tr('导入旧会话和报告前，请先打开一个项目。')}</p>
  return (
    <details className="model-limits">
      <summary>{tr('导入与查找历史会话、研究报告')}</summary>
      <p className="hint">
        {tr(
          '选择 Misaka 会话 JSONL、研究记录 JSON 或交付稿 Markdown。目录只识别会话及常见报告文件名。仅保留可见文字，导入后是本项目的只读副本。不会恢复执行权、发送材料或继续计费。请在确认前核对敏感内容。',
        )}
      </p>
      <fieldset disabled={busy}>
        <input
          hidden
          ref={file}
          type="file"
          multiple
          accept=".jsonl,.json,.md"
          aria-label={tr('选择旧记录文件')}
          onChange={(e) => {
            const files = Array.from(e.currentTarget.files || [])
            e.currentTarget.value = ''
            void run(() => preview(files, false))
          }}
        />
        <input
          hidden
          ref={folder}
          type="file"
          multiple
          aria-label={tr('选择历史目录')}
          onChange={(e) => {
            const files = Array.from(e.currentTarget.files || [])
            e.currentTarget.value = ''
            void run(() => preview(files, true))
          }}
        />
        <div className="prefs-actions">
          <button type="button" className="secondary" onClick={() => file.current?.click()}>
            {tr('选择历史文件')}
          </button>
          <button
            type="button"
            className="secondary"
            onClick={() => {
              if (folder.current) {
                folder.current.webkitdirectory = true
                folder.current.click()
              }
            }}
          >
            {tr('选择记录目录')}
          </button>
        </div>
        {previews.map(({ record, row }, i) => (
          <details key={row.id + ':' + i}>
            <summary>
              {tr('预览 · {title} · {count} 条')
                .replace('{title}', row.title)
                .replace('{count}', String(row.messages.length))}
            </summary>
            <Detail row={row} />
            <button
              type="button"
              className="primary"
              onClick={() =>
                void run(async () => {
                  const result = await act<{ added: boolean }>('import', { record, digest: row.id })
                  set(previews.filter((p) => p.row.id !== row.id))
                  note(result.added ? tr('已导入本机只读副本。') : tr('已存在同一副本。'))
                  type('')
                  await search(0, '')
                })
              }
            >
              {tr('确认导入此副本')}
            </button>
          </details>
        ))}
        {previews.length > 0 && (
          <button
            type="button"
            className="text-btn"
            onClick={() => {
              set([])
              note(tr('已关闭预览。'))
            }}
          >
            {tr('关闭预览')}
          </button>
        )}
        <label>
          {tr('搜索历史副本')}
          <input
            type="search"
            value={query}
            maxLength={160}
            onChange={(e) => {
              type(e.target.value)
              show(undefined)
            }}
          />
        </label>
        <button
          type="button"
          className="secondary"
          onClick={() =>
            void run(async () => {
              open(undefined)
              await search()
            })
          }
        >
          {tr('查找已导入记录')}
        </button>
        {list?.items.length === 0 && <p>{tr('没有匹配的副本。')}</p>}
        {list?.items.map((item) => (
          <p key={item.id}>
            <button
              type="button"
              className="text-btn"
              onClick={() => void run(async () => open(await act<Saved>('open', { digest: item.id })))}
            >
              {tr('{title} · {name} · {count} 条')
                .replace('{title}', item.title)
                .replace('{name}', item.name)
                .replace('{count}', String(item.count))}
            </button>
          </p>
        ))}
        {list && offset > 0 && (
          <button type="button" className="text-btn" onClick={() => void run(() => search(offset - 30))}>
            {tr('上一页')}
          </button>
        )}
        {list?.more && (
          <button type="button" className="text-btn" onClick={() => void run(() => search(offset + 30))}>
            {tr('下一页')}
          </button>
        )}
        {saved && <Detail row={saved} />}
      </fieldset>
      <p role="status">{busy ? tr('正在核对历史记录…') : message}</p>
    </details>
  )
}
