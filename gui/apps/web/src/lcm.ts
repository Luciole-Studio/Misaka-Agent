import type { ContextUsage } from './api'
import { tr } from './locale'

export type LcmEffect = 'read' | 'write'
export type LcmModelCalls = 'none' | 'on-execute'
export type LcmParameterSchema = {
  $ref?: string
  $defs?: Record<string, LcmParameterSchema>
  definitions?: Record<string, LcmParameterSchema>
  title?: string
  description?: string
  type?: string
  default?: unknown
  enum?: unknown[]
  const?: unknown
  anyOf?: LcmParameterSchema[]
  oneOf?: LcmParameterSchema[]
  properties?: Record<string, LcmParameterSchema>
  required?: string[]
  minimum?: number
  maximum?: number
  minLength?: number
  maxLength?: number
}
export type LcmOperation = {
  id: string
  description: string
  effect: LcmEffect
  permission: string
  requiresConfirmation: boolean
  requiresSession: boolean
  executable: boolean
  modelCalls: LcmModelCalls
  backup: string
  restore: string
  parameters: LcmParameterSchema
}
export type LcmCommand = {
  requestId: string
  workspaceId: string
  operation: string
  sessionId?: string
  parameters: Record<string, unknown>
  confirmation?: string
}
export type LcmPlan = {
  requestId: string
  operation: string
  workspaceId: string
  sessionId?: string | null
  status: 'completed' | 'preview'
  readOnly: boolean
  executable: boolean
  permission: string
  requiresConfirmation: boolean
  modelCalls: LcmModelCalls
  calls: number | null
  target: string
  impact: string
  backup: string
  restore: string
  data: Record<string, unknown>
  planDigest?: string | null
  confirmation?: string | null
}
export type LcmReceipt = {
  requestId: string
  operation?: string
  workspaceId?: string
  sessionId?: string | null
  status: 'accepted' | 'completed' | 'rejected' | 'unknown'
  readOnly?: boolean
  planDigest?: string
  target?: string
  modelCalls?: LcmModelCalls
  calls?: number | null
  backupPath?: string | null
  data?: Record<string, unknown>
}
export type LcmPending = {
  command: LcmCommand
  planDigest?: string
}
export type LcmTokenCounts = {
  input: number
  output: number
  cache_read: number
  cache_write: number
  total: number
}
export type LcmUsageReceipt = {
  request_id: string
  purpose?: string
  status: string
  model?: string
  tokens?: LcmTokenCounts | null
  sent_input?: number | null
  cache_miss?: number | null
  reasoning?: number | null
  estimated_cost_usd?: number | null
  retrieval?: Record<string, number | null> | null
  citations?: Record<string, number | null> | null
  compression?: Record<string, number | null> | null
}
export type LcmUsageSummary = {
  requests?: number | null
  http_attempts?: number | null
  reported?: number | null
  partial?: number | null
  missing?: number | null
  conflicting?: number | null
  circuit_refused?: number | null
  budget_refused?: number | null
  unfinished_http_counts?: number | null
  without_provider_usage_details?: number | null
  reported_tokens?: LcmTokenCounts | null
  sent_input_tokens?: number | null
  cache_miss_tokens?: number | null
  reasoning_tokens?: number | null
  reasoning_missing?: number | null
  estimated_input_tokens?: number | null
  retrieval?: Record<string, number | null> | null
  citations?: Record<string, number | null> | null
  compression?: Record<string, number | null> | null
  provider_confirmed?: {
    requests?: number | null
    tokens?: number | null
    priced_requests?: number | null
    unpriced_requests?: number | null
    estimated_cost_usd?: number | null
    sent_input?: number | null
    cache_miss?: number | null
    reasoning?: number | null
    reasoning_observed?: number | null
    reasoning_missing?: number | null
    receipts?: LcmUsageReceipt[] | null
  } | null
}
export type LcmContextRequest = {
  request_id: string
  prepare?: string
  preflight?: string
  coverage?: string
  sdk_submissions?: number | null
  http_attempts?: number | null
  candidate_tokens?: number | null
  usage?: LcmUsageReceipt | null
}
export type LcmUsageResponse = {
  sessionId: string
  workspaceId: string
  recording: 'present' | 'incomplete' | 'unavailable'
  usage: LcmUsageSummary
  contextRequests: LcmContextRequest[]
  contextUsage?: ContextUsage[] | null
  usageTrace?: unknown
}
export type LcmTraceResponse = {
  run_id?: string
  recording?: 'present' | 'incomplete' | 'unavailable'
  usage?: LcmUsageSummary
  context_requests?: LcmContextRequest[]
  operations?: { tool?: string; state?: string; call_id?: string }[]
  board_incomplete?: boolean
}

