import { useMemo, useRef, useState } from 'react'
import { ArrowLeft, Download, RefreshCw, Search, ShieldCheck } from 'lucide-react'
import {
  api,
  cache,
  err,
  id,
  saveBlob,
  ServiceError,
  url,
  useGet,
  type SkillArguments,
  type SkillCatalog,
  type SkillOperation,
  type SkillParameter,
  type SkillReceipt,
  type SkillRequest,
  type SkillSupport,
} from './api'
import { tr, useLocale } from './locale'
import './skills.css'

const labels: Record<string, string> = {
  adopt: '采用技能',
  approve: '通过审核',
  archive: '归档技能',
  audit: '本机审计',
  backup: '创建备份',
  backups: '备份列表',
  'bundled-diff': '随包差异',
  'bundled-modified': '随包修改',
  'bundled-opt-in': '启用随包播种',
  'bundled-opt-out': '停用随包播种',
  'bundled-remove': '移除随包副本',
  'bundled-reset': '重置随包技能',
  'bundled-sync': '同步随包技能',
  'curator-pause': '暂停整理',
  'curator-resume': '恢复整理',
  'curator-run': '运行整理',
  'curator-status': '整理状态',
  'generation-activate': '固定当前代',
  'generation-status': '查看代际',
  'hub-browse': '浏览本机市场',
  'hub-inspect': '检查技能来源',
  'hub-install': '安装 Hub 技能',
  'hub-installed': '已安装 Hub 技能',
  'hub-publish': '发布到 Hub',
  'hub-search': '搜索技能',
  'hub-snapshot-export': '导出来源快照',
  'hub-snapshot-import': '导入来源快照',
  'hub-uninstall': '卸载 Hub 技能',
  'hub-update': '更新 Hub 技能',
  'hub-update-check': '检查 Hub 更新',
  ledger: '操作账簿',
  list: '技能清单',
  mode: '技能写入策略',
  'optional-list': '可选技能',
  'optional-restore': '恢复可选技能',
  'org-clear': '清除组织镜像标记',
  'org-propose': '提交组织提案',
  'org-pull': '拉取组织技能',
  pending: '待审核写入',
  pin: '固定版本',
  reject: '拒绝写入',
  restore: '恢复归档',
  'restore-backup': '恢复备份',
  rollback: '回退事务',
  scan: '扫描项目技能',
  setup: '检查依赖与凭据',
  'sync-device': '设置设备名',
  'sync-off': '关闭技能同步',
  'sync-on': '开启技能同步',
  'sync-pull': '拉取同步',
  'sync-push': '推送同步',
  'sync-status': '同步状态',
  'tap-add': '添加来源',
  'tap-list': '来源列表',
  'tap-remove': '移除来源',
  unpin: '取消版本固定',
  usage: '使用记录',
}

const supportMeta: Record<SkillSupport, { label: string; className: string }> = {
  supported: { label: '已支持', className: 'skill-support-supported' },
  partial: { label: '局部支持', className: 'skill-support-partial' },
  restricted: { label: '受限', className: 'skill-support-restricted' },
}
const supportOrder: SkillSupport[] = ['supported', 'partial', 'restricted']
const modeLabels = {
  read: '只读',
  'preview-execute': '预览 → 确认 → 执行',
  'read-or-preview-execute': '只读或预览 → 确认 → 执行',
}
const operationLabel = (id: string) => (labels[id] ? tr(labels[id]) : id)
const modeLabel = (mode: keyof typeof modeLabels) => tr(modeLabels[mode])
const supportLabel = (support: SkillSupport) => tr(supportMeta[support].label)
const supportClass = (support: SkillSupport) => supportMeta[support].className
const parameterLabels: Record<string, string> = {
  name: '名称 / 标识',
  query: '检索词',
  source: '来源过滤',
  category: '分类 / 仓库内路径',
  location: '公开仓库位置',
  version: '精确版本',
  force: '允许覆盖本地修改',
  restore: '恢复原始字节',
  dry_run: '只预览，不提交变更',
  consolidate: '允许模型辅助整理',
  online: '主动在线搜索',
  expected_digest: '未变更摘要',
  reason: '备份原因',
  repo: '公开 GitHub owner/repo',
  protect_ids: '整理时不得裁掉的 ID',
  snapshot: '快照 JSON',
  remote_origin: '精确远端 origin',
}
const remoteOrigins = new Set(['sync-pull', 'sync-push', 'org-pull', 'org-propose'])
const networkWrites = new Set(['sync-push', 'org-propose', 'hub-publish'])
const parameterLimits: Record<string, number> = {
  name: 256,
  query: 220,
  source: 80,
  category: 180,
  location: 750,
  version: 64,
  expected_digest: 64,
  reason: 160,
  repo: 200,
  remote_origin: 500,
}

type Values = Record<string, string | boolean | string[]>
type Selection = { id: string; values?: Values; key: number }
type Phase = 'form' | 'preview' | 'receipt'

