import { tr } from '../locale'
import { useEffect, useRef, useState } from 'react'
import { BookOpen, Highlighter, ScanText } from 'lucide-react'
import { api, err, paths, refresh, url, useGet, type Material, type Page, type Notify } from '../api'
import { deskPath } from './service'
import { useCopy } from './Copies'
import './reading-layers.css'

type Line = { page: number; label?: string; heading: string; lead: string; corrected: boolean; base: string }
type Outline = {
  pages: Line[]
  next: number | null
  ocr: boolean
  ocrLanguages?: string[]
  imageId?: string
  sourceId: string
}
export type Span = { page: number; start: number; end: number; quote: string }
type Passage = { id: string; parts: Span[]; note: string }
type Clip = { start?: Span; note: string }
type Edit = { text: string; base: string; requestId: string }
type Props = {
  w: string
  doc: Material
  page: number
  go: (p: number) => void
  text: string
  choose?: (s: string, p: number) => void
  notice: Notify
  read: (n: number) => void
}

export function selectionSpan(
  range: Range,
  paper: HTMLElement,
  text: string,
  page: number,
): Span | undefined {
  if (!paper.contains(range.startContainer) || !paper.contains(range.endContainer) || range.collapsed) return
  const before = range.cloneRange()
  before.selectNodeContents(paper)
  before.setEnd(range.startContainer, range.startOffset)
  const start = Array.from(before.toString()).length
  const quote = range.toString()
  const end = start + Array.from(quote).length
  if (quote.trim() && Array.from(text).slice(start, end).join('') === quote)
    return { page, start, end, quote }
}
function intact(part: Span, chars: string[]) {
  return (
    part.start >= 0 &&
    part.end > part.start &&
    part.end <= chars.length &&
    chars.slice(part.start, part.end).join('') === part.quote
  )
}

export function highlight(text: string, spans: Span[], focus?: Span) {
  if (!spans.length && !focus) return text
  const chars = Array.from(text)
  const all = [...spans, ...(focus ? [focus] : [])].filter((s) => intact(s, chars))
  const bounds = [...new Set([0, chars.length, ...all.flatMap((s) => [s.start, s.end])])].sort(
    (a, b) => a - b,
  )
  return bounds.slice(0, -1).map((start, i) => {
    const end = bounds[i + 1],
      part = chars.slice(start, end).join('')
    const overlaps = all.filter((s) => s.start <= start && s.end >= end)
    if (!overlaps.length) return part
    return (
      <mark key={start} data-focus={!!focus && overlaps.includes(focus)}>
        {part}
      </mark>
    )
  })
}

export function usePassages(id: string, page: number) {
  const [entries, save] = useCopy<Passage[]>('passages:' + id, [])
  const [draft, edit] = useCopy<Clip>('passage:' + id, { note: '' })
  const [selection, select] = useState<Span>()
  const [focus, locate] = useState<Span>()
  const spans = entries.flatMap((e) => e.parts.filter((p) => p.page === page))
  return {
    entries,
    save,
    draft,
    edit,
    select,
    selection: selection?.page === page ? selection : undefined,
    focus: focus?.page === page ? focus : undefined,
    locate,
    spans,
  }
}

