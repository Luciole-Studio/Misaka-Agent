import { useEffect, useMemo, useRef, useState } from 'react'
import { BookOpenText, CornerDownLeft } from 'lucide-react'
import { tr, useLocale } from './locale'
import { api, err, paths, refresh, url, type Material } from './api'

export type Note = { path: string; text: string; file: File }
const normalize = (text: string) => text.replace(/\.md$/i, '').normalize('NFC')
function indexFor(notes: Note[]) {
  const full = new Map<string, Note>(),
    names = new Map<string, Note | null>()
  for (const note of notes) {
    const key = normalize(note.path)
    full.set(key, note)
    const last = key.split('/').at(-1)!
    names.set(last, names.has(last) ? null : note)
  }
  return { full, names }
}
export function linksFrom(notes: Note[], note: Note, index = indexFor(notes)) {
  const found = new Set<Note>()
  for (const match of note.text.matchAll(
    /\[\[([^\]#|\n]+)(?:[#|][^\]\n]*)?\]\]|\[[^\]\n]+\]\(([^)\n]+\.md)(?:#[^)]*)?\)/gi,
  )) {
    let target = match[1] || match[2]
    try {
      target = decodeURIComponent(target)
    } catch {
      continue
    }
    const dir = note.path.slice(0, note.path.lastIndexOf('/') + 1)
    const parts = (dir + target).split('/')
    const clean: string[] = []
    for (const part of parts) {
      if (part === '..') clean.pop()
      else if (part !== '.') clean.push(part)
    }
    const dest =
      index.full.get(normalize(clean.join('/'))) ??
      index.full.get(normalize(target)) ??
      index.names.get(normalize(target))
    if (dest && dest !== note) found.add(dest)
  }
  return found
}
export function Vault({ w, onImport }: { w: string; onImport: (ids: string[]) => void }) {
  const [notes, set] = useState<Note[]>([]),
    [note, pick] = useState<Note>()
  const [term, type] = useState(''),
    [busy, wait] = useState(false),
    [status, say] = useState<
      { kind: 'scan'; rows: number; skipped: number } | { kind: 'note'; path: string } | { kind: 'error'; text: string } | null
    >(null)
  const input = useRef<HTMLInputElement>(null)
  useLocale()
  const query = term.trim().toLocaleLowerCase()
  const results = notes.filter(
    (n) => !query || n.path.toLocaleLowerCase().includes(query) || n.text.toLocaleLowerCase().includes(query),
  )
  const excerpt = useRef<HTMLPreElement>(null)
  useEffect(() => {
    excerpt.current?.querySelector('mark')?.scrollIntoView?.({ block: 'nearest' })
  }, [note, term])
  async function scan(files: File[]) {
    if (!files.length) return
    wait(true)
    say(null)
    pick(undefined)
    set([])
    let size = 0,
      skipped = 0
    const rows: Note[] = []
    try {
      for (const file of files) {
        const path = file.webkitRelativePath.split('/').slice(1).join('/') || file.name
        if (!path.endsWith('.md') || path.split('/').some((p) => p.startsWith('.'))) continue
        if (file.size > 2097152 || size + file.size > 33554432 || rows.length >= 1500) {
          skipped++
          continue
        }
        size += file.size
        rows.push({ path, text: await file.text(), file })
      }
      set(rows)
      say({ kind: 'scan', rows: rows.length, skipped })
    } catch (e) {
      say({ kind: 'error', text: err(e) })
    } finally {
      wait(false)
    }
  }
  async function add() {
    if (!note) return
    wait(true)
    try {
      const hash = await crypto.subtle.digest(
        'SHA-256',
        new TextEncoder().encode('vault:' + note.file.webkitRelativePath),
      )
      const key = Array.from(new Uint8Array(hash), (x) => x.toString(16).padStart(2, '0')).join('')
      const base = '/workspaces/' + url(w)
      const result = (await api.file(base + '/market/folder/' + key + '/materials', note.file)) as Material
      await refresh(paths.sources(w), base + '/market/origins', base + '/desk')
      await onImport([result.id])
      say({ kind: 'note', path: note.path })
    } catch (e) {
      say({ kind: 'error', text: err(e) })
    } finally {
      wait(false)
    }
  }
  const linked = useMemo(() => {
    const index = indexFor(notes)
    return note
      ? {
          incoming: notes.filter((n) => linksFrom(notes, n, index).has(note)),
          outgoing: [...linksFrom(notes, note, index)],
        }
      : { incoming: [], outgoing: [] }
  }, [note, notes])
  const at = note && query ? note.text.toLocaleLowerCase().indexOf(query) : -1
  const nav = (m: Note) => (
    <button className="text-btn" key={m.path} onClick={() => pick(m)}>
      <CornerDownLeft size={14} />
      {m.path}
    </button>
  )
  return (
    <section className="market-connection">
      <div className="market-heading">
        <BookOpenText />
        <h3>Obsidian · Vault</h3>
        <button className="secondary" disabled={busy} onClick={() => input.current?.click()}>
          {tr('选择笔记库')}
        </button>
      </div>
      <input
        type="file"
        multiple
        hidden
        aria-label="Obsidian Vault"
        ref={input}
        {...{ webkitdirectory: '' }}
        onChange={(e) => {
          void scan(Array.from(e.target.files || []))
          e.target.value = ''
        }}
      />
      <p className="hint">
        {tr('在本机按文件名和正文查找 Markdown，仅将选中的笔记导入项目。')}
      </p>
      {status && (
        <p role="status">
          {status.kind === 'scan'
            ? tr('已读取') +
              ' ' +
              status.rows +
              (status.skipped ? ' · ' + tr('已跳过') + ' ' + status.skipped : '')
            : status.kind === 'note'
              ? tr('已导入') + ' · ' + status.path
              : status.text}
        </p>
      )}
      {!!notes.length && (
        <>
          <div className="desk-line">
            <input
              type="search"
              aria-label="Obsidian Search"
              placeholder={tr('笔记或原句')}
              value={term}
              onChange={(e) => type(e.target.value)}
            />
            <span>{results.length}</span>
            <button
              className="text-btn"
              onClick={() => {
                set([])
                pick(undefined)
                say(null)
                type('')
              }}
            >
              {tr('断开')}
            </button>
          </div>
          <div className="market-list">
            {results.slice(0, 80).map(nav)}
            {results.length > 80 && (
              <small>{tr('仅列前 80 条，请缩小范围。')}</small>
            )}
          </div>
        </>
      )}
      {note && (
        <>
          <div className="market-heading">
            <b>{note.path}</b>
            <button className="secondary" disabled={busy} onClick={add}>
              {tr('导入本条笔记')}
            </button>
          </div>
          <pre ref={excerpt} className="vault-note">
            {at < 0 ? (
              note.text
            ) : (
              <>
                {note.text.slice(0, at)}
                <mark>{note.text.slice(at, at + query.length)}</mark>
                {note.text.slice(at + query.length)}
              </>
            )}
          </pre>
          <div className="desk-line">
            {tr('出链')}
            {linked.outgoing.map(nav)}
          </div>
          <div className="desk-line">
            {tr('反向链接')}
            {linked.incoming.map(nav)}
          </div>
        </>
      )}
    </section>
  )
}
