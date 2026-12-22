import { tr } from '../locale'
import { useState } from 'react'
import { ListChecks } from 'lucide-react'
import { type Material } from '../api'
import { statuses, grants, type DeskRun } from './service'

// Keep canonical Chinese prompts stable for legacy record matching and existing requests.
const modeOrder = ['overview', 'argument', 'assumptions', 'perspective', 'compare', 'paraphrase', 'reread', 'questions'] as const
const modeLabels: Record<string, string> = {
  overview: '快速了解',
  argument: '梳理论证',
  assumptions: '追问前提',
  perspective: '换角度',
  compare: '对照',
  paraphrase: '转译',
  reread: '重读',
  questions: '继续提问',
}
const modePrompts: Record<string, string> = {
  overview: '概括本页回应的核心问题、结论和适用范围，逐项注明出处。',
  argument: '以主张、前提、支持原句和推理缺口重建论证。',
  assumptions: '指出本页没有明说的前提，说明哪些解释仍需额外证据。',
  perspective: '从材料未充分记录的人群或立场出发，提出另一种可检验的解释。',
  compare: '对照两份材料的口径和结论，列出共同点、冲突及各自页码。',
  paraphrase: '将原文转述为现代汉语，保留关键术语和限定，列出有争议的译法和理由。',
  reread: '重新核对上下文和页下注，列出足以改变先前判断的反例。',
  questions: '从仍然缺少证据的内容中提炼一个可查证的问题，指出应当补查的线索。',
}
const modeLabel = (id: string) => tr(modeLabels[id])
export type ReadPlan = (question: string, other?: { id: string; page: number }) => void
type Props = {
  start: ReadPlan
  doc: Material
  page: number
  documents: Material[]
  runs: DeskRun[]
  openRun: (id: string) => void
  blocked: string[]
  configured: boolean
}
export function ReadActions({ start, doc, page, documents, runs, openRun, blocked, configured }: Props) {
  const [choice, pick] = useState(0),
    [sid, select] = useState(''),
    [at, move] = useState(1)
  const mode = modeOrder[choice]
  const name = modeLabels[mode]
  const task = modePrompts[mode]
  const compare = mode === 'compare'
  const available = documents.filter((other) => other.id !== doc.id && !blocked.includes(other.id))
  const peer = available.find((other) => other.id === sid)
  const eligible = !compare || (peer && Number.isInteger(at) && at > 0 && at <= peer.pages)
  // Only the legacy service used title-prefixed prompts as a record of a reading.
  const results = runs.filter(
    (run) =>
      !run.practice &&
      grants(run).some((source) => source.sourceId === doc.id) &&
      modeOrder.some((id) => run.question.startsWith('【' + modeLabels[id] + '】')),
  )
  return (
    <details className="read-actions">
      <summary>
        <ListChecks size={15} /> {tr('选择读法')}
        {results.length ? ' ' + tr('· {count} 次记录').replace('{count}', String(results.length)) : ''}
      </summary>
      <div className="desk-line">
        <select aria-label={tr('本页读法')} value={choice} onChange={(e) => pick(+e.target.value)}>
          {modeOrder.map((id, i) => (
            <option key={id} value={i}>
              {modeLabel(id)}
            </option>
          ))}
        </select>
        <span className="desk-caption">
          {tr('材料 {number} · 第 {page} 页')
            .replace('{number}', '1')
            .replace('{page}', String(page))}
        </span>
      </div>
      <p>{tr(task)}</p>
      {compare && (
        <div className="desk-line">
          <select
            aria-label={tr('选择对照材料')}
            value={sid}
            onChange={(e) => {
              select(e.target.value)
              move(1)
            }}
          >
            <option value="">{tr('选择另一份材料')}</option>
            {available.map((m, i) => (
              <option key={m.id} value={m.id}>
                {tr('{number} · {name}（{pages} 页）')
                  .replace('{number}', String(i + 1))
                  .replace('{name}', m.name)
                  .replace('{pages}', String(m.pages))}
              </option>
            ))}
          </select>
          {peer && (
            <label>
              {tr('文件页')}
              <input
                aria-label={tr('对照材料文件页')}
                type="number"
                min={1}
                max={peer.pages}
                value={at || ''}
                onChange={(e) => move(+e.target.value)}
              />
            </label>
          )}
        </div>
      )}
      <p className="desk-caption">
        {blocked.includes(doc.id)
          ? tr('本材料仅本机阅读，可继续查阅记录。')
          : !configured
            ? tr('需要先接入模型。在原文中仍可写私注和划线。')
            : tr('新计划只带入上述页码，不含私人批注。核对计划并批准后才会调用模型。')}
      </p>
      <button
        className="secondary"
        disabled={!eligible || !configured || blocked.includes(doc.id)}
        onClick={() =>
          start('【' + name + '】' + task, compare && peer ? { id: peer.id, page: at } : undefined)
        }
      >
        {tr('用读法拟定研究计划')}
      </button>
      {results.map((r) => (
        <p key={r.id}>
          <button className="text-btn" onClick={() => openRun(r.id)}>
            {tr(statuses[r.status])} · {r.question.slice(0, 26)} · {tr('{count} 版').replace('{count}', String(r.versions.length))}
          </button>
        </p>
      ))}
    </details>
  )
}
