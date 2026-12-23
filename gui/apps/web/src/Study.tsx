import { tr, useLocale } from './locale'
import { useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import {
  BookCheck,
  ChevronDown,
  Check,
  CircleAlert,
  Download,
  FileText,
  GitBranch,
  Library,
  LoaderCircle,
  MessageSquareText,
  Play,
  Square,
  Workflow,
  X,
} from 'lucide-react'
import {
  api,
  err,
  id,
  paths,
  refresh,
  saveBlob,
  url,
  useGet,
  type Notify,
  type Review,
  type Study,
  type Receipt,
} from './api'
import { pendingStudy, resolveReceipt, persistPending, getState, writeState } from './recovery'
import { Alert } from './Panels'
import { RichText } from './RichText'
import { UsageDetails } from './StudyUsage'
import { ResearchStatusBadge } from './community/ResearchStatusBadge'
import { researchStopPresentation } from './community/researchPresentation'

export function assignment(name?: string | null) {
  return name || tr('未提供')
}
export function approvalPolicyLabel(planApproval?: boolean) {
  if (planApproval === true) return tr('每步手动审批')
  if (planApproval === false) return tr('范围内自动执行')
  return tr('审批策略未知')
}
export function waitingReasonLabel(reason?: string | null) {
  switch (reason) {
    case 'plan_approval':
      return tr('等待计划批准')
    case 'reconcile_approval':
      return tr('等待汇总方案批准')
    case 'consent_approval':
      return tr('等待研究变更确认')
    case 'clarification':
      return tr('等待补充信息')
    case 'call_cap':
      return tr('已达调用上限')
    default:
      return ''
  }
}
export function objectionDispositionLabel(disposition?: string) {
  switch (disposition) {
    case 'correct':
      return tr('更正')
    case 'decline_investigation':
      return tr('不予继续调查')
    case 'supplement_evidence':
      return tr('补充证据')
    case 'reassign':
      return tr('重新分配')
    case 'escalate_author':
      return tr('提交作者决定')
    default:
      return disposition || tr('未处置')
  }
}
export function StudyPage({
  outline,
  leaveSidebar,
  multi,
  runId,
  w,
  notice,
  read,
}: {
  outline: HTMLDivElement | null
  leaveSidebar: () => void
  multi: boolean
  runId: string
  w: string
  notice: Notify
  read: (source: string, page: number) => void
}) {
  useLocale()
  const path = paths.study(runId)
  const nodes = useRef<HTMLDivElement>(null)
  const { data: run, error } = useGet<Study>(path, true, 6000)
  const [busy, set] = useState(false),
    [chosen, expand] = useState<string | null>(),
    [revise, rev] = useState(''),
    [question, answer] = useState(''),
    [stopping, stop] = useState(false)
  const recoveryKey = 'research:run:' + runId
  const [pending, hold] = useState(() => getState(recoveryKey))
  const [stale, unconfirmed] = useState(false)
  const receiptFor = (requestId: string) => api.get<Receipt>('/receipts/' + url(requestId))
  useEffect(() => {
    if (!pending) return
    let expired = false
    const check = () =>
      receiptFor(pending)
        .then((r) => {
          if (expired || r.status === 'unknown' || r.status === 'accepted') return
          writeState(recoveryKey, '')
          hold('')
          unconfirmed(false)
          if (r.status === 'completed') {
            rev('')
            answer('')
          } else notice(tr('操作未执行，请刷新后重新确认。'), true)
          void refresh(path, paths.studies(w))
        })
        .catch(() => {})
    void check()
    const timer = setInterval(check, 5000)
    return () => {
      expired = true
      clearInterval(timer)
    }
  }, [pending])
  if (!run) return error ? <Alert text={err(error)} /> : <LoaderCircle className="spin" />
  const allowed = run.allowedActions || []
  const key = run.ownerInstanceId
  const revision = run.revision
  async function act(action: string, review?: Review, text?: string) {
    if (busy || pending || !allowed.includes(action)) return
    set(true)
    const rid = id()
    try {
      await persistPending(recoveryKey, rid)
      const result = await resolveReceipt(
        rid,
        () =>
          api.post<Receipt>(path + '/commands', {
            action,
            requestId: rid,
            ownerInstanceId: key,
            revision,
            ...(text ? { text } : {}),
            ...(review ? { review } : {}),
          }),
        receiptFor,
      )
      if (result.status === 'unknown' || result.status === 'accepted') {
        hold(rid)
        unconfirmed(result.status === 'unknown')
        if (action === 'stop') stop(true)
        return
      }
      writeState(recoveryKey, '')
      if (result.status === 'rejected') throw new Error(result.error || tr('操作未能执行。请核对研究状态。'))
      if (action === 'stop') stop(true)
      if (action === 'resume') stop(false)
      rev('')
      answer('')
      notice(tr('已提交，正在核对研究状态'))
    } catch (e) {
      writeState(recoveryKey, '')
      notice(err(e), true)
    } finally {
      await refresh(path, paths.studies(w))
      set(false)
    }
  }
  async function download(artifact?: { id: string; title: string; kind: string }) {
    try {
      const file = artifact
        ? { id: artifact.id, name: artifact.title }
        : await api.post<{ id: string; name: string }>('/exports', { runId })
      const blob = await api.blob('/artifacts/' + url(file.id))
      saveBlob(blob, file.name.endsWith('.md') ? file.name : file.name + '.md')
    } catch (e) {
      notice(err(e), true)
    }
  }
  const phase = researchStopPresentation(
    run.status,
    stopping ? 'pending' : undefined,
    stopping,
    run.status === 'stopped' ? false : undefined,
  )
  const waitingLabel = waitingReasonLabel(run.waitingReason)
  const selected = chosen === undefined && multi ? run.nodes?.[0]?.id : chosen
  function focusNode(nodeId: string, index: number) {
    expand(nodeId)
    requestAnimationFrame(() => {
      const target = nodes.current?.querySelectorAll<HTMLButtonElement>('.node')[index]
      target?.focus({ preventScroll: true })
      target?.scrollIntoView({ block: 'nearest' })
    })
  }
  const relatedNode = (id: string, kind: 'task' | 'branch') => {
    const index = run.nodes.findIndex((node) =>
      kind === 'branch' ? node.id === id : node.cards.some((card) => card.id === id),
    )
    const node = run.nodes[index]
    if (!node) return <span key={id}>{id}</span>
    const label = kind === 'branch' ? node.question : node.cards.find((card) => card.id === id)?.title
    return (
      <button key={id} type="button" className="text-btn" title={id} onClick={() => focusNode(node.id, index)}>
        {label || id}
      </button>
    )
  }
  const progress = (
    <>
      {' '}
      <h3 className="section-kicker">
        <GitBranch size={16} />
        {tr('研究过程 · {count} 个节点').replace('{count}', String(run.nodes?.length || 0))}
      </h3>
      <div className="tree" ref={nodes}>
        {run.nodes?.map((n, i) => (
          <section key={n.id} style={{ marginLeft: multi ? 0 : Math.min(n.depth, 4) * 16 }}>
            <button
              className="node"
              aria-expanded={selected === n.id}
              onClick={() => expand(selected === n.id ? null : n.id)}
            >
              <span title={n.id}>{String(i + 1).padStart(2, '0')}</span>
              <strong>{n.question}</strong>
              <ResearchStatusBadge status={n.status} />
              <ChevronDown size={16} />
            </button>
            {selected === n.id && (
              <div className="node-detail">
                {n.parents.length > 0 && (
                  <small>
                    {tr('前置节点')}{' '}
                    {n.parents
                      .map((p) => run.nodes.find((a) => a.id === p)?.question || tr('未命名'))
                      .join(tr('、'))}
                  </small>
                )}
                {!!n.plans?.length && (
                  <details className="node-plans">
                    <summary>{tr('总管计划记录')}</summary>
                    {n.plans.map((p, pi) => (
                      <div className="doc" key={`${p.round}-${pi}`}>
                        <small>{tr('· 第 {round} 轮').replace('{round}', String(p.round))}</small>
                        <RichText text={p.text} />
                      </div>
                    ))}
                  </details>
                )}
                {n.cards.map((c) => (
                  <div className="doc" key={c.id}>
                    <span>{c.title}</span>
                    <small>
                      {tr('执行人 {assignee} · 第 {round} 轮 · 尝试 {attempt}')
                        .replace('{assignee}', assignment(c.assignee))
                        .replace('{round}', String(c.round))
                        .replace('{attempt}', String(c.attempt))}
                    </small>
                    <ResearchStatusBadge status={c.status} />
                    {(c.attempts?.length || 0) > 1 && (
                      <details>
                        <summary>{tr('历史')}</summary>
                        {c.attempts!.map((a) => (
                          <p key={a.generation}>
                            {tr('第 {attempt} 次 · {assignee}')
                              .replace('{attempt}', String(a.attempt))
                              .replace('{assignee}', assignment(a.assignee))}{' '}
                            <ResearchStatusBadge status={a.status} />
                          </p>
                        ))}
                      </details>
                    )}
                  </div>
                ))}
                {n.artifacts.map((a) => (
                  <button key={a.id} className="secondary" onClick={() => void download(a)}>
                    <FileText />
                    {a.title}
                    <Download />
                  </button>
                ))}
                {!n.cards.length && !n.artifacts.length && (
                  <p className="hint">{tr('此节点尚未产生任务或文件。')}</p>
                )}
              </div>
            )}
          </section>
        ))}
      </div>
    </>
  )
  return (
    <div
      className={multi ? 'study-page tile-grid scroll' : 'study-page scroll'}
      role={multi ? 'region' : undefined}
      aria-label={multi ? tr('多窗对照') : undefined}
    >
      {outline &&
        !!run.nodes?.length &&
        createPortal(
          <section className="study-map" aria-label={tr('研究分工')}>
            <h3>{tr('研究分工')}</h3>
            {run.nodes.map((node, i) => (
              <div key={node.id} style={{ paddingLeft: Math.min(node.depth, 3) * 8 }}>
                <button
                  aria-current={selected === node.id}
                  onClick={() => {
                    focusNode(node.id, i)
                    leaveSidebar()
                  }}
                >
                  <GitBranch />
                  <span>{node.question}</span>
                  <ResearchStatusBadge status={node.status} />
                </button>
                {node.cards.map((card) => (
                  <p key={card.id}>
                    <span>{card.title}</span>
                    <small>{assignment(card.assignee)}</small>
                  </p>
                ))}
              </div>
            ))}
          </section>,
          outline,
        )}
      <article className={multi ? 'tile analysis prose' : 'prose'}>
        <div className="section-kicker">
          <Workflow size={16} />
          {tr('深入研究')} <ResearchStatusBadge status={run.status} />
        </div>
        <h1>{run.question}</h1>
        <div className="row controls">
          {allowed.includes('stop') && (
            <button
              disabled={busy || !!pending || (stopping && run.status === 'stopping')}
              className="secondary"
              onClick={() => void act('stop')}
            >
              <Square />
              {run.status === 'stopping' && phase === 'pending' ? tr('正在停止') : tr('停止本次研究')}
            </button>
          )}
          {allowed.includes('resume') && !run.questions?.length && (
            <button disabled={busy} className="secondary" onClick={() => void act('resume')}>
              <Play />
              {tr('继续研究')}
            </button>
          )}
          {allowed.includes('export') && (
            <button className="secondary" disabled={busy} onClick={() => void download()}>
              <Download />
              {tr('导出报告')}
            </button>
          )}
          {run.budget && !run.budget.usage && (
            <small className="usage">
              {tr('预算占用')} {run.budget.used.toLocaleString()} tokens
            </small>
          )}
          <UsageDetails usage={run.budget?.usage} />
          <small className="usage">{approvalPolicyLabel(run.limits?.planApproval)}</small>
          {waitingLabel && <small className="usage">{waitingLabel}</small>}
        </div>
        {pending && (
          <div className="ask">
            {stale ? tr('结果待核对，未自动重发。') : tr('已受理，正在核对结果。')}{' '}
            <button
              className="secondary"
              onClick={() => {
                hold('')
                writeState(recoveryKey, '')
                stop(false)
                void refresh(path)
              }}
            >
              {tr('我已核对')}
            </button>
          </div>
        )}
        <Alert text={run.error || ''} />
        {run.questions?.length > 0 && (
          <div className="ask">
            <h3>{tr('待补充信息')}</h3>
            {run.questions.map((q) => (
              <p key={q}>{q}</p>
            ))}
            <textarea
              placeholder={tr('补充你的说明')}
              value={question}
              onChange={(e) => answer(e.target.value)}
            />
            <button
              className="primary"
              disabled={busy || !question.trim() || !allowed.includes('resume')}
              onClick={() => void act('resume', undefined, question)}
            >
              {tr('提交并继续')}
            </button>
          </div>
        )}
        {run.reviews?.map((r) => (
          <div className="ask" key={r.toolCallId}>
            <b>
              <BookCheck size={16} />{' '}
              {r.kind === 'plan'
                ? tr('确认研究计划')
                : r.kind === 'reconcile'
                  ? tr('确认汇总方案')
                  : tr('确认研究变更')}{' '}
              {tr('· 第 {round} 轮').replace('{round}', String(r.round))}
              {r.version ? ' ' + tr('· 版本 {version}').replace('{version}', r.version.slice(0, 8)) : ''}
            </b>
            <RichText text={r.summary} />
            {r.details && (
              <details>
                <summary>{tr('查看完整内容')}</summary>
                <RichText text={r.details} />
              </details>
            )}
            {revise === r.toolCallId ? (
              <form
                onSubmit={(e) => {
                  e.preventDefault()
                  const t = String(new FormData(e.currentTarget).get('text') || '').trim()
                  if (t) void act('revise', r, t)
                }}
              >
                <textarea name="text" required placeholder={tr('写下需要修改的地方')} />
                <div className="foot">
                  <button type="button" className="secondary" onClick={() => rev('')}>
                    {tr('返回')}
                  </button>
                  <button className="primary" disabled={busy}>
                    {tr('发送修改意见')}
                  </button>
                </div>
              </form>
            ) : (
              <div className="foot">
                {allowed.includes('reject') && (
                  <button className="secondary" onClick={() => void act('reject', r)} disabled={busy}>
                    {r.kind === 'consent' ? tr('拒绝') : tr('拒绝并停止')}
                  </button>
                )}
                {r.kind !== 'consent' && allowed.includes('revise') && (
                  <button className="secondary" onClick={() => rev(r.toolCallId)} disabled={busy}>
                    {tr('提出修改')}
                  </button>
                )}
                {allowed.includes('approve') && (
                  <button
                    className="primary"
                    disabled={busy || !!pending}
                    onClick={() => void act('approve', r)}
                  >
                    <Check />
                    {tr('同意并继续')}
                  </button>
                )}
              </div>
            )}
          </div>
        ))}
        {!!run.memberObjections?.length && (
          <section className="member-objections" aria-label={tr('成员异议')}>
            <h3 className="section-kicker">
              <CircleAlert size={16} />
              {tr('成员异议 · {count} 条').replace('{count}', String(run.memberObjections.length))}
            </h3>
            {run.memberObjections.map((obj) => (
              <div className="ask" key={obj.id}>
                <div className="row controls">
                  <b>{obj.by}</b>
                  <small className="usage">
                    {tr('节点 {node} · 任务 {task} · 编号 {id}')
                      .replace('{node}', obj.nodeId)
                      .replace('{task}', obj.taskId)
                      .replace('{id}', obj.id)}
                  </small>
                  {obj.late && <small className="usage">{tr('迟到反证')}</small>}
                  {obj.planRef && <small className="usage">{tr('关联计划')} · {obj.planRef}</small>}
                  {obj.demonstratedError && <small className="usage">{tr('已证错误')}</small>}
                  <small className="usage">
                    {tr('处置')}：{objectionDispositionLabel(obj.disposition)}
                  </small>
                </div>
                <p>
                  <strong>{tr('异议主张')}：</strong>
                  {obj.claim}
                </p>
                <p>
                  <strong>{tr('证据')}：</strong>
                  {obj.evidence}
                </p>
                <p>
                  <strong>{tr('影响范围')}：</strong>
                  {obj.impact}
                </p>
                <p>
                  <strong>{tr('最小核查')}：</strong>
                  {obj.minimalCheck}
                </p>
                <p>
                  <strong>{tr('改判条件')}：</strong>
                  {obj.changeCondition}
                </p>
                <p>
                  <strong>{tr('答复')}：</strong>
                  {obj.answer || tr('尚未答复')}
                </p>
                {!!obj.executedTaskIds?.length && (
                  <div className="row controls">
                    <strong>{tr('已完成的关联任务')}</strong>
                    {obj.executedTaskIds.map((id) => relatedNode(id, 'task'))}
                  </div>
                )}
                {!!obj.branchNodeIds?.length && (
                  <div className="row controls">
                    <strong>{tr('关联研究分支')}</strong>
                    {obj.branchNodeIds.map((id) => relatedNode(id, 'branch'))}
                  </div>
                )}
                <p>
                  <strong>{tr('更正记录')}：</strong>
                  {obj.correction || tr('无更正记录')}
                </p>
                <p>
                  <strong>{tr('是否已纳入稿件')}：</strong>
                  {obj.correction ? tr('未确认（仅凭更正记录不能视为已修改稿件）') : tr('未确认')}
                </p>
                {obj.reason && (
                  <p>
                    <strong>{tr('理由')}：</strong>
                    {obj.reason}
                  </p>
                )}
              </div>
            ))}
          </section>
        )}
        {!multi && progress}
        {run.report && (
          <>
            <h2>{tr('研究报告')}</h2>
            <RichText text={run.report} sources={run.sourceIds} onRead={read} />
          </>
        )}
      </article>
      {multi && <aside className="tile progress">{progress}</aside>}
    </div>
  )
}