export const lcmOperationsPath = (workspaceId: string) =>
  '/lcm/operations?workspaceId=' + encodeURIComponent(workspaceId)
export const lcmReceiptPath = (workspaceId: string, requestId: string) =>
  '/lcm/receipts/' + encodeURIComponent(requestId) + '?workspaceId=' + encodeURIComponent(workspaceId)
export const lcmUsagePath = (workspaceId: string, sessionId: string) =>
  '/lcm/usage?workspaceId=' + encodeURIComponent(workspaceId) + '&sessionId=' + encodeURIComponent(sessionId)
export const lcmTracePath = (workspaceId: string, sessionId: string) =>
  '/lcm/trace?workspaceId=' + encodeURIComponent(workspaceId) + '&sessionId=' + encodeURIComponent(sessionId)

const operationNames: Record<string, string> = {
  'lcm.doctor': 'LCM 健康检查',
  'lcm.doctor.clean': '清理候选扫描',
  'lcm.doctor.clean.apply': '执行匹配清理',
  'lcm.doctor.clean-lifecycle': '空生命周期行扫描',
  'lcm.doctor.clean-lifecycle.apply': '清理空生命周期行',
  'lcm.doctor.repair': 'FTS 索引检查',
  'lcm.doctor.repair.apply': '重建 FTS 索引',
  'lcm.doctor.repair.schema-stamp': 'Schema 标记检查',
  'lcm.doctor.repair.schema-stamp.apply': '重置临时 Schema 标记',
  'lcm.doctor.source': '来源规范化检查',
  'lcm.doctor.source.apply': '规范化旧来源',
  'lcm.doctor.retention': '保留策略检查',
  'lcm.rollups.status': '时间汇总状态',
  'lcm.rollups.rebuild': '重建时间汇总',
  'lcm.assertions.rebuild': '重建断言',
  'lcm.preset.show': '查看随附预设',
  'lcm.preset.suggest': '建议随附预设',
  'lcm.preset.apply': '预览预设变更',
  'lcm.embed.warmup': '预热嵌入模型',
  'lcm.embed.backfill': '补建嵌入',
  'lcm.recall.get': '读取召回设置',
  'lcm.recall.configure': '修改召回设置',
  'lcm.backup': '创建 LCM 备份',
  'lcm.repair': '修复会话检查点摘要',
  'lcm.rotate': '轮转所选会话',
}

export function operationName(id: string) {
  return operationNames[id] ? tr(operationNames[id]) : id
}

export function operationTarget(id: string) {
  if (id === 'lcm.backup' || id.startsWith('lcm.doctor')) return tr('当前项目的 LCM 数据库与索引')
  if (id === 'lcm.repair') return tr('当前项目会话归档中的旧检查点摘要')
  if (id === 'lcm.recall.get' || id === 'lcm.recall.configure') return tr('本机 LCM 召回设置')
  if (id.startsWith('lcm.preset.')) return tr('Misaka 随附的 LCM 预设')
  if (id.startsWith('lcm.embed.')) return tr('当前项目的 LCM 嵌入数据')
  if (id.startsWith('lcm.rollups.') || id === 'lcm.assertions.rebuild' || id === 'lcm.rotate')
    return tr('所选会话的 LCM 派生数据')
  return tr('当前项目的 LCM 数据')
}

