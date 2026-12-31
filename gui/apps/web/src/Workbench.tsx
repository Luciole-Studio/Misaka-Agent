import { tr } from './locale'
import { UsageLine } from './GenerationControls'
import type { ContextUsage } from './api'
import { useMemo, useState, type ReactNode } from 'react'
import {
  Archive,
  ArchiveRestore,
  BookOpen,
  FileText,
  MessageCircle,
  NotebookPen,
  Search,
  Workflow,
  History,
  ArrowUpRight,
} from 'lucide-react'
import {
  type Material,
  type Message,
  type Mode,
  type Row,
  type Session,
  type Setup,
  type Study,
  splitReference,
} from './api'
import { type DeskRun, statuses } from './desk/service'
import { Dialog, Alert } from './Panels'
import { credentialInDraft, getState, writeState } from './recovery'
import { err } from './api'
import { examples } from './examples'

const archiveKey = (w: string) => 'misaka:archive:' + w

// Only session IDs are kept. The transcript remains in its original workspace.
export function useArchive(workspace: string) {
  const [version, update] = useState(0)
  const ids = useMemo(() => {
    try {
      const value: unknown = JSON.parse(getState(archiveKey(workspace)) || '[]')
      if (Array.isArray(value) && value.every((id) => typeof id === 'string')) return new Set<string>(value)
    } catch {}
    return new Set<string>()
  }, [workspace, version])
  function toggle(id: string) {
    const next = new Set(ids)
    if (next.has(id)) next.delete(id)
    else next.add(id)
    const value = next.size ? JSON.stringify([...next]) : ''
    if (!workspace || value.length > 32000 || next.size > 512) return false
    writeState(archiveKey(workspace), value)
    update((v) => v + 1)
    return true
  }
  return { ids, toggle }
}

type SearchProps = {
  w: string
  headerExtra?: ReactNode
  close: () => void
  sessions: Row[]
  active?: Session
  archive: Set<string>
  changeArchive: (id: string) => void
  openSession: (id: string) => void
  openMessage: (index: number) => void
  openHome: () => void
  studies: Study[]
  deskRuns: DeskRun[]
  notes?: import('./desk/service').PrivateNote[]
  openNote?: (note: import('./desk/service').PrivateNote) => void
  docs: Material[]
  openDesk: (id: string) => void
  openStudy: (id: string) => void
  openExample: (i: number) => void
  read: (id: string, page: number) => void
}

