import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Network, BookOpen } from 'lucide-react'
import { api, cache, err, id, url, useGet, type Material } from '../api'
import { tr, useLocale } from '../locale'
import {
  maxReadingSelectionChars,
  maxReadingSelections,
  pageList,
  readingParagraphs,
  type Grant,
  type ReadingSelection,
} from './service'
import { acceptable, size } from './Materials'
import { useCopy } from './Copies'
import './native-reading.css'

const methods = {
  overview: '快速了解',
  reconstruct: '梳理论证',
  presuppose: '追问前提',
  transform: '换角度',
  compare: '对照',
  translate: '理论转译',
  reread: '重读',
  generate: '继续提问',
} as const
type Method = keyof typeof methods
type Point = {
  id: string
  parents: string[]
  lens?: string
  question: string
  summary: string
  questions: string[]
  concepts: { term: string; note: string }[]
  sections: {
    action: Method
    mode: string
    model: string
    at: string
    text: string
    pending: number
    quotes: { material: number; page: number; quote: string }[]
  }[]
}
type Graph = {
  id: string
  revision: number
  question: string
  current: string
  nodes: Point[]
  busy: boolean
  used: number
  limit: number
  materials: Grant[]
  blocked: boolean
  operations: {
    method: Method
    requestId: string
    status: string
    model: string
    at: string
    detail?: string
    receipts: { status: string; tokens?: number; node: string }[]
  }[]
}
type Preview = {
  model: string
  approval: string
  prior: string[]
  calls: number
  config: { endpoint: string; contextWindow: number; reasoning: string }
}
export type ReadingHandoff = {
  readingId: string
  revision: number
  materials: Grant[]
  selections: ReadingSelection[]
}
export type ReadingOptions = {
  action?: string
  question?: string
  sourceIds?: string[]
  model: string
  limit?: number
  readingId?: string
  nodeId?: string
  focus?: string
  lenses?: string[]
  using?: string[]
  supportsReadingSelections?: boolean
  plan: (q: string, materials: Grant[], handoff?: ReadingHandoff) => void
}
type Props = {
  w: string
  doc: Material
  documents: Material[]
  page: number
  blocked: string[]
  read: (sid: string, n: number) => void
  options: ReadingOptions
}
const readingStatus: Record<string, string> = {
  running: '研读中',
  completed: '完成',
  interrupted: '已中断',
  partial: '部分完成',
  stopped: '已停止',
  unknown: '用量未知',
  confirmed: '已回执',
  unsent: '未发出',
  incomplete: '回复不完整',
  reserved: '已预留',
}
function useWords() {
  const lang = useLocale()
  return {
    status: (s: string) => (readingStatus[s] ? tr(readingStatus[s]) : s),
    date: (iso: string) => new Date(iso).toLocaleString(lang, { dateStyle: 'short', timeStyle: 'short' }),
    label: (m: Method) => tr(methods[m] ?? m),
  }
}
function methodKeys() {
  return Object.keys(methods) as Method[]
}

