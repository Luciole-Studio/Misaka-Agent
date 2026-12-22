import type { Material, Setup } from './api'
import { pendingIssueDecision, type DeskRun, type Edition, type Evidence, type Issue } from './desk/service'
import { tr } from './locale'

export type GoalStatus =
  | 'running'
  | 'waiting_decision'
  | 'paused'
  | 'stopped'
  | 'blocked'
  | 'achieved'
  | 'bounded_closeout'

export type GoalAction = 'edit' | 'confirm' | 'pause' | 'resume' | 'stop' | 'revoke' | 'clear' | 'verify'

export type GoalRange = { first: number; last: number }

export type GoalMaterialScope = {
  sourceId: string
  sourceVersion: string
  ranges: GoalRange[]
}

export type GoalScope = {
  materials: GoalMaterialScope[]
  models: string[]
  modelFingerprints?: Record<string, string>
  tools: string[]
  mode: 'standard' | 'deep'
  allowSupplement?: boolean
  allowCloseout?: boolean
  engine?: 'native'
  memberFirstSourceIds?: string[]
  members: string[]
  memberModels: Record<string, string>
}

export type GoalHistoryEntry = {
  objective: string
  acceptance: string[]
  event: string
  authVersion: number
}

export type VerifiedAnswerEntry = {
  id?: string
  item?: string
  artifactId?: string
  runId?: string
  edition?: number
  basis?: string
  reason?: string
  [key: string]: unknown
}

export type VerifiedAnswer = string | VerifiedAnswerEntry

export type Goal = {
  id: string
  workspaceId: string
  version: number
  objective: string
  acceptance: string[]
  status: GoalStatus
  requiredAnswers?: string[]
  verifiedAnswers?: VerifiedAnswer[]
  bound: boolean
  authVersion: number
  authorizationActive: boolean
  authScope?: GoalScope | null
  budgetCap: number
  budgetSpent: number
  budgetRemaining: number
  canResumeCloseout?: boolean
  closeoutReserve: number
  runIds: string[]
  taskIds: string[]
  evidenceVersions?: unknown
  manuscriptVersions?: unknown
  ownerInstanceId?: string | null
  completedItems?: unknown
  pendingItems?: unknown
  lastProgressAt?: number | null
  lastProgressKind?: string | null
  stalledRounds?: number | null
  blocker?: string | null
  nextStep?: string | null
  endReason?: string | null
  inFlightOnStop?: boolean | number | string[] | null
  unknownReceipts?: boolean | number | string[] | null
  history: GoalHistoryEntry[]
}

export type GoalsResponse = {
  currentId: string | null
  goals: Goal[]
}

export type PageSelection = {
  sourceVersion?: string
  selected: boolean
  first: string
  last: string
}

export type ParsedCommand =
  | { kind: 'view' }
  | { kind: 'edit' }
  | { kind: 'confirm_action'; action: 'pause' | 'resume' | 'stop' | 'revoke' | 'clear' }
  | { kind: 'create'; objective: string }

export const CONFIRMABLE_STATUSES: ReadonlySet<GoalStatus> = new Set([
  'waiting_decision',
  'paused',
  'blocked',
])

export function canConfirmGoal(goal: Goal): boolean {
  return CONFIRMABLE_STATUSES.has(goal.status) && !canVerifyGoal(goal)
}

export function goalEventLabel(code: string) {
  const labels: Record<string, string> = {
    awaiting_authorization: tr('等待确认授权范围'),
    awaiting_verification: tr('等待作者核验'),
    objective_changed: tr('目标已修改，请重新授权'),
    authorization_inactive: tr('授权未激活'),
    authorization_revoked: tr('授权已撤回'),
    revoked: tr('授权已撤回'),
    stalled: tr('连续两轮没有新进展'),
    user_paused: tr('作者已暂停'),
    user_stopped: tr('作者已停止'),
    uncertain_in_flight: tr('有请求未收到明确回执'),
    closeout_reserve_reached: tr('剩余额度已留给收尾'),
    budget_exhausted: tr('调用额度已用尽。'),
    created: tr('已创建目标'),
    authorized: tr('授权有效'),
    edited: tr('目标已更新。'),
    resumed: tr('目标已恢复'),
    paused: tr('已暂停'),
    stopped: tr('已停止'),
    run_bound: tr('已关联研究'),
    required_answers_set: tr('已设置必答项'),
    answer_verified: tr('作者已核验'),
    budget_charged: tr('已记录调用'),
    stall_warning: tr('本轮没有新进展'),
    stalled_paused: tr('因缺少新进展而暂停'),
    restart_blocked: tr('重启后等待核对回执'),
    manuscript_update: tr('稿件已更新'),
    new_evidence: tr('新增证据'),
    conclusion_change: tr('结论已更新'),
    exclusion: tr('已排除候选解释'),
    verification: tr('作者已核验'),
    achieved: tr('已达成'),
    bounded_closeout: tr('有据收束'),
  }
  if (code.startsWith('user_stopped; in_flight=')) return labels.user_stopped
  if (code.startsWith('scope_denied:')) return tr('超出已确认的授权范围')
  return Object.hasOwn(labels, code) ? labels[code] : code
}

