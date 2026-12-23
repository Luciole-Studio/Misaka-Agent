import { useEffect, useRef, useState } from 'react'
import { CheckCircle2, Coins, GitBranch, ReceiptText, RefreshCw, ShieldCheck, UserRound } from 'lucide-react'
import {
  api,
  id,
  type Action,
  type ActionParameter,
  type ActionParametersValues,
  type ActionParameterValue,
  type ActionResult,
  type Generation,
  type Material,
  type Session,
  type Setup,
} from './api'
import {
  actionFailure,
  actionRequest,
  defaultActionParameters,
  sameActionRequest,
  validateActionParameters,
} from './actionContract'
import { Dialog } from './Panels'
import { GenerationFields } from './GenerationControls'
import { localOutline } from './ConversationCard'
import { tr, useLocale, locale } from './locale'
import './action-parameters.css'

const parameterLabels: Record<string, [string, string, string]> = {
  summary: ['摘要', 'Summary', '要約'],
  quote: ['引文', 'Quotation', '引用'],
  sourceIds: ['材料编号', 'Material IDs', '資料ID'],
  text: ['文字', 'Text', 'テキスト'],
  question: ['问题', 'Question', '質問'],
  model: ['模型', 'Model', 'モデル'],
  generationSettings: ['生成设置', 'Generation settings', '生成設定'],
  expectedProvider: ['预期服务商', 'Expected provider', '期待するプロバイダー'],
  expectedModel: ['预期模型', 'Expected model', '期待するモデル'],
  maxCalls: ['调用上限', 'Maximum calls', '最大呼び出し数'],
  maxNodes: ['节点上限', 'Maximum nodes', '最大ノード数'],
  maxDepth: ['深度上限', 'Maximum depth', '最大深さ'],
  parallel: ['并行分支', 'Parallel branches', '並列分岐'],
  sisterParallel: ['成员并发', 'Parallel members', '並列メンバー'],
  outputLanguage: ['输出语言', 'Output language', '出力言語'],
  readingId: ['阅读编号', 'Reading ID', '読解ID'],
  nodeId: ['节点编号', 'Node ID', 'ノードID'],
  focus: ['焦点', 'Focus', '焦点'],
  lenses: ['视角', 'Lenses', '視点'],
  using: ['使用节点', 'Using', '使用ノード'],
  limit: ['上限', 'Limit', '上限'],
  methodId: ['方法编号', 'Method ID', '手法ID'],
  bundleId: ['组合编号', 'Bundle ID', '組み合わせID'],
  query: ['查询', 'Query', '検索'],
  term: ['搜索词', 'Search term', '検索語'],
  runId: ['研究编号', 'Run ID', '実行ID'],
  directoryGrant: ['目录授权', 'Directory grant', 'ディレクトリ許可'],
  connectionId: ['连接编号', 'Connection ID', '接続ID'],
  presetId: ['预设编号', 'Preset ID', 'プリセットID'],
  taskId: ['任务编号', 'Task ID', 'タスクID'],
  member: ['成员', 'Member', 'メンバー'],
  carry: ['附带上下文', 'Carry context', '文脈を引き継ぐ'],
  title: ['标题', 'Title', 'タイトル'],
  body: ['正文', 'Body', '本文'],
  entryId: ['条目编号', 'Entry ID', 'エントリID'],
  steps: ['复现步骤', 'Steps', '手順'],
  actual: ['实际表现', 'Actual result', '実際の結果'],
  expected: ['预期效果', 'Expected result', '期待する結果'],
  kind: ['类型', 'Kind', '種類'],
  category: ['分类', 'Category', '分類'],
}