function excerpt(text: string, query: string) {
  const from = Math.max(0, text.toLocaleLowerCase().indexOf(query) - 18)
  return (from ? '…' : '') + text.slice(from, from + 78) + (text.length > from + 78 ? '…' : '')
}
export function ProjectSearch(p: SearchProps) {
  const [search, setSearch] = useState('')
  const [scope, setScope] = useState<'project' | 'draft' | 'archived'>('project')
  const q = search.trim().toLocaleLowerCase()
  const match = (name: string) => name.toLocaleLowerCase().includes(q)
  const local = useMemo(
    () =>
      p.sessions.map((s) => ({
        ...s,
        draft: getState('draft:' + p.w + ':session:' + s.id),
        next: getState('queue:' + p.w + ':session:' + s.id),
      })),
    [p.w, p.sessions],
  )
  const homeDraft = getState('draft:' + (p.w || 'new') + ':home:')
  const project = scope === 'project'
  const items = []
  if (scope !== 'archived' && homeDraft && match(homeDraft))
    items.push(
      <button className="result" key="home" onClick={p.openHome}>
        <NotebookPen />
        <span>
          {tr('新对话草稿')}
          <small>{excerpt(homeDraft, q)}</small>
        </span>
      </button>,
    )
  for (const s of local) {
    const archived = p.archive.has(s.id)
    if (scope === 'draft' ? !(s.draft || s.next) : archived !== (scope === 'archived')) continue
    const draft = [s.draft, s.next].find((t) => !!t && match(t))
    if (!match(s.title) && !draft) continue
    items.push(
      <div className="search-item" key={'chat:' + s.id}>
        <button className="result" onClick={() => p.openSession(s.id)}>
          <MessageCircle />
          <span>
            {s.title}
            {draft && (
              <small>
                {draft === s.next ? tr('待发') : tr('草稿')} · {excerpt(draft, q)}
              </small>
            )}
          </span>
        </button>
        <button
          className="icon"
          title={archived ? tr('恢复到最近对话') : tr('在本机归档')}
          aria-label={
            archived
              ? tr('恢复对话 {title}').replace('{title}', s.title)
              : tr('归档对话 {title}').replace('{title}', s.title)
          }
          onClick={() => p.changeArchive(s.id)}
        >
          {archived ? <ArchiveRestore /> : <Archive />}
        </button>
      </div>,
    )
  }
  if (project) {
    if (q && p.active && !p.archive.has(p.active.id))
      p.active.messages.forEach((m, i) => {
        if (match(m.text))
          items.push(
            <button className="result" key={'msg:' + i} onClick={() => p.openMessage(i)}>
              <MessageCircle />
              <span>
                {excerpt(m.text, q)}
                <small>{tr('当前对话 · 第 {index} 条').replace('{index}', String(i + 1))}</small>
              </span>
            </button>,
          )
      })
    if (q && p.openNote)
      for (const note of p.notes ?? []) {
        const text = [note.question, note.text, note.quote].find((t) => !!t && match(t))
        if (text)
          items.push(
            <button className="result" key={'note:' + note.id} onClick={() => p.openNote?.(note)}>
              <NotebookPen />
              <span>
                {excerpt(text, q)}
                <small>
                  {tr('私人批注 · {name} · 第 {page} 页')
                    .replace('{name}', p.docs.find((d) => d.id === note.sourceId)?.name ?? '')
                    .replace('{page}', String(note.page))}
                </small>
              </span>
            </button>,
          )
      }
    for (const s of p.deskRuns)
      if (match(s.question) || (s.status !== 'revoked' && s.versions.some((v) => match(v.body))))
        items.push(
          <button className="result" key={'desk:' + s.id} onClick={() => p.openDesk(s.id)}>
            <NotebookPen />
            <span>
              {s.question}
              {!match(s.question) && (
                <small>{excerpt(s.versions.findLast((v) => match(v.body))?.body ?? '', q)}</small>
              )}
            </span>
            <small>{tr(statuses[s.status])}</small>
          </button>,
        )
    for (const s of p.studies)
      if (match(s.question))
        items.push(
          <button className="result" key={'study:' + s.id} onClick={() => p.openStudy(s.id)}>
            <Workflow />
            <span>{s.question}</span>
            <small>{tr('旧版研究')}</small>
          </button>,
        )
    for (const d of p.docs)
      if (match(d.name))
        items.push(
          <button className="result" key={'doc:' + d.id} onClick={() => p.read(d.id, 1)}>
            <FileText />
            <span>{d.name}</span>
            <small>
              {d.pages} {tr('页')}
            </small>
          </button>,
        )
    examples.forEach((e, i) => {
      if (match(e.title + e.tag))
        items.push(
          <button className="result" key={'ex:' + i} onClick={() => p.openExample(i)}>
            <BookOpen />
            <span>{e.title}</span>
            <small>{tr('示例')}</small>
          </button>,
        )
    })
  }
  return (
    <Dialog title={tr('搜索')} headerExtra={p.headerExtra} close={p.close} wide>
      <div className="search">
        <Search />
        <input
          type="search"
          aria-label={tr('搜索内容')}
          placeholder={tr('当前对话正文、标题、草稿、材料与研究')}
          autoFocus
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      <div className="search-controls" role="group" aria-label={tr('搜索范围')}>
        {(
          [
            ['project', tr('项目')],
            ['draft', tr('草稿')],
            ['archived', tr('已归档')],
          ] as const
        ).map(([value, label]) => (
          <button key={value} aria-pressed={scope === value} onClick={() => setScope(value)}>
            {label}
          </button>
        ))}
      </div>
      <div className="doclist search-list">
        {items.length ? (
          items
        ) : (
          <p className="hint">
            {q
              ? tr('没有匹配结果。')
              : scope === 'archived'
                ? tr('还没有归档的对话。')
                : tr('没有待处理的草稿。')}
          </p>
        )}
      </div>
      <p className="hint">{tr('归档只隐藏本机列表中的对话，仍可恢复。草稿不会发送给模型。')}</p>
    </Dialog>
  )
}

