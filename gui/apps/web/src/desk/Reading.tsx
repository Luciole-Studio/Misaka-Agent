import { tr } from '../locale'
import { useEffect, useRef, useState } from 'react'
import { ArrowUpRight, ChevronLeft, ChevronRight, LockKeyhole, PencilLine, ScanText } from 'lucide-react'
import { err, url, useGet, type Material, type Notify, type Page } from '../api'
import { ReadingLayers, highlight, selectionSpan, usePassages } from './ReadingLayers'
import { ReadActions, type ReadPlan } from './ReadActions'
import { NativeReading, type ReadingOptions } from './NativeReading'
import { ReadingTools } from './ReadingTools'
import { useCopy } from './Copies'
import { Alert } from '../Panels'
import { statuses, type DeskActions, type DeskRun, type PrivateNote } from './service'

type Draft = { quote: string; text: string; question: string; id?: string; version?: number }
const empty: Draft = { quote: '', text: '', question: '' }
const notePageSearchText = (page: number) => '第 ' + page + ' 页'
type Props = {
  startReading?: ReadPlan
  nativeReading?: ReadingOptions
  configured?: boolean
  blocked?: string[]
  supportsLayers?: boolean
  chooseSource?: (id: string, p: number) => void
  w: string
  documents?: Material[]
  doc: Material
  page: number
  go: (page: number) => void
  notes: PrivateNote[]
  focusNote?: string
  runs: DeskRun[]
  actions: DeskActions
  notice: Notify
  plan: (noteId?: string) => void
  openRun: (id: string, version?: number) => void
  read: (page: number) => void
}

