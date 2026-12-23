import { tr, useLocale } from '../locale'
import type { Material } from '../api'
import { type Grant, type PageRange, pageList } from './service'

export function acceptable(grant: Grant, doc?: Material) {
  return (
    !!doc &&
    grant.ranges.length > 0 &&
    grant.ranges.length <= 32 &&
    grant.ranges.every(
      ({ first, last }, i) =>
        Number.isInteger(first) &&
        Number.isInteger(last) &&
        first > (grant.ranges[i - 1]?.last ?? 0) &&
        last >= first &&
        last <= doc.pages,
    )
  )
}
export const size = (ranges: PageRange[]) => ranges.reduce((n, r) => n + r.last - r.first + 1, 0)

export function Materials({
  docs,
  primary,
  other,
  blocked,
  change,
  read,
}: {
  docs: Material[]
  primary: Material
  other: Grant[]
  blocked: string[]
  change: (next: Grant[]) => void
  read: (page: number, source?: string) => void
}) {
  useLocale()
  function revise(g: Grant, ranges: PageRange[]) {
    change(other.map((item) => (item === g ? { ...g, ranges } : item)))
  }
  return (
    <section className="desk-rule material-groups">
      <div className="desk-line">
        <h3>{tr('对照材料 · {count} / 12').replace('{count}', String(other.length + 1))}</h3>
        <span className="grow" />
        <select
          aria-label={tr('添加对照材料')}
          value=""
          disabled={other.length >= 11}
          onChange={(event) => {
            const item = docs.find((d) => d.id === event.target.value)
            if (item) change([...other, { sourceId: item.id, ranges: [{ first: 1, last: item.pages }] }])
          }}
        >
          <option value="">{tr('＋ 添加材料')}</option>
          {docs
            .filter((d) => d.id !== primary.id && !other.some((g) => g.sourceId === d.id))
            .map((d) => (
              <option key={d.id} value={d.id} disabled={blocked.includes(d.id)}>
                {d.name}
                {blocked.includes(d.id) ? ' ' + tr('· 仅本机') : ''}
              </option>
            ))}
        </select>
      </div>
      {other.map((g, i) => {
        const doc = docs.find((d) => d.id === g.sourceId)
        const denied = blocked.includes(g.sourceId)
        return (
          <div className="desk-pick" key={g.sourceId}>
            <div className="desk-line">
              <b>
                {tr('材料')} {i + 2} · {doc?.name ?? tr('未找到该材料')}
              </b>
              <span className="grow" />
              <button className="text-btn" onClick={() => change(other.filter((x) => x !== g))}>
                {tr('移出计划')}
              </button>
            </div>
            {denied ? (
              <p className="desk-caution">{tr('仅本机阅读，请先移出计划。')}</p>
            ) : (
              doc && (
                <>
                  {g.ranges.map((range, j) => (
                    <div className="desk-line desk-range" key={j}>
                      {(['first', 'last'] as const).map((field) => (
                        <label key={field}>
                          {field === 'first' ? tr('起始页') : tr('结束页')}
                          <input
                            type="number"
                            min={1}
                            max={doc.pages}
                            value={range[field] || ''}
                            aria-label={tr(
                              field === 'first'
                                ? '材料 {number} 第 {index} 段起始页'
                                : '材料 {number} 第 {index} 段结束页',
                            )
                              .replace('{number}', String(i + 2))
                              .replace('{index}', String(j + 1))}
                            onChange={(e) =>
                              revise(
                                g,
                                g.ranges.map((r, k) => (k === j ? { ...r, [field]: +e.target.value } : r)),
                              )
                            }
                          />
                        </label>
                      ))}
                      {g.ranges.length > 1 && (
                        <button
                          className="text-btn"
                          onClick={() =>
                            revise(
                              g,
                              g.ranges.filter((x) => x !== range),
                            )
                          }
                        >
                          {tr('移除页段')}
                        </button>
                      )}
                      <button
                        className="text-btn"
                        disabled={!acceptable(g, doc)}
                        onClick={() => read(range.first, g.sourceId)}
                      >
                        {tr('查看原文')}
                      </button>
                    </div>
                  ))}
                  <div className="desk-line">
                    <small>
                      {tr('{pages} 页').replace('{pages}', String(doc.pages))} ·{' '}
                      {acceptable(g, doc) ? pageList(g.ranges) : tr('请核对页码和顺序')}
                    </small>
                    {g.ranges.length < 32 && g.ranges.at(-1)!.last < doc.pages && (
                      <button
                        className="text-btn"
                        onClick={() =>
                          revise(g, [...g.ranges, { first: g.ranges.at(-1)!.last + 1, last: doc.pages }])
                        }
                      >
                        {tr('添加页段')}
                      </button>
                    )}
                  </div>
                </>
              )
            )}
          </div>
        )
      })}
    </section>
  )
}