const methods = [
  {
    name: () => tr('快速了解'),
    prompt: () => tr('请用几句话概括材料回答的问题、主要结论和适用范围。标出关键页码。'),
  },
  {
    name: () => tr('梳理论证'),
    prompt: () => tr('请列出论点、证据和推理步骤，指出缺少依据的环节。'),
  },
  {
    name: () => tr('对照'),
    prompt: () => tr('请对照不同出处，分别列出相同与相异的说法、各自口径和页码。'),
  },
  {
    name: () => tr('重读'),
    prompt: () => tr('请回到相关原文，核对上下文、附注和可能改变结论的反例。'),
  },
  {
    name: () => tr('追问前提'),
    prompt: () => tr('这项判断依赖哪些前提？请区分原文明确说明和需要另行证明的部分。'),
  },
  {
    name: () => tr('换角度'),
    prompt: () => tr('请从材料未充分记录的群体出发，提出另一种可检验的解释。'),
  },
  {
    name: () => tr('换理论'),
    prompt: () => tr('请换一种理论解释同一现象，说明哪条新证据能区分两种解释。'),
  },
  {
    name: () => tr('继续提问'),
    prompt: () => tr('根据尚未核实的部分，提出一个最值得追查的问题，说明从哪一页开始。'),
  },
]
export function Methods({
  close,
  append,
  recent,
  mode,
  canPlan,
  inline = false,
}: {
  close: () => void
  append: (value: string) => void
  recent: Message[]
  mode: Mode
  canPlan: boolean
  inline?: boolean
}) {
  const previous = recent
    .filter((m) => m.role === 'user')
    .reverse()
    .slice(0, 5)
  const content = (
    <>
      <p className="explain">
        {tr('选择一种读法，把提问追加到草稿。你可以继续修改，确认后再发送。')}
        {mode === 'extract' &&
          (canPlan
            ? tr('将切换到新建研究，先核对材料和计划。')
            : tr('当前为本地检索，分析原文请切换到对话。'))}
      </p>
      <div className="doclist method-list">
        {methods.map(({ name, prompt }) => (
          <button key={name()} className="result" aria-label={name()} onClick={() => append(prompt())}>
            <span>
              {name()}
              <small>{prompt()}</small>
            </span>
            <ArrowUpRight />
          </button>
        ))}
      </div>
      {!!previous.length && (
        <details className="recent-prompts">
          <summary>
            <History size={15} />
            {tr('用过的问题 · 当前对话')}
          </summary>
          {previous.map((m, i) => (
            <button className="result" key={i} onClick={() => append(m.text)}>
              {excerpt(m.text, '')}
            </button>
          ))}
        </details>
      )}
    </>
  )
  return inline ? (
    <div className="drawer-stack">{content}</div>
  ) : (
    <Dialog title={tr('方法与工具')} close={close} wide>
      {content}
    </Dialog>
  )
}

export function BranchDialog({
  message,
  docs,
  close,
  create,
  busy,
}: {
  message: Message
  docs: Material[]
  close: () => void
  create: (text: string, ids: string[]) => Promise<void>
  busy: boolean
}) {
  const [draft, setDraft] = useState(message.text)
  const [include, setInclude] = useState(false)
  const [error, setError] = useState('')
  const sources = docs.filter((d) => message.sourceIds?.includes(d.id))
  const canInclude = !!sources.length && sources.length === message.sourceIds?.length
  return (
    <Dialog
      title={tr('从消息另开对话')}
      close={() => {
        if (!busy) close()
      }}
      wide
    >
      <p className="explain">
        {tr('只把下方文字带到新对话。原对话、研究任务和预算保持不变。创建后仍需手动发送。')}
      </p>
      <label className="branch-text">
        {tr('分支草稿')}
        <textarea
          rows={6}
          readOnly={busy}
          value={draft}
          maxLength={32000}
          onChange={(e) => setDraft(e.target.value)}
        />
      </label>
      {draft.length > 32000 && <Alert text={tr('请先把草稿缩短到 32000 字符以内。')} />}
      {credentialInDraft(draft) && <Alert text={tr('草稿里可能有密钥。请移除后再继续。')} />}
      {error && <Alert text={tr('{error} 请先检查最近对话，以免重复创建。').replace('{error}', error)} />}
      {canInclude && (
        <label className="branch-sources">
          <input type="checkbox" checked={include} onChange={(e) => setInclude(e.target.checked)} />
          {tr('同时选中本条材料 · {materials}').replace('{materials}', sources.map((s) => s.name).join('、'))}
        </label>
      )}
      <div className="foot">
        <button className="secondary" disabled={busy} onClick={close}>
          {tr('取消')}
        </button>
        <button
          className="primary"
          disabled={busy || !draft.trim() || draft.length > 32000 || credentialInDraft(draft)}
          onClick={() => {
            setError('')
            void create(draft, include && canInclude ? message.sourceIds! : []).catch((e) => setError(err(e)))
          }}
        >
          {tr('创建分支')}
        </button>
      </div>
    </Dialog>
  )
}