export function canVerifyGoal(goal: Goal): boolean {
  return (
    goal.status === 'bounded_closeout' ||
    (goal.status === 'waiting_decision' && goal.blocker === 'awaiting_verification')
  )
}

export type FormattedVerifiedAnswer = {
  id: string
  artifactId: string
  basis: string
  legacy: boolean
}

export function formatVerifiedAnswer(entry: VerifiedAnswer): FormattedVerifiedAnswer {
  if (typeof entry === 'string') {
    return { id: entry, artifactId: '', basis: '', legacy: true }
  }
  const idText =
    typeof entry.id === 'string' && entry.id
      ? entry.id
      : typeof entry.item === 'string' && entry.item
        ? entry.item
        : ''
  const artifactText =
    typeof entry.artifactId === 'string' && entry.artifactId
      ? entry.artifactId
      : typeof entry.runId === 'string' && entry.runId
        ? typeof entry.edition === 'number' && Number.isInteger(entry.edition) && entry.edition > 0
          ? `${entry.runId}#v${entry.edition}`
          : entry.runId
        : ''
  const basisText =
    typeof entry.basis === 'string' && entry.basis
      ? entry.basis
      : typeof entry.reason === 'string' && entry.reason
        ? entry.reason
        : ''
  return { id: idText, artifactId: artifactText, basis: basisText, legacy: false }
}

export type VerificationItem = {
  kind: 'acceptance' | 'requiredAnswer'
  value: string
}

export function getVerificationItems(goal: Goal): VerificationItem[] {
  const items: VerificationItem[] = []
  for (const value of goal.acceptance ?? []) {
    items.push({ kind: 'acceptance', value })
  }
  for (const value of goal.requiredAnswers ?? []) {
    items.push({ kind: 'requiredAnswer', value })
  }
  return items.filter((item, index) => items.findIndex((other) => other.value === item.value) === index)
}

export type StudyVerificationEvaluation = {
  eligible: boolean
  requiresReview: boolean
  issues: string[]
  latestEdition: Edition | null
  sources: Evidence[]
}

function getLatestEdition(run: DeskRun): Edition | null {
  const valid = (run.versions ?? []).filter(
    (v): v is Edition => !!v && typeof v.number === 'number' && Number.isInteger(v.number) && v.number > 0,
  )
  if (!valid.length) return null
  return valid.reduce((best, cur) => (cur.number > best.number ? cur : best))
}

function hasPendingIssue(issues: Issue[] | undefined): boolean {
  if (!issues?.length) return false
  return issues.some(
    (issue) =>
      issue.decision === pendingIssueDecision ||
      issue.manuscriptAction === 'pending' ||
      issue.missingEvidence === true,
  )
}

export function evaluateStudyForVerification(
  run: DeskRun,
  localOnlyIds: Iterable<string> = [],
): StudyVerificationEvaluation {
  const issues: string[] = []
  const localSet = new Set(localOnlyIds)
  const latestEdition = getLatestEdition(run)
  const sources: Evidence[] = latestEdition
    ? Array.isArray(latestEdition.sources)
      ? latestEdition.sources
      : (run.sources ?? [])
    : (run.sources ?? [])

  if (run.status !== 'done' && run.status !== 'limited') {
    issues.push(tr('仅允许已交稿或受限交稿的研究用于核验。'))
  }

  const runSourceIds = [run.sourceId, ...(run.materials ?? []).map((m) => m.sourceId)].filter(Boolean)
  if (runSourceIds.some((sid) => localSet.has(sid))) {
    issues.push(tr('该研究涉及仅限本机或受限材料，不可用于核验。'))
  }

  if (run.draft != null) {
    issues.push(tr('该研究存在未完成草稿，不可用于核验。'))
  }

  if (!latestEdition) {
    issues.push(tr('该研究缺少可用的稿件版本。'))
  } else if (!latestEdition.body?.trim()) {
    issues.push(tr('最新稿件正文为空，不可用于核验。'))
  }

  const hasPending =
    (run.pending?.length ?? 0) > 0 ||
    (latestEdition?.pending?.length ?? 0) > 0 ||
    (latestEdition?.paragraphs?.some((p) => (p.pending?.length ?? 0) > 0) ?? false) ||
    hasPendingIssue(run.issues) ||
    hasPendingIssue(latestEdition?.issues)

  if (!sources.length) {
    issues.push(tr('该研究缺少来源引用，不可用于核验。'))
  }

  return {
    eligible: issues.length === 0 && !!latestEdition,
    requiresReview: hasPending || run.status === 'limited',
    issues,
    latestEdition,
    sources,
  }
}