export function operationImpact(id: string, data?: Record<string, unknown>) {
  const count = (key: string) => (typeof data?.[key] === 'number' ? data[key] : undefined)
  switch (id) {
    case 'lcm.backup':
      return tr('创建一个带时间戳的 SQLite 备份；不覆盖已有备份。')
    case 'lcm.repair': {
      const changed = count('changed_files')
      return (
        tr('仅修复当前项目中可安全修改的旧检查点摘要') +
        (changed == null ? '' : tr('（预览涉及 {count} 个文件）').replace('{count}', String(changed))) +
        tr('；损坏或占用中的文件保留不动。')
      )
    }
    case 'lcm.rotate':
      return tr('将所选会话的生命周期前沿推进到尾部保留区之前；执行前自动保存滚动备份。')
    case 'lcm.recall.configure':
      return tr('修改本机自动召回与嵌入偏好；启用时会在执行前探测嵌入模型。')
    case 'lcm.embed.warmup':
      return tr('探测嵌入服务并登记模型维度，可能下载本机模型。')
    case 'lcm.embed.backfill':
      return tr('只为缺失的嵌入补齐有限批次；不确定的行不会自动重试。')
    case 'lcm.assertions.rebuild':
      return tr('只处理有限数量的确切来源行，并保留可核对的回执。')
    case 'lcm.rollups.rebuild':
      return tr('只重建预览中列出的有限 UTC 时间段；不修改原始消息。')
    case 'lcm.doctor.clean.apply':
    case 'lcm.doctor.clean-lifecycle.apply':
      return tr('只删除本次预览列出的候选；执行前自动备份。')
    case 'lcm.doctor.repair.apply':
      return tr('只重建预览中发现需要修复的消息与摘要索引；执行前自动备份。')
    case 'lcm.doctor.repair.schema-stamp.apply':
      return tr('只重置预览确认处于临时状态的 Schema 标记；执行前自动备份。')
    case 'lcm.doctor.source.apply':
      return tr('只把预览确认的旧空来源规范为未知来源；执行前自动备份。')
    default:
      return tr('按当前预览范围执行；不会运行客户端提供的脚本。')
  }
}

export function permissionText(permission: string) {
  const parts = []
  if (permission.includes('paired-session')) parts.push(tr('已配对的桌面会话'))
  if (permission.includes('confirmation')) parts.push(tr('逐次确认'))
  if (permission.includes('LCM_DOCTOR_CLEAN_APPLY_ENABLED')) parts.push(tr('服务端已启用清理'))
  if (permission.includes('confirmRawText')) parts.push(tr('原始文本需另行确认'))
  return parts.length ? parts.join(' · ') : permission || tr('权限未报告')
}

export function modelCallsText(calls: LcmModelCalls) {
  return calls === 'none' ? tr('不调用模型') : tr('执行时可能调用模型')
}

export function safeBackupName(path?: string | null) {
  if (!path) return null
  const clean = path
    .replace(/[\\/]+$/, '')
    .split(/[\\/]/)
    .pop()
    ?.replace(/[\u0000-\u001f]/g, '')
    .trim()
  return clean ? clean.slice(0, 160) : null
}

const hiddenKey =
  /(?:path|directory|(?:^|_)dir$|text|content|message|raw|payload|sql|query|prompt|summary|source|title|quote|transcript|file|workspace|target|backup_path|db_path)/i
const labelNames: Record<string, string> = {
  overall: '总体状态',
  status: '状态',
  databaseExists: '数据库存在',
  databaseSize: '数据库大小',
  databaseMtimeNs: '数据库修改时间',
  schemaDigest: '结构摘要',
  changed_files: '涉及文件',
  changed_entries: '涉及检查点',
  busy_files: '占用文件',
  invalid_files: '损坏文件',
  candidates: '候选数量',
  empty_rows: '空行数量',
  needs_repair: '需要修复',
  would_update_messages: '需要规范化的消息',
  selected_count: '选中来源行',
  enabled: '已启用',
  embeddingsEnabled: '嵌入已启用',
  provider: '服务',
  model: '模型',
  period: '周期',
  date: '日期',
  calls: '调用次数',
  read_only: '只读',
  readOnly: '只读',
  runtimeMutation: '修改运行时',
  note: '说明',
}

function safeScalar(key: string, value: unknown): string | null {
  if (typeof value === 'number') return Number.isFinite(value) ? value.toLocaleString() : null
  if (typeof value === 'boolean') return tr(value ? '是' : '否')
  if (typeof value !== 'string' || !value.trim() || value.length > 120) return null
  if (/[\\/]|[\r\n]/.test(value)) return null
  if (!/^(?:overall|status|reason|mode|provider|model|period|kind|coverage|format|note)$/i.test(key))
    return null
  return value
}

export function safeResultRows(data: unknown): [string, string][] {
  const rows: [string, string][] = []
  const seen = new Set<string>()
  const visit = (value: unknown, prefix = '', depth = 0) => {
    if (depth > 2 || rows.length >= 14 || !value || typeof value !== 'object') return
    for (const [rawKey, child] of Object.entries(value as Record<string, unknown>)) {
      if (rows.length >= 14) break
      const key = prefix ? prefix + '.' + rawKey : rawKey
      const countKey =
        /^(?:changed_files|changed_entries|busy_files|invalid_files|candidates|empty_rows|would_update_messages|selected_count)$/.test(
          rawKey,
        )
      if (hiddenKey.test(rawKey) && !countKey) continue
      if (Array.isArray(child)) {
        if (!hiddenKey.test(rawKey) && child.length && rows.length < 14) {
          const row: [string, string] = [
            labelNames[rawKey] ? tr(labelNames[rawKey]) : rawKey,
            child.length.toLocaleString(),
          ]
          if (!seen.has(row[0])) {
            seen.add(row[0])
            rows.push(row)
          }
        }
        continue
      }
      if (child && typeof child === 'object') {
        visit(child, key, depth + 1)
        continue
      }
      const scalar = safeScalar(rawKey, child)
      if (scalar == null) continue
      const label = labelNames[rawKey] ? tr(labelNames[rawKey]) : key
      if (seen.has(label)) continue
      seen.add(label)
      rows.push([label, scalar])
    }
  }
  visit(data)
  return rows
}