function MapView({
  graph,
  current,
  choose,
}: {
  graph: Graph
  current: Point
  choose: (node: string) => void
}) {
  const { label, status, date } = useWords()
  const [map, show] = useState(true)
  const columns: number[] = []
  const cells = new Map<string, { col: number; row: number }>()
  for (const node of graph.nodes) {
    const col = node.parents.reduce((n, id) => Math.max(n, (cells.get(id)?.col ?? 0) + 1), 0)
    const row = columns[col] || 0
    columns[col] = row + 1
    cells.set(node.id, { col, row })
  }
  return (
    <>
      <div className="desk-line">
        <button className="text-btn" aria-pressed={map} onClick={() => show(true)}>
          {tr('阅读图')}
        </button>
        <button className="text-btn" aria-pressed={!map} onClick={() => show(false)}>
          {tr('历史')}
        </button>
      </div>
      <div className="reading-map">
        {map ? (
          <div
            style={{
              position: 'relative',
              width: columns.length * 152 - 20,
              height: Math.max(...columns) * 70,
            }}
          >
            <svg width="100%" height="100%" aria-hidden="true">
              {graph.nodes.map((node) =>
                node.parents.map((parent) => {
                  const a = cells.get(parent)!,
                    b = cells.get(node.id)!
                  return (
                    <line
                      key={parent + '-' + node.id}
                      x1={a.col * 152 + 128}
                      x2={b.col * 152 + 2}
                      y1={a.row * 70 + 34}
                      y2={b.row * 70 + 34}
                      stroke="currentColor"
                      strokeWidth={1.5}
                    />
                  )
                }),
              )}
            </svg>
            {graph.nodes.map((node) => {
              const { col, row } = cells.get(node.id)!
              return (
                <button
                  type="button"
                  key={node.id}
                  className="reading-node"
                  style={{ left: col * 152 + 2, top: row * 70 + 5 }}
                  aria-pressed={current === node}
                  onClick={() => choose(node.id)}
                >
                  <b>
                    {node.id}　
                    {node.lens || (node.sections.length ? label(node.sections.at(-1)!.action) : tr('起点'))}
                  </b>
                  <span>{node.summary || node.question}</span>
                </button>
              )
            })}
          </div>
        ) : (
          graph.operations.map((op) => (
            <article key={op.requestId}>
              <small>
                {date(op.at)} · {label(op.method)} · {op.model}
              </small>
              {op.receipts.map((r) => (
                <button
                  key={r.node}
                  disabled={!cells.has(r.node)}
                  className="text-btn"
                  onClick={() => choose(r.node)}
                >
                  {r.node} · {status(r.status)} · {r.tokens ?? '?'} tokens
                </button>
              ))}
            </article>
          ))
        )}
      </div>
    </>
  )
}

export function NativeReading(props: Props) {
  const { w, doc, options } = props
  useLocale()
  const [expanded, toggle] = useState(!!options.action)
  const path = '/workspaces/' + url(w) + '/reading-graph'
  const list = path + '?sourceId=' + url(doc.id)
  const choices = useGet<{ readings: { id: string; question: string; revision: number }[] }>(list, expanded)
  const [rid, select] = useState(options.readingId ?? '')
  const item = path + '?readingId=' + url(rid)
  const [waiting, wait] = useState(false)
  const [error, fail] = useState('')
  const result = useQuery<Graph>({
    queryKey: [item],
    queryFn: ({ signal }) => api.get<Graph>(item, signal),
    enabled: !!rid && expanded,
    refetchInterval: (q) => (q.state.data?.busy ? 900 : false),
  })
  async function submit(command: object) {
    if (waiting) return
    wait(true)
    fail('')
    try {
      const graph = await api.post<Graph>(path, command)
      const key = path + '?readingId=' + url(graph.id)
      await cache.cancelQueries({ queryKey: [key] })
      cache.setQueryData([key], graph)
      select(graph.id)
      void choices.refetch()
    } catch (e) {
      fail(err(e))
      if (rid) void result.refetch()
    } finally {
      wait(false)
    }
  }
  return (
    <details className="native-reading" open={expanded} onToggle={(e) => toggle(e.currentTarget.open)}>
      <summary>
        <Network size={15} /> {tr('领读与分支')}
      </summary>
      {expanded && (
        <>
          <div className="desk-line">
            <select
              disabled={waiting}
              aria-label={tr('领读记录')}
              value={rid}
              onChange={(e) => {
                select(e.target.value)
                fail('')
              }}
            >
              <option value="">{tr('新建领读')}</option>
              {choices.data?.readings.map((g) => (
                <option value={g.id} key={g.id}>
                  {g.question.slice(0, 70)} · {g.id.slice(0, 6)}
                </option>
              ))}
            </select>
            {rid && (
              <button className="text-btn" onClick={() => void result.refetch()}>
                {tr('刷新')}
              </button>
            )}
          </div>
          {error && <p role="alert">{error}</p>}
          {choices.error && <p role="alert">{err(choices.error)}</p>}
          {!rid ? (
            <NewGraph {...props} waiting={waiting} submit={submit} />
          ) : result.error ? (
            <p role="alert">{err(result.error)}</p>
          ) : (
            result.data && (
              <Study key={rid} {...props} path={path} graph={result.data} waiting={waiting} submit={submit} />
            )
          )}
        </>
      )}
    </details>
  )
}
type Submit = { waiting: boolean; submit: (cmd: object) => Promise<void> }

