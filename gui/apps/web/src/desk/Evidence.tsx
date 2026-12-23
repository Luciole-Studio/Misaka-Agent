import { tr } from '../locale'
import { useState } from 'react'
import { BookOpen, Plus } from 'lucide-react'
import { api, type TextAnchor } from '../api'
import {
  deskPath,
  grants,
  includesPage,
  issueDecisions,
  pendingIssueDecision,
  relations,
  type Check,
  type DeskRun,
  type Edition,
  type Evidence,
  type Issue,
  type IssueCheck,
} from './service'

type Read = (page: number, anchor?: TextAnchor, source?: string) => void
export function anchorOf(source: Evidence): TextAnchor | undefined {
  const { start, end, quote } = source
  if (start == null || end == null || start < 0 || end - start !== Array.from(quote).length || !quote) return
  return { start, end, quote }
}

function paragraphLabel(edition: Edition, id?: string) {
  const index = edition.paragraphs?.findIndex((p) => p.id === id) ?? -1
  return index >= 0 ? tr('第 {index} 段').replace('{index}', String(index + 1)) : ''
}

type CandidatePage = { items: TextAnchor[]; nextOffset: number | null; total: number }

function OtherPassages({
  run,
  edition,
  source,
  read,
}: {
  run: DeskRun
  edition: Edition
  source: Evidence
  read: Read
}) {
  const [page, setPage] = useState<CandidatePage>()
  const [history, setHistory] = useState<number[]>([])
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const sourceNumber =
    source.sourceNumber ?? grants(run).findIndex((g) => g.sourceId === (source.sourceId ?? run.sourceId)) + 1
  if (!sourceNumber || !run.workspaceId || !source.paragraphId) return null
  const url = deskPath(run.workspaceId) + '/candidates'
  const query = {
    runId: run.id,
    version: String(edition.number),
    paragraphId: source.paragraphId,
    sourceNumber: String(sourceNumber),
    page: String(source.page),
  }
  async function load(offsets: number[]) {
    setBusy(true)
    setFailed(false)
    try {
      const params = new URLSearchParams({ ...query, offset: String(offsets.at(-1) ?? 0) })
      const next = await api.get<CandidatePage>(url + '?' + params.toString())
      setPage(next)
      setHistory(offsets)
    } catch {
      setPage(undefined)
      setFailed(true)
    } finally {
      setBusy(false)
    }
  }
  return (
    <div className="desk-passages">
      {!page && (
        <button className="text-btn" disabled={busy} onClick={() => void load([0])}>
          {tr('查阅同页更多原句')}
        </button>
      )}
      {failed && <p role="alert">{tr('无法读取原句，请刷新后重试。')}</p>}
      {page && (
        <>
          <div className="desk-line">
            <b>{tr('候选原句共 {count} 条').replace('{count}', String(page.total))}</b>
            <button className="text-btn" disabled={busy} onClick={() => setPage(undefined)}>
              {tr('收起')}
            </button>
          </div>
          {page.items.map((item) => (
            <button
              key={item.start}
              className="text-btn"
              onClick={() => read(source.page, item, source.sourceId)}
            >
              {item.quote}
            </button>
          ))}
          <div className="desk-line">
            <button
              className="secondary"
              disabled={busy || history.length < 2}
              onClick={() => void load(history.slice(0, -1))}
            >
              {tr('上一页')}
            </button>
            <button
              className="secondary"
              disabled={busy || page.nextOffset == null}
              onClick={() => void load([...history, page.nextOffset!])}
            >
              {tr('下一页')}
            </button>
          </div>
        </>
      )}
    </div>
  )
}

