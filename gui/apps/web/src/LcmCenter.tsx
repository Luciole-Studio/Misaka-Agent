import { useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity,
  Check,
  CircleAlert,
  Clock3,
  Database,
  HardDrive,
  RefreshCw,
  Search,
  ShieldCheck,
} from 'lucide-react'
import { ServiceError, api, err, id, paths, useGet, type SessionsData, type Setup } from './api'
import { getState, writeState } from './recovery'
import {
  commandParameters,
  defaultParameters,
  formatCost,
  formatCount,
  lcmOperationsPath,
  lcmReceiptPath,
  lcmTracePath,
  lcmUsagePath,
  modelCallsText,
  operationImpact,
  operationName,
  operationTarget,
  parameterFields,
  parameterIssue,
  permissionText,
  safeBackupName,
  safeLcmError,
  safeResultRows,
  unknownUsageRows,
  usageMetrics,
  type LcmCommand,
  type LcmOperation,
  type LcmParameterField,
  type LcmPending,
  type LcmPlan,
  type LcmReceipt,
  type LcmTraceResponse,
  type LcmUsageReceipt,
  type LcmUsageResponse,
} from './lcm'
import { tr, useLocale } from './locale'
import './lcm.css'

type Props = {
  workspaceId: string
  setup: Setup
  available: boolean
  online?: boolean
  localOnly?: boolean
  allowedLocalModel?: string
  initialSessionId?: string
}

type Catalog = { operations: LcmOperation[]; capabilities?: string[] }

function ParameterInput({
  field,
  value,
  onChange,
}: {
  field: LcmParameterField
  value: unknown
  onChange: (value: unknown) => void
}) {
  if (field.kind === 'boolean')
    return (
      <label className="lcm-check">
        <input
          type="checkbox"
          aria-label={field.label}
          checked={!!value}
          onChange={(event) => onChange(event.target.checked)}
        />
        {field.description || field.label}
      </label>
    )
  return (
    <label>
      {field.label}
      {field.kind === 'enum' ? (
        <select
          aria-label={field.label}
          value={String(value ?? '')}
          onChange={(event) => onChange(event.target.value)}
        >
          <option value="">{field.required ? tr('请选择') : tr('不指定')}</option>
          {field.options?.map((option) => (
            <option key={option} value={option}>
              {option}
            </option>
          ))}
        </select>
      ) : (
        <input
          aria-label={field.label}
          type={field.kind === 'integer' || field.kind === 'number' ? 'number' : 'text'}
          min={field.minimum}
          max={field.maximum}
          value={String(value ?? '')}
          onChange={(event) => onChange(event.target.value)}
        />
      )}
      {field.description && <small>{field.description}</small>}
    </label>
  )
}

