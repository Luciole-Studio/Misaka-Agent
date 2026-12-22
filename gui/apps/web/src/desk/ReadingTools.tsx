import { tr, useLocale } from '../locale'
import { useState } from 'react'
import { api, err, url, useGet, type Material, type Page } from '../api'
import { useCopy } from './Copies'

type Hits = { hits: { page: number; excerpt: string }[]; next: number | null }
export function ReadingTools({
  w,
  doc,
  page,
  go,
  others,
  text,
}: {
  w: string
  doc: Material
  page: number
  go: (n: number) => void
  others: Material[]
  text: string
}) {
  useLocale()
  const [bookmarks, setMarks] = useCopy<number[]>('bookmarks:' + doc.id, [])
  const [term, type] = useState('')
  const [finding, setFinding] = useState(false)
  const [hits, setHits] = useState<Hits>()
  const [error, fail] = useState('')
  const [sid, select] = useState('')
  const [otherPage, move] = useState(1)
  const peer = others.find((d) => d.id === sid && d.id !== doc.id)
  const peerPage = useGet<Page>(
    '/sources/' + url(sid) + '/pages/' + otherPage + '?workspaceId=' + url(w),
    !!peer,
  )
  async function find(start = 1) {
    setFinding(true)
    fail('')
    try {
      const next = await api.post<Hits>('/workspaces/' + url(w) + '/find', {
        sourceId: doc.id,
        query: term.trim(),
        start,
      })
      setHits({ hits: [...(start === 1 ? [] : (hits?.hits ?? [])), ...next.hits], next: next.next })
    } catch (e) {
      fail(err(e))
    } finally {
      setFinding(false)
    }
  }
  return (
    <>
      <div className="desk-line browse-tools">
        <button
          className="text-btn"
          aria-pressed={bookmarks.includes(page)}
          onClick={() =>
            setMarks((old) =>
              old.includes(page) ? old.filter((n) => n !== page) : [...old, page].sort((a, b) => a - b),
            )
          }
        >
          {bookmarks.includes(page) ? tr('已加书签') : tr('加书签')}
        </button>
        {!!bookmarks.length && (
          <select aria-label={tr('书签')} value="" onChange={(e) => go(+e.target.value)}>
            <option value="" disabled>
              {tr('我的书签')}
            </option>
            {bookmarks.map((n) => (
              <option value={n} key={n}>
                {tr('第 {page} 页').replace('{page}', String(n))}
              </option>
            ))}
          </select>
        )}
        {others.length > 1 && (
          <select
            aria-label={tr('并排对读')}
            value={sid}
            onChange={(e) => {
              select(e.target.value)
              move(1)
            }}
          >
            <option value="">{tr('并排对读')}</option>
            {others
              .filter((d) => d.id !== doc.id)
              .map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name}
                </option>
              ))}
          </select>
        )}
        <details>
          <summary>{tr('查找全文')}</summary>
          <form
            className="desk-line"
            onSubmit={(e) => {
              e.preventDefault()
              void find()
            }}
          >
            <input
              aria-label={tr('全文关键词')}
              type="search"
              maxLength={128}
              disabled={finding}
              value={term}
              onChange={(e) => {
                type(e.target.value)
                setHits(undefined)
              }}
            />
            <button className="secondary" disabled={!term.trim() || finding}>
              {tr('本机查找')}
            </button>
          </form>
          {error && <p role="alert">{error}</p>}
          {hits && (
            <p className="desk-caption">
              {tr(hits.next ? '已找到 {count} 页，还有未检索的页' : '已找到 {count} 页').replace(
                '{count}',
                String(hits.hits.length),
              )}
              {tr('。本机检索不会将文字交给模型。')}
            </p>
          )}
          <div className="book-hits">
            {hits?.hits.map((hit) => (
              <button key={hit.page} onClick={() => go(hit.page)}>
                {tr('第 {page} 页').replace('{page}', String(hit.page))}　{hit.excerpt}
              </button>
            ))}
          </div>
          {hits?.next && (
            <button className="text-btn" disabled={finding} onClick={() => find(hits.next!)}>
              {tr('继续查找')}
            </button>
          )}
        </details>
      </div>
      {peer && (
        <div className="two-books">
          <article>
            <b>
              {doc.name} · {page}
            </b>
            <p>{text}</p>
          </article>
          <article>
            <b>{peer.name}</b>
            <div className="desk-line">
              <button disabled={otherPage <= 1} onClick={() => move(otherPage - 1)}>
                {tr('前页')}
              </button>
              {otherPage} / {peer.pages}
              <button disabled={otherPage >= peer.pages} onClick={() => move(otherPage + 1)}>
                {tr('后页')}
              </button>
              <button onClick={() => select('')}>{tr('结束对读')}</button>
            </div>
            <p>{peerPage.data?.text || (peerPage.error ? err(peerPage.error) : tr('暂无文字层'))}</p>
          </article>
        </div>
      )}
    </>
  )
}