export function EvidenceList({
  run,
  edition,
  sources,
  read,
}: {
  run?: DeskRun
  edition: Edition
  sources: Evidence[]
  read: Read
}) {
  const [filter, setFilter] = useState('')
  const paragraphs = edition.paragraphs ?? []
  const visible = filter ? sources.filter((s) => s.paragraphId === filter) : sources
  const selected = paragraphs.find((p) => p.id === filter)
  return (
    <section className="desk-rule">
      <div className="desk-line">
        <h3>{tr('本轮依据')}</h3>
        {paragraphs.length > 0 && (
          <select aria-label={tr('按段落查依据')} value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="">
              {tr('全部段落 · {count} 条依据').replace('{count}', String(sources.length))}
            </option>
            {paragraphs.map((p, i) => (
              <option key={p.id} value={p.id}>
                {tr(p.pending?.length ? '第 {index} 段 · 待核' : '第 {index} 段').replace(
                  '{index}',
                  String(i + 1),
                )}
                　{p.text.slice(0, 28)}
              </option>
            ))}
          </select>
        )}
      </div>
      <p className="desk-caption">{tr('页码指向原文。请核对上下文、同页反例和适用范围。')}</p>
      {!!edition.links?.length && (
        <details>
          <summary>{tr('共读线索在稿件中的位置')}</summary>
          {edition.links.map((link, i) => (
            <div key={i} className="desk-line desk-record-pages">
              <span>
                {tr('第 {page} 页 · 私注第 {version} 版')
                  .replace('{page}', String(link.page))
                  .replace('{version}', String(link.noteVersion))}
                {' · '}
                {link.part === 'question' ? tr('问题') : tr('批注')}
              </span>
              {link.paragraphIds.length ? (
                link.paragraphIds.map((id) => (
                  <button key={id} className="text-btn" onClick={() => setFilter(id)}>
                    {paragraphLabel(edition, id)}
                  </button>
                ))
              ) : (
                <span className="desk-caption">{tr('未关联到正文')}</span>
              )}
            </div>
          ))}
        </details>
      )}
      {selected && (
        <div className="desk-quote">
          <p>{selected.text}</p>
          {selected.pending?.map((item, i) => (
            <p className="desk-caution" key={i}>
              {item}
            </p>
          ))}
          <button className="text-btn" onClick={() => setFilter('')}>
            {tr('显示全部段落')}
          </button>
        </div>
      )}
      {visible.map((s, i) => {
        const anchor = anchorOf(s)
        const paragraph = paragraphLabel(edition, s.paragraphId)
        return (
          <article
            className="desk-source-row"
            key={JSON.stringify([run?.id, edition.number, s.sourceId, s.page, s.paragraphId, i])}
          >
            <div className="desk-line">
              <button className="text-btn" onClick={() => read(s.page, anchor, s.sourceId)}>
                <BookOpen />
                {tr('第 {page} 页 · {label}').replace('{page}', String(s.page)).replace('{label}', s.label)}
              </button>
              <div className="desk-line">
                {!!paragraph && (
                  <button className="text-btn" onClick={() => setFilter(s.paragraphId!)}>
                    {paragraph}
                  </button>
                )}
                {s.relation && <b data-relation={s.relation}>{tr(relations[s.relation])}</b>}
              </div>
            </div>
            <p className="desk-quote">
              {anchor ? (
                <>
                  {s.before}
                  <mark>{s.quote}</mark>
                  {s.after}
                </>
              ) : (
                s.quote
              )}
            </p>
            {s.reason && <p>{s.reason}</p>}
            <small
              title={
                tr('来源版 {version}').replace('{version}', s.version) +
                (s.layer ? ' · ' + tr('文字层 {layer}').replace('{layer}', s.layer) : '')
              }
            >
              {s.verified === true
                ? (s.checkedBy ?? '') + tr('已核对')
                : s.verified === false
                  ? tr('仍需核对')
                  : tr('待作者判断')}{' '}
              ·{' '}
              {anchor
                ? tr('第 {start}–{end} 字')
                    .replace('{start}', String(anchor.start + 1))
                    .replace('{end}', String(anchor.end))
                : tr('页级定位')}
              {s.printedPage ? ' ' + tr('· 印刷页码 {page}').replace('{page}', s.printedPage) : ''}{' '}
              {tr('· 来源版 {version}').replace('{version}', s.version.slice(0, 8))}
              {s.layer ? ' ' + tr('· 文字层 {layer}').replace('{layer}', s.layer.slice(0, 8)) : ''}
            </small>
            {run &&
              !!s.paragraphId &&
              visible.findIndex(
                (item) =>
                  item.paragraphId === s.paragraphId && item.sourceId === s.sourceId && item.page === s.page,
              ) === i && <OtherPassages run={run} source={s} read={read} edition={edition} />}
          </article>
        )
      })}
      {!visible.length && (
        <p className="desk-caption">
          {filter ? tr('这段正文暂无可定位的来源。') : tr('本稿暂无可定位的来源。')}
        </p>
      )}
    </section>
  )
}

