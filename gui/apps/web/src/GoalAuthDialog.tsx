import type { FormEvent } from 'react'
import { ShieldCheck } from 'lucide-react'
import type { Material, Setup } from './api'
import type { Goal, PageSelection } from './goalHelpers'
import { tr } from './locale'

export interface GoalAuthDialogProps {
  activeGoal: Goal
  docs: Material[]
  setup: Setup
  blockedSet: Set<string>
  draftStale: boolean
  mutationsDisabled: boolean
  busy: boolean
  budgetCapText: string
  onChangeBudgetCapText: (value: string) => void
  selections: Record<string, PageSelection>
  onUpdateDocSelection: (docId: string, patch: Partial<PageSelection>) => void
  engine: '' | 'native'
  onChangeEngine: (next: '' | 'native') => void
  memberFirstIds: string[]
  onToggleMemberFirst: (docId: string, checked: boolean) => void
  members: string[]
  onToggleMember: (memberId: string) => void
  onSelectAllMembers: (all: string[]) => void
  supportsNative: boolean
  nativeDowngradeBlocked: boolean
  nativeMinMembers: number
  nativeMissingMembers: boolean
  reserveText: string
  onChangeReserveText: (value: string) => void
  deep: boolean
  onChangeDeep: (value: boolean) => void
  supplement: boolean
  onChangeSupplement: (value: boolean) => void
  offerCloseout: boolean
  allowCloseout: boolean
  onChangeAllowCloseout: (value: boolean) => void
  modelFingerprints?: Record<string, string> | null
  confirmIssues: string[]
  canSubmitConfirm: boolean
  onSyncDraftWithLatest: () => void
  onCancel: () => void
  onSubmit: (e: FormEvent) => void
}