const blankValues = (operation: SkillOperation): Values =>
  Object.fromEntries(
    operation.parameters.map((parameter) => [
      parameter.name,
      parameter.type === 'boolean' ? false : parameter.type === 'string_list' ? [] : '',
    ]),
  )

function record(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : undefined
}

function rows(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value) ? value.map(record).filter((row): row is Record<string, unknown> => !!row) : []
}

function text(value: unknown) {
  return typeof value === 'string' || typeof value === 'number' ? String(value) : ''
}

function listValue(value: unknown) {
  return Array.isArray(value) ? value.map(text).filter(Boolean) : []
}

function splitList(value: string) {
  return value
    .split(/[\r\n,，]+/)
    .map((item) => item.trim())
    .filter(Boolean)
}

function buildArguments(operation: SkillOperation, values: Values) {
  const args: Record<string, unknown> = {}
  for (const parameter of operation.parameters) {
    const value = values[parameter.name]
    if (parameter.type === 'boolean') {
      args[parameter.name] = value === true
    } else if (parameter.type === 'string_list') {
      args[parameter.name] = Array.isArray(value) ? value : splitList(text(value))
    } else if (parameter.type === 'object') {
      const body = text(value).trim()
      if (body) {
        try {
          const parsed: unknown = JSON.parse(body)
          if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed))
            throw Error(tr('快照必须是 JSON 对象。'))
          args[parameter.name] = parsed
        } catch (error) {
          throw Error(error instanceof Error ? error.message : tr('快照 JSON 无效。'))
        }
      }
    } else if (parameter.type === 'integer') {
      if (text(value).trim()) args[parameter.name] = Number(value)
    } else if (text(value).trim()) {
      args[parameter.name] = text(value).trim()
    }
  }
  return args as SkillArguments
}

function validateArguments(operation: SkillOperation, args: SkillArguments, localOnly: boolean) {
  for (const parameter of operation.parameters) {
    const value = (args as Record<string, unknown>)[parameter.name]
    if (parameter.required && (value == null || value === '' || (Array.isArray(value) && !value.length))) {
      const label = parameterLabels[parameter.name] ? tr(parameterLabels[parameter.name]) : parameter.name
      return tr('请填写 {name}。').replace('{name}', label)
    }
  }
  if (operation.id === 'hub-inspect' && !args.name && !args.location)
    return tr('请填写 Hub 标识或公开仓库位置。')
  if (remoteOrigins.has(operation.id)) {
    if (!args.remote_origin) return tr('请填写并核对精确远端 origin。')
    try {
      const target = new URL(args.remote_origin)
      if (
        !['http:', 'https:'].includes(target.protocol) ||
        !target.hostname ||
        target.username ||
        target.password ||
        target.search ||
        target.hash
      )
        throw Error()
    } catch {
      return tr('远端 origin 必须是无账号、查询参数或片段的 HTTP(S) 地址。')
    }
  }
  if (operation.id === 'hub-search' && localOnly && args.online)
    return tr('仅本机模式已开启，不能发送在线检索词。')
  return ''
}

function isReadOnly(operation: SkillOperation, args: SkillArguments) {
  if (operation.id === 'mode' && !args.name) return true
  return operation.executionMode === 'read'
}

function PermissionFacts({ operation }: { operation: SkillOperation }) {
  return (
    <dl className="skill-facts">
      <div>
        <dt>{tr('GUI 路径')}</dt>
        <dd>
          <code>{operation.guiPath}</code>
        </dd>
      </div>
      <div>
        <dt>{tr('执行模式')}</dt>
        <dd>{modeLabel(operation.executionMode)}</dd>
      </div>
      <div>
        <dt>{tr('权限')}</dt>
        <dd>{operation.permissions.join('、')}</dd>
      </div>
      <div>
        <dt>{tr('网络费用')}</dt>
        <dd>
          {operation.cost.network === 'none'
            ? tr('无')
            : operation.cost.network === 'read'
              ? tr('网络读取')
              : tr('网络写入')}
        </dd>
      </div>
      <div>
        <dt>{tr('模型调用')}</dt>
        <dd>
          {operation.cost.model === 'none'
            ? tr('无')
            : operation.cost.model === 'optional'
              ? tr('可选')
              : tr('需要')}
          {operation.cost.billing !== 'none' ? ' · ' + tr('计费') + ' ' + operation.cost.billing : ''}
        </dd>
      </div>
      <div>
        <dt>{tr('接收者')}</dt>
        <dd>{operation.recipient}</dd>
      </div>
      <div>
        <dt>{tr('恢复规则')}</dt>
        <dd>
          <code>{operation.recovery}</code>
        </dd>
      </div>
      <div>
        <dt>{tr('参数')}</dt>
        <dd>
          {operation.parameters.length
            ? operation.parameters
                .map((parameter) => parameter.name + (parameter.required ? tr('（必填）') : ''))
                .join('、')
            : tr('无')}
        </dd>
      </div>
    </dl>
  )
}