export function Reading({
  startReading,
  nativeReading,
  configured,
  blocked,
  supportsLayers,
  chooseSource,
  w,
  documents,
  doc,
  page,
  go,
  notes,
  focusNote,
  runs,
  actions,
  notice,
  plan,
  openRun,
  read,
}: Props) {
  const marks = usePassages(doc.id, page)
  const paper = useRef<HTMLParagraphElement>(null)
  const [marked, mark] = useState(focusNote)
  const [query, search] = useState('')
  const filter = query.trim().toLocaleLowerCase()
  const visible = notes.filter(
    (n) =>
      !filter ||
      [n.text, n.question, n.quote, notePageSearchText(n.page)].some((v) =>
        v.toLocaleLowerCase().includes(filter),
      ),
  )
  const [drafts, setDrafts] = useCopy<Record<number, Draft>>('note:' + doc.id, {})
  const draft = drafts[page] ?? empty
  const update = (fields: Partial<Draft>) => setDrafts((old) => ({ ...old, [page]: { ...draft, ...fields } }))
  const clear = () => setDrafts((old) => ({ ...old, [page]: empty }))
  const info = useGet<Page>('/sources/' + url(doc.id) + '/pages/' + page + '?workspaceId=' + url(w))
  const text = info.data?.text ?? ''
  const ref = notes.find((n) => n.id === marked && n.page === page)
  const points = ref ? Array.from(text) : []
  const exact =
    ref?.start != null &&
    ref.end != null &&
    ref.start >= 0 &&
    points.slice(ref.start, ref.end).join('') === ref.quote
  useEffect(() => {
    if (exact || marks.focus)
      paper.current?.querySelector('mark[data-focus=true]')?.scrollIntoView?.({ block: 'center' })
  }, [exact, marked, page, marks.focus, text])
  function locate(n: PrivateNote) {
    marks.locate(undefined)
    mark(n.id)
    go(n.page)
    if (n.page === page)
      paper.current?.querySelector('mark[data-focus=true]')?.scrollIntoView?.({ block: 'center' })
  }
  const short = text.length <= 300
  const quote = draft.quote || (short ? text : '')
  const valid = quote.trim() && quote.length <= 8000 && text.includes(quote)
  const stale = !!draft.id && notes.find((n) => n.id === draft.id)?.version !== draft.version
  function selectText() {
    const selection = window.getSelection()
    if (
      !selection ||
      selection.isCollapsed ||
      !paper.current?.contains(selection.anchorNode) ||
      !paper.current.contains(selection.focusNode)
    )
      return
    if (supportsLayers && selection.rangeCount)
      marks.select(selectionSpan(selection.getRangeAt(0), paper.current, text, page))
    const quote = selection.toString()
    if (quote.trim() && text.includes(quote)) update({ quote })
  }
  async function save() {
    const result = await actions.send({
      action: 'note',
      sourceId: doc.id,
      page,
      quote,
      text: draft.text,
      question: draft.question,
      ...(draft.id ? { noteId: draft.id } : {}),
    })
    if (result) {
      clear()
      notice(tr('已保存私注，仅你可见。'))
    }
  }
  function edit(n: PrivateNote) {
    locate(n)
    setDrafts((old) => ({
      ...old,
      [n.page]: {
        id: n.id,
        version: n.version,
        quote: n.quote,
        text: n.text,
        question: n.question,
      },
    }))
  }
  return (
    <div className="desk-spread">
      <section className="desk-source" aria-label={tr('材料原文')}>
        <div className="desk-line desk-pages">
          <button
            className="icon"
            aria-label={tr('上一页')}
            disabled={page <= 1}
            onClick={() => go(page - 1)}
          >
            <ChevronLeft />
          </button>
          {doc.pages <= 10 ? (
            Array.from({ length: doc.pages }, (_, i) => (
              <button
                className="icon"
                key={i}
                aria-label={tr('第 {page} 页').replace('{page}', String(i + 1))}
                aria-current={page === i + 1 ? 'page' : undefined}
                onClick={() => go(i + 1)}
              >
                {i + 1}
              </button>
            ))
          ) : (
            <label className="desk-line">
              {tr('第')}{' '}
              <input
                type="number"
                min={1}
                max={doc.pages}
                key={page}
                defaultValue={page}
                aria-label={tr('跳转页码')}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') e.currentTarget.blur()
                }}
                onBlur={(e) => {
                  const n = +e.target.value
                  if (Number.isInteger(n) && n > 0 && n <= doc.pages) go(n)
                  else e.target.value = String(page)
                }}
              />{' '}
              / {doc.pages} {tr('页')}
            </label>
          )}
          <button
            className="icon"
            aria-label={tr('下一页')}
            disabled={page >= doc.pages}
            onClick={() => go(page + 1)}
          >
            <ChevronRight />
          </button>
        </div>
        {documents && <ReadingTools w={w} doc={doc} others={documents} text={text} go={go} page={page} />}
        {supportsLayers && (
          <ReadingLayers
            w={w}
            doc={doc}
            page={page}
            go={go}
            marks={marks}
            notice={notice}
            choose={chooseSource}
            read={read}
            text={text}
          />
        )}
        {nativeReading && documents && (
          <div className="reading-layers">
            <NativeReading
              w={w}
              options={nativeReading}
              doc={doc}
              documents={documents}
              page={page}
              blocked={blocked || []}
              read={(sid, n) => chooseSource?.(sid, n)}
            />
          </div>
        )}
        {!nativeReading && supportsLayers && startReading && (
          <div className="reading-layers">
            <ReadActions
              start={startReading}
              doc={doc}
              page={page}
              documents={documents || []}
              runs={runs}
              openRun={openRun}
              blocked={blocked || []}
              configured={!!configured}
            />
          </div>
        )}
        <article className="desk-leaf" key={page}>
          <h2>{doc.name.replace(/\.(txt|pdf|md)$/i, '')}</h2>
          {info.error ? (
            <>
              <Alert text={err(info.error)} />
              <button className="secondary" onClick={() => void info.refetch()}>
                {tr('重新读取')}
              </button>
            </>
          ) : (
            <p ref={paper} tabIndex={0} onMouseUp={selectText} onKeyUp={selectText} onTouchEnd={selectText}>
              {text
                ? highlight(
                    text,
                    supportsLayers ? marks.spans : [],
                    marks.focus ??
                      (exact && ref
                        ? { page, start: ref.start!, end: ref.end!, quote: ref.quote }
                        : undefined),
                  )
                : info.isFetching
                  ? tr('正在读取…')
                  : tr('本页没有可提取的文字。')}
            </p>
          )}
          <footer>
            {tr('第 {page} 页').replace('{page}', String(page))}{' '}
            {info.data?.printedPage && tr('· 印刷页码 {page}').replace('{page}', info.data.printedPage)}
          </footer>
        </article>
        <div className="desk-line">
          <span className="desk-caption">{tr('选中原文即可摘录到私注。')}</span>
          {doc.kind === 'pdf' && (
            <button className="text-btn" onClick={() => read(page)}>
              <ScanText />
              {tr('核对原图')}
            </button>
          )}
        </div>
        <button className="secondary" onClick={() => plan()}>
          {tr('用这份材料新建研究')}
          <ArrowUpRight />
        </button>
      </section>
      <section className="desk-notes">
        <h3>
          <LockKeyhole />
          {draft.id ? tr('编辑私注') : tr('写私注')}
          <span className="desk-caption">{tr('仅你可见')}</span>
        </h3>
        <fieldset disabled={actions.busy || !text}>
          <label className="desk-field">
            {tr('摘录原句 · 第 {page} 页').replace('{page}', String(page))}
            <textarea
              rows={2}
              value={draft.quote}
              maxLength={8000}
              placeholder={
                short ? tr('未选中片段时，引用本页全文') : tr('选中原文，或粘贴需要核对的原句')
              }
              onChange={(e) => update({ quote: e.target.value })}
            />
          </label>
          {draft.quote && !valid && (
            <p className="desk-caution">{tr('请逐字引用本页中的一段原文，最多 8000 字。')}</p>
          )}
          <label className="desk-field">
            {tr('个人批注')}
            <textarea
              rows={2}
              value={draft.text}
              aria-label={tr('个人批注')}
              maxLength={16000}
              placeholder={tr('记下你的理解或猜想')}
              onChange={(e) => update({ text: e.target.value })}
            />
          </label>
          <label className="desk-field">
            {tr('我的问题')}
            <textarea
              rows={2}
              value={draft.question}
              aria-label={tr('我的问题')}
              maxLength={4000}
              placeholder={tr('哪一点需要进一步核对？')}
              onChange={(e) => update({ question: e.target.value })}
            />
          </label>
          {stale && <p className="desk-caution">{tr('这条私注已有新版。请先复制想保留的内容，再打开新版。')}</p>}
          <div className="desk-line">
            {draft.id ? (
              <button className="secondary" onClick={clear}>
                {tr('取消编辑')}
              </button>
            ) : (
              <span className="desk-caption">{tr('保存后可单独提交问题。')}</span>
            )}
            <button
              className="primary"
              disabled={stale || !valid || !(draft.text.trim() || draft.question.trim())}
              onClick={save}
            >
              {draft.id ? tr('保存修改') : tr('保存私注')}
            </button>
          </div>
        </fieldset>
        {!!notes.length && (
          <h3 className="desk-rule">
            {tr('这份材料的私注 · {count}').replace('{count}', String(notes.length))}
          </h3>
        )}
        {notes.length > 2 && (
          <input
            type="search"
            aria-label={tr('查找私注')}
            placeholder={tr('查找原句、批注或问题')}
            value={query}
            onChange={(e) => search(e.target.value)}
          />
        )}
        {filter && !visible.length && <p className="desk-caption">{tr('没有匹配的私注。')}</p>}
        {visible.map((n) => (
          <article className="desk-note" key={n.id} data-focused={n.id === marked}>
            <div className="desk-line">
              <button className="text-btn" onClick={() => locate(n)}>
                {tr('第 {page} 页 · 第 {version} 版')
                  .replace('{page}', String(n.page))
                  .replace('{version}', String(n.version))}
              </button>
              {n.runVersion && (
                <span className="desk-caption">
                  {tr('重读 · 稿件第 {version} 版').replace('{version}', String(n.runVersion))}
                </span>
              )}
              <button
                className="icon"
                aria-label={tr('编辑第 {page} 页私注').replace('{page}', String(n.page))}
                title={tr('编辑私注')}
                onClick={() => edit(n)}
              >
                <PencilLine />
              </button>
            </div>
            <p className="desk-quote">{n.quote}</p>
            {!!n.text &&
              (n.text.length > 600 ? (
                <details>
                  <summary>{tr('查看全文 · {count} 字符').replace('{count}', String(n.text.length))}</summary>
                  <p>{n.text}</p>
                </details>
              ) : (
                <p>{n.text}</p>
              ))}
            {!!n.question && (
              <p>
                <strong>{n.question}</strong>
              </p>
            )}
            {n.parentId && notes.some((p) => p.id === n.parentId) && (
              <button className="text-btn" onClick={() => locate(notes.find((p) => p.id === n.parentId)!)}>
                {tr('核对原私注')}
              </button>
            )}
            {runs
              .filter((r) => r.id === n.runId || r.chosen.some((s) => s.noteId === n.id))
              .map((r) => (
                <button
                  className="text-btn"
                  key={r.id}
                  onClick={() => openRun(r.id, n.runId === r.id ? n.runVersion : undefined)}
                >
                  {n.runId === r.id
                    ? tr('重读来源') +
                      (n.runVersion ? tr('重读来源 · 第 {version} 版').replace('{version}', String(n.runVersion)) : '')
                    : tr('研究处理')}{' '}
                  · {tr(statuses[r.status])} · {r.question}
                </button>
              ))}
            <button
              className="secondary"
              disabled={!!n.runId && runs.some((r) => r.id === n.runId && r.status === 'revoked')}
              onClick={() => plan(n.id)}
            >
              {tr('请研究组考虑')}
              <ArrowUpRight />
            </button>
          </article>
        ))}
      </section>
    </div>
  )
}