export function CheckForm({
  run,
  edition,
  sources,
  read,
  save,
  cancel,
  initial,
}: {
  initial?: Evidence
  run: DeskRun
  edition: Edition
  sources: Evidence[]
  read: Read
  save: (value: Check) => void
  cancel: () => void
}) {
  const paragraphs = edition.paragraphs!
  const [id, choose] = useState(initial?.paragraphId ?? paragraphs[0].id)
  const [sid, selectSource] = useState(initial?.sourceId ?? run.sourceId)
  const grant = grants(run).find((g) => g.sourceId === sid)
  const ranges = grant?.ranges ?? []
  const [page, setPage] = useState(initial ? String(initial.page) : '')
  const [quote, setQuote] = useState(initial?.quote ?? '')
  const [offset, startAt] = useState(initial?.start != null ? String(initial.start + 1) : '')
  const [reason, explain] = useState('')
  const [relation, classify] = useState<Check['relation']>('pending')
  const validPage = includesPage(ranges, Number(page))
  const validStart = !offset || (Number.isInteger(+offset) && +offset > 0)
  const ready = validPage && validStart && quote.trim() && quote.length <= 8000 && reason.trim()
  const references = sources.filter((s) => s.paragraphId === id)
  const allowedPages = ranges
    .map(({ first, last }) =>
      first === last
        ? tr('第 {page} 页').replace('{page}', String(first))
        : tr('第 {first}–{last} 页').replace('{first}', String(first)).replace('{last}', String(last)),
    )
    .join('、')
  function useSource(s: Evidence) {
    selectSource(s.sourceId ?? run.sourceId)
    setPage(String(s.page))
    setQuote(s.quote)
    startAt(s.start != null ? String(s.start + 1) : '')
  }
  return (
    <div className="desk-subform">
      <label className="desk-field">
        {tr('底稿段落')}
        <select aria-label={tr('底稿段落')} value={id} onChange={(e) => choose(e.target.value)}>
          {paragraphs.map((p, i) => (
            <option value={p.id} key={p.id}>
              {tr('第 {index} 段').replace('{index}', String(i + 1))} · {p.text.slice(0, 42)}
            </option>
          ))}
        </select>
      </label>
      <p className="desk-quote">{paragraphs.find((p) => p.id === id)?.text}</p>
      <p className="desk-caption">
        {tr('按底稿段落核对。新增段落请先存为新版。原句相同但位置不同，可填写首字序号。')}
      </p>
      {!!references.length && (
        <div className="desk-record-pages">
          {references.map((s, i) => (
            <button key={i} className="text-btn" onClick={() => useSource(s)}>
              {run.materials?.length && run.materials.length > 1
                ? tr('材料 {number}').replace(
                    '{number}',
                    String(run.materials.findIndex((g) => g.sourceId === s.sourceId) + 1),
                  ) + ' · '
                : ''}
              {tr('填入第 {page} 页引文{index}')
                .replace('{page}', String(s.page))
                .replace('{index}', references.length > 1 ? ' ' + (i + 1) : '')}
            </button>
          ))}
        </div>
      )}
      <div className="desk-line desk-target">
        <label>
          {grants(run).length > 1 && (
            <select
              aria-label={tr('原文材料')}
              value={sid}
              onChange={(e) => {
                selectSource(e.target.value)
                setQuote('')
                setPage('')
                startAt('')
              }}
            >
              {grants(run).map((g, i) => (
                <option key={g.sourceId} value={g.sourceId}>
                  {i + 1} · {g.name}
                </option>
              ))}
            </select>
          )}
          {tr('原文页码')}
          <input
            type="number"
            min={ranges[0]?.first}
            max={ranges.at(-1)?.last}
            value={page}
            onChange={(e) => {
              setPage(e.target.value)
              startAt('')
            }}
          />
        </label>
        <label>
          {tr('首字序号')}
          <input
            type="number"
            placeholder={tr('选填')}
            min={1}
            value={offset}
            onChange={(e) => startAt(e.target.value)}
          />
        </label>
        {validPage && (
          <button className="text-btn" onClick={() => read(+page, undefined, sid)}>
            {tr('查原文')}
          </button>
        )}
      </div>
      {page && !validPage && (
        <p className="desk-caution">{tr('请选择 {pages}。').replace('{pages}', allowedPages)}</p>
      )}
      <label className="desk-field">
        {tr('核对原句')}
        <textarea
          rows={2}
          value={quote}
          maxLength={8000}
          onChange={(e) => {
            setQuote(e.target.value)
            startAt('')
          }}
          placeholder={tr('粘贴本页连续原文。正文中需标明对应页码，如 [1:3]。')}
        />
      </label>
      <label className="desk-field">
        {tr('与本段的关系')}
        <select
          aria-label={tr('与本段的关系')}
          value={relation}
          onChange={(e) => classify(e.target.value as Check['relation'])}
        >
          {Object.entries(relations).map(([key, label]) => (
            <option key={key} value={key}>
              {label}
            </option>
          ))}
        </select>
      </label>
      <label className="desk-field">
        {tr('核对理由')}
        <textarea
          rows={2}
          value={reason}
          maxLength={4000}
          onChange={(e) => explain(e.target.value)}
          placeholder={tr('这句话能说明什么？还缺哪些依据？')}
        />
      </label>
      <div className="desk-line">
        <button className="text-btn" onClick={cancel}>
          {tr('取消核对')}
        </button>
        <button
          className="secondary"
          disabled={!ready}
          onClick={() =>
            save({
              paragraphId: id,
              ...(grants(run).length > 1 ? { sourceId: sid } : {}),
              page: +page,
              quote,
              relation,
              reason: reason.trim(),
              ...(offset ? { start: +offset - 1 } : {}),
            })
          }
        >
          <Plus />
          {tr('记入本次修改')}
        </button>
      </div>
    </div>
  )
}