function NewGraph({ doc, documents, options, blocked, page, waiting, submit }: Props & Submit) {
  useLocale()
  const [draft, edit] = useCopy('reading:' + doc.id, '')
  const [seed, seeded] = useState(options.question)
  const [limit, cap] = useState(options.limit ?? 12)
  const [other, pick] = useState(() => (options.sourceIds ?? []).filter((s) => s !== doc.id))
  const [spans, set] = useState<Record<string, string>>({})
  const [request] = useState(id)
  const question = seed ?? draft
  const materials = [doc.id, ...other].map((sourceId) => ({
    sourceId,
    ranges: (spans[sourceId] ?? String(sourceId === doc.id ? page : 1)).split(/[,，、]/).map((s) => {
      const m = /^\s*(\d+)(?:\s*[-–至]\s*(\d+))?\s*$/.exec(s)
      return { first: Number(m?.[1]), last: Number(m?.[2] || m?.[1]) }
    }),
  }))
  const valid =
    materials.every(
      (g) =>
        !blocked.includes(g.sourceId) &&
        acceptable(
          g,
          documents.find((d) => d.id === g.sourceId),
        ),
    ) && materials.reduce((n, g) => n + size(g.ranges), 0) <= 500
  return (
    <fieldset disabled={waiting}>
      <label className="desk-field">
        {tr('领读问题')}
        <textarea
          maxLength={4000}
          rows={2}
          value={question}
          onChange={(e) => {
            seeded(undefined)
            edit(e.target.value)
          }}
        />
      </label>
      {materials.map((m, i) => (
        <div className="desk-line" key={m.sourceId}>
          <label className="reading-scope">
            {i + 1} · {documents.find((d) => d.id === m.sourceId)?.name ?? '?'}
            <input
              aria-label={tr('领读文件页') + ' ' + (i + 1)}
              value={spans[m.sourceId] ?? String(i === 0 ? page : 1)}
              onChange={(e) => set({ ...spans, [m.sourceId]: e.target.value })}
            />
          </label>
          {i > 0 && (
            <button className="text-btn" onClick={() => pick(other.filter((o) => o !== m.sourceId))}>
              {tr('移除')}
            </button>
          )}
        </div>
      ))}
      <div className="desk-line">
        <select
          value=""
          disabled={materials.length >= 12}
          aria-label={tr('添加领读材料')}
          onChange={(e) => pick([...other, e.target.value])}
        >
          <option value="">{tr('＋ 加入对照材料')}</option>
          {documents
            .filter((d) => d.id !== doc.id && !other.includes(d.id))
            .map((d) => (
              <option key={d.id} value={d.id} disabled={blocked.includes(d.id)}>
                {d.name} · {d.id.slice(0, 6)}
              </option>
            ))}
        </select>
        <label className="reading-scope">
          {tr('调用上限')}
          <input
            type="number"
            min={1}
            max={5000}
            value={limit || ''}
            onChange={(e) => cap(+e.target.value)}
          />
        </label>
      </div>
      <p className="desk-caption">{tr('文件页可填 2-4,7。仅建立本机阅读图，逐次批准后才发送。')}</p>
      {!valid && <p role="alert">{tr('请核对材料权限、页码顺序和 500 页合计上限。')}</p>}
      <button
        className="secondary"
        disabled={!question.trim() || !valid || !Number.isInteger(limit) || limit < 1 || limit > 5000}
        onClick={() => void submit({ action: 'open', requestId: request, question, materials, limit })}
      >
        {tr('建立领读')}
      </button>
    </fieldset>
  )
}