function Json({ value }: { value: unknown }) {
  return <pre className="skill-json">{JSON.stringify(value, null, 2)}</pre>
}

function PreviewFacts({ receipt, operation }: { receipt: SkillReceipt; operation: SkillOperation }) {
  const preview = receipt.preview
  if (!preview) return null
  return (
    <div className="market-sample skill-preview-facts">
      <p>
        <b>{tr('作用范围')}</b>　{preview.scope?.role || tr('当前角色')} ·{' '}
        {preview.scope?.workspaceId || tr('当前项目')}
      </p>
      {!!preview.remoteOrigin && (
        <p className="skill-target">
          <b>{tr('精确远端来源')}</b>　<code>{preview.remoteOrigin}</code>
        </p>
      )}
      <p>
        <b>{tr('目标与参数')}</b>
      </p>
      <Json value={preview.target || {}} />
      {!!preview.changes && (
        <>
          <p>
            <b>{tr('预览变更')}</b>
          </p>
          <Json value={preview.changes} />
        </>
      )}
      <p className="hint">
        {tr('权限')} {preview.permissions?.join('、') || operation.permissions.join('、')} {tr('· 接收者')}{' '}
        {preview.recipient || operation.recipient} {tr('· 恢复')} {preview.recovery || operation.recovery}
      </p>
      {!!preview.baseDigest && (
        <p className="hint">
          {tr('状态摘要')} <code>{preview.baseDigest}</code>
        </p>
      )}
    </div>
  )
}

function ResultView({
  receipt,
  operation,
  onChoose,
}: {
  receipt: SkillReceipt
  operation: SkillOperation
  onChoose: (id: string, values?: Values) => void
}) {
  const result = receipt.result
  if (!result) return null
  const skills = rows(result.skills)
  const entries = rows(result.entries)
  const backups = rows(result.backups)
  const pending = rows(result.pending)
  const snapshot = record(result.snapshot)
  const backupPath = text(result.path)
  const backupId = backupPath ? backupPath.split(/[\\/]/).filter(Boolean).at(-1) || '' : ''

  function downloadSnapshot() {
    if (!snapshot) return
    saveBlob(
      new Blob([JSON.stringify(snapshot, null, 2)], { type: 'application/json' }),
      'misaka-skills-snapshot.json',
    )
  }

  return (
    <div className="skill-result" aria-label={tr('操作结果')}>
      {operation.id === 'list' || operation.id === 'optional-list' ? (
        skills.length ? (
          <div className="market-list">
            {skills.map((skill, index) => (
              <article key={text(skill.name) + index}>
                <b>{text(skill.name) || tr('未命名技能')}</b>
                <small>
                  {text(skill.layer)} · {text(skill.source) || tr('本机')} · {text(skill.path)}
                </small>
                <div className="market-buttons">
                  <button
                    type="button"
                    className="text-btn"
                    onClick={() => onChoose('pin', { name: text(skill.name) })}
                  >
                    {tr('固定版本')}
                  </button>
                  <button
                    type="button"
                    className="text-btn"
                    onClick={() => onChoose('archive', { name: text(skill.name) })}
                  >
                    {tr('归档')}
                  </button>
                  <button
                    type="button"
                    className="text-btn"
                    onClick={() => onChoose('setup', { name: text(skill.name) })}
                  >
                    {tr('检查依赖')}
                  </button>
                </div>
              </article>
            ))}
          </div>
        ) : (
          <p className="hint">{tr('当前项目没有可见技能。')}</p>
        )
      ) : operation.id === 'ledger' ? (
        entries.length ? (
          <div className="market-list">
            {entries.map((entry) => (
              <article key={text(entry.id)}>
                <b>
                  {text(entry.action) || tr('事务')} · {text(entry.skill) || tr('未命名')}
                </b>
                <small>
                  <code>{text(entry.id)}</code> · {text(entry.at)} ·{' '}
                  {entry.rollbackable === false ? tr('不可回退') : tr('可回退')}
                </small>
                {entry.rollbackable !== false && (
                  <div className="market-buttons">
                    <button
                      type="button"
                      className="text-btn"
                      onClick={() => onChoose('rollback', { name: text(entry.id) })}
                    >
                      {tr('回退此事务')}
                    </button>
                  </div>
                )}
              </article>
            ))}
          </div>
        ) : (
          <p className="hint">{tr('当前角色和项目没有可回退事务。')}</p>
        )
      ) : operation.id === 'backups' ? (
        backups.length ? (
          <div className="market-list">
            {backups.map((backup) => (
              <article key={text(backup.id)}>
                <b>{text(backup.id)}</b>
                <small>
                  {text(backup.reason) || tr('手动备份')} · {text(backup.created_at) || text(backup.created)}
                </small>
                <div className="market-buttons">
                  <button
                    type="button"
                    className="text-btn"
                    onClick={() => onChoose('restore-backup', { name: text(backup.id) })}
                  >
                    {tr('恢复此备份')}
                  </button>
                </div>
              </article>
            ))}
          </div>
        ) : (
          <p className="hint">{tr('当前角色还没有备份。')}</p>
        )
      ) : operation.id === 'pending' ? (
        pending.length ? (
          <div className="market-list">
            {pending.map((item) => (
              <article key={text(item.id)}>
                <b>{text(item.summary) || text(item.id)}</b>
                <small>
                  <code>{text(item.id)}</code>
                </small>
                <div className="market-buttons">
                  <button
                    type="button"
                    className="text-btn"
                    onClick={() => onChoose('approve', { name: text(item.id) })}
                  >
                    {tr('通过审核')}
                  </button>
                  <button
                    type="button"
                    className="text-btn"
                    onClick={() => onChoose('reject', { name: text(item.id) })}
                  >
                    {tr('拒绝')}
                  </button>
                </div>
              </article>
            ))}
          </div>
        ) : (
          <p className="hint">{tr('当前角色和项目没有待审核写入。')}</p>
        )
      ) : operation.id === 'hub-snapshot-export' && snapshot ? (
        <>
          <p className="hint">{tr('快照只包含来源与安装清单，不包含技能脚本执行权。')}</p>
          <Json value={snapshot} />
          <div className="market-buttons">
            <button type="button" className="secondary" onClick={downloadSnapshot}>
              <Download />
              {tr('下载快照 JSON')}
            </button>
            <button
              type="button"
              className="primary"
              onClick={() => onChoose('hub-snapshot-import', { snapshot: JSON.stringify(snapshot, null, 2) })}
            >
              {tr('载入导入表单')}
            </button>
          </div>
        </>
      ) : operation.id === 'generation-status' ? (
        <>
          <Json value={result} />
          {!!result.root_digest && (
            <button
              type="button"
              className="secondary"
              onClick={() => onChoose('generation-activate', { expected_digest: text(result.root_digest) })}
            >
              {tr('固定此代')}
            </button>
          )}
        </>
      ) : operation.id === 'scan' ? (
        skills.length ? (
          <div className="market-list">
            {skills.map((skill, index) => (
              <article key={text(skill.skill) + index}>
                <b>
                  {text(skill.skill)} · {text(skill.verdict)}
                </b>
                <p>{text(skill.summary)}</p>
                {!!text(skill.report) && <pre className="skill-json">{text(skill.report)}</pre>}
              </article>
            ))}
          </div>
        ) : (
          <p className="hint">{tr('项目 skills/ 目录没有扫描到技能。')}</p>
        )
      ) : operation.id === 'backup' && backupId ? (
        <>
          <p className="hint">
            {tr('已创建备份')} {backupId}
            {tr('。恢复前会先保存当前状态的安全快照。')}
          </p>
          <button
            type="button"
            className="secondary"
            onClick={() => onChoose('restore-backup', { name: backupId })}
          >
            {tr('恢复此备份')}
          </button>
        </>
      ) : (
        <Json value={result} />
      )}
    </div>
  )
}