export function hasUnknownReceipts(value: Goal['unknownReceipts']): boolean {
  if (value === true) return true
  if (typeof value === 'number') return value > 0
  if (Array.isArray(value)) return value.length > 0
  return false
}

export function parseGoalCommand(raw?: string): ParsedCommand {
  const trimmed = (raw ?? '').trim()
  if (!trimmed || trimmed.toLowerCase() === 'list') return { kind: 'view' }
  const lower = trimmed.toLowerCase()
  if (lower === 'edit') return { kind: 'edit' }
  if (
    lower === 'pause' ||
    lower === 'resume' ||
    lower === 'stop' ||
    lower === 'revoke' ||
    lower === 'clear'
  ) {
    return { kind: 'confirm_action', action: lower }
  }
  return { kind: 'create', objective: trimmed }
}

export function parseAcceptanceLines(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean)
}

export function formatUnixTime(seconds?: number | null): string {
  if (typeof seconds !== 'number' || !Number.isFinite(seconds) || seconds <= 0) return ''
  try {
    return new Date(seconds * 1000).toLocaleString()
  } catch {
    return String(seconds)
  }
}

export function formatSummaryValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return ''
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  if (typeof value === 'number' || typeof value === 'string') return String(value)
  if (Array.isArray(value)) {
    if (!value.length) return ''
    return value
      .map((item) => (typeof item === 'object' && item !== null ? JSON.stringify(item) : String(item)))
      .join('、')
  }
  if (typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>)
    if (!entries.length) return ''
    return entries
      .map(([k, v]) => `${k}: ${typeof v === 'object' && v !== null ? JSON.stringify(v) : String(v)}`)
      .join('；')
  }
  return String(value)
}

export type ScopeValidationResult = {
  issues: string[]
  scope: GoalScope | null
}

export function validateGoalBudget(
  capText: string,
  reserveText: string,
  spent: number,
): { issues: string[]; budgetCap: number; closeoutReserve: number } {
  const issues: string[] = []
  const budgetCap = Number(capText)
  const closeoutReserve = Number(reserveText)
  if (!Number.isSafeInteger(closeoutReserve) || closeoutReserve <= 0) {
    issues.push(tr('收尾预留须为正整数。'))
  }
  if (!Number.isSafeInteger(budgetCap) || budgetCap <= 0) {
    issues.push(tr('预算上限须为正整数。'))
  } else if (Number.isFinite(closeoutReserve) && closeoutReserve > 0) {
    if (budgetCap <= spent + closeoutReserve) {
      issues.push(tr('预算上限必须大于已用预算与收尾预留之和。'))
    }
  }
  return { issues, budgetCap, closeoutReserve }
}

