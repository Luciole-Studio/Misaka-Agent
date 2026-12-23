import { useRef, useState } from 'react'
import {
  api,
  err,
  id,
  paths,
  refresh,
  url,
  ServiceError,
  type Receipt,
  type Setup,
  type Study,
  type Material,
} from './api'
import { getState, persistPending, writeState } from './recovery'
import { Dialog } from './Panels'
import { tr, useLocale } from './locale'
import { approvalPolicyLabel } from './Study'

type Preview = {
  models: { model: string; sisterModels: Record<string, string> }
  excerpt: string
  digest: string
  maxCalls: number
  limits?: {
    plan_approval?: unknown
  }
}

function readEffectivePlanApproval(preview?: Preview): boolean | undefined {
  const value = preview?.limits?.plan_approval
  return typeof value === 'boolean' ? value : undefined
}
type GraphMode = 'standard' | 'deep'
type OutputLanguage = 'zh-CN' | 'en' | 'ja'
export function ResearchGraph({
  w,
  setup,
  materials,
  question,
  initialLimits,
  initialMode = 'deep',
  initialOutputLanguage,
  close,
  open,
  team,
}: {
  w: string
  setup: Setup
  materials: Material[]
  question: string
  initialLimits?: Partial<{
    maxDepth: number
    maxNodes: number
    parallel: number
    sisterParallel: number
    maxCalls: number
    planApproval: boolean
  }>
  initialMode?: GraphMode
  initialOutputLanguage?: OutputLanguage
  close: () => void
  open: (run: string) => void
  team: () => void
}) {
  useLocale()
  const key = 'research:' + w
  const [text, edit] = useState(question)
  const [limits, set] = useState({
    maxDepth: initialLimits?.maxDepth ?? 1,
    maxNodes: initialLimits?.maxNodes ?? (initialMode === 'standard' ? 6 : 3),
    parallel: initialLimits?.parallel ?? 1,
    sisterParallel: initialLimits?.sisterParallel ?? 2,
    maxCalls: initialLimits?.maxCalls ?? setup.preferences?.limit ?? 0,
  })
  const [mode, setMode] = useState<GraphMode>(initialMode)
  const [planApproval, setPlanApproval] = useState<boolean>(initialLimits?.planApproval ?? false)
  const [outputLanguage, setOutputLanguage] = useState<OutputLanguage | ''>(initialOutputLanguage ?? '')
  const [preview, show] = useState<Preview>()
  const [busy, wait] = useState(false)
  const lock = useRef(false)
  const [problem, warn] = useState('')
  const [requestId, request] = useState(id)
  const labels = [
    ['maxNodes', tr('最多节点'), 30],
    ['maxDepth', tr('最大深度'), 5],
    ['parallel', tr('并行分支'), 4],
    ['sisterParallel', tr('成员并发'), 4],
    ['maxCalls', tr('最多模型请求'), Math.min(5000, setup.preferences?.limit ?? 5000)],
  ] as const
  const valid =
    !!materials.length &&
    text.trim().length > 1 &&
    labels.every(([k, , max]) => Number.isInteger(limits[k]) && limits[k] >= 1 && limits[k] <= max)
  const effectivePlanApproval = readEffectivePlanApproval(preview)
  const previewPolicyProblem = !preview
    ? ''
    : effectivePlanApproval === undefined
      ? tr('预览结果缺少有效的审批策略，请核对或升级本机服务后再发起研究。')
      : effectivePlanApproval !== planApproval
        ? tr('预览返回的审批策略与请求不一致，请核对或升级本机服务后再发起研究。')
        : ''
  async function confirm() {
    if (busy || lock.current || !valid) return
    lock.current = true
    wait(true)
    warn('')
    const body = {
      question: text,
      workspaceId: w,
      sourceIds: materials.map((m) => m.id),
      requestId,
      ...limits,
      mode,
      planApproval,
      ...(outputLanguage ? { outputLanguage } : {}),
    }
    try {
      if (!preview) {
        show(await api.post<Preview>('/research/runs/preview', body))
        return
      }
      if (previewPolicyProblem) {
        warn(previewPolicyProblem)
        return
      }
      if (getState(key)) throw Error(tr('请先核对上一次研究的启动回执。'))
      await persistPending(key, requestId)
      let rid: string | undefined
      try {
        rid = (
          await api.post<Study>('/research/runs', {
            ...body,
            expectedModels: preview.models,
            previewDigest: preview.digest,
          })
        ).id
      } catch (e) {
        if (e instanceof ServiceError && e.status < 500) {
          writeState(key, '')
          show(undefined)
          request(id())
          throw e
        }
        const receipt = await api.get<Receipt>('/receipts/' + url(requestId))
        if (receipt.status === 'completed') rid = receipt.runId
      }
      if (!rid) throw Error(tr('启动结果未确认，请查看研究历史，不会重复发送。'))
      writeState(key, '')
      await refresh(paths.studies(w))
      open(rid)
    } catch (e) {
      warn(err(e))
    } finally {
      lock.current = false
      wait(false)
    }
  }
  return (
    <Dialog title={tr('多分支研究与并行复核')} close={close} wide>
      <div className="issue-form">
        <p>
          {planApproval
            ? tr(
                '使用原生研究流程。仅交接下方摘录，不传私注。总管与已配置的协作者可以参与，每步计划和汇总需手动审批。',
              )
            : tr(
                '使用原生研究流程。仅交接下方摘录，不传私注。总管与已配置的协作者在授权范围内自动推进，改题或超预算仍会停下等待。',
              )}
        </p>
        <p>{materials.map((m) => m.name).join(' · ')}</p>
        <fieldset disabled={busy || !!preview}>
          <label>
            {tr('研究问题')}
            <textarea rows={3} value={text} maxLength={4000} onChange={(e) => edit(e.target.value)} />
          </label>
          <div className="graph-parameters">
            <label>
              {tr('研究模式')}
              <select
                aria-label={tr('研究模式')}
                value={mode}
                onChange={(e) => {
                  const next = e.target.value as GraphMode
                  setMode(next)
                  if (next === 'standard')
                    set((prior) => ({
                      ...prior,
                      maxDepth: 1,
                      maxNodes: 6,
                      parallel: 1,
                      sisterParallel: 2,
                    }))
                }}
              >
                <option value="deep">{tr('深度研究')}</option>
                <option value="standard">{tr('标准研究')}</option>
              </select>
            </label>
            <label>
              {tr('输出语言')}
              <select
                aria-label={tr('输出语言')}
                value={outputLanguage}
                onChange={(e) => setOutputLanguage(e.target.value as OutputLanguage | '')}
              >
                <option value="">{tr('沿用原语言语义')}</option>
                <option value="zh-CN">{tr('简体中文')}</option>
                <option value="en">English</option>
                <option value="ja">{tr('日本語')}</option>
              </select>
            </label>
            <label>
              {tr('审批策略')}
              <select
                aria-label={tr('审批策略')}
                value={planApproval ? 'manual' : 'auto'}
                onChange={(e) => setPlanApproval(e.target.value === 'manual')}
              >
                <option value="manual">{tr('每步手动审批')}</option>
                <option value="auto">{tr('范围内自动执行')}</option>
              </select>
            </label>
          </div>
          <p className="hint">
            {mode === 'standard'
              ? tr('标准模式使用单节点和精简复核；扩大节点、深度或并行范围会被拒绝。')
              : tr('深度模式按下方节点、深度与并发上限执行。')}{' '}
            {tr('预览不调用模型；启动仍受项目权限与调用预算约束。')}
          </p>
          <div className="graph-parameters">
            {labels.map(([k, name, max]) => (
              <label key={k}>
                {name}
                <input
                  type="number"
                  min={1}
                  max={max}
                  placeholder={'1 – ' + max}
                  value={limits[k] || ''}
                  onChange={(e) => set({ ...limits, [k]: +e.target.value })}
                />
              </label>
            ))}
          </div>
        </fieldset>
        {!setup.sisters.length && (
          <button className="secondary" onClick={team}>
            {tr('添加协作者')}
          </button>
        )}
        {preview && (
          <>
            <b>
              {mode === 'standard' ? tr('标准研究') : tr('深度研究')} ·{' '}
              {approvalPolicyLabel(effectivePlanApproval)} · {outputLanguage || tr('沿用原语言语义')} ·{' '}
              {preview.models.model} ·{' '}
              {tr('最多 {count} 次调用').replace('{count}', String(preview.maxCalls))}
            </b>
            {Object.entries(preview.models.sisterModels).map(([role, m]) => (
              <span key={role}>
                {role} · {m}
              </span>
            ))}
            <pre className="vault-note">{preview.excerpt}</pre>
          </>
        )}
        {(problem || previewPolicyProblem) && <p role="alert">{problem || previewPolicyProblem}</p>}
        <div className="foot">
          {preview && (
            <button
              disabled={busy}
              className="secondary"
              onClick={() => {
                show(undefined)
                warn('')
                request(id())
              }}
            >
              {tr('修改')}
            </button>
          )}
          <button
            className="primary"
            disabled={!valid || busy || !setup.sisters.length || !!previewPolicyProblem}
            onClick={confirm}
          >
            {preview ? tr('确认发起研究') : tr('预览实际摘录')}
          </button>
        </div>
      </div>
    </Dialog>
  )
}