function ParameterField({
  parameter,
  value,
  localOnly,
  disabled,
  change,
}: {
  parameter: SkillParameter
  value: string | boolean | string[]
  localOnly: boolean
  disabled: boolean
  change: (value: string | boolean | string[]) => void
}) {
  const label = parameterLabels[parameter.name] ? tr(parameterLabels[parameter.name]) : parameter.name
  const description = parameter.description
  if (parameter.type === 'boolean') {
    const checked = value === true
    const locked = parameter.name === 'online' && localOnly
    return (
      <label className="market-selector skill-checkbox">
        <input
          type="checkbox"
          checked={locked ? false : checked}
          disabled={disabled || locked}
          onChange={(event) => change(event.target.checked)}
        />
        <span>
          {label}
          {description && <small>{description}</small>}
          {locked && <small>{tr('仅本机模式已开启，在线搜索不可用。')}</small>}
        </span>
      </label>
    )
  }
  if (parameter.choices?.length) {
    return (
      <label>
        {label}
        <select
          aria-label={label}
          value={text(value)}
          disabled={disabled}
          onChange={(event) => change(event.target.value)}
        >
          <option value="">{parameter.required ? tr('请选择') : tr('不修改')}</option>
          {parameter.choices.map((choice) => (
            <option key={choice} value={choice}>
              {choice}
            </option>
          ))}
        </select>
        {description && <small>{description}</small>}
      </label>
    )
  }
  if (parameter.type === 'object' || parameter.type === 'string_list') {
    return (
      <label>
        {label}
        <textarea
          aria-label={label}
          rows={parameter.type === 'object' ? 8 : 4}
          value={Array.isArray(value) ? value.join('\n') : text(value)}
          disabled={disabled}
          onChange={(event) => change(event.target.value)}
          placeholder={parameter.type === 'object' ? '{"skills": [], "taps": []}' : tr('每行一个 ID')}
        />
        {description && <small>{description}</small>}
      </label>
    )
  }
  return (
    <label>
      {label}
      <input
        aria-label={label}
        type={parameter.type === 'integer' ? 'number' : 'text'}
        value={text(value)}
        disabled={disabled}
        maxLength={parameterLimits[parameter.name] || 750}
        onChange={(event) => change(event.target.value)}
      />
      {description && <small>{description}</small>}
    </label>
  )
}