export function lcmRequestIdentity(command: LcmCommand) {
  const { confirmation: _confirmation, ...body } = command
  return JSON.stringify(body, (_key, value) => {
    if (value && typeof value === 'object' && !Array.isArray(value))
      return Object.fromEntries(
        Object.entries(value as Record<string, unknown>).sort(([a], [b]) => a.localeCompare(b)),
      )
    return value
  })
}

export function sameLcmRequest(a: LcmCommand, b: LcmCommand) {
  return lcmRequestIdentity(a) === lcmRequestIdentity(b)
}

export type LcmParameterField = {
  key: string
  label: string
  description: string
  kind: 'string' | 'number' | 'integer' | 'boolean' | 'enum'
  required: boolean
  options?: string[]
  minimum?: number
  maximum?: number
  minLength?: number
  maxLength?: number
}

function resolveSchema(schema: LcmParameterSchema, root: LcmParameterSchema): LcmParameterSchema {
  if (!schema.$ref) return schema
  const name = schema.$ref.split('/').pop() || ''
  return { ...(root.$defs?.[name] || root.definitions?.[name] || {}), ...schema, $ref: undefined }
}

function concreteSchema(schema: LcmParameterSchema, root: LcmParameterSchema): LcmParameterSchema {
  let current = resolveSchema(schema, root)
  const variants = current.anyOf || current.oneOf
  if (variants?.length) {
    const selected = variants.find((item) => resolveSchema(item, root).type !== 'null') || variants[0]
    current = { ...current, ...resolveSchema(selected, root) }
    current = resolveSchema(current, root)
  }
  return current
}

export function parameterFields(schema: LcmParameterSchema): LcmParameterField[] {
  const root = schema
  return Object.entries(schema.properties || {}).map(([key, raw]) => {
    const item = concreteSchema(raw, root)
    const values = item.enum || (item.const != null ? [item.const] : undefined)
    const kind = values?.length
      ? 'enum'
      : item.type === 'boolean'
        ? 'boolean'
        : item.type === 'integer'
          ? 'integer'
          : item.type === 'number'
            ? 'number'
            : 'string'
    return {
      key,
      label: item.title || key,
      description: item.description || '',
      kind,
      required: !!schema.required?.includes(key),
      options: values?.map(String),
      minimum: item.minimum,
      maximum: item.maximum,
      minLength: item.minLength,
      maxLength: item.maxLength,
    }
  })
}

export function defaultParameters(schema: LcmParameterSchema): Record<string, unknown> {
  const values: Record<string, unknown> = {}
  for (const field of parameterFields(schema)) {
    const raw = resolveSchema(schema.properties?.[field.key] || {}, schema)
    const item = concreteSchema(raw, schema)
    if (item.default !== undefined) values[field.key] = item.default
    else if (field.kind === 'boolean') values[field.key] = false
  }
  return values
}

export function parameterIssue(field: LcmParameterField, value: unknown) {
  if (value == null || value === '') return field.required ? tr('请填写{label}').replace('{label}', field.label) : ''
  if (field.kind === 'integer' || field.kind === 'number') {
    const number = Number(value)
    if (!Number.isFinite(number) || (field.kind === 'integer' && !Number.isInteger(number)))
      return tr('{label}应为整数').replace('{label}', field.label)
    if (field.minimum != null && number < field.minimum)
      return tr('{label}不能小于 {min}').replace('{label}', field.label).replace('{min}', String(field.minimum))
    if (field.maximum != null && number > field.maximum)
      return tr('{label}不能大于 {max}').replace('{label}', field.label).replace('{max}', String(field.maximum))
  }
  if (field.kind === 'string') {
    const text = String(value)
    if (field.minLength != null && text.length < field.minLength)
      return tr('{label}过短').replace('{label}', field.label)
    if (field.maxLength != null && text.length > field.maxLength)
      return tr('{label}过长').replace('{label}', field.label)
  }
  if (field.kind === 'enum' && field.options && !field.options.includes(String(value)))
    return tr('请选择{label}').replace('{label}', field.label)
  return ''
}