export function manuscriptActionLabel(action: string) {
  switch (action) {
    case 'revised':
      return tr('已修订稿件')
    case 'retained':
      return tr('保留原稿')
    case 'none':
      return tr('无稿件改动')
    case 'pending':
      return tr('待处理')
    default:
      return action
  }
}

export function IssueList({
  items,
  checks,
  change,
  read,
}: {
  items: Issue[]
  checks?: IssueCheck[]
  change?: (items: IssueCheck[]) => void
  read: Read
}) {
  const [filter, setFilter] = useState('')
  const [gaps, setGaps] = useState(false)
  if (!items.length) return null
  const pending = items.filter((item) => item.decision === pendingIssueDecision).length
  const canFilter = pending > 0 && pending < items.length
  const grouped = new Map<string, number[]>()
  const topic = (item: Issue) =>
    (item.impact?.trim() || item.question).toLocaleLowerCase().replace(/[\s，。？！、,?!]/gu, '')
  items.forEach((item, i) => {
    const key = topic(item)
    grouped.set(key, [...(grouped.get(key) ?? []), i])
  })
  const groups = [...grouped.entries()].filter(([key, rows]) => key && rows.length > 1)
  return (
    <section className="desk-rule">
      <h3>{tr('问题去向')}</h3>
      {canFilter && (
        <label className="desk-check">
          <input
            type="checkbox"
            checked={gaps}
            onChange={(e) => {
              setGaps(e.target.checked)
              setFilter('')
            }}
          />
          {tr('只看待核的')} {tr('{count} 项').replace('{count}', String(pending))}
        </label>
      )}
      {groups.length > 0 && (
        <label className="desk-field">
          {tr('按争议查看')}
          <select
            value={filter}
            onChange={(e) => {
              setFilter(e.target.value)
              setGaps(false)
            }}
          >
            <option value="">{tr('全部 {count} 条原始意见').replace('{count}', String(items.length))}</option>
            {groups.map(([key, rows]) => (
              <option key={key} value={key}>
                {tr('{text} · {count} 条')
                  .replace('{text}', items[rows[0]].impact ?? items[rows[0]].question)
                  .replace('{count}', String(rows.length))}
              </option>
            ))}
          </select>
        </label>
      )}
      {items.map((item, i) => {
        if (canFilter && gaps && item.decision !== pendingIssueDecision) return null
        if (filter && groups.some(([k]) => k === filter) && filter !== topic(item)) return null
        const index = i + 1
        const check = checks?.find((c) => c.index === index)
        const update = (value?: IssueCheck) => {
          const other = checks?.filter((c) => c.index !== index) ?? []
          change?.(value ? [...other, value] : other)
        }
        const statusParts: string[] = []
        if (typeof item.delivered === 'boolean') {
          statusParts.push(tr('送达') + '：' + (item.delivered ? tr('已送达') : tr('未送达')))
        }
        if (typeof item.answered === 'boolean') {
          statusParts.push(tr('答复') + '：' + (item.answered ? tr('已答复') : tr('未答复')))
        }
        if (item.adopted !== undefined) {
          statusParts.push(
            tr('采纳') +
              '：' +
              (item.adopted === true ? tr('已采纳') : item.adopted === false ? tr('未采纳') : tr('待决定')),
          )
        }
        if (item.manuscriptAction !== undefined) {
          statusParts.push(tr('稿件影响') + '：' + manuscriptActionLabel(item.manuscriptAction))
        }
        return (
          <div className="desk-issue" key={i}>
            {item.by && item.page && (
              <div className="desk-line">
                <button className="text-btn" onClick={() => read(item.page!, undefined, item.sourceId)}>
                  {tr('{by} · 第 {page} 页').replace('{by}', item.by).replace('{page}', String(item.page))}
                </button>
                {item.sourceNumber != null && (
                  <span className="desk-caption">
                    {tr('材料 {number}').replace('{number}', String(item.sourceNumber))}
                  </span>
                )}
              </div>
            )}
            <p>
              <b>
                {item.checkedBy && item.checkedBy + ' · '}
                {tr(item.decision)}
              </b>
              　{item.question}
            </p>
            {item.impact && (
              <p>
                {tr('影响的判断')}　{item.impact}
              </p>
            )}
            {item.check && (
              <p>
                {tr('建议核查')}　{item.check}
              </p>
            )}
            {item.quote && <p className="desk-quote">{item.quote}</p>}
            {item.condition && (
              <p>
                {tr('改判条件')}　{item.condition}
              </p>
            )}
            {item.missingEvidence && <p className="desk-caution">{tr('缺少证据')}</p>}
            {statusParts.length > 0 && <p className="desk-caption">{statusParts.join(' · ')}</p>}
            {!!item.manuscriptParagraphIds?.length && (
              <p className="desk-caption">
                {tr('关联段落')}：{item.manuscriptParagraphIds.join('、')}
              </p>
            )}
            <p className="desk-caption">{item.reason}</p>
            {change && (
              <>
                <label className="desk-check">
                  <input
                    type="checkbox"
                    checked={!!check}
                    disabled={!check && (checks?.length ?? 0) >= 100}
                    onChange={(e) =>
                      update(
                        e.target.checked ? { index, decision: pendingIssueDecision, reason: '' } : undefined,
                      )
                    }
                  />
                  {item.decision === pendingIssueDecision
                    ? tr('记录第 {index} 项的处理').replace('{index}', String(index))
                    : tr('重新判断第 {index} 项').replace('{index}', String(index))}
                </label>
                {check && (
                  <>
                    <select
                      aria-label={tr('第 {index} 项处理决定').replace('{index}', String(index))}
                      value={check.decision}
                      onChange={(e) =>
                        update({ ...check, decision: e.target.value as IssueCheck['decision'] })
                      }
                    >
                      {issueDecisions.map((decision) => (
                        <option key={decision} value={decision}>
                          {tr(decision)}
                        </option>
                      ))}
                    </select>
                    <textarea
                      aria-label={tr('第 {index} 项理由').replace('{index}', String(index))}
                      maxLength={4000}
                      rows={2}
                      value={check.reason}
                      onChange={(e) => update({ ...check, reason: e.target.value })}
                      placeholder={tr('说明改动、驳回理由或还缺的依据，引用可写作 [1:5]')}
                    />
                  </>
                )}
              </>
            )}
          </div>
        )
      })}
    </section>
  )
}
