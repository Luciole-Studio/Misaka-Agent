import { useState } from 'react'
import { Pause, Play, Square, Target } from 'lucide-react'
import { api, err, id, refresh, url, type Notify } from './api'
import { goalEventLabel, type Goal } from './goalHelpers'
import { tr, useLocale } from './locale'

const ACTIVE_STATUSES = new Set<Goal['status']>(['running', 'paused', 'waiting_decision', 'blocked'])

function statusLabel(status: Goal['status']): string {
  switch (status) {
    case 'running':
      return tr('运行中')
    case 'paused':
      return tr('已暂停')
    case 'waiting_decision':
      return tr('待决策')
    case 'blocked':
      return tr('已阻塞')
    case 'stopped':
      return tr('已停止')
    case 'achieved':
      return tr('已达成')
    case 'bounded_closeout':
      return tr('有据收束')
  }
}

export function GoalStatusBar({
  w,
  goal,
  onOpen,
  notice,
}: {
  w: string
  goal?: Goal | null
  onOpen: (goalId: string) => void
  notice: Notify
}) {
  useLocale()
  const [busy, setBusy] = useState(false)
  if (!goal || !ACTIVE_STATUSES.has(goal.status)) return null

  const endpoint = '/goals?workspaceId=' + url(w)
  const canPause = goal.status === 'running'
  const canResume = goal.status === 'paused'
  const canStop = goal.status === 'running' || goal.status === 'paused' || goal.status === 'waiting_decision'
  const detail = goal.blocker
    ? goalEventLabel(goal.blocker)
    : goal.nextStep
      ? goal.nextStep
      : ''

  async function runAction(action: 'pause' | 'resume' | 'stop') {
    if (!goal || busy) return
    setBusy(true)
    try {
      await api.post<Goal>('/goals/' + url(goal.id) + '/commands', {
        action,
        requestId: id(),
        expectedVersion: goal.version,
        expectedAuthVersion: goal.authVersion,
      })
      await refresh(endpoint)
    } catch (e) {
      notice(err(e), true)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className={'goal-status-bar status-' + goal.status} role="status" aria-label={tr('当前持续目标')}>
      <span className="goal-status-dot" aria-hidden="true" />
      <Target size={14} aria-hidden="true" />
      <span className="goal-status-badge">{statusLabel(goal.status)}</span>
      <span className="goal-status-title" title={goal.objective}>
        {goal.objective}
      </span>
      <span className="goal-status-meta">
        {goal.budgetSpent}/{goal.budgetCap}
        {detail ? ' · ' + detail : ''}
      </span>
      <div className="grow" />
      {canPause && (
        <button
          className="text-btn"
          disabled={busy}
          onClick={() => void runAction('pause')}
          aria-label={tr('暂停目标')}
        >
          <Pause size={13} />
          {tr('暂停')}
        </button>
      )}
      {canResume && (
        <button
          className="text-btn"
          disabled={busy}
          onClick={() => void runAction('resume')}
          aria-label={tr('继续目标')}
        >
          <Play size={13} />
          {tr('继续')}
        </button>
      )}
      {canStop && (
        <button
          className="text-btn"
          disabled={busy}
          onClick={() => void runAction('stop')}
          aria-label={tr('停止目标')}
        >
          <Square size={12} />
          {tr('停止')}
        </button>
      )}
      <button className="secondary" onClick={() => onOpen(goal.id)}>
        {tr('查看详情')}
      </button>
    </div>
  )
}