export function validateAndBuildGoalScope({
  docs,
  blocked,
  setup,
  selections,
  members,
  engine = '',
  mode = 'standard',
  allowSupplement = false,
  supportsNative = true,
  memberFirstSourceIds = [],
}: {
  docs: Material[]
  blocked: string[]
  setup: Setup
  selections: Record<string, PageSelection>
  members: string[]
  engine?: '' | 'native'
  mode?: 'standard' | 'deep'
  allowSupplement?: boolean
  supportsNative?: boolean
  memberFirstSourceIds?: string[]
}): ScopeValidationResult {
  const issues: string[] = []
  const blockedSet = new Set(blocked)
  const coordinatorModel = setup.coordinatorModel?.trim() || ''
  if (!coordinatorModel || !setup.configured) {
    issues.push(tr('缺少总管模型配置。'))
  }
  if (setup.preferences?.localOnly) issues.push(tr('请核对材料和项目隐私设置。'))
  if (Object.entries(selections).some(([sid, sel]) => sel.selected && !docs.some((d) => d.id === sid)))
    issues.push(tr('所选材料已变化，请到材料库重新选择。'))

  const materials: GoalMaterialScope[] = []
  for (const doc of docs) {
    const sel = selections[doc.id]
    if (!sel?.selected) continue
    if (blockedSet.has(doc.id)) {
      issues.push(doc.name + ' · ' + tr('仅限本机或已阻止'))
      continue
    }
    const sourceVersion = doc.sourceVersion?.trim() || ''
    if (!sourceVersion || sourceVersion !== sel.sourceVersion) {
      issues.push(doc.name + ' · ' + tr('材料版本缺失或已变化，请重新选择。'))
      continue
    }
    const first = Number(sel.first)
    const last = Number(sel.last)
    if (
      !Number.isInteger(first) ||
      !Number.isInteger(last) ||
      first < 1 ||
      last < first ||
      last > doc.pages
    ) {
      issues.push(doc.name + ' · ' + tr('请核对授权页段。'))
      continue
    }
    materials.push({
      sourceId: doc.id,
      sourceVersion,
      ranges: [{ first, last }],
    })
  }

  const memberModels: Record<string, string> = {}
  if (!materials.length) issues.push(tr('请至少选择一份有版本记录的材料。'))
  if (materials.reduce((n, m) => n + m.ranges[0].last - m.ranges[0].first + 1, 0) > 500)
    issues.push(tr('单次研究最多查阅 500 页。'))
  if (materials.length > 12) issues.push(tr('每次最多选择 12 份材料'))
  if (members.length > 3) issues.push(tr('每次最多选择 3 名协作者。'))
  const uniqueMembers = Array.from(new Set(members)).filter((m) => setup.sisters.includes(m))
  if (uniqueMembers.length !== members.length) issues.push(tr('请重新选择协作者。'))
  for (const member of uniqueMembers) {
    const model = setup.sisterModels?.[member]?.trim() || ''
    if (!model) {
      issues.push(member + ' · ' + tr('缺少模型配置'))
      continue
    }
    memberModels[member] = model
  }

  const selectedSourceIds = new Set(materials.map((m) => m.sourceId))
  const validMemberFirstIds =
    engine === 'native'
      ? Array.from(new Set(memberFirstSourceIds.filter((sid) => selectedSourceIds.has(sid))))
      : []

  if (engine === 'native') {
    const deep = mode === 'deep'
    const nativeMinMembers = deep ? 2 : 1
    if (!supportsNative) {
      issues.push(tr('当前服务暂不支持原生调度，请升级服务后再生成计划。'))
    }
    if (setup.sisters.length > 3) {
      issues.push(tr('原生调度最多支持 3 名协作者，请调整团队或使用研究台默认调度。'))
    }
    if (!allowSupplement) {
      issues.push(tr('原生调度需要开启定向补证（允许追加补证）。'))
    }
    if (materials.length > 0 && validMemberFirstIds.length >= materials.length) {
      issues.push(tr('请至少保留一份非附录材料供总管先查阅。'))
    }
    if (setup.sisters.length < nativeMinMembers) {
      issues.push(
        deep
          ? tr('原生调度深度研究至少需要 2 名已配置协作者，请先添加协作者或切换为精简模式。')
          : tr('原生调度至少需要 1 名已配置协作者，请先添加协作者。'),
      )
    } else if (uniqueMembers.length < nativeMinMembers) {
      issues.push(
        deep
          ? tr('原生调度深度研究至少需要选择 2 名协作者。')
          : tr('原生调度至少需要选择 1 名协作者。'),
      )
    } else if (
      uniqueMembers.length !== setup.sisters.length ||
      !setup.sisters.every((m) => uniqueMembers.includes(m))
    ) {
      issues.push(tr('原生调度需要勾选全部已配置协作者。'))
    }
  }

  const models = [...new Set([coordinatorModel, ...Object.values(memberModels)])]
  if (
    setup.preferences?.allowedLocalModel &&
    models.some((model) => model !== setup.preferences?.allowedLocalModel)
  )
    issues.push(tr('本项目只允许指定的本机模型，请调整接收者。'))
  if (issues.length > 0 || !coordinatorModel) {
    return { issues, scope: null }
  }

  return {
    issues: [],
    scope: {
      materials,
      models,
      tools: ['read'],
      mode,
      ...(engine === 'native'
        ? {
            engine: 'native' as const,
            allowSupplement: true,
            ...(validMemberFirstIds.length ? { memberFirstSourceIds: validMemberFirstIds } : {}),
          }
        : {}),
      members: uniqueMembers,
      memberModels,
    },
  }
}

export function buildInitialSelections(docs: Material[], goal?: Goal | null): Record<string, PageSelection> {
  const result: Record<string, PageSelection> = {}
  const existing = new Map((goal?.authScope?.materials ?? []).map((m) => [m.sourceId, m]))
  for (const doc of docs) {
    const prev = existing.get(doc.id)
    const range = prev?.ranges?.[0]
    result[doc.id] = {
      sourceVersion: doc.sourceVersion,
      selected: !!prev && prev.sourceVersion === doc.sourceVersion && prev.ranges.length === 1,
      first: String(range?.first ?? 1),
      last: String(range?.last ?? Math.max(1, doc.pages || 1)),
    }
  }
  return result
}
