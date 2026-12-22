import { tr, useLocale } from '../locale'
import { useState } from 'react'
import { grants, type DeskActions, type DeskRun } from './service'
import { useCopy } from './Copies'
import { progress } from './Records'

export type Extension = {
  id: string
  by: string
  model: string
  sourceId: string
  number: number
  page: number
  question: string
  limit: number
  before: number
  version: number
  approved?: boolean
}

// Keep the canonical role identifier stable for existing plans and requests.
const coordinatorRole = '总管'
const roleName = (name: string) => (name === coordinatorRole ? tr('总管') : name)

export function Assignments({ run, actions }: { run: DeskRun; actions: DeskActions }) {
  useLocale()
  const { stages, receipts } = progress(run)
  const ext = run.extension
  const readers = [
    ...new Set(stages.filter((s) => s.kind === 'final' || s.kind === 'evidence').map((s) => s.by)),
  ]
  const documents = grants(run)
  const [by, assign] = useState<string>(coordinatorRole),
    [sid, choose] = useState(run.sourceId),
    [page, locate] = useState(String(run.first))
  const [question, edit] = useCopy('branch:' + run.id, '')
  const blocked =
    run.status === 'running' && receipts.at(-1)?.kind === 'final' && receipts.at(-1)?.status === 'reserved'
  const canAsk =
    run.nativeRunId &&
    !run.toolRequest &&
    ['running', 'stopped', 'interrupted'].includes(run.status) &&
    !blocked
  const decide = (accept: boolean) => {
    if (ext)
      void actions.send({
        action: 'decideExtension',
        runId: run.id,
        proposalId: ext.id,
        planVersion: ext.version,
        accept,
      })
  }
  return (
    <section className="desk-rule">
      <details>
        <summary>{tr('任务板 · {count} 项分工').replace('{count}', String(stages.length))}</summary>
        <ol className="assignment-list">
          {stages.map((s, i) => {
            const receipt = receipts.filter((r) => r.stageIndex === i).at(-1)
            const prior = stages[i - 1]
            const first = s.kind === 'cold' || s.kind === 'select'
            const matching = (item: { by: string; kind: string }) => item.by === s.by && item.kind === s.kind
            const finding = run.findings.filter(matching)[stages.slice(0, i).filter(matching).length]
            return (
              <li key={i}>
                <strong>
                  {s.label} · {roleName(s.by)}
                </strong>
                <span>
                  {s.status === 'completed'
                    ? tr('已交付')
                    : s.status === 'reserved'
                      ? tr('进行中')
                      : s.status === 'invalid'
                        ? tr('待重新核对')
                        : run.status === 'stopped'
                          ? tr('暂停')
                          : prior && prior.status !== 'completed'
                            ? tr('等待前一步')
                            : tr('待执行')}
                </span>
                <small>
                  {first
                    ? tr('独立取材，首稿封存')
                    : prior
                      ? tr('接续 {label}').replace('{label}', prior.label)
                      : tr('按计划开展')}
                  {s.extra ? ' · ' + s.extra.question : ''}
                  {receipt?.taskId ? ' · ' + receipt.taskId : ''}
                </small>
                {s.status === 'completed' && !first && finding?.text && <p>{finding.text}</p>}
              </li>
            )
          })}
        </ol>
      </details>
      {run.extensions?.map((item) => (
        <p key={item.id} className="desk-caption">
          {item.approved ? tr('已批准') : tr('未采用')} ·{' '}
          {tr('第 {version} 版补充要求').replace('{version}', String(item.version))} · {roleName(item.by)} ·{' '}
          {item.question}
        </p>
      ))}
      {ext ? (
        <div className="tool-confirm">
          <b>
            {tr('补充研究 · {by} · {model}')
              .replace('{by}', roleName(ext.by))
              .replace('{model}', ext.model)}
          </b>
          <p>{ext.question}</p>
          <p>
            {tr(
              '材料 {number} 第 {page} 页。沿用原授权，新增 1 步取证。总调用上限 {before} → {limit}。批准后计划更新为第 {version} 版。',
            )
              .replace('{number}', String(ext.number))
              .replace('{page}', String(ext.page))
              .replace('{before}', String(ext.before))
              .replace('{limit}', String(ext.limit))
              .replace('{version}', String(ext.version + 1))}
          </p>
          {run.status === 'running' ? (
            <p>{tr('当前请求结束后暂停，等待你的决定。')}</p>
          ) : (
            <div className="tool-row">
              <button type="button" className="secondary" onClick={() => decide(false)}>
                {tr('沿用原计划')}
              </button>
              <button type="button" className="primary" onClick={() => decide(true)}>
                {tr('批准补充取证')}
              </button>
            </div>
          )}
        </div>
      ) : (
        canAsk && (
          <details>
            <summary>{tr('追加一项研究任务')}</summary>
            <fieldset className="tool-box" disabled={actions.busy}>
              <label>
                {tr('指派成员')}
                <select value={by} onChange={(e) => assign(e.target.value)}>
                  {readers.map((r) => (
                    <option key={r} value={r}>
                      {roleName(r)}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                {tr('核查材料')}
                <select
                  value={sid}
                  onChange={(e) => {
                    choose(e.target.value)
                    locate(String(documents.find((d) => d.sourceId === e.target.value)?.ranges[0].first ?? 1))
                  }}
                >
                  {documents.map((m, i) => (
                    <option key={m.sourceId} value={m.sourceId}>
                      {i + 1} · {m.name || m.sourceId}
                    </option>
                  ))}
                </select>
              </label>
              <label>
                {tr('授权文件页')}
                <input type="number" min={1} value={page} onChange={(e) => locate(e.target.value)} />
              </label>
              <label>
                {tr('补充取证要求')}
                <textarea value={question} maxLength={1000} onChange={(e) => edit(e.target.value)} />
              </label>
              <button
                type="button"
                className="secondary"
                disabled={!question.trim() || !page}
                onClick={() =>
                  void actions
                    .send({
                      action: 'proposeExtension',
                      runId: run.id,
                      planVersion: run.planVersion!,
                      by,
                      sourceId: sid,
                      page: Number(page),
                      question,
                    })
                    .then((next) => {
                      if (next) edit('')
                    })
                }
              >
                {tr('查看计划和用量变化')}
              </button>
            </fieldset>
          </details>
        )
      )}
    </section>
  )
}