function OperationDetail({
  operation,
  path,
  initialValues,
  localOnly,
  onBack,
  onChoose,
  onChanged,
}: {
  operation: SkillOperation
  path: string
  initialValues?: Values
  localOnly: boolean
  onBack: () => void
  onChoose: (id: string, values?: Values) => void
  onChanged: () => void
}) {
  useLocale()
  const [values, setValues] = useState<Values>(() => initialValues || blankValues(operation))
  const [phase, setPhase] = useState<Phase>('form')
  const [preview, setPreview] = useState<SkillReceipt>()
  const [receipt, setReceipt] = useState<SkillReceipt>()
  const [requestId, setRequestId] = useState('')
  const [executeId, setExecuteId] = useState('')
  const [pending, setPending] = useState<'preview' | 'execute'>()
  const [confirmed, setConfirmed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState('')
  const [conflict, setConflict] = useState(false)
  const [lookupId, setLookupId] = useState('')
  const restricted = operation.support === 'restricted'
  const previewArgs = useRef<SkillArguments | undefined>(undefined)

  function reset() {
    setPhase('form')
    setPreview(undefined)
    setReceipt(undefined)
    setRequestId('')
    setExecuteId('')
    setPending(undefined)
    setConfirmed(false)
    setProblem('')
    setConflict(false)
    previewArgs.current = undefined
  }

  function change(name: string, value: string | boolean | string[]) {
    setValues((current) => ({ ...current, [name]: value }))
    setProblem('')
  }

  async function runPreview(fresh = false) {
    if (busy || restricted) return
    let args: SkillArguments
    try {
      args = buildArguments(operation, values)
    } catch (error) {
      setProblem(error instanceof Error ? error.message : tr('参数无效。'))
      return
    }
    const invalid = validateArguments(operation, args, localOnly)
    if (invalid) {
      setProblem(invalid)
      return
    }
    if (isReadOnly(operation, args)) {
      await runRead(args)
      return
    }
    const ticket = !fresh && requestId ? requestId : id()
    setRequestId(ticket)
    setLookupId(ticket)
    previewArgs.current = args
    setPending('preview')
    setBusy(true)
    setProblem('')
    setConflict(false)
    try {
      const result = await api.post<SkillReceipt>(path + '/preview', {
        requestId: ticket,
        operation: operation.id,
        arguments: args,
      } satisfies SkillRequest)
      if (result.status === 'previewed' && result.confirmation && result.preview) {
        setPreview(result)
        setReceipt(undefined)
        setPhase('preview')
        setConfirmed(false)
      } else {
        setProblem(result.error || tr('预览未获确认，请检查参数后重试。'))
        setPhase('form')
      }
    } catch (error) {
      setPreview(undefined)
      setConfirmed(false)
      setPhase('form')
      if (error instanceof ServiceError && error.status === 409) {
        setConflict(true)
        setProblem(tr('同一请求编号不能提交不同内容。请使用新请求号重新预览。'))
      } else {
        setProblem(err(error) + tr(' 未自动重发；可查询原回执。'))
      }
    } finally {
      setBusy(false)
    }
  }

  async function runRead(args: SkillArguments) {
    const ticket = id()
    setRequestId(ticket)
    setLookupId(ticket)
    setPending(undefined)
    setBusy(true)
    setProblem('')
    setConflict(false)
    try {
      const result = await api.post<SkillReceipt>(path + '/execute', {
        requestId: ticket,
        operation: operation.id,
        arguments: args,
      } satisfies SkillRequest)
      setReceipt(result)
      setPhase('receipt')
      if (result.status === 'unknown')
        setProblem(tr('操作结果未知，未自动重发。请查询原回执，不要重复执行。'))
      onChanged()
    } catch (error) {
      const unknown: SkillReceipt = {
        requestId: ticket,
        operation: operation.id,
        status: 'unknown',
        error: err(error),
      }
      setReceipt(unknown)
      setPhase('receipt')
      setProblem(tr('请求结果未知，未自动重发。请查询原回执，不要重复执行。'))
    } finally {
      setBusy(false)
    }
  }

  async function execute() {
    if (!preview?.confirmation || !confirmed || busy) return
    const args = buildArguments(operation, values)
    const ticket = executeId || id()
    setExecuteId(ticket)
    setLookupId(ticket)
    setPending('execute')
    setBusy(true)
    setProblem('')
    setConflict(false)
    try {
      const result = await api.post<SkillReceipt>(path + '/execute', {
        requestId: ticket,
        operation: operation.id,
        arguments: args,
        confirmation: preview.confirmation,
      } satisfies SkillRequest)
      setReceipt(result)
      setPhase('receipt')
      if (result.status === 'unknown')
        setProblem(tr('操作结果未知，未自动重发。请查询原回执，不要重复执行。'))
      if (result.status === 'completed' || result.status === 'accepted') onChanged()
    } catch (error) {
      if (error instanceof ServiceError && error.status === 409) {
        setConflict(true)
        setPhase('form')
        setProblem(tr('确认已使用、过期、状态已变化或请求内容冲突。请重新预览，未自动重发。'))
      } else {
        const unknown: SkillReceipt = {
          requestId: ticket,
          operation: operation.id,
          status: 'unknown',
          error: err(error),
        }
        setReceipt(unknown)
        setPhase('receipt')
        setProblem(tr('请求结果未知，未自动重发。请查询原回执，不要重复执行。'))
      }
    } finally {
      setBusy(false)
    }
  }

  async function lookup(ticket: string) {
    const value = ticket.trim()
    if (!value || busy) return
    setBusy(true)
    setProblem('')
    try {
      const result = await api.get<SkillReceipt>(path + '/receipts/' + url(value))
      setLookupId(value)
      setReceipt(result)
      setPhase('receipt')
      let sameArguments = false
      try {
        sameArguments =
          !!previewArgs.current &&
          JSON.stringify(buildArguments(operation, values)) === JSON.stringify(previewArgs.current)
      } catch {
        sameArguments = false
      }
      if (
        pending === 'preview' &&
        sameArguments &&
        result.status === 'previewed' &&
        result.confirmation &&
        result.preview
      ) {
        setRequestId(result.requestId)
        setPreview(result)
        setPhase('preview')
      }
      if (result.status === 'unknown') setProblem(tr('回执仍为未知结果，未自动重发。请勿重复执行。'))
    } catch (error) {
      setProblem(err(error))
    } finally {
      setBusy(false)
    }
  }

  const args = useMemo(() => {
    try {
      return buildArguments(operation, values)
    } catch {
      return {} as SkillArguments
    }
  }, [operation, values])
  const readOnly = isReadOnly(operation, args)
  const exactOrigin = remoteOrigins.has(operation.id)
  const remoteWrite = networkWrites.has(operation.id)
  const activeTicket = executeId || requestId || lookupId

  return (
    <div className="market-detail skill-operation-detail">
      <button type="button" className="text-btn" onClick={onBack} disabled={busy}>
        <ArrowLeft size={14} /> {tr('返回操作目录')}
      </button>
      <div className="market-heading">
        <ShieldCheck />
        <h3>{operationLabel(operation.id)}</h3>
        <span className={supportClass(operation.support)}>{supportLabel(operation.support)}</span>
        <code>{operation.id}</code>
      </div>
      {!!operation.reason && <p className="market-note">{operation.reason}</p>}
      <PermissionFacts operation={operation} />

      {phase === 'preview' && preview ? (
        <>
          <PreviewFacts receipt={preview} operation={operation} />
          {readOnly ? (
            <p className="hint">{tr('当前参数按只读操作执行。')}</p>
          ) : (
            <>
              <label className="market-selector skill-checkbox">
                <input
                  type="checkbox"
                  checked={confirmed}
                  disabled={busy}
                  onChange={(event) => setConfirmed(event.target.checked)}
                />
                <span>
                  {exactOrigin
                    ? tr('我已核对精确远端来源、目标参数、权限、费用和恢复规则，允许本次变更。')
                    : remoteWrite
                      ? tr('我已核对接收者和网络写入范围，允许本次变更。')
                      : tr('我已核对目标参数、权限、费用和恢复规则，允许执行此变更。')}
                </span>
              </label>
              <div className="market-buttons">
                <button
                  type="button"
                  className="primary"
                  disabled={!confirmed || busy}
                  onClick={() => void execute()}
                >
                  {tr('确认执行')}
                </button>
                <button type="button" className="secondary" disabled={busy} onClick={() => void runPreview()}>
                  <RefreshCw />
                  {tr('重新读取预览（原请求号）')}
                </button>
                <button type="button" className="text-btn" disabled={busy} onClick={reset}>
                  {tr('取消并修改参数')}
                </button>
              </div>
            </>
          )}
        </>
      ) : phase === 'receipt' && receipt ? (
        <>
          <p
            role={receipt.status === 'unknown' || receipt.status === 'rejected' ? 'alert' : 'status'}
            className={
              receipt.status === 'completed' || receipt.status === 'accepted'
                ? 'positive'
                : receipt.status === 'unknown' || receipt.status === 'rejected'
                  ? 'skill-receipt-bad'
                  : 'hint'
            }
          >
            {tr('回执')} {receipt.status} · <code>{receipt.requestId}</code>
            {receipt.error ? ' · ' + receipt.error : ''}
          </p>
          <ResultView receipt={receipt} operation={operation} onChoose={onChoose} />
          <div className="market-buttons">
            <button type="button" className="secondary" disabled={busy} onClick={reset}>
              {tr('返回操作表单')}
            </button>
            {receipt.status === 'unknown' && (
              <button
                type="button"
                className="primary"
                disabled={busy}
                onClick={() => void lookup(receipt.requestId)}
              >
                {tr('查询原回执')}
              </button>
            )}
          </div>
        </>
      ) : (
        <fieldset disabled={busy || restricted} className="skill-form">
          {operation.parameters.map((parameter) => (
            <ParameterField
              key={parameter.name}
              parameter={parameter}
              value={values[parameter.name] ?? (parameter.type === 'boolean' ? false : '')}
              localOnly={localOnly}
              disabled={busy || restricted}
              change={(value) => change(parameter.name, value)}
            />
          ))}
          {operation.id === 'hub-search' && (
            <p className="hint">
              {tr(
                '输入和打开页面不会外送关键词。只有主动点击“在线搜索”才会把检索词发送到所选市场来源；仅本机模式始终只查本机缓存。',
              )}
            </p>
          )}
          {operation.id === 'hub-install' && (
            <p className="hint">
              {tr('指定 version 时只接受已审核的 GitHub market 缓存；离线或仅本机模式不会自动访问网络。')}
            </p>
          )}
          {operation.id === 'hub-snapshot-import' && (
            <p className="hint">
              {tr('只接受快照 JSON 对象，不接受客户端文件路径。导入会安装来源清单中的技能，仍须预览确认。')}
            </p>
          )}
          {operation.id === 'curator-run' && args.consolidate && (
            <p className="market-note">{tr('已允许模型辅助整理；执行时可能产生模型费用。')}</p>
          )}
          {exactOrigin && (
            <p className="market-note">
              {tr('远端操作必须在预览中核对精确 origin；目标不一致、确认过期或结果未知时不会自动重发。')}
            </p>
          )}
          {readOnly && <p className="hint">{tr('只读操作直接执行，不调用模型，也不提交本地变更。')}</p>}
          <div className="market-buttons">
            {restricted ? (
              <button type="button" className="primary" disabled>
                {tr('受限操作 · 不执行')}
              </button>
            ) : (
              <button type="button" className="primary" disabled={busy} onClick={() => void runPreview(true)}>
                {readOnly ? tr('执行只读操作') : tr('预览变更')}
              </button>
            )}
          </div>
        </fieldset>
      )}

      {!!problem && <p role="alert">{problem}</p>}
      {conflict && phase !== 'preview' && (
        <button type="button" className="secondary" disabled={busy} onClick={() => void runPreview(true)}>
          {tr('使用新请求号重新预览')}
        </button>
      )}
      {(requestId || executeId || lookupId) && (
        <details className="skill-receipt-lookup">
          <summary>{tr('请求回执与幂等查询')}</summary>
          <p className="hint">
            {tr('同一请求号和同一内容返回原回执；同号异内容会冲突。未知结果只查询，不自动重放。')}
          </p>
          <div className="market-buttons">
            <input
              aria-label={tr('请求编号')}
              value={lookupId}
              maxLength={256}
              onChange={(event) => setLookupId(event.target.value)}
              placeholder={tr('输入请求编号')}
            />
            <button
              type="button"
              className="secondary"
              disabled={busy || !lookupId.trim()}
              onClick={() => void lookup(lookupId)}
            >
              {tr('查询回执')}
            </button>
            {pending === 'preview' && requestId && phase === 'form' && (
              <button type="button" className="text-btn" disabled={busy} onClick={() => void runPreview()}>
                {tr('重试预览（原请求号）')}
              </button>
            )}
            {pending === 'execute' && executeId && phase === 'form' && (
              <button
                type="button"
                className="text-btn"
                disabled={busy}
                onClick={() => void lookup(executeId)}
              >
                {tr('查询执行回执')}
              </button>
            )}
          </div>
        </details>
      )}
    </div>
  )
}

export function SkillOperations({
  w,
  localOnly = false,
  initialOperation,
  onPrivateMethods,
}: {
  w: string
  localOnly?: boolean
  initialOperation?: string
  onPrivateMethods?: () => void
}) {
  useLocale()
  const path = '/workspaces/' + url(w) + '/skills'
  const { data, error, refetch } = useGet<SkillCatalog>(path, !!w)
  const [selection, setSelection] = useState<Selection | null>(
    initialOperation ? { id: initialOperation, key: 0 } : null,
  )
  const [query, setQuery] = useState('')
  const [support, setSupport] = useState<SkillSupport | ''>('')
  const sequence = useRef(0)
  const active = data?.operations.find((operation) => operation.id === selection?.id)

  function choose(operation: string, values?: Values) {
    setSelection({ id: operation, values, key: ++sequence.current })
  }

  const counts = useMemo(
    () =>
      supportOrder.reduce<Record<SkillSupport, number>>(
        (all, key) => ({
          ...all,
          [key]: data?.operations.filter((item) => item.support === key).length || 0,
        }),
        { supported: 0, partial: 0, restricted: 0 },
      ),
    [data],
  )
  const visible = supportOrder
    .filter((key) => !support || support === key)
    .map((key) => ({
      key,
      operations: (data?.operations || []).filter((operation) => {
        if (operation.support !== key) return false
        const term = query.trim().toLowerCase()
        return (
          !term ||
          [
            operation.id,
            operationLabel(operation.id),
            operation.recipient,
            operation.guiPath,
            operation.reason,
          ]
            .join(' ')
            .toLowerCase()
            .includes(term)
        )
      }),
    }))
    .filter((group) => group.operations.length)

  return (
    <section className="skill-operations" aria-label={tr('技能操作目录')}>
      <header className="skill-operations-head">
        <div>
          <h3>{tr('技能操作目录')}</h3>
          <p>
            {tr('当前项目 · 角色')} <code>{data?.scope.role || 'last_order'}</code> {tr('· 核心角色技能存储')}
          </p>
        </div>
        <strong>
          {data?.operations.length || 0} {tr('项 ·')} {counts.supported} {tr('支持 ·')} {counts.partial}{' '}
          {tr('局部 ·')} {counts.restricted} {tr('受限')}
        </strong>
      </header>
      {localOnly && (
        <p className="market-note">
          {tr(
            '仅本机模式已开启。目录和搜索只查本机；在线检索不可用，外部读取与写入仍由本机服务拒绝或要求精确确认。',
          )}
        </p>
      )}
      {error && (
        <p role="alert">
          {err(error)}{' '}
          <button type="button" className="text-btn" onClick={() => void refetch()}>
            {tr('重新读取目录')}
          </button>
        </p>
      )}
      {!data && !error && <p className="hint">{tr('正在读取技能操作目录…')}</p>}
      {data && active ? (
        <OperationDetail
          key={selection?.key}
          operation={active}
          path={path}
          initialValues={selection?.values}
          localOnly={localOnly}
          onBack={() => setSelection(null)}
          onChoose={choose}
          onChanged={() => {
            void cache.invalidateQueries({ queryKey: ['/workspaces/' + url(w) + '/market'] })
          }}
        />
      ) : data ? (
        <>
          <div className="market-tools">
            <div className="search">
              <Search />
              <input
                type="search"
                aria-label={tr('搜索技能操作')}
                placeholder={tr('搜索操作、权限、接收者或恢复规则')}
                value={query}
                onChange={(event) => setQuery(event.target.value)}
              />
            </div>
            <select
              aria-label={tr('按支持状态筛选')}
              value={support}
              onChange={(event) => setSupport(event.target.value as SkillSupport | '')}
            >
              <option value="">{tr('全部支持状态')}</option>
              {supportOrder.map((key) => (
                <option key={key} value={key}>
                  {supportLabel(key)} · {counts[key]}
                </option>
              ))}
            </select>
          </div>
          <div className="skill-quicklinks" aria-label={tr('常用技能入口')}>
            <button type="button" className="secondary" onClick={() => choose('list')}>
              {tr('技能清单与归档')}
            </button>
            <button type="button" className="secondary" onClick={() => choose('ledger')}>
              {tr('版本与回退')}
            </button>
            <button type="button" className="secondary" onClick={() => choose('backups')}>
              {tr('备份与恢复')}
            </button>
            <button type="button" className="secondary" onClick={() => choose('hub-snapshot-export')}>
              {tr('来源快照')}
            </button>
            {onPrivateMethods && (
              <button type="button" className="text-btn" onClick={onPrivateMethods}>
                {tr('私人方法 · learn/refine')}
              </button>
            )}
          </div>
          {visible.map((group) => (
            <section key={group.key} className="skill-operation-group" aria-label={supportLabel(group.key)}>
              <h4>
                {supportLabel(group.key)} · {group.operations.length}
              </h4>
              <div className="market-grid">
                {group.operations.map((operation) => (
                  <button
                    type="button"
                    className="market-card skill-operation-card"
                    key={operation.id}
                    onClick={() => choose(operation.id)}
                  >
                    <span>
                      <small className={supportClass(operation.support)}>
                        {supportLabel(operation.support)}
                      </small>
                      <small>{modeLabel(operation.executionMode)}</small>
                    </span>
                    <b>{operationLabel(operation.id)}</b>
                    <code>{operation.id}</code>
                    <p>
                      {operation.permissions.join('、')} {tr('· 模型')}{' '}
                      {operation.cost.model === 'none' ? tr('无') : operation.cost.model} {tr('· 接收者')}{' '}
                      {operation.recipient}
                    </p>
                  </button>
                ))}
              </div>
            </section>
          ))}
          {!visible.length && <p className="hint">{tr('没有匹配的技能操作。')}</p>}
          <p className="hint">
            {tr(
              '方法组合与本次研究选择保持独立；技能操作只修改当前项目可见的当前角色状态，不把操作参数写入研究上下文。',
            )}
          </p>
        </>
      ) : null}
      {!data && selection && (
        <p className="hint">
          {tr('正在打开')} {tr(selection.id)}…
        </p>
      )}
    </section>
  )
}