function ResultRows({ data }: { data: unknown }) {
  const rows = safeResultRows(data)
  if (!rows.length)
    return <p className="hint">{tr('检查完成；详细证据保留在本机，界面不展示内部路径、原文或提示词。')}</p>
  return (
    <dl className="lcm-result">
      {rows.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  )
}

function BackupSummary({ path, restore }: { path?: string | null; restore?: string }) {
  const name = safeBackupName(path)
  return (
    <div className="lcm-backup">
      <HardDrive />
      <div>
        <strong>{name ? tr('备份已生成') : tr('备份信息')}</strong>
        <p>
          {name
            ? tr('备份文件名：{value1}').replace('{value1}', String(name))
            : tr('未报告单独备份文件；请按恢复方式核对。')}
        </p>
        {restore && (
          <p>
            {tr('恢复方式：')}
            {restore}
          </p>
        )}
        <p className="hint">{tr('完整本机路径不在界面展示。')}</p>
      </div>
    </div>
  )
}

const recordingText = { present: '已记录', incomplete: '记录不完整', unavailable: '暂无记录' } as const
const recordingLabel = (state: keyof typeof recordingText) => tr(recordingText[state])

export function LcmCenter({
  workspaceId,
  setup,
  available,
  online = true,
  localOnly = false,
  allowedLocalModel,
  initialSessionId,
}: Props) {
  useLocale()
  const [networkOnline, setNetworkOnline] = useState(
    () => typeof navigator === 'undefined' || navigator.onLine,
  )
  const connected = online && networkOnline
  const catalog = useGet<Catalog>(lcmOperationsPath(workspaceId), available && !!workspaceId && connected)
  const sessions = useGet<SessionsData>(paths.sessions(workspaceId), available && !!workspaceId && connected)
  const [tab, setTab] = useState<'operations' | 'usage'>('operations')
  const [query, setQuery] = useState('')
  const [effect, setEffect] = useState<'all' | LcmOperation['effect']>('all')
  const [selectedId, setSelectedId] = useState('')
  const [sessionId, setSessionId] = useState(initialSessionId || '')
  const [parameters, setParameters] = useState<Record<string, unknown>>({})
  const [plan, setPlan] = useState<LcmPlan>()
  const [planCommand, setPlanCommand] = useState<LcmCommand>()
  const [receipt, setReceipt] = useState<LcmReceipt>()
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')
  const [denied, setDenied] = useState(false)
  const [acknowledged, setAcknowledged] = useState(false)
  const [clearPendingArmed, setClearPendingArmed] = useState(false)
  const pendingKey = 'lcm:pending:' + workspaceId
  const [pending, setPending] = useState<LcmPending | undefined>(() => {
    if (!workspaceId) return undefined
    try {
      const value = JSON.parse(getState(pendingKey) || 'null')
      return value?.command?.requestId ? (value as LcmPending) : undefined
    } catch {
      return undefined
    }
  })
  const [usage, setUsage] = useState<LcmUsageResponse>()
  const [trace, setTrace] = useState<LcmTraceResponse>()
  const [usageBusy, setUsageBusy] = useState(false)
  const lock = useRef(false)

  const operations = catalog.data?.operations || []
  const selected = operations.find((operation) => operation.id === selectedId) || operations[0]
  const fields = useMemo(() => parameterFields(selected?.parameters || {}), [selected])
  const filtered = operations.filter((operation) => {
    const text = (
      operationName(operation.id) +
      ' ' +
      operation.id +
      ' ' +
      operation.description
    ).toLowerCase()
    return (effect === 'all' || operation.effect === effect) && text.includes(query.trim().toLowerCase())
  })
  const sessionTitle = sessions.data?.sessions.find((session) => session.id === sessionId)?.title

  useEffect(() => {
    const update = () => setNetworkOnline(navigator.onLine)
    window.addEventListener('online', update)
    window.addEventListener('offline', update)
    return () => {
      window.removeEventListener('online', update)
      window.removeEventListener('offline', update)
    }
  }, [])
  useEffect(() => {
    if (initialSessionId) setSessionId(initialSessionId)
  }, [initialSessionId])
  useEffect(() => {
    setPlan(undefined)
    setPlanCommand(undefined)
    setReceipt(undefined)
    setAcknowledged(false)
  }, [sessionId])
  useEffect(() => {
    if (!selected && operations.length) setSelectedId(operations[0].id)
  }, [operations, selected])
  useEffect(() => {
    setParameters(defaultParameters(selected?.parameters || {}))
    setPlan(undefined)
    setPlanCommand(undefined)
    setReceipt(undefined)
    setAcknowledged(false)
    setMessage('')
  }, [selected?.id])
  useEffect(() => {
    if (catalog.error instanceof ServiceError && [401, 403].includes(catalog.error.status)) setDenied(true)
  }, [catalog.error])
  useEffect(() => {
    if (sessions.error instanceof ServiceError && [401, 403].includes(sessions.error.status)) setDenied(true)
  }, [sessions.error])

  function choose(operation: LcmOperation) {
    if (operation.id === selected?.id) return
    setSelectedId(operation.id)
  }
  function updateParameter(key: string, value: unknown) {
    setParameters((current) => ({ ...current, [key]: value }))
    setPlan(undefined)
    setPlanCommand(undefined)
    setReceipt(undefined)
    setAcknowledged(false)
    setMessage('')
  }
  function permissionBlocked(operation: LcmOperation) {
    return !operation.permission.includes('paired-session')
  }
  function blockedReason(operation: LcmOperation) {
    if (!available) return tr('当前服务未提供 LCM 能力，操作保持禁用。')
    if (!workspaceId) return tr('请先打开项目，再使用当前项目的 LCM 维护与用量。')
    if (!connected) return tr('当前离线或正在重连，LCM 操作与用量读取保持禁用。')
    if (denied) return tr('当前凭据的角色权限不足，LCM 操作保持禁用。')
    if (pending) return tr('有一条结果待回查；核对前不会开始新请求。')
    if (permissionBlocked(operation)) return tr('当前操作要求的角色权限不足，操作保持禁用。')
    if (operation.requiresSession && !sessionId) return tr('此操作需要先选择会话。')
    if (operation.modelCalls !== 'none' && (localOnly || allowedLocalModel || !setup.configured))
      return localOnly
        ? tr('仅本机阅读已开启；可能调用模型的 LCM 操作保持禁用。')
        : allowedLocalModel
          ? tr('当前项目限定本机模型；LCM 嵌入或模型调用保持禁用。')
          : tr('尚未配置可用模型；可能调用模型的 LCM 操作保持禁用。')
    return ''
  }
  function rememberUnknown(command: LcmCommand, digest?: string) {
    const value = { command: { ...command, confirmation: undefined }, planDigest: digest }
    setPending(value)
    setPlan(undefined)
    setPlanCommand(undefined)
    setAcknowledged(false)
    setClearPendingArmed(false)
    writeState(pendingKey, JSON.stringify(value))
    setMessage(tr('结果未知，未自动重发。请回查同一请求的回执。'))
  }
  async function lookup(command: LcmCommand) {
    return api.get<LcmReceipt>(lcmReceiptPath(command.workspaceId, command.requestId))
  }
  async function runPreview() {
    if (!selected || lock.current || blockedReason(selected)) return
    const issue = fields.map((field) => parameterIssue(field, parameters[field.key])).find(Boolean)
    if (issue) {
      setMessage(issue)
      return
    }
    lock.current = true
    setBusy(true)
    setMessage('')
    setReceipt(undefined)
    const command: LcmCommand = {
      requestId: id(),
      workspaceId,
      operation: selected.id,
      parameters: commandParameters(fields, parameters),
      ...(sessionId ? { sessionId } : {}),
    }
    try {
      const result = await api.post<LcmPlan>('/lcm/preview', command)
      setPlan(result)
      setPlanCommand(command)
      setAcknowledged(false)
      if (selected.effect === 'read') setMessage(tr('只读检查完成。'))
    } catch (error) {
      if (error instanceof ServiceError && [401, 403].includes(error.status)) setDenied(true)
      setMessage(safeLcmError(err(error)))
    } finally {
      lock.current = false
      setBusy(false)
    }
  }
  async function execute() {
    if (!selected || !plan || !planCommand || lock.current || !acknowledged || blockedReason(selected)) return
    if (!plan.executable || !plan.confirmation) {
      setMessage(tr('当前预览没有可执行的变更，未发送执行请求。'))
      return
    }
    const command: LcmCommand = { ...planCommand, confirmation: plan.confirmation }
    lock.current = true
    setBusy(true)
    setMessage('')
    try {
      const result = await api.post<LcmReceipt>('/lcm/execute', command)
      if (result.status === 'unknown' || result.status === 'accepted') {
        rememberUnknown(command, result.planDigest)
        return
      }
      setReceipt(result)
      setPlan(undefined)
      setPlanCommand(undefined)
    } catch (error) {
      if (error instanceof ServiceError && [401, 403].includes(error.status)) {
        setDenied(true)
        setMessage(safeLcmError(err(error)))
        return
      }
      if (error instanceof ServiceError && error.status === 409) {
        setPlan(undefined)
        setPlanCommand(undefined)
        setMessage(
          /请求编号|request/i.test(error.message)
            ? tr('请求编号冲突，未重发。请使用新请求重新预览。')
            : tr('预览已过期或当前没有可执行变更，未重发。请重新预览。'),
        )
        return
      }
      try {
        const result = await lookup(command)
        if (result.status === 'completed' || result.status === 'rejected') {
          setReceipt(result)
          setPlan(undefined)
          setPlanCommand(undefined)
          setMessage(tr('网络响应中断，已按同一请求回查到原回执；未重发。'))
        } else rememberUnknown(command, result.planDigest)
      } catch {
        rememberUnknown(command, plan.planDigest || undefined)
      }
    } finally {
      lock.current = false
      setBusy(false)
    }
  }
  async function checkPending() {
    if (!pending || lock.current) return
    lock.current = true
    setBusy(true)
    try {
      const result = await lookup(pending.command)
      if (result.status === 'completed' || result.status === 'rejected') {
        setReceipt(result)
        setPending(undefined)
        setClearPendingArmed(false)
        writeState(pendingKey, '')
        setMessage(tr('已回查到原回执；未重发操作。'))
      } else setMessage(tr('回执仍为未知，未自动重发。请稍后再次回查。'))
    } catch (error) {
      setMessage(safeLcmError(err(error)))
    } finally {
      lock.current = false
      setBusy(false)
    }
  }
  function clearPending() {
    if (!clearPendingArmed) {
      setClearPendingArmed(true)
      return
    }
    setPending(undefined)
    writeState(pendingKey, '')
    setClearPendingArmed(false)
    setMessage(tr('已清除本地待核对状态；没有重发操作。'))
  }
  async function loadUsage() {
    if (!sessionId || !workspaceId || !available || lock.current || !connected || denied) return
    lock.current = true
    setUsageBusy(true)
    setMessage('')
    try {
      const [nextUsage, nextTrace] = await Promise.all([
        api.get<LcmUsageResponse>(lcmUsagePath(workspaceId, sessionId)),
        api.get<LcmTraceResponse>(lcmTracePath(workspaceId, sessionId)),
      ])
      setUsage(nextUsage)
      setTrace(nextTrace)
    } catch (error) {
      if (error instanceof ServiceError && [401, 403].includes(error.status)) setDenied(true)
      setMessage(safeLcmError(err(error)))
    } finally {
      lock.current = false
      setUsageBusy(false)
    }
  }

  const selectedBlocked = selected ? blockedReason(selected) : ''
  const usageDisabled = !available || !workspaceId || !sessionId || !connected || denied || usageBusy
  const contextRows = trace?.context_requests || usage?.contextRequests || []
  const receipts = new Map<string, LcmUsageReceipt>(
    usage?.usage.provider_confirmed?.receipts?.map((row) => [row.request_id, row]) || [],
  )
  const receiptOperation = receipt
    ? operations.find((operation) => operation.id === receipt.operation) || selected
    : selected

  return (
    <section className="lcm-center" aria-label={tr('上下文与用量')}>
      {!available && (
        <p className="lcm-notice">
          {tr('当前服务未提供 LCM 能力。旧版设置、对话用量与研究记录仍可正常使用。')}
        </p>
      )}
      {available && !connected && (
        <p className="lcm-notice">{tr('当前离线或正在重连，操作与用量读取已禁用。')}</p>
      )}
      {available && denied && <p className="lcm-notice">{tr('当前凭据的角色权限不足，LCM 操作已禁用。')}</p>}
      {pending && (
        <div className="lcm-pending" role="status">
          <Clock3 />
          <div>
            <strong>{tr('有一条 LCM 请求结果待核对')}</strong>
            <p>
              {operationName(pending.command.operation)} {tr('· 请求')} {pending.command.requestId}
              {tr('。不会自动重发。')}
            </p>
            <div className="prefs-actions">
              <button
                className="secondary"
                disabled={busy || !connected || denied}
                onClick={() => void checkPending()}
              >
                {tr('回查回执')}
              </button>
              <button className="text-btn" disabled={busy} onClick={clearPending}>
                {clearPendingArmed ? tr('确认清除本地待核对状态') : tr('我已人工核对，清除待核对状态')}
              </button>
            </div>
          </div>
        </div>
      )}
      <div className="lcm-tabs" role="tablist" aria-label={tr('LCM 视图')}>
        <button role="tab" aria-selected={tab === 'operations'} onClick={() => setTab('operations')}>
          <Database /> {tr('维护操作')}
        </button>
        <button role="tab" aria-selected={tab === 'usage'} onClick={() => setTab('usage')}>
          <Activity /> {tr('用量与 trace')}
        </button>
      </div>
      <div className="lcm-session">
        <label>
          {tr('会话')}
          <select
            aria-label={tr('LCM 会话')}
            value={sessionId}
            onChange={(event) => {
              setSessionId(event.target.value)
              setUsage(undefined)
              setTrace(undefined)
            }}
            disabled={!available || !connected || denied || !sessions.data?.sessions.length}
          >
            <option value="">{sessions.isLoading ? tr('正在读取会话…') : tr('请选择会话')}</option>
            {sessions.data?.sessions.map((session) => (
              <option key={session.id} value={session.id}>
                {session.title || session.id}
              </option>
            ))}
          </select>
        </label>
        {sessionTitle && (
          <span className="hint">
            {tr('当前：')}
            {sessionTitle}
          </span>
        )}
      </div>
      {message && (
        <p role="status" className="lcm-message">
          {message}
        </p>
      )}

      {tab === 'operations' ? (
        <>
          <div className="lcm-toolbar">
            <label className="lcm-search">
              <Search />
              <input
                type="search"
                aria-label={tr('搜索 LCM 操作')}
                placeholder={tr('搜索操作')}
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </label>
            <div className="lcm-filters" role="group" aria-label={tr('LCM 操作类型')}>
              {(['all', 'read', 'write'] as const).map((value) => (
                <button key={value} aria-pressed={effect === value} onClick={() => setEffect(value)}>
                  {value === 'all' ? tr('全部') : value === 'read' ? tr('只读') : tr('变更')}
                </button>
              ))}
            </div>
          </div>
          {catalog.error ? (
            <p className="lcm-notice">{safeLcmError(err(catalog.error))}</p>
          ) : catalog.isLoading ? (
            <p className="hint">{tr('正在读取 LCM 操作目录…')}</p>
          ) : (
            <div className="lcm-catalog" aria-label={tr('LCM 操作目录')}>
              {filtered.map((operation) => (
                <button
                  key={operation.id}
                  aria-pressed={operation.id === selected?.id}
                  onClick={() => choose(operation)}
                >
                  <span>
                    <strong>{operationName(operation.id)}</strong>
                    <small>{operation.id}</small>
                  </span>
                  <span className="lcm-badges">
                    <i>{operation.effect === 'read' ? tr('只读') : tr('变更')}</i>
                    {operation.requiresConfirmation && <i>{tr('需确认')}</i>}
                    {operation.requiresSession && <i>{tr('需会话')}</i>}
                    {operation.modelCalls !== 'none' && <i>{tr('模型调用')}</i>}
                  </span>
                </button>
              ))}
              {!filtered.length && <p className="hint">{tr('没有匹配的 LCM 操作。')}</p>}
            </div>
          )}
          {selected && (
            <article className="lcm-detail">
              <header>
                <div>
                  <h4>{operationName(selected.id)}</h4>
                  <code>{selected.id}</code>
                </div>
                <span className="lcm-effect">
                  {selected.effect === 'read' ? tr('只读操作') : tr('变更操作')}
                </span>
              </header>
              <p>{selected.description}</p>
              <dl className="lcm-facts">
                <div>
                  <dt>{tr('目标')}</dt>
                  <dd>{operationTarget(selected.id)}</dd>
                </div>
                <div>
                  <dt>{tr('影响')}</dt>
                  <dd>{operationImpact(selected.id, plan?.data)}</dd>
                </div>
                <div>
                  <dt>{tr('权限')}</dt>
                  <dd>{permissionText(selected.permission)}</dd>
                </div>
                <div>
                  <dt>{tr('确认')}</dt>
                  <dd>
                    {selected.requiresConfirmation ? tr('每次变更都要预览并确认') : tr('只读，无需确认')}
                  </dd>
                </div>
                <div>
                  <dt>{tr('会话')}</dt>
                  <dd>{selected.requiresSession ? tr('必须选择会话') : tr('不依赖会话')}</dd>
                </div>
                <div>
                  <dt>{tr('模型')}</dt>
                  <dd>{modelCallsText(selected.modelCalls)}</dd>
                </div>
                <div>
                  <dt>{tr('备份')}</dt>
                  <dd>{selected.backup}</dd>
                </div>
                <div>
                  <dt>{tr('恢复')}</dt>
                  <dd>{selected.restore}</dd>
                </div>
              </dl>
              {!!fields.length && (
                <div className="lcm-parameters">
                  {fields.map((field) => (
                    <ParameterInput
                      key={field.key}
                      field={field}
                      value={parameters[field.key]}
                      onChange={(value) => updateParameter(field.key, value)}
                    />
                  ))}
                </div>
              )}
              {(selectedBlocked || busy) && (
                <p className="lcm-notice">{selectedBlocked || tr('正在处理，请稍候…')}</p>
              )}
              <div className="prefs-actions">
                <button
                  className="secondary"
                  disabled={!!selectedBlocked || busy}
                  onClick={() => void runPreview()}
                >
                  {selected.effect === 'read' ? tr('运行只读检查') : tr('预览变更')}
                </button>
              </div>

              {plan && selected.effect === 'read' && (
                <section className="lcm-result-panel" aria-label={tr('只读检查结果')}>
                  <h5>{tr('检查结果')}</h5>
                  {plan.operation === 'lcm.preset.apply' && (
                    <p className="hint">{tr('预设应用仅提供预览，不修改环境变量或运行时配置。')}</p>
                  )}
                  <ResultRows data={plan.data} />
                </section>
              )}

              {plan && selected.effect === 'write' && (
                <section className="lcm-confirm" aria-label={tr('确认 LCM 变更')}>
                  <h5>{tr('确认本次变更')}</h5>
                  <dl className="lcm-facts">
                    <div>
                      <dt>{tr('目标')}</dt>
                      <dd>{operationTarget(selected.id)}</dd>
                    </div>
                    <div>
                      <dt>{tr('影响')}</dt>
                      <dd>{operationImpact(selected.id, plan.data)}</dd>
                    </div>
                    <div>
                      <dt>{tr('备份')}</dt>
                      <dd>{plan.backup}</dd>
                    </div>
                    <div>
                      <dt>{tr('恢复')}</dt>
                      <dd>{plan.restore}</dd>
                    </div>
                    <div>
                      <dt>{tr('模型')}</dt>
                      <dd>{modelCallsText(plan.modelCalls)}</dd>
                    </div>
                  </dl>
                  {!plan.executable && (
                    <p className="lcm-notice">{tr('当前预览没有可执行的变更，确认执行保持禁用。')}</p>
                  )}
                  <label className="lcm-check">
                    <input
                      type="checkbox"
                      aria-label={tr('我已核对目标、影响、备份与恢复方式')}
                      checked={acknowledged}
                      onChange={(event) => setAcknowledged(event.target.checked)}
                    />
                    {tr('我已核对目标、影响、备份与恢复方式')}
                  </label>
                  <div className="prefs-actions">
                    <button
                      className="secondary"
                      disabled={busy}
                      onClick={() => {
                        setPlan(undefined)
                        setPlanCommand(undefined)
                        setAcknowledged(false)
                      }}
                    >
                      {tr('取消')}
                    </button>
                    <button
                      className="primary"
                      disabled={
                        busy || !acknowledged || !plan.executable || !plan.confirmation || !!selectedBlocked
                      }
                      onClick={() => void execute()}
                    >
                      <Check /> {tr('确认执行')}
                    </button>
                  </div>
                </section>
              )}

              {receipt && (
                <section className="lcm-receipt" aria-label={tr('LCM 回执')}>
                  <h5>
                    {tr('回执 ·')}{' '}
                    {receipt.status === 'completed'
                      ? tr('已完成')
                      : receipt.status === 'rejected'
                        ? tr('未执行')
                        : tr('结果未知')}
                  </h5>
                  <p>
                    {tr('请求')} {receipt.requestId}
                    {receipt.operation ? ` · ${operationName(receipt.operation)}` : ''}
                  </p>
                  <BackupSummary path={receipt.backupPath} restore={receiptOperation?.restore} />
                  {receipt.data && <ResultRows data={receipt.data} />}
                </section>
              )}
            </article>
          )}
        </>
      ) : (
        <section className="lcm-usage" aria-label={tr('LCM 用量与 trace')}>
          <div className="lcm-usage-head">
            <div>
              <h4>{tr('服务方确认用量')}</h4>
              <p className="hint">{tr('未知量保持未知；缓存与推理是上级量的子集，不重复累加。')}</p>
            </div>
            <button className="secondary" disabled={usageDisabled} onClick={() => void loadUsage()}>
              <RefreshCw /> {usageBusy ? tr('正在读取…') : tr('读取用量与 trace')}
            </button>
          </div>
          {!sessionId && <p className="lcm-notice">{tr('请选择会话后读取用量与 trace。')}</p>}
          {usageDisabled && sessionId && !usageBusy && (
            <p className="lcm-notice">{tr('当前状态无法读取用量与 trace。')}</p>
          )}
          {usage && (
            <>
              <p className="lcm-recording">
                <ShieldCheck /> Trace：{recordingLabel(trace?.recording || usage.recording)}{' '}
                {tr('· 当前 turn 上下文记录')}{' '}
                {usage.contextUsage?.length ? usage.contextUsage.length + tr(' 条') : tr('未报告')}
              </p>
              <dl className="lcm-metrics" aria-label={tr('LCM 用量指标')}>
                {usageMetrics(usage.usage).map((metric) => (
                  <div key={metric.label}>
                    <dt>{metric.label}</dt>
                    <dd>{metric.value}</dd>
                    {metric.hint && <small>{metric.hint}</small>}
                  </div>
                ))}
              </dl>
              <details className="lcm-unknowns" open>
                <summary>{tr('未知与不完整项')}</summary>
                <dl className="lcm-result">
                  {unknownUsageRows(usage.usage).map(([label, value]) => (
                    <div key={label}>
                      <dt>{label}</dt>
                      <dd>{value}</dd>
                    </div>
                  ))}
                </dl>
              </details>
              <h5>{tr('上下文请求 trace')}</h5>
              {contextRows.length ? (
                <div className="lcm-table-wrap">
                  <table className="lcm-table">
                    <thead>
                      <tr>
                        <th>{tr('请求')}</th>
                        <th>{tr('状态')}</th>
                        <th>HTTP</th>
                        <th>{tr('发送输入')}</th>
                        <th>{tr('缓存读/写')}</th>
                        <th>{tr('输出')}</th>
                        <th>{tr('推理')}</th>
                        <th>{tr('费用')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {contextRows.map((row) => {
                        const detail = row.usage || receipts.get(row.request_id)
                        return (
                          <tr key={row.request_id}>
                            <td>
                              <code>{row.request_id}</code>
                              <small>{detail?.purpose || row.coverage || tr('用途未报告')}</small>
                            </td>
                            <td>{detail?.status || row.prepare || row.preflight || tr('未知')}</td>
                            <td>{formatCount(row.http_attempts)}</td>
                            <td>{formatCount(detail?.sent_input)}</td>
                            <td>
                              {formatCount(detail?.tokens?.cache_read)} /{' '}
                              {formatCount(detail?.tokens?.cache_write)}
                            </td>
                            <td>{formatCount(detail?.tokens?.output)}</td>
                            <td>{formatCount(detail?.reasoning)}</td>
                            <td>{formatCost(detail?.estimated_cost_usd)}</td>
                          </tr>
                        )
                      })}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="hint">{tr('暂无上下文请求记录。旧会话可能只有对话历史。')}</p>
              )}
              <p className="hint">{tr('Trace 只展示计数与状态，不展示提示词、原文、工具参数或内部路径。')}</p>
            </>
          )}
        </section>
      )}
      <p className="lcm-privacy">
        <CircleAlert /> {tr('维护操作只作用于当前项目；界面不会显示内部数据库路径或敏感内容。')}
      </p>
    </section>
  )
}