function Study({
  options,
  blocked,
  read,
  graph,
  submit,
  waiting,
  path,
}: Props & Submit & { graph: Graph; path: string }) {
  const { label, status, date } = useWords()
  const [selected, pick] = useState(options.nodeId ?? '')
  const [method, change] = useState<Method>(
    options.action && Object.hasOwn(methods, options.action) ? (options.action as Method) : 'overview',
  )
  const [using, link] = useState<string[]>(options.using ?? [])
  const [question, edit] = useCopy(
    'reading-next:' + graph.id,
    options.readingId ? (options.question ?? '') : '',
  )
  const [fork, split] = useState(!!options.lenses?.length)
  const [lenses, reframe] = useState((options.lenses ?? []).join('\n'))
  const [focus, setFocus] = useState(options.focus ?? '')
  const [error, fail] = useState('')
  const [preparing, prepare] = useState(false)
  const [approval, confirm] = useState<{ preview: Preview; key: string; requestId: string }>()
  const [picked, setPicked] = useState<{ key: string; selection: ReadingSelection }[]>([])
  const activePicked = options.supportsReadingSelections
    ? picked.filter(
        (item) => item.selection.readingId === graph.id && item.selection.revision === graph.revision,
      )
    : []
  function toggleParagraph(nodeId: string, sectionIndex: number, paragraphIndex: number, value: string) {
    if (!options.supportsReadingSelections) return
    const itemKey = `${graph.id}:${graph.revision}:${nodeId}:${sectionIndex}:${paragraphIndex}`
    setPicked((old) => {
      const scoped = old.filter(
        (item) => item.selection.readingId === graph.id && item.selection.revision === graph.revision,
      )
      if (scoped.some((item) => item.key === itemKey)) {
        return scoped.filter((item) => item.key !== itemKey)
      }
      if (!value.trim() || value.length > maxReadingSelectionChars || scoped.length >= maxReadingSelections) {
        return scoped
      }
      return [
        ...scoped,
        {
          key: itemKey,
          selection: {
            readingId: graph.id,
            revision: graph.revision,
            nodeId,
            sectionIndex,
            value,
          },
        },
      ]
    })
  }
  const point = graph.nodes.find((n) => n.id === (selected || graph.current)) ?? graph.nodes[0]
  const requestedNode = selected || graph.current
  const missingNode = !!requestedNode && !graph.nodes.some((node) => node.id === requestedNode)
  const paired = method === 'reread' || method === 'compare'
  const others = graph.nodes.filter((n) => n !== point && n.sections.length)
  const unknownUsing = using.some((id) => id === point.id || !graph.nodes.some((node) => node.id === id))
  const views = lenses
    .split(/\r?\n/)
    .map((x) => x.trim())
    .filter(Boolean)
  const calls = fork ? views.length : 1
  const invalid =
    missingNode ||
    unknownUsing ||
    (fork && paired) ||
    (method === 'reread'
      ? !using.length || !point.sections.length
      : method === 'compare'
        ? using.length > 0
          ? !point.sections.length
          : graph.materials.length < 2
        : fork && (!calls || calls > 4 || new Set(views).size !== calls))
  const locked = graph.blocked || graph.materials.some((m) => blocked.includes(m.sourceId)) || !options.model
  const op = {
    readingId: graph.id,
    model: options.model,
    revision: graph.revision,
    operation: {
      method,
      nodeId: point.id,
      using: paired ? using : [],
      lenses: fork ? views : [],
      question: question.trim(),
      ...(focus.trim() ? { focus: focus.trim() } : {}),
    },
  }
  const key = JSON.stringify(op)
  const preview = key === approval?.key ? approval.preview : undefined
  const latest = graph.operations[0]
  function choose(node: string) {
    pick(node)
    link([])
    confirm(undefined)
  }
  async function previewStep() {
    prepare(true)
    fail('')
    try {
      const requestId = id()
      const preview = await api.post<Preview>(path, { ...op, action: 'preview', requestId })
      confirm({ key, preview, requestId })
    } catch (e) {
      fail(err(e))
    } finally {
      prepare(false)
    }
  }
  return (
    <>
      <strong>{graph.question}</strong>
      <p className="desk-caption">
        {tr('领读')} {graph.id} · {tr('当前节点')} {point.id} · {tr('版本')} {graph.revision}
      </p>
      <p className="desk-caption">
        {tr('已用')} {graph.used} / {graph.limit} ·{' '}
        {graph.materials.map((g, i) => i + 1 + ' ' + g.name + ' · ' + pageList(g.ranges)).join(' / ')}
      </p>
      <MapView graph={graph} current={point} choose={choose} />
      {point.parents.length > 0 && (
        <div className="desk-line">
          {tr('来源')}{' '}
          {point.parents.map((p) => (
            <button key={p} className="text-btn" onClick={() => choose(p)}>
              {p}
            </button>
          ))}
        </div>
      )}
      {point.sections.map((s, i) => {
        const paragraphs = options.supportsReadingSelections ? readingParagraphs(s.text) : []
        return (
          <details key={point.id + i} open={i === point.sections.length - 1}>
            <summary>
              {label(s.action)} · {s.model.split('/').at(-1)} · {date(s.at)}
            </summary>
            {options.supportsReadingSelections && paragraphs.length > 0 ? (
              <div className="reading-paragraphs">
                {paragraphs.map((p, pi) => {
                  const itemKey = `${graph.id}:${graph.revision}:${point.id}:${i}:${pi}`
                  const checked = activePicked.some((item) => item.key === itemKey)
                  const tooLong = p.length > maxReadingSelectionChars
                  const atLimit = !checked && activePicked.length >= maxReadingSelections
                  return (
                    <label key={itemKey} className="reading-choice">
                      <input
                        type="checkbox"
                        aria-label={tr('带入研究段落 · 节点 {node} · 第 {section} 节 · 第 {paragraph} 段')
                          .replace('{node}', point.id)
                          .replace('{section}', String(i + 1))
                          .replace('{paragraph}', String(pi + 1))}
                        checked={checked}
                        disabled={tooLong || atLimit || locked || graph.busy}
                        onChange={() => toggleParagraph(point.id, i, pi, p)}
                      />
                      <span className="reading-body">{p}</span>
                      {tooLong && (
                        <small className="desk-caution">{tr('超过 4000 字，不能单独带入。')}</small>
                      )}
                    </label>
                  )
                })}
              </div>
            ) : (
              <p className="reading-body">{s.text}</p>
            )}
            {s.quotes.map((q, j) => (
              <button
                className="reading-quote"
                key={j}
                onClick={() => read(graph.materials[q.material - 1].sourceId, q.page)}
              >
                <BookOpen size={14} /> [{q.material}:{q.page}] {q.quote}
              </button>
            ))}
            <p className="desk-caption">
              {tr('只核对引文位置，推论由你判断。')}{' '}
              {s.pending > 0 && (
                <b>
                  {tr('待核')} {s.pending}
                </b>
              )}
            </p>
          </details>
        )
      })}
      {point.concepts.map((c) => (
        <p key={c.term}>
          <b>{c.term}</b>　{c.note}
        </p>
      ))}
      {point.questions.map((q) => (
        <button className="text-btn" key={q} onClick={() => edit(q)}>
          {q}
        </button>
      ))}
      {latest && (
        <p role="status" className="desk-caption">
          {status(latest.status)} ·{' '}
          {latest.receipts
            .map((r) => r.node + ' ' + status(r.status) + ' ' + (r.tokens ?? '?') + ' tokens')
            .join(' / ')}{' '}
          {latest.detail}
        </p>
      )}
      {graph.busy ? (
        <button
          className="secondary"
          disabled={waiting}
          onClick={() =>
            void submit({ action: 'stop', requestId: id(), readingId: graph.id, target: latest.requestId })
          }
        >
          {tr('停止本次领读')}
        </button>
      ) : (
        <>
          <fieldset disabled={waiting || preparing || locked}>
            <div className="desk-line">
              <select
                aria-label={tr('原生阅读动作')}
                value={method}
                onChange={(e) => {
                  change(e.target.value as Method)
                  link([])
                  split(false)
                  confirm(undefined)
                }}
              >
                {methodKeys().map((m) => (
                  <option key={m} value={m}>
                    {label(m)}
                  </option>
                ))}
              </select>
              {!paired && (
                <label>
                  <input type="checkbox" checked={fork} onChange={(e) => split(e.target.checked)} />{' '}
                  {tr('独立分支')}
                </label>
              )}
            </div>
            {fork && (
              <label className="desk-field">
                {tr('每行一个视角，最多 4 个。各分支互不可见。')}
                <textarea rows={2} value={lenses} onChange={(e) => reframe(e.target.value)} />
              </label>
            )}
            {paired && (
              <div>
                <p>
                  {method === 'reread'
                    ? tr('选中旧节点，再勾选带回的新理解。')
                    : tr('勾选要比较的分支，或直接对照两份材料。')}
                </p>
                {others.map((n) => (
                  <label key={n.id} className="reading-choice">
                    <input
                      type="checkbox"
                      checked={using.includes(n.id)}
                      onChange={(e) =>
                        link(e.target.checked ? [...using, n.id] : using.filter((x) => x !== n.id))
                      }
                    />{' '}
                    {n.id} {n.lens || n.summary}
                  </label>
                ))}
              </div>
            )}
            <label className="desk-field">
              {tr('本次追问或重读重点')}
              <textarea
                rows={2}
                maxLength={4000}
                value={question}
                placeholder={point.question}
                onChange={(e) => edit(e.target.value)}
              />
            </label>
            <label className="desk-field">
              {tr('研读焦点')}
              <textarea
                rows={2}
                maxLength={4000}
                value={focus}
                placeholder={tr('限定本次研读要核对的节点内容')}
                onChange={(e) => setFocus(e.target.value)}
              />
            </label>
            {(missingNode || unknownUsing) && (
              <p role="alert">{tr('指定节点不属于当前阅读图或已被移出，请重新选择。')}</p>
            )}
            {fork && paired && <p role="alert">{tr('独立视角不能与对照或重读同时使用。')}</p>}
            {calls > graph.limit - graph.used && (
              <p role="alert">{tr('剩余次数不足，请减少分支或新建领读。')}</p>
            )}
            {preview && approval ? (
              <div className="reading-confirm">
                <p>
                  {preview.model} · {preview.config.endpoint} · {preview.calls} {tr('次调用')}
                </p>
                <p>
                  {tr('只发送上述授权页、问题、读法和指定的节点记录，不含私注。')} {preview.prior.join(' / ')}
                </p>
                <button
                  className="primary"
                  onClick={() => {
                    confirm(undefined)
                    pick('')
                    link([])
                    void submit({
                      ...op,
                      action: 'execute',
                      requestId: approval.requestId,
                      approval: preview.approval,
                    })
                  }}
                >
                  {tr('批准本次领读')}
                </button>
                <button className="text-btn" onClick={() => confirm(undefined)}>
                  {tr('取消')}
                </button>
              </div>
            ) : (
              <button
                className="secondary"
                disabled={!!invalid || calls > graph.limit - graph.used}
                onClick={() => void previewStep()}
              >
                {tr('预览本次领读')}
              </button>
            )}
            {options.supportsReadingSelections && (
              <div className="desk-line">
                <span className="desk-caption">
                  {activePicked.length
                    ? tr(
                        '已选 {count} / 12 段领读结果待带入正式研究。独立初读者不会提前收到这些段落。',
                      ).replace('{count}', String(activePicked.length))
                    : tr('默认不带入领读段落。勾选完整段落后可交接到正式研究，不含私注或其他未选节。')}
                </span>
                {activePicked.length > 0 && (
                  <button type="button" className="text-btn" onClick={() => setPicked([])}>
                    {tr('清空所选段落')}
                  </button>
                )}
              </div>
            )}
            <button
              className="text-btn"
              onClick={() =>
                options.supportsReadingSelections && activePicked.length > 0
                  ? options.plan(question.trim() || point.question, graph.materials, {
                      readingId: graph.id,
                      revision: graph.revision,
                      materials: graph.materials,
                      selections: activePicked.map((item) => item.selection),
                    })
                  : options.plan(question.trim() || point.question, graph.materials)
              }
            >
              {tr('带入正式研究')}
            </button>
          </fieldset>
          {locked && <p>{tr('请检查材料权限与模型设置。')}</p>}
          {error && <p role="alert">{error}</p>}
        </>
      )}
    </>
  )
}
