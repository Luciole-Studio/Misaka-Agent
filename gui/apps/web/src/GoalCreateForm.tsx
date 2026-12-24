import type { FormEvent } from 'react'
import { tr } from './locale'

export interface GoalCreateFormProps {
  objective: string
  onChangeObjective: (value: string) => void
  budgetCapText: string
  onChangeBudgetCapText: (value: string) => void
  acceptanceText: string
  onChangeAcceptanceText: (value: string) => void
  requiredText: string
  onChangeRequiredText: (value: string) => void
  reserveText: string
  onChangeReserveText: (value: string) => void
  mutationsDisabled: boolean
  busy: boolean
  hasQuickStart: boolean
  quickStartMaterialCount: number
  canQuickStart: boolean
  onCancel: () => void
  onSubmit: (e: FormEvent) => void
  onQuickStart: () => void
}

export function GoalCreateForm({
  objective,
  onChangeObjective,
  budgetCapText,
  onChangeBudgetCapText,
  acceptanceText,
  onChangeAcceptanceText,
  requiredText,
  onChangeRequiredText,
  reserveText,
  onChangeReserveText,
  mutationsDisabled,
  busy,
  hasQuickStart,
  quickStartMaterialCount,
  canQuickStart,
  onCancel,
  onSubmit,
  onQuickStart,
}: GoalCreateFormProps) {
  return (
    <form onSubmit={onSubmit} className="service-current goal-form">
      <h3>{tr('新建目标')}</h3>
      <p className="hint">{tr('创建后需由你显式确认授权范围，不会自动开始运行或产生调用。')}</p>
      <fieldset disabled={mutationsDisabled}>
        <label>
          {tr('目标内容')}
          <textarea
            rows={3}
            maxLength={8000}
            value={objective}
            onChange={(e) => onChangeObjective(e.target.value)}
            placeholder={tr('填写需要持续推进的目标')}
          />
        </label>
        <label>
          {tr('预算上限')}
          <input
            type="number"
            step="1"
            min="0"
            value={budgetCapText}
            onChange={(e) => onChangeBudgetCapText(e.target.value)}
          />
        </label>
        <details>
          <summary>{tr('更多')}</summary>
          <label>
            {tr('验收标准（每行一条）')}
            <textarea
              rows={3}
              value={acceptanceText}
              onChange={(e) => onChangeAcceptanceText(e.target.value)}
              placeholder={tr('可以留空')}
            />
          </label>
          <label>
            {tr('必答项（可选，每行一条）')}
            <textarea rows={2} value={requiredText} onChange={(e) => onChangeRequiredText(e.target.value)} />
          </label>
          <label>
            {tr('收尾预留')}
            <input
              type="number"
              step="1"
              min="0"
              value={reserveText}
              onChange={(e) => onChangeReserveText(e.target.value)}
            />
          </label>
        </details>
        {hasQuickStart && (
          <p className="hint">
            {tr('将自动使用当前项目 {count} 份可用材料，并在授权范围内自动推进（仅改题、扩材、加预算或外发时询问）。').replace(
              '{count}',
              String(quickStartMaterialCount),
            )}
          </p>
        )}
        <div className="foot">
          <button type="button" className="secondary" onClick={onCancel}>
            {tr('取消')}
          </button>
          <button type="submit" className={hasQuickStart ? 'secondary' : 'primary'}>
            {busy ? tr('处理中…') : tr('创建目标')}
          </button>
          {hasQuickStart && (
            <button type="button" className="primary" disabled={!canQuickStart} onClick={onQuickStart}>
              {busy ? tr('处理中…') : tr('确认并开始')}
            </button>
          )}
        </div>
      </fieldset>
    </form>
  )
}
