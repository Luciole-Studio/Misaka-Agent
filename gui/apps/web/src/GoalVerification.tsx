import { useEffect, useMemo, useState } from 'react'
import { AlertTriangle, LoaderCircle, RefreshCw, ShieldCheck } from 'lucide-react'
import { Alert } from './Panels'
import { api, err, useGet } from './api'
import { deskPath, statuses, type DeskRun, type DeskState } from './desk/service'
import { tr } from './locale'
import { credentialInDraft } from './recovery'
import {
  evaluateStudyForVerification,
  formatVerifiedAnswer,
  getVerificationItems,
  type Goal,
} from './goalHelpers'

type EditionBase = { runId: string; edition: number }

export function GoalVerification({
  w,
  goal,
  blocked,
  disabled,
  draftStale,
  onSyncGoal,
  onCancel,
  onVerify,
}: {
  w: string
  goal: Goal
  blocked: string[]
  disabled: boolean
  draftStale: boolean
  onSyncGoal: () => void
  onCancel: () => void
  onVerify: (payload: { runId: string; edition: number; item: string; reason: string }) => Promise<boolean>
}) {
  const path = deskPath(w)
  const desk = useGet<DeskState>(path, !!w && goal.runIds.length > 0, 5000)

  const [selectedRunId, setSelectedRunId] = useState<string>(() => goal.runIds.at(-1) ?? '')
  const [editionBase, setEditionBase] = useState<EditionBase | null>(null)
  const [selectedItem, setSelectedItem] = useState<string>(() => {
    const items = getVerificationItems(goal)
    return (
      items.find((entry) => Array.isArray(goal.pendingItems) && goal.pendingItems.includes(entry.value))
        ?.value ??
      items[0]?.value ??
      ''
    )
  })
  const [reason, setReason] = useState('')
  const [checking, setChecking] = useState(false)
  const [localError, setLocalError] = useState('')

  const verificationItems = useMemo(() => getVerificationItems(goal), [goal])

  const associatedRuns = useMemo(() => {
    const allowedIds = new Set(goal.runIds ?? [])
    return (desk.data?.runs ?? []).filter((r) => allowedIds.has(r.id))
  }, [desk.data?.runs, goal.runIds])

  const localOnlyIds = useMemo(() => {
    const ids = new Set(blocked)
    for (const sid of desk.data?.localOnly ?? []) ids.add(sid)
    return ids
  }, [blocked, desk.data?.localOnly])

  const selectedRun: DeskRun | null = useMemo(() => {
    if (!selectedRunId) return null
    return associatedRuns.find((r) => r.id === selectedRunId) ?? null
  }, [associatedRuns, selectedRunId])

  const evaluation = useMemo(() => {
    if (!selectedRun) return null
    return evaluateStudyForVerification(selectedRun, localOnlyIds)
  }, [selectedRun, localOnlyIds])

  // Record initial edition baseline once the selected study loads; never silently advance it.
  useEffect(() => {
    if (!selectedRun || !evaluation?.latestEdition) return
    setEditionBase((prev) => {
      if (prev && prev.runId === selectedRun.id) return prev
      return { runId: selectedRun.id, edition: evaluation.latestEdition!.number }
    })
  }, [selectedRun, evaluation?.latestEdition])

  const manuscriptStale =
    !!editionBase &&
    editionBase.runId === selectedRunId &&
    (!selectedRun || !evaluation?.latestEdition || evaluation.latestEdition.number !== editionBase.edition)

  const selectedItemValid =
    verificationItems.length === 0
      ? selectedItem === ''
      : verificationItems.some((entry) => entry.value === selectedItem)
  const trimmedReason = reason.trim()
  const reasonHasCredential = trimmedReason ? credentialInDraft(trimmedReason) : false
  const hasEdition = !!evaluation?.latestEdition && evaluation.latestEdition.number > 0

  const canSubmit =
    !disabled &&
    !checking &&
    !draftStale &&
    !manuscriptStale &&
    !desk.isError &&
    !!editionBase &&
    !!selectedRun &&
    !!evaluation?.eligible &&
    hasEdition &&
    selectedItemValid &&
    trimmedReason.length > 0 &&
    !reasonHasCredential

  function handleSelectRun(nextRunId: string) {
    setReason('')
    setSelectedRunId(nextRunId)
    setLocalError('')
    const found = associatedRuns.find((r) => r.id === nextRunId)
    const nextEval = found ? evaluateStudyForVerification(found, localOnlyIds) : null
    setEditionBase(
      nextEval?.latestEdition ? { runId: nextRunId, edition: nextEval.latestEdition.number } : null,
    )
  }

  function handleSyncManuscript() {
    setReason('')
    setLocalError('')
    if (!selectedRun || !evaluation?.latestEdition) {
      setEditionBase(null)
      return
    }
    setEditionBase({ runId: selectedRun.id, edition: evaluation.latestEdition.number })
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault()
    if (!canSubmit || !selectedRun || !evaluation?.latestEdition) return
    setLocalError('')
    setChecking(true)
    try {
      const latestDesk = await api.get<DeskState>(path)
      const latestRun = (latestDesk.runs ?? []).find(
        (r) => r.id === selectedRun.id && goal.runIds.includes(r.id),
      )
      if (!latestRun) {
        setLocalError(tr('所选关联研究已不存在或不再属于该目标，请刷新核对。'))
        void desk.refetch()
        return
      }
      const latestLocalIds = new Set(blocked)
      for (const sid of latestDesk.localOnly ?? []) latestLocalIds.add(sid)
      const latestEval = evaluateStudyForVerification(latestRun, latestLocalIds)
      if (!latestEval.latestEdition || latestEval.latestEdition.number !== editionBase?.edition) {
        setLocalError(tr('稿件版本已更新，请先采用最新版本后再核验。'))
        void desk.refetch()
        return
      }
      if (!latestEval.eligible) {
        setLocalError(latestEval.issues.join(' '))
        void desk.refetch()
        return
      }
      const ok = await onVerify({
        runId: latestRun.id,
        edition: latestEval.latestEdition.number,
        item: selectedItem,
        reason: trimmedReason,
      })
      if (ok) {
        setReason('')
      }
    } catch (e) {
      setLocalError(err(e))
    } finally {
      setChecking(false)
    }
  }

  return (
    <form onSubmit={(e) => void handleSubmit(e)} className="service-current goal-form">
      <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
        <h3>
          <ShieldCheck size={16} /> {tr('核验目标')}
        </h3>
        <button
          type="button"
          className="secondary"
          disabled={desk.isFetching || checking}
          onClick={() => void desk.refetch()}
        >
          {desk.isFetching ? <LoaderCircle className="spin" size={16} /> : <RefreshCw size={16} />}
          {tr('刷新研究')}
        </button>
      </div>

      <p className="hint">
        {tr('请选择一项关联研究及对应条款，并填写人工核验理由。不会自动提交、采纳或调用模型。')}
      </p>

      {draftStale && (
        <div role="alert" className="error">
          <AlertTriangle size={16} /> <span>{tr('目标版本已更新，请先采用最新版本。')}</span>{' '}
          <button type="button" className="text-btn" onClick={onSyncGoal}>
            {tr('重新核对最新版')}
          </button>
        </div>
      )}

      {manuscriptStale && (
        <div role="alert" className="error">
          <AlertTriangle size={16} /> <span>{tr('稿件版本已更新，请先核对最新稿件后再核验。')}</span>{' '}
          <button type="button" className="text-btn" onClick={handleSyncManuscript}>
            {tr('重新核对最新版')}
          </button>
        </div>
      )}

      {desk.isError && <Alert text={err(desk.error)} />}
      {localError && <Alert text={localError} />}

      {!!goal.verifiedAnswers?.length && (
        <div aria-label={tr('已核验的回答')} className="explain">
          <strong>{tr('已核验的回答')}</strong>
          <ul>
            {goal.verifiedAnswers.map((entry, idx) => {
              const formatted = formatVerifiedAnswer(entry)
              return (
                <li key={`${formatted.id}-${idx}`}>
                  <span>{formatted.id}</span>
                  {formatted.artifactId ? ` · ${tr('产出')}：${formatted.artifactId}` : ''}
                  {formatted.basis ? ` · ${tr('依据')}：${formatted.basis}` : ''}
                </li>
              )
            })}
          </ul>
        </div>
      )}

      <fieldset disabled={disabled || checking}>
        {goal.runIds.length === 0 ? (
          <p className="hint">{tr('当前目标暂无关联研究，无法执行核验。')}</p>
        ) : (
          <label>
            {tr('选择关联研究')}
            <select value={selectedRunId} onChange={(e) => handleSelectRun(e.target.value)}>
              {goal.runIds.map((rid) => {
                const found = associatedRuns.find((r) => r.id === rid)
                const label = found
                  ? `${rid} · ${tr(statuses[found.status] ?? found.status)}`
                  : `${rid} · ${tr('未找到')}`
                return (
                  <option key={rid} value={rid}>
                    {label}
                  </option>
                )
              })}
            </select>
          </label>
        )}

        {desk.isLoading && !desk.data && (
          <p className="hint">
            <LoaderCircle className="spin" size={16} /> {tr('正在加载关联研究…')}
          </p>
        )}

        {selectedRun && evaluation && (
          <div className="explain" aria-label={tr('稿件核对')}>
            <p>
              <strong>{tr('最新稿件版本')}</strong>：
              {evaluation.latestEdition ? `v${evaluation.latestEdition.number}` : tr('无可用版本')}
              {' · '}
              {tr(statuses[selectedRun.status] ?? selectedRun.status)}
            </p>

            {evaluation.issues.length > 0 && (
              <ul className="error" aria-label={tr('研究不可核验原因')}>
                {evaluation.issues.map((issue, idx) => (
                  <li key={idx}>{issue}</li>
                ))}
              </ul>
            )}

            {evaluation.requiresReview && (
              <p className="desk-caution">
                {tr('本次核验可以留档。请到关联研究核对待办事项，再对最新版稿件逐条验收。')}
              </p>
            )}
            {evaluation.latestEdition && (
              <div>
                <strong>{tr('稿件正文')}</strong>
                <pre style={{ whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
                  {evaluation.latestEdition.body}
                </pre>
              </div>
            )}

            <div>
              <strong>{tr('来源引用')}</strong>
              {evaluation.sources.length === 0 ? (
                <p className="hint">{tr('无来源引用。')}</p>
              ) : (
                <ul>
                  {evaluation.sources.map((src, idx) => (
                    <li key={`${src.label}-${src.page}-${idx}`}>
                      <strong>{src.label}</strong>
                      {src.page ? ` (${tr('第 {page} 页').replace('{page}', String(src.page))})` : ''}
                      {src.version ? ` · ${src.version}` : ''}
                      {src.quote ? ` — ${src.quote}` : ''}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        )}

        <div>
          <strong>{tr('选择核验条款')}</strong>
          {verificationItems.length === 0 ? (
            <p className="hint">{tr('未设置分项要求，请核对整份稿件。')}</p>
          ) : (
            <div className="doclist" role="radiogroup" aria-label={tr('核验条款')}>
              {verificationItems.map((entry, idx) => (
                <label className="doc row" key={`${entry.kind}-${idx}`} style={{ gap: 8 }}>
                  <input
                    type="radio"
                    name="verify-item"
                    value={entry.value}
                    checked={selectedItem === entry.value}
                    onChange={() => {
                      setReason('')
                      setSelectedItem(entry.value)
                    }}
                  />
                  <span>
                    {entry.value}{' '}
                    <small className="hint">
                      ({entry.kind === 'acceptance' ? tr('验收标准') : tr('必答项')})
                    </small>
                  </span>
                </label>
              ))}
            </div>
          )}
        </div>

        <label>
          {tr('核验理由（必填）')}
          <textarea
            rows={3}
            maxLength={1000}
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder={tr('请填写人工核验依据和理由')}
          />
        </label>
        {reasonHasCredential && <Alert text={tr('草稿里可能有密钥。请移除后再继续。')} />}

        <div className="foot">
          <button type="button" className="secondary" onClick={onCancel}>
            {tr('取消')}
          </button>
          <button type="submit" className="primary" disabled={!canSubmit}>
            {checking ? tr('核对中…') : tr('提交核验')}
          </button>
        </div>
      </fieldset>
    </form>
  )
}