export function GoalAuthDialog({
  activeGoal,
  docs,
  setup,
  blockedSet,
  draftStale,
  mutationsDisabled,
  busy,
  budgetCapText,
  onChangeBudgetCapText,
  selections,
  onUpdateDocSelection,
  engine,
  onChangeEngine,
  memberFirstIds,
  onToggleMemberFirst,
  members,
  onToggleMember,
  onSelectAllMembers,
  supportsNative,
  nativeDowngradeBlocked,
  nativeMinMembers,
  nativeMissingMembers,
  reserveText,
  onChangeReserveText,
  deep,
  onChangeDeep,
  supplement,
  onChangeSupplement,
  offerCloseout,
  allowCloseout,
  onChangeAllowCloseout,
  modelFingerprints,
  confirmIssues,
  canSubmitConfirm,
  onSyncDraftWithLatest,
  onCancel,
  onSubmit,
}: GoalAuthDialogProps) {
  return (
    <form onSubmit={onSubmit} className="service-current goal-form">
      <h3>
        <ShieldCheck size={16} /> {tr('确认授权')}
      </h3>
      <strong>{activeGoal.objective}</strong>
      {!!activeGoal.acceptance.length && <p>{activeGoal.acceptance.join(' · ')}</p>}
      {!!activeGoal.requiredAnswers?.length && (
        <p>
          {tr('必答项')} · {activeGoal.requiredAnswers.join(' · ')}
        </p>
      )}
      <p className="hint">{tr('确认后将在此范围内自动研究。预算与收尾预留均按模型调用次数计算。')}</p>
      {draftStale && (
        <div role="alert" className="error">
          <span>{tr('目标版本已更新，授权草稿已过期。')}</span>{' '}
          <button type="button" className="text-btn" onClick={onSyncDraftWithLatest}>
            {tr('采用最新版本')}
          </button>
        </div>
      )}

      <fieldset disabled={mutationsDisabled}>
        <div className="row" style={{ gap: 12 }}>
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
          <span className="hint">
            {tr('已用预算')} {activeGoal.budgetSpent}
          </span>
        </div>

        <div>
          <strong>{tr('选择材料与页码范围')}</strong>
          {docs.length === 0 ? (
            <p className="hint">{tr('当前项目暂无可选材料。')}</p>
          ) : (
            <div className="doclist">
              {docs.map((doc) => {
                const sel = selections[doc.id] ?? {
                  selected: false,
                  first: '1',
                  last: String(Math.max(1, doc.pages || 1)),
                }
                const isBlocked = blockedSet.has(doc.id)
                const unversioned = !doc.sourceVersion?.trim()
                return (
                  <div className="doc" key={doc.id} style={{ flexWrap: 'wrap', gap: 8 }}>
                    <label className="row" style={{ gap: 6, flex: 1 }}>
                      <input
                        type="checkbox"
                        aria-label={tr('授权材料 {name}').replace('{name}', doc.name)}
                        checked={sel.selected}
                        onChange={(e) => onUpdateDocSelection(doc.id, { selected: e.target.checked })}
                      />
                      <span>{doc.name}</span>
                    </label>
                    <small className="hint">
                      {unversioned
                        ? tr('缺少版本')
                        : tr('版本 {version}').replace('{version}', doc.sourceVersion!)}
                      {isBlocked ? ' · ' + tr('仅限本机或已阻止') : ''}
                      {' · '}
                      {tr('共 {pages} 页').replace('{pages}', String(doc.pages))}
                    </small>
                    {sel.selected && (
                      <div className="row" style={{ gap: 6, flexWrap: 'wrap' }}>
                        <label>
                          {tr('起始页')}
                          <input
                            type="number"
                            aria-label={tr('{name} 起始页').replace('{name}', doc.name)}
                            min={1}
                            max={doc.pages || undefined}
                            value={sel.first}
                            onChange={(e) => onUpdateDocSelection(doc.id, { first: e.target.value })}
                            style={{ width: 72 }}
                          />
                        </label>
                        <label>
                          {tr('结束页')}
                          <input
                            type="number"
                            aria-label={tr('{name} 结束页').replace('{name}', doc.name)}
                            min={1}
                            max={doc.pages || undefined}
                            value={sel.last}
                            onChange={(e) => onUpdateDocSelection(doc.id, { last: e.target.value })}
                            style={{ width: 72 }}
                          />
                        </label>
                        {engine === 'native' && (
                          <label className="row" style={{ gap: 6 }}>
                            <input
                              type="checkbox"
                              aria-label={tr('先交成员查阅') + ' ' + doc.name}
                              checked={memberFirstIds.includes(doc.id)}
                              onChange={(e) => onToggleMemberFirst(doc.id, e.target.checked)}
                            />
                            <span>{tr('先交成员查阅')}</span>
                          </label>
                        )}
                      </div>
                    )}
                  </div>
                )
              })}
            </div>
          )}
        </div>

        <div>
          <strong>{tr('选择参与成员')}</strong>
          {setup.sisters.length === 0 ? (
            <p className="hint">{tr('暂无可选协作者，仅使用总管模型。')}</p>
          ) : (
            <div className="doclist">
              {setup.sisters.map((memberId) => {
                const model = setup.sisterModels?.[memberId]?.trim() || ''
                return (
                  <div className="doc" key={memberId}>
                    <label className="row" style={{ gap: 6, flex: 1 }}>
                      <input
                        type="checkbox"
                        aria-label={tr('授权成员 {name}').replace('{name}', memberId)}
                        checked={members.includes(memberId)}
                        onChange={() => onToggleMember(memberId)}
                      />
                      <span>{memberId}</span>
                    </label>
                    <small className={model ? 'hint' : 'error'}>
                      {model ? tr('接收模型 {model}').replace('{model}', model) : tr('缺少模型配置')}
                    </small>
                  </div>
                )
              })}
            </div>
          )}
        </div>

        <details className="explain" open={engine === 'native' || nativeDowngradeBlocked}>
          <summary>{tr('高级选项')}</summary>
          <div className="row" style={{ gap: 12, marginTop: 8 }}>
            <label>
              {tr('收尾预留')}
              <input
                type="number"
                step="1"
                min="0"
                value={reserveText}
                onChange={(e) => {
                  onChangeReserveText(e.target.value)
                  if (!Number.isSafeInteger(e.target.valueAsNumber) || e.target.valueAsNumber <= 0)
                    onChangeAllowCloseout(false)
                }}
              />
            </label>
          </div>
          {(supportsNative || engine === 'native' || nativeDowngradeBlocked) && (
            <div style={{ marginTop: 8 }}>
              <label>
                {tr('调度引擎')}
                <select
                  aria-label={tr('调度引擎')}
                  value={engine}
                  disabled={nativeDowngradeBlocked}
                  onChange={(e) => {
                    const next = e.target.value === 'native' ? 'native' : ''
                    onChangeEngine(next)
                  }}
                >
                  <option value="">{tr('研究台默认调度')}</option>
                  <option value="native" disabled={!supportsNative}>
                    {tr('原生调度')}
                  </option>
                </select>
              </label>
              {engine === 'native' && (
                <>
                  <p className="hint">
                    {tr('原生调度需勾选全部已配置协作者并开启定向补证，且最多支持 3 名协作者。')}
                  </p>
                  <p className="hint">
                    {tr('总管先看其余材料拟定计划，附录由成员先查阅。汇合时总管可查阅全部材料。')}
                  </p>
                  <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
                    {!supplement && (
                      <label className="row" style={{ gap: 6 }}>
                        <input
                          type="checkbox"
                          checked={supplement}
                          onChange={(e) => onChangeSupplement(e.target.checked)}
                        />
                        {tr('开启定向补证以启用原生调度')}
                      </label>
                    )}
                    {setup.sisters.length <= 3 &&
                      setup.sisters.length >= nativeMinMembers &&
                      nativeMissingMembers && (
                        <button
                          type="button"
                          className="text-btn"
                          onClick={() => onSelectAllMembers([...setup.sisters])}
                        >
                          {tr('勾选全部已配置协作者')}
                        </button>
                      )}
                  </div>
                </>
              )}
            </div>
          )}
        </details>

        <label>
          {tr('研究模式')}
          <select value={deep ? 'deep' : 'standard'} onChange={(e) => onChangeDeep(e.target.value === 'deep')}>
            <option value="standard">{tr('标准研究')}</option>
            <option value="deep">{tr('深度研究')}</option>
          </select>
        </label>
        <label>
          <input type="checkbox" checked={supplement} onChange={(e) => onChangeSupplement(e.target.checked)} />
          {tr('允许在预算和授权范围内追加定向补证与复核')}
        </label>
        {offerCloseout && (
          <>
            <label>
              <input
                type="checkbox"
                checked={allowCloseout}
                aria-describedby="goal-closeout-description"
                onChange={(e) => onChangeAllowCloseout(e.target.checked)}
              />
              {tr('允许使用收尾预留')}
            </label>
            <span className="hint" id="goal-closeout-description">
              {tr('终稿因输出上限被截断时，可从预留额度中再调用一次模型，断点续写。此次调用不使用工具。')}
            </span>
          </>
        )}
        <div className="explain">
          <strong>{tr('授权范围核对')}</strong>
          <p>
            {tr('总管模型')}：{setup.coordinatorModel?.trim() || tr('缺少模型配置')}
          </p>
          {modelFingerprints &&
            Object.keys(modelFingerprints).map((ref) => (
              <p key={ref}>
                {ref} · {setup.modelCapabilities?.[ref]?.endpoint || tr('缺少模型配置')}
              </p>
            ))}
          <p>
            {tr('调度引擎')}：{engine === 'native' ? tr('原生调度') : tr('研究台默认调度')}
          </p>
          <p>
            {tr('工具与模式')} · {tr('只读材料')} · {deep ? tr('深度研究') : tr('标准研究')}
          </p>
          <p>
            {tr('已选协作者')}：
            {members.length
              ? members
                  .map((m) => `${m} (${setup.sisterModels?.[m]?.trim() || tr('缺少模型配置')})`)
                  .join('、')
              : tr('无')}
          </p>
          <p>
            {tr('已选材料与版本')}：
            {docs.filter((d) => selections[d.id]?.selected).length
              ? docs
                  .filter((d) => selections[d.id]?.selected)
                  .map((d) => {
                    const sel = selections[d.id]
                    const suffix =
                      engine === 'native' && memberFirstIds.includes(d.id)
                        ? `（${tr('先交成员查阅')}）`
                        : ''
                    return `${d.name} [${d.sourceVersion?.trim() || tr('缺少版本')}] p.${sel.first}-${sel.last}${suffix}`
                  })
                  .join('；')
              : tr('无')}
          </p>
        </div>

        {confirmIssues.length > 0 && (
          <ul className="error" aria-label={tr('授权校验问题')}>
            {confirmIssues.map((issue, idx) => (
              <li key={idx}>{tr(issue)}</li>
            ))}
          </ul>
        )}

        <div className="foot">
          <button type="button" className="secondary" onClick={onCancel}>
            {tr('取消')}
          </button>
          <button type="submit" className="primary" disabled={!canSubmitConfirm}>
            {busy ? tr('处理中…') : tr('提交授权')}
          </button>
        </div>
      </fieldset>
    </form>
  )
}