export function commandParameters(fields: LcmParameterField[], values: Record<string, unknown>) {
  const parameters: Record<string, unknown> = {}
  for (const field of fields) {
    const value = values[field.key]
    if (value == null || value === '') continue
    parameters[field.key] = field.kind === 'integer' || field.kind === 'number' ? Number(value) : value
  }
  return parameters
}

export function formatCount(value?: number | null) {
  return typeof value === 'number' && Number.isFinite(value) ? value.toLocaleString() : tr('未知')
}

export function formatCost(value?: number | null) {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? '$' + value.toFixed(4) : tr('未知')
}

export function safeLcmError(message: string) {
  return message
    .replace(/\b(?:sk-[a-zA-Z0-9_-]{12,}|Bearer\s+\S+)\b/gi, tr('[已隐藏]'))
    .replace(/[A-Za-z]:\\[^\r\n"'`<>]+/g, tr('[本机路径]'))
    .replace(/\/(?:Users|home|tmp|private|var|mnt|workspace)\/[^\r\n"'`<>]+/gi, tr('[本机路径]'))
    .slice(0, 300)
}

export type LcmMetric = { label: string; value: string; hint?: string }
export function usageMetrics(usage: LcmUsageSummary): LcmMetric[] {
  const confirmed = usage.provider_confirmed
  const receipts = (confirmed?.receipts || []).filter((row) => row.status === 'reported' && row.tokens)
  const complete = !!confirmed?.requests && receipts.length === confirmed.requests
  const sum = (key: keyof LcmTokenCounts) =>
    complete ? receipts.reduce((total, row) => total + (row.tokens?.[key] || 0), 0) : null
  const costKnown = !!confirmed?.priced_requests && confirmed.unpriced_requests === 0
  const retrieval = usage.retrieval || {}
  const citations = usage.citations || {}
  const compression = usage.compression || {}
  return [
    {
      label: tr('发送输入'),
      value: formatCount(usage.sent_input_tokens),
      hint: tr('含缓存读写，不重复加总'),
    },
    { label: tr('缓存读取'), value: formatCount(sum('cache_read')), hint: tr('发送输入的子集') },
    { label: tr('缓存写入'), value: formatCount(sum('cache_write')), hint: tr('发送输入的子集') },
    { label: tr('缓存未命中'), value: formatCount(usage.cache_miss_tokens), hint: tr('未缓存输入 + 缓存写入') },
    { label: tr('输出'), value: formatCount(sum('output')), hint: tr('已包含推理 token') },
    { label: tr('推理'), value: formatCount(usage.reasoning_tokens), hint: tr('输出的子集；缺失时不填零') },
    { label: tr('检索命中'), value: formatCount(retrieval.hits) },
    { label: tr('检索未命中'), value: formatCount(retrieval.misses) },
    { label: tr('检索错误'), value: formatCount(retrieval.errors) },
    {
      label: tr('引用'),
      value: formatCount(citations.citations),
      hint: tr('LCM {lcm} · 页码 {pages}')
        .replace('{lcm}', formatCount(citations.lcm_citations))
        .replace('{pages}', formatCount(citations.page_citations)),
    },
    { label: tr('压缩来源'), value: formatCount(compression.source_tokens), hint: 'token' },
    {
      label: tr('费用'),
      value: costKnown ? formatCost(confirmed?.estimated_cost_usd) : tr('未知'),
      hint: costKnown
        ? tr('服务方确认回执的估算')
        : tr('{count} 次未计价').replace('{count}', formatCount(confirmed?.unpriced_requests)),
    },
  ]
}

export function unknownUsageRows(usage: LcmUsageSummary): [string, string][] {
  const confirmed = usage.provider_confirmed
  return [
    [tr('请求总数'), formatCount(usage.requests)],
    [tr('服务方确认'), formatCount(confirmed?.requests)],
    [tr('部分回执'), formatCount(usage.partial)],
    [tr('缺失回执'), formatCount(usage.missing)],
    [tr('冲突回执'), formatCount(usage.conflicting)],
    [tr('推理量缺失'), formatCount(usage.reasoning_missing)],
    [tr('未计价请求'), formatCount(confirmed?.unpriced_requests)],
    [tr('HTTP 次数未知'), formatCount(usage.unfinished_http_counts)],
  ]
}
