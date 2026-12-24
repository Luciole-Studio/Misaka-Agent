import type { Material, Study } from './api'
import {
  canConfirmGoal,
  canVerifyGoal,
  formatSummaryValue,
  formatUnixTime,
  formatVerifiedAnswer,
  goalEventLabel,
  hasUnknownReceipts,
  type Goal,
  type GoalStatus,
} from './goalHelpers'
import { tr } from './locale'
import { Alert } from './Panels'
import { approvalPolicyLabel, waitingReasonLabel } from './Study'
import { UsageDetails } from './StudyUsage'

export type GoalPromptAction = 'pause' | 'resume' | 'stop' | 'revoke' | 'clear'

export interface GoalDetailViewProps {
  activeGoal: Goal
  docs: Material[]
  statusLabels: Record<GoalStatus, string>
  actionLabels: Record<GoalPromptAction, string>
  availableActions: GoalPromptAction[]
  mutationsDisabled: boolean
  nativeStudyMismatchOrError: boolean
  validNativeStudy?: Study | null
  latestNativeRunId?: string | null
  onOpenEdit: (goal: Goal) => void
  onOpenConfirm: (goal: Goal) => void
  onOpenVerify: (goal: Goal) => void
  onPromptAction: (action: GoalPromptAction) => void
  onOpenRun: (runId: string) => void
  onOpenStudy?: (runId: string) => void
}