function Passages({
  w,
  doc,
  text,
  go,
  page,
  marks,
  notice,
}: { marks: ReturnType<typeof usePassages> } & Props) {
  const { entries, save, draft, edit, selection, select, locate } = marks
  const [busy, wait] = useState(false)
  const [problem, fail] = useState('')
  const [term, query] = useState('')
  const active = draft.start
  async function record() {
    if (!selection || busy) return
    wait(true)
    fail('')
    try {
      const first = active || selection
      if (first.page > page || (first.page === page && first.start >= selection.end))
        throw Error(tr('请选择起点之后的文字。'))
      if (page - first.page > 15) throw Error(tr('单次可以连续标注 16 页，更长的内容请分段标注。'))
      const parts: Span[] = []
      let size = 0
      for (let n = first.page; n <= page; n++) {
        const raw =
          n === page
            ? text
            : (await api.get<Page>('/sources/' + url(doc.id) + '/pages/' + n + '?workspaceId=' + url(w))).text
        const chars = Array.from(raw)
        if ((n === first.page && !intact(first, chars)) || (n === page && !intact(selection, chars)))
          throw Error(tr('文字层已变动，请重新选取原文。'))
        const start = n === first.page ? first.start : 0,
          end = n === page ? selection.end : chars.length
        const quote = chars.slice(start, end).join('')
        size += quote.length
        if (size > 64000) throw Error(tr('本次原文过长，请分段标注。'))
        if (!quote.trim())
          throw Error(tr('第 {page} 页没有可核对的文字，请先校订文字层。').replace('{page}', String(n)))
        parts.push({ page: n, start, end, quote })
      }
      const updated = [{ id: crypto.randomUUID(), parts, note: draft.note.trim() }, ...entries]
      if (JSON.stringify(updated).length > 720000)
        throw Error(tr('本材料划线记录已接近本机容量，请先整理旧记录。'))
      save(updated)
      edit({ note: '' })
      locate(parts[parts.length - 1])
      select(undefined)
      notice(tr('划线与连页批注仅留在本机。'))
    } catch (e) {
      fail(err(e))
    } finally {
      wait(false)
    }
  }
  const q = term.trim().toLowerCase()
  return (
    <details className="reading-passage">
      <summary>
        <Highlighter size={15} /> {tr('划线与连页批注')} {entries.length ? '· ' + entries.length : ''}
        {active ? ' ' + tr('· 起点在第 {page} 页').replace('{page}', String(active.page)) : ''}
      </summary>
      <p className="desk-caption">
        {tr('在原文选中一段文字即可划线。跨页时先设起点，再翻到末页选中结束位置。批注只存本机。')}
      </p>
      <fieldset disabled={busy}>
        {active && (
          <p className="desk-quote">
            {tr('从第 {page} 页「{quote}」开始')
              .replace('{page}', String(active.page))
              .replace('{quote}', active.quote.slice(0, 56))}
          </p>
        )}
        {selection && (
          <p className="desk-quote">
            {tr('已选「{quote}」').replace('{quote}', selection.quote.slice(0, 64))}
          </p>
        )}
        <label className="desk-field">
          {tr('划线批注')}
          <textarea
            rows={2}
            placeholder={tr('可以留空')}
            value={draft.note}
            maxLength={5000}
            onChange={(e) => edit({ ...draft, note: e.target.value })}
          />
        </label>
        <div className="desk-line">
          {active ? (
            <button className="text-btn" onClick={() => edit({ note: draft.note })}>
              {tr('取消跨页起点')}
            </button>
          ) : (
            <button
              className="text-btn"
              disabled={!selection}
              onClick={() => {
                edit({ ...draft, start: selection })
                select(undefined)
              }}
            >
              {tr('设为跨页起点')}
            </button>
          )}
          <button className="secondary" disabled={!selection} onClick={() => void record()}>
            {active ? tr('划到此处') : tr('保存划线')}
          </button>
        </div>
        {problem && <p role="alert">{problem}</p>}
      </fieldset>
      {entries.length > 2 && (
        <input
          type="search"
          aria-label={tr('查找划线与批注')}
          value={term}
          placeholder={tr('按原文或批注搜索')}
          onChange={(e) => query(e.target.value)}
        />
      )}
      {entries
        .filter(
          (e) => !q || [e.note, ...e.parts.map((s) => s.quote)].some((t) => t.toLowerCase().includes(q)),
        )
        .map((e) => (
          <article key={e.id}>
            <p className="desk-quote">
              {e.parts
                .map((p) => p.quote.slice(0, 72))
                .join(' … ')
                .slice(0, 165)}
            </p>
            {e.note && <p>{e.note}</p>}
            <div className="desk-line">
              {e.parts.map((p) => (
                <button
                  className="text-btn"
                  key={p.page}
                  onClick={() => {
                    locate({ ...p })
                    go(p.page)
                  }}
                >
                  {tr('回第 {page} 页').replace('{page}', String(p.page))}
                </button>
              ))}
            </div>
          </article>
        ))}
    </details>
  )
}