const parameterDescriptions: Record<string, [string, string, string]> = {
  summary: ['压缩后保留的摘要。', 'Summary retained after compaction.', '圧縮後に残す要約。'],
  quote: [
    '要在所选材料中逐字查找的原句。',
    'Exact quotation to find in the selected materials.',
    '選択資料内で逐語検索する原文。',
  ],
  sourceIds: ['本操作涉及的材料编号。', 'Material IDs in scope for this action.', 'この操作で扱う資料ID。'],
  text: ['本动作要处理的文字。', 'Text handled by this action.', 'この操作で扱うテキスト。'],
  question: ['研究或阅读问题。', 'Research or reading question.', '調査または読解の問い。'],
  model: ['本动作使用的模型。', 'Model used by this action.', 'この操作で使うモデル。'],
  generationSettings: [
    '上下文窗口、输出上限与推理强度。',
    'Context window, output limit and reasoning.',
    'コンテキスト長、出力上限、推論の強さ。',
  ],
  maxCalls: [
    '本次研究的模型调用上限。',
    'Model call limit for this run.',
    '今回の調査のモデル呼び出し上限。',
  ],
  limit: [
    '本次操作的调用或阅读上限。',
    'Call or reading limit for this operation.',
    '今回の操作の呼び出しまたは読解上限。',
  ],
  member: ['接收任务的成员。', 'Member receiving the task.', 'タスクを受け取るメンバー。'],
  title: ['显示名称或标题。', 'Display name or title.', '表示名またはタイトル。'],
  body: ['交给成员的任务正文。', 'Assignment body for the member.', 'メンバーに渡すタスク本文。'],
  entryId: [
    '会话树中已完成回复的编号。',
    'ID of a completed reply in the session tree.',
    '会話ツリー内の完了済み返信ID。',
  ],
}

export type ClientActionHandler = (
  action: Action,
  parameters: ActionParametersValues,
  receipt: ActionResult,
) => void | string | Promise<void | string>

type Props = {
  action: Action
  workspaceId: string
  session?: Session
  docs?: Material[]
  setup?: Setup
  text?: string
  generation?: Generation
  initialParameters?: ActionParametersValues
  originLabel?: string
  onClose: () => void
  onClient: ClientActionHandler
  onNative?: (action: Action, result: ActionResult) => void | Promise<void>
  onFork?: (entryId: string, origin: string) => void
  onRead?: (sourceId: string, page: number, anchor: { start: number; end: number; quote: string }) => void
  onChanged?: () => void | Promise<void>
  onEnsureWorkspace?: () => Promise<string>
}

function seedValues({
  action,
  session,
  docs,
  setup,
  text,
  generation,
  initialParameters,
}: Pick<Props, 'action' | 'session' | 'docs' | 'setup' | 'text' | 'generation' | 'initialParameters'>) {
  const seed: ActionParametersValues = { ...initialParameters }
  const names = new Set(action.parameters.map((parameter) => parameter.name))
  if (names.has('text') && text != null) seed.text = text
  if (names.has('question') && text != null) seed.question = text
  if (names.has('quote') && text != null) seed.quote = text.slice(0, 4096)
  if (names.has('summary') && !seed.summary)
    seed.summary = session ? localOutline(session.messages) : (text ?? '')
  if (names.has('sourceIds') && docs && !seed.sourceIds) seed.sourceIds = docs.map((doc) => doc.id)
  if (names.has('title') && session && !seed.title) seed.title = session.title
  const memberAction = action.id === 'team' || action.id === 'sister'
  if (
    names.has('model') &&
    setup?.configured &&
    setup.provider &&
    setup.model &&
    !seed.model &&
    action.modelPolicy.allowModelOverride &&
    !memberAction
  )
    seed.model = setup.provider + '/' + setup.model
  if (names.has('generationSettings') && !seed.generationSettings)
    seed.generationSettings = memberAction ? {} : (generation ?? {})
  if (action.id === 'chat' && setup) {
    if (names.has('expectedProvider') && !seed.expectedProvider) seed.expectedProvider = setup.provider
    if (names.has('expectedModel') && !seed.expectedModel) seed.expectedModel = setup.model
  }
  return seed
}