export function ConversationInfo({
  setup,
  session,
  selection,
  project,
  mode,
  onLcm,
  close,
  inline = false,
}: {
  setup: Setup
  session: Session
  selection: Material[]
  project: string
  mode: Mode
  onLcm?: () => void
  close: () => void
  inline?: boolean
}) {
  const replies = session.messages.filter((m) => m.role === 'assistant')
  const receipts = replies.flatMap((m) => (m as { contextUsage?: ContextUsage[] }).contextUsage ?? [])
  const local = replies.filter((m) => m.mode === 'extract').length
  const citations = new Set<string>()
  for (const m of replies)
    for (const ref of splitReference(m.text, m.sourceIds ?? [])) {
      if (typeof ref !== 'string') citations.add(ref.source + ':' + ref.page)
    }
  const provider = setup.providers.find((p) => p.id === setup.provider)
  const content = (
    <>
      <dl className="conversation-info">
        <dt>{tr('当前项目')}</dt>
        <dd>{project}</dd>
        <dt>{tr('默认模型')}</dt>
        <dd>
          {setup.configured ? setup.provider + '/' + setup.model : tr('未配置')}
          {setup.configured && provider?.baseUrl && <small>{provider.baseUrl}</small>}
        </dd>
        <dt>{tr('可见消息')}</dt>
        <dd>
          {tr('{messages} 条 · 本地检索 {local} 次')
            .replace('{messages}', String(session.messages.length))
            .replace('{local}', String(local))}
        </dd>
        <dt>{tr('回答中的引文')}</dt>
        <dd>{tr('涉及 {count} 页').replace('{count}', String(citations.size))}</dd>
        <dt>{tr('输入框已选')}</dt>
        <dd>{selection.length ? selection.map((s) => s.name).join('、') : tr('未选材料')}</dd>
        <dt>{tr('当前状态')}</dt>
        <dd>
          {session.stopping
            ? tr('正在停止')
            : {
                idle: () => tr('空闲'),
                working: () => tr('正在回答'),
                paused: () => tr('暂停中'),
                error: () => tr('需要核对'),
              }[session.state]()}
        </dd>
      </dl>
      {receipts.length > 0 && (
        <section className="conversation-receipts">
          <h3>{tr('请求与上下文 · {count} 条').replace('{count}', String(receipts.length))}</h3>
          {receipts.map((value, i) => (
            <UsageLine key={i} value={value} />
          ))}
        </section>
      )}
      {onLcm && (
        <div className="prefs-actions">
          <button className="secondary" onClick={onLcm}>
            {tr('查看完整 LCM 用量与 trace')}
          </button>
        </div>
      )}
      <p className="explain">
        {tr('上方消息和引用只统计可见记录。每次发出的内容以请求记录为准，估算量与服务商实报分开显示。')}
      </p>
      <p className="hint">
        {mode === 'extract' && tr('本地检索不调用模型。') + ' '}
        {tr('未取得可靠计价时费用未知。正式研究的调用次数和上限可在对应研究中查看。')}
      </p>
    </>
  )
  return inline ? (
    <div className="drawer-stack">{content}</div>
  ) : (
    <Dialog title={tr('上下文与费用')} close={close}>
      {content}
    </Dialog>
  )
}