export function GoalDetailView({
  activeGoal,
  docs,
  statusLabels,
  actionLabels,
  availableActions,
  mutationsDisabled,
  nativeStudyMismatchOrError,
  validNativeStudy,
  latestNativeRunId,
  onOpenEdit,
  onOpenConfirm,
  onOpenVerify,
  onPromptAction,
  onOpenRun,
  onOpenStudy,
}: GoalDetailViewProps) {
  return (
    <section aria-label={tr('目标详情')} className="service-current">
      <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
        <h3>{activeGoal.objective}</h3>
        <span className="hint">
          {statusLabels[activeGoal.status] ?? activeGoal.status}
          {activeGoal.bound ? ' · ' + tr('当前绑定') : ''}
          {' · '}
          {activeGoal.authorizationActive ? tr('授权有效') : tr('授权未激活')}
        </span>
      </div>

      <div className="row" style={{ flexWrap: 'wrap', gap: 8 }}>
        <button
          type="button"
          className="secondary"
          disabled={mutationsDisabled || ['achieved', 'bounded_closeout'].includes(activeGoal.status)}
          onClick={() => onOpenEdit(activeGoal)}
        >
          {tr('编辑目标')}
        </button>
        {canConfirmGoal(activeGoal) && (
          <button
            type="button"
            className="primary"
            disabled={mutationsDisabled}
            onClick={() => onOpenConfirm(activeGoal)}
          >
            {tr('确认授权')}
          </button>
        )}
        {canVerifyGoal(activeGoal) && (
          <button
            type="button"
            className="primary"
            disabled={mutationsDisabled}
            onClick={() => onOpenVerify(activeGoal)}
          >
            {tr('核验目标')}
          </button>
        )}
        {availableActions.map((action) => (
          <button
            key={action}
            type="button"
            className={action === 'clear' ? 'text-btn' : 'secondary'}
            disabled={mutationsDisabled}
            onClick={() => onPromptAction(action)}
          >
            {actionLabels[action]}
          </button>
        ))}
      </div>

      {activeGoal.authScope?.materials?.length || activeGoal.authScope?.engine === 'native' ? (
        <details>
          <summary>{tr('授权范围核对')}</summary>
          <p>
            {tr('调度引擎')}：
            {activeGoal.authScope.engine === 'native' ? tr('原生调度') : tr('研究台默认调度')}
            {typeof activeGoal.authScope.allowSupplement === 'boolean'
              ? ` · ${tr('定向补证')}：${activeGoal.authScope.allowSupplement ? tr('已允许') : tr('未允许')}`
              : ''}
            {activeGoal.authScope.allowCloseout === true && ` · ${tr('允许使用收尾预留')}`}
          </p>
          <p>
            {activeGoal.authScope.models.join(' · ')} · {activeGoal.authScope.tools.join(' · ')} ·{' '}
            {activeGoal.authScope.mode}
          </p>
          {Object.entries(activeGoal.authScope.memberModels ?? {}).map(([name, model]) => (
            <p key={name}>
              {name} · {model}
            </p>
          ))}
          {activeGoal.authScope.materials.map((m) => (
            <p key={m.sourceId}>
              {docs.find((d) => d.id === m.sourceId)?.name ?? m.sourceId} · {m.sourceVersion} ·{' '}
              {m.ranges.map((r) => r.first + '–' + r.last).join('、')}
              {activeGoal.authScope?.memberFirstSourceIds?.includes(m.sourceId)
                ? ` · ${tr('先交成员查阅')}`
                : ''}
            </p>
          ))}
        </details>
      ) : null}
      {activeGoal.authScope?.engine === 'native' && nativeStudyMismatchOrError && (
        <Alert text={tr('研究状态暂不可用或与当前目标不匹配。')} />
      )}
      {activeGoal.authScope?.engine === 'native' && validNativeStudy && (
        <div className="explain" aria-label={tr('原生研究审批状态')}>
          <UsageDetails usage={validNativeStudy.budget?.usage} />
          <p>
            <strong>{tr('原生调度')}</strong> · {approvalPolicyLabel(validNativeStudy.limits?.planApproval)}
            {waitingReasonLabel(validNativeStudy.waitingReason)
              ? ` · ${waitingReasonLabel(validNativeStudy.waitingReason)}`
              : ''}
          </p>
          <p className="hint">
            {tr('待处理审批')}：{validNativeStudy.reviews?.length ?? 0} · {tr('研究分支')}：
            {validNativeStudy.nodes?.length ?? 0} · {tr('成员异议')}：
            {validNativeStudy.memberObjections?.length ?? 0}
          </p>
          <p className="hint">{tr('此研究已由原生调度接管，请在原生研究视图中查看进度与执行控制。')}</p>
        </div>
      )}
      {hasUnknownReceipts(activeGoal.unknownReceipts) && (
        <Alert text={tr('此目标存在未知回执，确认授权前请先核对。')} />
      )}

      {!!activeGoal.acceptance.length && (
        <div>
          <strong>{tr('验收标准')}</strong>
          <ul>
            {activeGoal.acceptance.map((item, idx) => (
              <li key={idx}>{item}</li>
            ))}
          </ul>
        </div>
      )}

      <div className="explain">
        <p>
          {tr('调用次数')}：{activeGoal.budgetSpent} / {activeGoal.budgetCap} · {tr('剩余预算')}：
          {activeGoal.budgetRemaining}
        </p>
        {activeGoal.lastProgressAt ? (
          <p>
            {tr('最近进展')}：{formatUnixTime(activeGoal.lastProgressAt)}
            {activeGoal.lastProgressKind ? ` (${goalEventLabel(activeGoal.lastProgressKind)})` : ''}
          </p>
        ) : null}
        {activeGoal.blocker && (
          <p>
            {tr('阻塞原因')}：{goalEventLabel(activeGoal.blocker)}
          </p>
        )}
        {activeGoal.nextStep && (
          <p>
            {tr('下一步')}：{activeGoal.nextStep}
          </p>
        )}
        {activeGoal.endReason && (
          <p>
            {tr('结束原因')}：{goalEventLabel(activeGoal.endReason)}
          </p>
        )}
        {activeGoal.inFlightOnStop ? (
          <p>
            {tr('停止时在途请求')}：{formatSummaryValue(activeGoal.inFlightOnStop)}
          </p>
        ) : null}
        {formatSummaryValue(activeGoal.completedItems) ? (
          <p>
            {tr('已完成项')}：{formatSummaryValue(activeGoal.completedItems)}
          </p>
        ) : null}
        {formatSummaryValue(activeGoal.pendingItems) ? (
          <p>
            {tr('待处理项')}：{formatSummaryValue(activeGoal.pendingItems)}
          </p>
        ) : null}
        {!!activeGoal.requiredAnswers?.length && (
          <p>
            {tr('必答项')} · {activeGoal.requiredAnswers.join(' · ')}
          </p>
        )}
        {!!activeGoal.verifiedAnswers?.length && (
          <div>
            <strong>{tr('已核验的回答')}</strong>
            <ul>
              {activeGoal.verifiedAnswers.map((entry, idx) => {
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
        <details>
          <summary>{tr('运行详情')}</summary>
          <p>
            {tr('目标版本')}：v{activeGoal.version} · {tr('授权版本')}：{activeGoal.authVersion} ·{' '}
            {tr('收尾预留')}：{activeGoal.closeoutReserve}
            {typeof activeGoal.stalledRounds === 'number'
              ? ` · ${tr('停滞轮数')}：${activeGoal.stalledRounds}`
              : ''}
            {activeGoal.ownerInstanceId ? ` · ${tr('实例')}：${activeGoal.ownerInstanceId}` : ''}
          </p>
          {activeGoal.taskIds?.length > 0 && (
            <p>
              {tr('关联任务')}：{activeGoal.taskIds.join('、')}
            </p>
          )}
          {formatSummaryValue(activeGoal.evidenceVersions) ? (
            <p>
              {tr('证据版本')}：{formatSummaryValue(activeGoal.evidenceVersions)}
            </p>
          ) : null}
          {formatSummaryValue(activeGoal.manuscriptVersions) ? (
            <p>
              {tr('稿件版本')}：{formatSummaryValue(activeGoal.manuscriptVersions)}
            </p>
          ) : null}
        </details>
      </div>

      {activeGoal.runIds?.length > 0 && (
        <div>
          <strong>{tr('关联研究')}</strong>
          <div className="row" style={{ flexWrap: 'wrap', gap: 8 }}>
            {activeGoal.runIds.map((runId) => (
              <div key={runId} className="row" style={{ gap: 6 }}>
                <button type="button" className="text-btn" onClick={() => onOpenRun(runId)}>
                  {runId}
                </button>
                {activeGoal.authScope?.engine === 'native' &&
                  onOpenStudy &&
                  runId === latestNativeRunId &&
                  !!validNativeStudy && (
                    <button type="button" className="secondary" onClick={() => onOpenStudy(runId)}>
                      {tr('打开研究图')}
                    </button>
                  )}
              </div>
            ))}
          </div>
        </div>
      )}

      {activeGoal.history?.length > 0 && (
        <details>
          <summary>
            {tr('历史记录')} ({activeGoal.history.length})
          </summary>
          <ul>
            {activeGoal.history.map((entry, idx) => (
              <li key={idx}>
                <strong>{goalEventLabel(entry.event)}</strong> ({tr('授权版本')} {entry.authVersion}) —{' '}
                {entry.objective}
                {entry.acceptance?.length > 0 && <div className="hint">{entry.acceptance.join('；')}</div>}
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  )
}