function display(value: ActionParameterValue | undefined) {
  if (value == null) return tr('未指定')
  if (Array.isArray(value)) return value.length ? value.join(' / ') : tr('空列表')
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

function ParameterField({
  parameter,
  value,
  docs,
  setup,
  onChange,
}: {
  parameter: ActionParameter
  value: ActionParameterValue
  docs: Material[]
  setup?: Setup
  onChange: (value: ActionParameterValue) => void
}) {
  const language = useLocale()
  const label =
    parameterLabels[parameter.name]?.[language === 'ja' ? 2 : language === 'en' ? 1 : 0] ?? parameter.name
  const required = parameter.required ? ' · ' + tr('必填') : ''
  const description =
    parameterDescriptions[parameter.name]?.[language === 'ja' ? 2 : language === 'en' ? 1 : 0] ??
    tr('由动作契约定义')
  const limits = [
    parameter.maxLength != null
      ? tr('最多 {count} 字符').replace('{count}', String(parameter.maxLength))
      : '',
    parameter.minimum != null || parameter.maximum != null
      ? tr('范围 {min}–{max}')
          .replace('{min}', String(parameter.minimum ?? '—'))
          .replace('{max}', String(parameter.maximum ?? '—'))
      : '',
    parameter.maxItems != null ? tr('最多 {count} 项').replace('{count}', String(parameter.maxItems)) : '',
  ].filter(Boolean)
  if (parameter.type === 'boolean') {
    return (
      <label className="action-parameter action-check">
        <input type="checkbox" checked={value === true} onChange={(e) => onChange(e.target.checked)} />
        <span>
          <b>{label}</b>
          {required}
          <small title={parameter.descriptionKey}>{description}</small>
        </span>
      </label>
    )
  }
  if (parameter.type === 'settings') {
    const model = setup?.provider + '/' + setup?.model
    return (
      <fieldset className="action-parameter action-settings">
        <legend>
          {label}
          {required}
        </legend>
        <GenerationFields
          caps={setup?.modelCapabilities?.[model || '']}
          value={(value as Generation | null) ?? {}}
          inherited={setup?.preferences?.generationSettings}
          onChange={onChange}
          label={label + ' '}
        />
        <small title={parameter.descriptionKey}>{description}</small>
      </fieldset>
    )
  }
  const array = parameter.type === 'string[]' || parameter.type === 'identifier[]'
  const text = Array.isArray(value) ? value.join('\n') : typeof value === 'string' ? value : ''
  return (
    <label className="action-parameter">
      <span>
        <b>{label}</b>
        {required}
        <small title={parameter.descriptionKey}>{description}</small>
      </span>
      {parameter.options ? (
        <select
          aria-label={label}
          value={value == null ? '' : String(value)}
          onChange={(e) => {
            const next = e.target.value
            const option = parameter.options?.find((item) => String(item) === next)
            onChange(next === '' && !parameter.required ? null : (option ?? next))
          }}
        >
          <option value="">{tr('未指定')}</option>
          {parameter.options.map((option) => (
            <option key={String(option)} value={String(option)}>
              {String(option)}
            </option>
          ))}
        </select>
      ) : array ? (
        <textarea
          aria-label={label}
          rows={Math.max(2, Math.min(6, text.split('\n').length))}
          maxLength={parameter.maxItems ? parameter.maxItems * 257 : undefined}
          value={text}
          placeholder={tr('每行一项')}
          onChange={(e) => onChange(e.target.value === '' ? [] : e.target.value.split('\n'))}
        />
      ) : parameter.type === 'string' && (parameter.maxLength ?? 0) > 300 ? (
        <textarea
          aria-label={label}
          rows={5}
          maxLength={parameter.maxLength}
          value={text}
          onChange={(e) => onChange(e.target.value)}
        />
      ) : (
        <input
          aria-label={label}
          type="text"
          inputMode={parameter.type === 'integer' ? 'numeric' : undefined}
          maxLength={parameter.maxLength ?? (parameter.type === 'identifier' ? 256 : undefined)}
          value={value == null ? '' : String(value)}
          onChange={(e) => {
            if (parameter.type === 'integer') {
              if (!/^-?\d*$/.test(e.target.value)) return
              onChange(e.target.value === '' ? null : Number(e.target.value))
            } else onChange(e.target.value === '' && !parameter.required ? null : e.target.value)
          }}
        />
      )}
      {parameter.name === 'sourceIds' && docs.length > 0 && (
        <span className="action-source-choices">
          {docs.map((doc) => {
            const selected = Array.isArray(value) && value.includes(doc.id)
            return (
              <label key={doc.id}>
                <input
                  type="checkbox"
                  checked={selected}
                  onChange={(e) => {
                    const prior = Array.isArray(value) ? value : []
                    onChange(
                      e.target.checked ? [...prior, doc.id] : prior.filter((sourceId) => sourceId !== doc.id),
                    )
                  }}
                />
                {doc.name}
              </label>
            )
          })}
        </span>
      )}
      {limits.length > 0 && <small>{limits.join(' · ')}</small>}
    </label>
  )
}

function ContractDetails({ action }: { action: Action }) {
  useLocale()
  const p = action.permission,
    c = action.cost,
    r = action.recipient,
    e = action.execution,
    recovery = action.recovery
  return (
    <details className="action-contract">
      <summary>
        {tr('完整动作契约')} · v{action.contractVersion}
      </summary>
      <dl>
        <dt>{tr('动作编号')}</dt>
        <dd>{action.id}</dd>
        <dt>{tr('命令别名')}</dt>
        <dd>/{action.alias}</dd>
        <dt>{tr('三语标签')}</dt>
        <dd>
          {action.labels['zh-CN']} / {action.labels.ja} / {action.labels.en}
        </dd>
        <dt>{tr('参数')}</dt>
        <dd>
          {action.parameters.length ? (
            <ul>
              {action.parameters.map((parameter) => (
                <li key={parameter.name}>
                  <code>{parameter.name}</code> · {parameter.type}
                  {parameter.required ? ' · ' + tr('必填') : ''} · {tr('默认')} {display(parameter.default)}
                  {parameter.options ? ' · ' + tr('选项') + ' ' + parameter.options.join(' / ') : ''}
                </li>
              ))}
            </ul>
          ) : (
            tr('无')
          )}
        </dd>
        <dt>{tr('模型策略')}</dt>
        <dd>
          {action.modelPolicy.requiresModel ? tr('需要模型') : tr('无需模型')} ·{' '}
          {action.modelPolicy.allowedModels} · {tr('来源')} {action.modelPolicy.source} · {tr('模型覆盖')}{' '}
          {String(action.modelPolicy.allowModelOverride)} · {tr('推理覆盖')}{' '}
          {String(action.modelPolicy.allowReasoningOverride)} · {tr('窗口覆盖')}{' '}
          {String(action.modelPolicy.allowContextWindowOverride)} · {tr('输出覆盖')}{' '}
          {String(action.modelPolicy.allowMaxOutputOverride)}
        </dd>
        <dt>{tr('权限')}</dt>
        <dd>
          {p.capabilities.join(' / ') || tr('无')} · {tr('项目')} {p.workspace} · {tr('材料')} {p.materials} ·{' '}
          {tr('成员')} {p.members} · {tr('外部')} {String(p.external)}
        </dd>
        <dt>{tr('费用')}</dt>
        <dd>
          {c.kind} ·{' '}
          {c.modelCalls == null
            ? tr('调用次数未知')
            : tr('{count} 次模型调用').replace('{count}', String(c.modelCalls))}{' '}
          · {tr('预算')} {c.budgetSource} · {tr('可能产生服务商费用')} {String(c.mayIncurProviderFee)}
        </dd>
        <dt>{tr('接收者')}</dt>
        <dd>
          {r.kind} · {r.selection}
        </dd>
        <dt>{tr('GUI 入口')}</dt>
        <dd>{action.guiPath ?? tr('本机')}</dd>
        <dt>{tr('执行')}</dt>
        <dd>
          {e.mode} · {e.handler} · {e.sideEffects} · {tr('写入')} {String(e.writes)} · {tr('委托')}{' '}
          {e.delegateRoute ?? tr('无')}
        </dd>
        <dt>{tr('恢复规则')}</dt>
        <dd>
          {tr('重复')} {recovery.duplicateRequest} · {tr('同号异内容')} {recovery.sameIdDifferentContent} ·{' '}
          {tr('未知回执')} {recovery.unknownReceipt} · {tr('过期')} {recovery.staleRevision} · {tr('确认')}{' '}
          {recovery.confirmation} · {tr('回执')} {recovery.receiptRoute}
        </dd>
      </dl>
    </details>
  )
}

export function ActionParameters({
  action,
  workspaceId,
  session,
  docs = [],
  setup,
  text,
  generation,
  initialParameters,
  originLabel,
  onClose,
  onClient,
  onNative,
  onFork,
  onRead,
  onChanged,
  onEnsureWorkspace,
}: Props) {
  useLocale()
  const [values, setValues] = useState(() =>
    defaultActionParameters(
      action.parameters,
      seedValues({ action, session, docs, setup, text, generation, initialParameters }),
    ),
  )
  const [preview, setPreview] = useState<ActionResult>()
  const [receipt, setReceipt] = useState<ActionResult>()
  const [request, setRequest] = useState<ReturnType<typeof actionRequest>>()
  const [busy, wait] = useState(false)
  const [problem, setProblem] = useState<ReturnType<typeof actionFailure>>()
  const [clientResult, setClientResult] = useState('')
  const locked = useRef(false)
  const revision = useRef(session?.revision)
  const actionId = useRef(action.id)
  const issue = validateActionParameters(action, values)

  useEffect(() => {
    if (actionId.current === action.id) return
    actionId.current = action.id
    setValues(
      defaultActionParameters(
        action.parameters,
        seedValues({ action, session, docs, setup, text, generation, initialParameters }),
      ),
    )
    setPreview(undefined)
    setRequest(undefined)
    setReceipt(undefined)
    setClientResult('')
    setProblem(undefined)
  }, [action.id])

  useEffect(() => {
    if (revision.current === session?.revision) return
    revision.current = session?.revision
    setPreview(undefined)
    setRequest(undefined)
    setReceipt(undefined)
    setClientResult('')
    setProblem({ kind: 'stale', message: tr('会话已变化。请刷新后重新预览，未自动重发。') })
  }, [session?.revision])

  function change(name: string, value: ActionParameterValue) {
    setValues((prior) => ({ ...prior, [name]: value }))
    setPreview(undefined)
    setRequest(undefined)
    setReceipt(undefined)
    setClientResult('')
    setProblem(undefined)
  }

  async function previewAction() {
    if (issue || locked.current) return
    locked.current = true
    wait(true)
    setProblem(undefined)
    try {
      const workspace = workspaceId || (await onEnsureWorkspace?.())
      if (!workspace) throw new Error(tr('请先选择或创建项目。'))
      const packet = actionRequest(action, workspace, values, id(), session)
      const result = await api.post<ActionResult>(action.execution.preview.replace(/^\/api\/v1/, ''), packet)
      if (!result.confirmation) throw new Error(tr('预览未返回确认凭证，请刷新后重试。'))
      setRequest(packet)
      setPreview(result)
      setReceipt(undefined)
      setClientResult('')
    } catch (error) {
      setProblem(actionFailure(error))
    } finally {
      locked.current = false
      wait(false)
    }
  }

  async function execute(packet: ReturnType<typeof actionRequest>, confirmation: string) {
    if (locked.current) return
    locked.current = true
    wait(true)
    setProblem(undefined)
    try {
      const result = await api.post<ActionResult>(action.execution.execute.replace(/^\/api\/v1/, ''), {
        ...packet,
        confirmation,
      })
      setReceipt(result)
      if (result.status === 'unknown') {
        setProblem({ kind: 'unknown', message: tr('回执状态未知。请先核对原回执，系统不会自动重发。') })
        return
      }
      if (result.status === 'rejected') {
        setProblem({ kind: 'error', message: result.error || tr('请求未执行，请检查当前设置。') })
        return
      }
      if (action.execution.mode === 'client' || result.clientRequired || action.execution.delegateRoute) {
        const message = await onClient(action, result.parameters ?? packet.parameters, result)
        setClientResult(
          typeof message === 'string'
            ? message
            : tr('动作回执已登记；目标操作仍须在对应入口完成专属确认，回执不代表外部写入完成。'),
        )
      } else await onNative?.(action, result)
    } catch (error) {
      setProblem(actionFailure(error))
    } finally {
      locked.current = false
      wait(false)
    }
  }

  async function inspectReceipt() {
    if (!request || locked.current) return
    locked.current = true
    wait(true)
    try {
      const route = action.recovery.receiptRoute
        .replace(/^\/api\/v1/, '')
        .replace('{requestId}', encodeURIComponent(request.requestId))
      const result = await api.get<ActionResult>(route)
      setReceipt(result)
      if (result.status === 'unknown')
        setProblem({ kind: 'unknown', message: tr('未找到已确认回执。请人工核对，系统不会自动重发。') })
      else setProblem(undefined)
    } catch (error) {
      setProblem(actionFailure(error))
    } finally {
      locked.current = false
      wait(false)
    }
  }

  const userQuestions =
    session?.messages.filter((message) => message.role === 'user').map((message) => message.text) ?? []
  const assistantReplies =
    session?.messages.filter((message) => message.role === 'assistant').map((message) => message.text) ?? []
  const originFor = (entry: NonNullable<ActionResult['entries']>[number], index: number) => {
    const reply = assistantReplies.findIndex(
      (text) =>
        text === entry.label || text.startsWith(entry.label) || entry.label.startsWith(text.slice(0, 120)),
    )
    if (reply >= 0) return userQuestions[reply] ?? userQuestions[index] ?? ''
    const question = userQuestions.findIndex(
      (text) =>
        text === entry.label || text.startsWith(entry.label) || entry.label.startsWith(text.slice(0, 120)),
    )
    return question >= 0 ? userQuestions[question] : (userQuestions[index] ?? '')
  }
  const completed = receipt?.status === 'completed'
  const hint =
    action.id === 'doc.verify'
      ? tr('仅在当前选中的材料中逐字查找，结果用于定位，证据关系由作者判断。')
      : action.id === 'session.compact'
        ? tr('仅采用你在这里确认的摘要。保留原会话记录，当前操作不会发送模型请求。')
        : action.id === 'session.tree'
          ? tr('选取一轮已完成的回复，在新会话继续。')
          : action.id === 'session.fork'
            ? tr('复制当前分支及其历史，不会重新发送问题。')
            : tr('打开此卡片不会调用模型。预览只生成规范化参数与确认凭证。')
  return (
    <Dialog title={action.labels[locale()] || action.labels['zh-CN']} close={onClose} wide>
      <div className="action-parameters">
        <p className="explain">
          {originLabel && (
            <>
              <GitBranch size={16} /> {tr('分支起点')} · {originLabel}
            </>
          )}
          {hint}
        </p>
        <ContractDetails action={action} />
        <fieldset disabled={busy || completed}>
          {action.parameters.map((parameter) => (
            <ParameterField
              key={parameter.name}
              parameter={parameter}
              value={values[parameter.name]}
              docs={docs}
              setup={setup}
              onChange={(value) => change(parameter.name, value)}
            />
          ))}
        </fieldset>
        {issue && <p role="alert">{issue}</p>}
        {problem && <p role="alert">{problem.message}</p>}
        {preview && (
          <section className="action-preview" aria-label={tr('预览结果')}>
            <h3>{tr('规范化参数')}</h3>
            <pre>{JSON.stringify(preview.parameters ?? values, null, 2)}</pre>
            <h3>{tr('确认凭证')}</h3>
            <code className="action-confirmation">{preview.confirmation}</code>
            <h3>{tr('执行计划')}</h3>
            <ol>
              {(preview.executionPlan?.steps ?? []).map((step) => (
                <li key={step}>{step}</li>
              ))}
            </ol>
            <p>
              {preview.executionPlan?.mode} · {preview.executionPlan?.handler} ·{' '}
              {preview.executionPlan?.sideEffects} · {tr('委托')}{' '}
              {preview.executionPlan?.delegateRoute ?? tr('无')}
            </p>
            <p>
              {tr('权限')} · {preview.permission?.capabilities.join(' / ') || tr('无')} · {tr('材料')}{' '}
              {preview.permission?.materials} · {tr('成员')} {preview.permission?.members}
            </p>
            <p>
              {tr('费用')} · {preview.cost?.kind} · {preview.cost?.modelCalls ?? '—'} ·{' '}
              {preview.cost?.budgetSource}
            </p>
            <p>
              {tr('接收者')} · {preview.recipient?.kind} · {preview.recipient?.selection}
            </p>
          </section>
        )}
        {action.id === 'session.tree' && preview?.entries && (
          <section className="action-tree" aria-label={tr('原生会话树')}>
            <h3>{tr('选择分支起点')}</h3>
            {!preview.entries.length && <p>{tr('尚无可分支的回复。')}</p>}
            {preview.entries.map((entry, index) => (
              <button
                key={entry.id}
                className="result"
                disabled={busy}
                onClick={() => onFork?.(entry.id, originFor(entry, index))}
              >
                <span>
                  <b>
                    {tr('用户原问题')} · {originFor(entry, index) || entry.label}
                  </b>
                  <small>{entry.label}</small>
                </span>
                <GitBranch />
              </button>
            ))}
          </section>
        )}
        {action.id === 'doc.verify' && receipt?.hits && (
          <section className="doclist" aria-label={tr('核对结果')}>
            <p>
              {tr('检查了')} {receipt.scanned} {tr('页')}，{tr('命中')} {receipt.hits.length} {tr('页')}。
              {!receipt.complete && tr('已达到本次检索上限，尚未查完。')}
            </p>
            {receipt.hits.map((hit) => (
              <button
                key={hit.sourceId + ':' + hit.page}
                className="result"
                onClick={() =>
                  onRead?.(hit.sourceId, hit.page, { start: hit.start, end: hit.end, quote: hit.quote })
                }
              >
                {hit.name} · {tr('第')} {hit.page} {tr('页')}
              </button>
            ))}
          </section>
        )}
        {receipt && (
          <section className="action-receipt" aria-label={tr('动作回执')}>
            <h3>
              <ReceiptText size={17} /> {tr('动作回执')}
            </h3>
            <p>
              {receipt.requestId} · {receipt.status ?? 'completed'}
              {receipt.sessionId ? ' · ' + receipt.sessionId : ''}
            </p>
            <h4>{tr('生效参数')}</h4>
            <pre aria-label={tr('生效参数')}>
              {JSON.stringify(receipt.parameters ?? request?.parameters ?? {}, null, 2)}
            </pre>
            {completed && action.execution.mode === 'client' && (
              <p role="status">
                {clientResult ||
                  tr('动作回执已登记；目标操作仍须在对应入口完成专属确认，回执不代表外部写入完成。')}
              </p>
            )}
            {completed && action.execution.mode === 'native' && (
              <p role="status">
                <CheckCircle2 size={16} /> {tr('本机操作已完成。')}
              </p>
            )}
          </section>
        )}
        <div className="foot">
          <button className="secondary" onClick={onClose}>
            {tr('关闭')}
          </button>
          {problem && onChanged && (
            <button
              className="secondary"
              disabled={busy}
              onClick={async () => {
                await onChanged()
                setPreview(undefined)
                setRequest(undefined)
                setReceipt(undefined)
                setProblem(undefined)
              }}
            >
              <RefreshCw /> {tr('刷新后重新预览')}
            </button>
          )}
          {request && (problem?.kind === 'unknown' || completed) && (
            <button className="secondary" disabled={busy} onClick={() => void inspectReceipt()}>
              <ReceiptText /> {tr('核对原回执')}
            </button>
          )}
          {!preview && (
            <button className="primary" disabled={busy || !!issue} onClick={() => void previewAction()}>
              <ShieldCheck /> {tr('预览动作')}
            </button>
          )}
          {preview && !completed && request && (
            <button
              className="primary"
              disabled={
                busy ||
                !!issue ||
                !sameActionRequest(
                  request,
                  actionRequest(action, workspaceId, values, request.requestId, session),
                )
              }
              onClick={() => void execute(request, preview.confirmation!)}
            >
              <CheckCircle2 /> {tr('确认执行')}
            </button>
          )}
        </div>
        <div className="action-cost-line">
          <span>
            <Coins size={15} /> {action.cost.kind} · {action.cost.modelCalls ?? '—'} ·{' '}
            {action.cost.budgetSource}
          </span>
          <span>
            <UserRound size={15} /> {action.recipient.kind} · {action.recipient.selection}
          </span>
        </div>
      </div>
    </Dialog>
  )
}