function Correction({
  w,
  doc,
  page,
  text,
  choose,
  read,
  notice,
  row,
  ocr,
  packs,
}: { row: Line; ocr: boolean; packs?: string[] } & Props) {
  const path = '/workspaces/' + url(w) + '/reading-layers'
  const [draft, edit] = useCopy<Edit | undefined>('proof:' + doc.id + ':' + page, undefined)
  const [lang, language] = useState('chi_sim+eng')
  const [busy, wait] = useState(false)
  const [warning, warn] = useState('')
  const active = useRef(true)
  useEffect(() => {
    active.current = true
    return () => {
      active.current = false
    }
  }, [])
  async function run(action: 'ocr' | 'save') {
    wait(true)
    warn('')
    try {
      if (action === 'ocr') {
        const preview = await api.post<{ base: string; text: string }>(path, {
          sourceId: doc.id,
          page,
          action,
          language: lang,
        })
        if (active.current) edit({ ...preview, requestId: crypto.randomUUID() })
      } else if (draft) {
        const { id } = await api.post<{ id: string }>(path, { sourceId: doc.id, page, action, ...draft })
        await refresh(paths.sources(w), deskPath(w))
        edit(undefined)
        notice(tr('已另存校订版，默认仅本机阅读。原版和旧引文保持不变。'))
        if (active.current) choose?.(id, page)
      }
    } catch (e) {
      warn(err(e))
    } finally {
      wait(false)
    }
  }
  return (
    <details className="reading-proof">
      <summary>
        <ScanText size={15} /> {text.trim() ? tr('校订文字层') : tr('本机 OCR 与手工录入')}
        {draft ? ' ' + tr('· 有草稿') : ''}
      </summary>
      <p className="desk-caption">
        {tr('第 {page} 页，共 1 页。识别与校订均在本机完成。先对照原图，另存后再决定是否允许研究。').replace('{page}', String(page))}
      </p>
      <fieldset disabled={busy}>
        <div className="desk-line">
          <button className="text-btn" onClick={() => read(page)}>
            {tr('对照此页原图')}
          </button>
          {ocr ? (
            <>
              <select aria-label={tr('识别语言')} value={lang} onChange={(e) => language(e.target.value)}>
                <option value="chi_sim+eng">{tr('简体中文和英文')}</option>
                <option value="chi_sim">{tr('简体中文')}</option>
                <option value="eng">{tr('英文')}</option>
                {packs?.includes('jpn') && <option value="jpn">{tr('日本語')}</option>}
                {packs?.includes('jpn') && packs.includes('eng') && (
                  <option value="jpn+eng">{tr('日本語と英語')}</option>
                )}
              </select>
              <button className="secondary" disabled={!!draft} onClick={() => void run('ocr')}>
                {tr('本机识别本页')}
              </button>
            </>
          ) : (
            <span className="desk-caption">{tr('未找到 Tesseract，可手工录入。')}</span>
          )}
        </div>
        <label className="desk-field">
          {tr('校订文字')}
          <textarea
            rows={7}
            maxLength={50000}
            value={draft?.text ?? text}
            onChange={(e) =>
              edit({ text: e.target.value, base: draft?.base || row.base, requestId: crypto.randomUUID() })
            }
          />
        </label>
        {draft && draft.base !== row.base && <p role="alert">{tr('原文字层已更新，请复制校订后重新核对。')}</p>}
        <div className="desk-line">
          {draft && (
            <button className="text-btn" onClick={() => edit(undefined)}>
              {tr('放弃本页校订')}
            </button>
          )}
          <button
            className="primary"
            disabled={!draft?.text.trim() || draft.text === text || draft.base !== row.base}
            onClick={() => void run('save')}
          >
            {tr('另存校订版')}
          </button>
        </div>
      </fieldset>
      {busy && <p role="status">{tr('正在处理本页，请稍候…')}</p>}
      {warning && <p role="alert">{warning}</p>}
    </details>
  )
}

export function ReadingLayers(props: Props & { marks: ReturnType<typeof usePassages> }) {
  const { w, doc, page, go, text, choose } = props
  const [from, move] = useState<number>()
  const [term, type] = useState('')
  const [show, expand] = useState(false)
  const first = 1 + Math.floor((page - 1) / 80) * 80
  const start = from ?? first
  const path = '/workspaces/' + url(w) + '/reading-layers?sourceId=' + url(doc.id) + '&start='
  const { data, error } = useGet<Outline>(path + start, show || doc.kind === 'pdf')
  const here = useGet<Outline>(path + first, doc.kind === 'pdf' && first !== start)
  const current = first === start ? data : here.data
  const row = current?.pages.find((p) => p.page === page)
  const query = term.trim().toLowerCase()
  useEffect(() => move(undefined), [page])
  return (
    <div className="reading-layers">
      <details onToggle={(e) => expand(e.currentTarget.open)}>
        <summary>
          <BookOpen size={15} /> {tr('目录与纸面页码')}
        </summary>
        <p className="desk-caption">{tr('目录按本页标题或首行生成。前面为文件页，印刷页另列。')}</p>
        <input
          type="search"
          aria-label={tr('筛选本组目录')}
          placeholder={tr('查本组标题、页码或正文首行')}
          value={term}
          onChange={(e) => type(e.target.value)}
        />
        {error && <p role="alert">{err(error)}</p>}
        {data && (
          <>
            <div className="reading-contents">
              {data.pages
                .filter(
                  (p) =>
                    !query ||
                    [String(p.page), p.heading, p.lead, p.label || ''].some((v) =>
                      v.toLowerCase().includes(query),
                    ),
                )
                .map((p) => (
                  <button
                    key={p.page}
                    aria-current={p.page === page ? 'page' : undefined}
                    onClick={() => go(p.page)}
                  >
                    <small>
                      {p.page}
                      {p.label ? ' ' + tr('· 印刷 {page}').replace('{page}', p.label) : ''}
                    </small>
                    <span>
                      {p.heading || p.lead}
                      {p.corrected ? ' ' + tr('· 校订') : ''}
                    </span>
                  </button>
                ))}
            </div>
            <div className="desk-line">
              {start > 1 && (
                <button className="text-btn" onClick={() => move(start - 80)}>
                  {tr('前 80 页')}
                </button>
              )}
              {data.next && (
                <button className="text-btn" onClick={() => move(data.next!)}>
                  {tr('后 80 页')}
                </button>
              )}
            </div>
          </>
        )}
      </details>
      <Passages {...props} />
      {doc.kind === 'pdf' && row && (
        <Correction
          key={page}
          {...props}
          text={text}
          row={row}
          ocr={!!current?.ocr}
          packs={current?.ocrLanguages}
        />
      )}
      {data?.imageId && (
        <button className="text-btn" onClick={() => choose?.(data.imageId!, page)}>
          {tr('查看原版第 {page} 页').replace('{page}', String(page))}
        </button>
      )}
    </div>
  )
}
