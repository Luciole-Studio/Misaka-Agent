import { useEffect, useMemo, useRef, useState } from 'react'
import { LoaderCircle, RefreshCw, ShieldCheck, AlertTriangle } from 'lucide-react'
import { Dialog, Alert } from './Panels'
import { api, err, id, paths, ServiceError, url, useGet, type Material, type Setup, type Study } from './api'
import { tr } from './locale'
import { credentialInDraft } from './recovery'
import { approvalPolicyLabel, waitingReasonLabel } from './Study'
import { UsageDetails } from './StudyUsage'
import {
  buildInitialSelections,
  canConfirmGoal,
  canVerifyGoal,
  formatSummaryValue,
  formatUnixTime,
  formatVerifiedAnswer,
  goalEventLabel,
  hasUnknownReceipts,
  parseAcceptanceLines,
  parseGoalCommand,
  validateAndBuildGoalScope,
  validateGoalBudget,
  type Goal,
  type GoalAction,
  type GoalsResponse,
  type GoalStatus,
  type PageSelection,
} from './goalHelpers'
import { GoalVerification } from './GoalVerification'

type PanelMode = 'view' | 'create' | 'edit' | 'confirm' | 'verify'
type PromptAction = 'pause' | 'resume' | 'stop' | 'revoke' | 'clear'
type DraftBase = { goalId: string; version: number; authVersion: number }

function labels() {
  const STATUS_LABELS: Record<GoalStatus, string> = {
    running: tr('运行中'),
    waiting_decision: tr('待确认'),
    paused: tr('已暂停'),
    stopped: tr('已停止'),
    blocked: tr('已阻塞'),
    achieved: tr('已达成'),
    bounded_closeout: tr('有据收束'),
  }

  const ACTION_LABELS: Record<PromptAction, string> = {
    pause: tr('暂停目标'),
    resume: tr('恢复目标'),
    stop: tr('停止目标'),
    revoke: tr('撤回授权'),
    clear: tr('清除绑定'),
  }

  const ACTION_CONFIRM_DESCRIPTIONS: Record<PromptAction, string> = {
    pause: tr('确认暂停此持续目标？暂停后可重新确认授权或恢复。'),
    resume: tr('确认恢复此持续目标？'),
    stop: tr('确认停止此持续目标？停止后将不再继续推进。'),
    revoke: tr('确认撤回此目标的当前授权？'),
    clear: tr('确认清除当前目标绑定？清除绑定不会停止正在运行的目标。'),
  }

  return { STATUS_LABELS, ACTION_LABELS, ACTION_CONFIRM_DESCRIPTIONS }
}

function available(g: Goal, action: PromptAction) {
  switch (action) {
    case 'clear':
      return g.bound
    case 'revoke':
      return g.authorizationActive
    case 'pause':
      return g.status === 'running'
    case 'resume':
      return (
        ['paused', 'blocked'].includes(g.status) &&
        g.authorizationActive &&
        !hasUnknownReceipts(g.unknownReceipts) &&
        g.blocker !== 'uncertain_in_flight' &&
        (g.budgetRemaining > g.closeoutReserve || g.canResumeCloseout === true)
      )
    case 'stop':
      return !['stopped', 'achieved', 'bounded_closeout'].includes(g.status)
  }
}

export function GoalPanel({
  w,
  docs,
  setup,
  blocked,
  close,
  openRun,
  openStudy,
  supportsNative = false,
  bindRecipients = false,
  goalCloseout = false,
  command,
  initialId,
  initialSourceIds,
}: {
  w: string
  docs: Material[]
  setup: Setup
  blocked: string[]
  close: () => void
  openRun: (id: string) => void
  openStudy?: (id: string) => void
  supportsNative?: boolean
  bindRecipients?: boolean
  goalCloseout?: boolean
  command?: string
  initialId?: string
  initialSourceIds?: string[]
}) {
  const { STATUS_LABELS, ACTION_LABELS, ACTION_CONFIRM_DESCRIPTIONS } = labels()
  const endpoint = '/goals?workspaceId=' + url(w)
  const list = useGet<GoalsResponse>(endpoint, !!w, 5000)

  const [selectedId, setSelectedId] = useState<string | null>(initialId ?? null)
  const [mode, setMode] = useState<PanelMode>('view')
  const [prompt, setPrompt] = useState<{ action: PromptAction; base: DraftBase } | null>(null)
  const promptAction = prompt?.action
  function setPromptAction(action: PromptAction | null) {
    setPrompt(
      action && activeGoal
        ? {
            action,
            base: { goalId: activeGoal.id, version: activeGoal.version, authVersion: activeGoal.authVersion },
          }
        : null,
    )
  }

  const [objective, setObjective] = useState('')
  const [acceptanceText, setAcceptanceText] = useState('')
  const [requiredText, setRequiredText] = useState('')
  const [deep, setDeep] = useState(false)
  const [supplement, setSupplement] = useState(false)
  const [allowCloseout, setAllowCloseout] = useState(false)
  const [engine, setEngine] = useState<'' | 'native'>('')
  const [memberFirstIds, setMemberFirstIds] = useState<string[]>([])
  const [budgetCapText, setBudgetCapText] = useState('10')
  const [reserveText, setReserveText] = useState('2')

  const [selections, setSelections] = useState<Record<string, PageSelection>>(() =>
    buildInitialSelections(docs, null),
  )
  const [members, setMembers] = useState<string[]>([])
  const [draftBase, setDraftBase] = useState<DraftBase | null>(null)

  const [busy, setBusy] = useState(false)
  const submittingRef = useRef(false)
  const [errorText, setErrorText] = useState('')
  const [statusText, setStatusText] = useState('')
  const [unknownOutcome, setUnknownOutcome] = useState('')
  const [online, setOnline] = useState(() => (typeof navigator === 'undefined' ? true : navigator.onLine))
  const lastRefreshedAt = list.dataUpdatedAt

  const appliedCommandRef = useRef<string | null>(null)
  const blockedSet = useMemo(() => new Set(blocked), [blocked])

  const goals = list.data?.goals ?? []
  const currentId = list.data?.currentId ?? null

  const activeGoal = useMemo(() => {
    if (selectedId) {
      const found = goals.find((g) => g.id === selectedId)
      return found ?? null
    }
    if (currentId) {
      const current = goals.find((g) => g.id === currentId)
      if (current) return current
    }
    return null
  }, [goals, selectedId, currentId])

  const latestNativeRunId =
    activeGoal?.authScope?.engine === 'native' && activeGoal.runIds?.length
      ? activeGoal.runIds[activeGoal.runIds.length - 1]
      : null
  const nativeStudy = useGet<Study>(
    latestNativeRunId ? paths.study(latestNativeRunId) : '',
    !!latestNativeRunId && mode === 'view',
    6000,
  )
  const validNativeStudy =
    !!latestNativeRunId &&
    !!nativeStudy.data &&
    !nativeStudy.isError &&
    nativeStudy.data.id === latestNativeRunId &&
    nativeStudy.data.workspaceId === w
      ? nativeStudy.data
      : null
  const nativeStudyMismatchOrError =
    !!latestNativeRunId &&
    (nativeStudy.isError ||
      (!!nativeStudy.data &&
        (nativeStudy.data.id !== latestNativeRunId || nativeStudy.data.workspaceId !== w)))

  useEffect(() => {
    const onOnline = () => {
      setOnline(true)
      void list.refetch()
    }
    const onOffline = () => setOnline(false)
    window.addEventListener('online', onOnline)
    window.addEventListener('offline', onOffline)
    return () => {
      window.removeEventListener('online', onOnline)
      window.removeEventListener('offline', onOffline)
    }
  }, [list.refetch])

  useEffect(() => {
    const key = command ?? ''
    if (appliedCommandRef.current === key) return
    const parsed = parseGoalCommand(command)
    if (parsed.kind === 'create') {
      appliedCommandRef.current = key
      setMode('create')
      setPromptAction(null)
      setObjective(parsed.objective)
      setAcceptanceText('')
      setBudgetCapText('10')
      setReserveText('2')
      setDraftBase(null)
      setErrorText('')
      return
    }
    if (parsed.kind === 'view') {
      appliedCommandRef.current = key
      setMode('view')
      setPromptAction(null)
      return
    }
    if (!list.data) return
    appliedCommandRef.current = key
    if (!activeGoal || !activeGoal.bound) {
      setErrorText(tr('当前没有绑定目标，请从列表选择。'))
      return
    }
    if (parsed.kind === 'confirm_action' && !available(activeGoal, parsed.action)) {
      setErrorText(tr('当前状态不允许这项操作，请核对目标详情。'))
      return
    }
    if (parsed.kind === 'edit') {
      openEdit(activeGoal)
    } else if (parsed.kind === 'confirm_action') {
      setMode('view')
      setPromptAction(parsed.action)
      setErrorText('')
    }
  }, [command, activeGoal, list.data])

  const draftStale =
    !!draftBase &&
    !!activeGoal &&
    (draftBase.goalId !== activeGoal.id ||
      draftBase.version !== activeGoal.version ||
      draftBase.authVersion !== activeGoal.authVersion)

  function openCreate(seedObjective = '') {
    setMode('create')
    setPromptAction(null)
    setObjective(seedObjective)
    setRequiredText('')
    setAcceptanceText('')
    setBudgetCapText('10')
    setReserveText('2')
    setDraftBase(null)
    setErrorText('')
    setStatusText('')
  }

  function openEdit(g: Goal) {
    setSelectedId(g.id)
    setMode('edit')
    setPromptAction(null)
    setObjective(g.objective)
    setAcceptanceText(g.acceptance.join('\n'))
    setDraftBase({ goalId: g.id, version: g.version, authVersion: g.authVersion })
    setErrorText('')
    setStatusText('')
  }

  function openConfirm(g: Goal) {
    setSelectedId(g.id)
    setMode('confirm')
    setPromptAction(null)
    setBudgetCapText(String(g.budgetCap))
    setReserveText(String(g.closeoutReserve))
    setSelections(buildInitialSelections(docs, g))
    setDeep(g.authScope?.mode === 'deep')
    setSupplement(g.authScope?.allowSupplement ?? false)
    setAllowCloseout(
      goalCloseout &&
        g.closeoutReserve > 0 &&
        g.authVersion === 1 &&
        !g.authorizationActive &&
        Object.keys(g.authScope ?? {}).length === 0 &&
        !g.runIds.length &&
        g.budgetSpent === 0,
    )
    setEngine(g.authScope?.engine === 'native' ? 'native' : '')
    const selectedSourceIds = new Set(
      (g.authScope?.materials ?? [])
        .filter((m) =>
          docs.some((d) => d.id === m.sourceId && d.sourceVersion === m.sourceVersion && m.ranges.length === 1),
        )
        .map((m) => m.sourceId),
    )
    setMemberFirstIds(
      g.authScope?.engine === 'native'
        ? (g.authScope?.memberFirstSourceIds ?? []).filter((sid) => selectedSourceIds.has(sid))
        : [],
    )
    const existingMembers = g.authScope?.members?.filter((m) => setup.sisters.includes(m)) ?? []
    setMembers(existingMembers)
    setDraftBase({ goalId: g.id, version: g.version, authVersion: g.authVersion })
    setErrorText('')
    setStatusText('')
  }

  function openVerify(g: Goal) {
    setSelectedId(g.id)
    setMode('verify')
    setPromptAction(null)
    setDraftBase({ goalId: g.id, version: g.version, authVersion: g.authVersion })
    setErrorText('')
    setStatusText('')
  }

  function syncDraftWithLatest() {
    if (!activeGoal) return
    if (mode === 'edit') openEdit(activeGoal)
    else if (mode === 'confirm') openConfirm(activeGoal)
    else if (mode === 'verify') openVerify(activeGoal)
  }

  async function handleRefresh() {
    setErrorText('')
    const res = await list.refetch()
    if (!res.error) {
      if (unknownOutcome) {
        setUnknownOutcome('')
        setStatusText(tr('已刷新核对最新状态，请确认结果后再操作。'))
      }
    }
  }

  function classifyMutationError(e: unknown) {
    if (e instanceof ServiceError && e.status >= 400 && e.status < 500) {
      setErrorText(err(e))
      return
    }
    const msg = err(e)
    setErrorText(msg)
    setUnknownOutcome(tr('操作结果未知，已暂停重试。请先点击「刷新核对」查看最新状态。'))
  }

  async function submitCreate(e: React.FormEvent) {
    e.preventDefault()
    if (submittingRef.current || busy || unknownOutcome) return
    const trimmedObjective = objective.trim()
    const acceptance = parseAcceptanceLines(acceptanceText)
    const budget = validateGoalBudget(budgetCapText, reserveText, 0)
    const requiredAnswers = parseAcceptanceLines(requiredText)
    if (credentialInDraft([trimmedObjective, ...acceptance, ...requiredAnswers].join('\n'))) {
      setErrorText(tr('草稿里可能有密钥。请移除后再继续。'))
      return
    }
    if (requiredAnswers.length > 30) {
      setErrorText(tr('最多填写 30 个必答项。'))
      return
    }
    if (acceptance.length > 30) {
      setErrorText(tr('最多填写 30 条验收标准。'))
      return
    }
    if (!trimmedObjective) {
      setErrorText(tr('请填写目标内容。'))
      return
    }
    if (budget.issues.length) {
      setErrorText(budget.issues.map((m) => tr(m)).join(' '))
      return
    }
    submittingRef.current = true
    setBusy(true)
    setErrorText('')
    setStatusText('')
    try {
      const created = await api.post<Goal>('/goals', {
        workspaceId: w,
        requestId: id(),
        objective: trimmedObjective,
        acceptance,
        ...(requiredAnswers.length ? { requiredAnswers } : {}),
        budgetCap: budget.budgetCap,
        closeoutReserve: budget.closeoutReserve,
      })
      setSelectedId(created.id)
      setMode('view')
      setStatusText(tr('目标已创建，等待你显式确认授权。'))
      await list.refetch()
    } catch (e) {
      classifyMutationError(e)
    } finally {
      submittingRef.current = false
      setBusy(false)
    }
  }

  const quickStartSelections = useMemo<Record<string, PageSelection>>(() => {
    const blockedSet = new Set(blocked)
    const eligible = docs.filter((d) => !blockedSet.has(d.id) && !!d.sourceVersion?.trim())
    const preferred = initialSourceIds?.length
      ? eligible.filter((d) => initialSourceIds.includes(d.id))
      : eligible
    const chosen = preferred.length ? preferred : eligible
    const out: Record<string, PageSelection> = {}
    for (const d of docs) {
      const selected = chosen.some((item) => item.id === d.id)
      const total = Math.max(1, d.pages || 1)
      out[d.id] = {
        selected,
        sourceVersion: d.sourceVersion?.trim() || '',
        first: '1',
        last: String(total),
      }
    }
    return out
  }, [docs, blocked, initialSourceIds])

  const quickStartScope = useMemo(
    () =>
      validateAndBuildGoalScope({
        docs,
        blocked,
        selections: quickStartSelections,
        mode: 'standard',
        allowSupplement: true,
        setup,
        members: [],
        engine: '',
        memberFirstSourceIds: [],
      }),
    [docs, blocked, quickStartSelections, setup],
  )

  const quickStartBudget = useMemo(
    () => validateGoalBudget(budgetCapText, reserveText, 0),
    [budgetCapText, reserveText],
  )

  const quickStartMaterialCount = useMemo(
    () => Object.values(quickStartSelections).filter((s) => s.selected).length,
    [quickStartSelections],
  )

  const canQuickStart =
    !!quickStartScope.scope &&
    quickStartBudget.issues.length === 0 &&
    quickStartBudget.budgetCap > quickStartBudget.closeoutReserve &&
    !busy &&
    online &&
    !unknownOutcome &&
    objective.trim().length > 0

  async function submitCreateAndStart() {
    if (submittingRef.current || busy || unknownOutcome) return
    const trimmedObjective = objective.trim()
    const acceptance = parseAcceptanceLines(acceptanceText)
    const requiredAnswers = parseAcceptanceLines(requiredText)
    if (credentialInDraft(trimmedObjective) || acceptance.some((line) => credentialInDraft(line))) {
      setErrorText(tr('目标文本不能包含密钥或令牌。'))
      return
    }
    if (!trimmedObjective) {
      setErrorText(tr('请填写目标内容。'))
      return
    }
    if (quickStartBudget.issues.length) {
      setErrorText(quickStartBudget.issues.map((m) => tr(m)).join(' '))
      return
    }
    if (!quickStartScope.scope) {
      setErrorText(quickStartScope.issues.map((m) => tr(m)).join(' '))
      return
    }
    submittingRef.current = true
    setBusy(true)
    setErrorText('')
    setStatusText('')
    let created: Goal | null = null
    try {
      created = await api.post<Goal>('/goals', {
        workspaceId: w,
        requestId: id(),
        objective: trimmedObjective,
        acceptance,
        ...(requiredAnswers.length ? { requiredAnswers } : {}),
        budgetCap: quickStartBudget.budgetCap,
        closeoutReserve: quickStartBudget.closeoutReserve,
      })
      setSelectedId(created.id)
      const fingerprints =
        bindRecipients && setup.modelCapabilities
          ? Object.fromEntries(
              quickStartScope.scope.models
                .map((ref) => [ref, setup.modelCapabilities?.[ref]?.fingerprint ?? ''])
                .filter((entry): entry is [string, string] => entry[1].length === 64),
            )
          : undefined
      await api.post<Goal>('/goals/' + url(created.id) + '/commands', {
        action: 'confirm',
        requestId: id(),
        expectedVersion: created.version,
        expectedAuthVersion: created.authVersion,
        authScope: {
          ...quickStartScope.scope,
          ...(fingerprints && Object.keys(fingerprints).length === quickStartScope.scope.models.length
            ? { modelFingerprints: fingerprints }
            : {}),
          allowSupplement: true,
        },
        budgetCap: quickStartBudget.budgetCap,
        closeoutReserve: quickStartBudget.closeoutReserve,
      })
      setMode('view')
      setStatusText(tr('已确认授权并更新目标状态。'))
      await list.refetch()
    } catch (e) {
      if (created) {
        openConfirm(created)
      }
      classifyMutationError(e)
      await list.refetch()
    } finally {
      submittingRef.current = false
      setBusy(false)
    }
  }

  async function sendCommand(
    g: Goal,
    action: GoalAction,
    extra: Record<string, unknown> = {},
  ): Promise<boolean> {
    if (submittingRef.current || busy || unknownOutcome) return false
    submittingRef.current = true
    setBusy(true)
    setErrorText('')
    setStatusText('')
    try {
      const updated = await api.post<Goal>('/goals/' + url(g.id) + '/commands', {
        action,
        requestId: id(),
        expectedVersion: g.version,
        expectedAuthVersion: g.authVersion,
        ...extra,
      })
      setSelectedId(updated.id)
      setPromptAction(null)
      setDraftBase(null)
      if (action === 'verify') {
        const backendStatus = STATUS_LABELS[updated.status] ?? updated.status
        setStatusText(tr('核验已提交，当前状态：{status}').replace('{status}', backendStatus))
      }
      await list.refetch()
      return true
    } catch (e) {
      classifyMutationError(e)
      return false
    } finally {
      submittingRef.current = false
      setBusy(false)
    }
  }

  async function submitEdit(e: React.FormEvent) {
    e.preventDefault()
    if (!activeGoal || draftStale) return
    const trimmedObjective = objective.trim()
    const acceptance = parseAcceptanceLines(acceptanceText)
    if (credentialInDraft([trimmedObjective, ...acceptance].join('\n'))) {
      setErrorText(tr('草稿里可能有密钥。请移除后再继续。'))
      return
    }
    if (acceptance.length > 30) {
      setErrorText(tr('最多填写 30 条验收标准。'))
      return
    }
    if (!trimmedObjective) {
      setErrorText(tr('请填写目标内容。'))
      return
    }
    const ok = await sendCommand(activeGoal, 'edit', {
      objective: trimmedObjective,
      acceptance,
    })
    if (ok) {
      setMode('view')
      setStatusText(tr('目标已更新。'))
    }
  }

  const nativeMinMembers = deep ? 2 : 1
  const nativeMissingMembers =
    engine === 'native' &&
    setup.sisters.length >= nativeMinMembers &&
    (members.length !== setup.sisters.length || !setup.sisters.every((m) => members.includes(m)))

  const scopeValidation = useMemo(
    () =>
      validateAndBuildGoalScope({
        docs,
        blocked,
        setup,
        selections,
        members,
        engine,
        mode: deep ? 'deep' : 'standard',
        allowSupplement: supplement,
        supportsNative,
        memberFirstSourceIds: memberFirstIds,
      }),
    [docs, blocked, setup, selections, members, engine, deep, supplement, supportsNative, memberFirstIds],
  )

  const confirmBudgetValidation = useMemo(
    () => validateGoalBudget(budgetCapText, reserveText, activeGoal?.budgetSpent ?? 0),
    [budgetCapText, reserveText, activeGoal?.budgetSpent],
  )

  const offerCloseout =
    goalCloseout &&
    engine !== 'native' &&
    Number.isSafeInteger(confirmBudgetValidation.closeoutReserve) &&
    confirmBudgetValidation.closeoutReserve > 0
  const confirmUnknownReceipts = activeGoal ? hasUnknownReceipts(activeGoal.unknownReceipts) : false
  const confirmAllowed = activeGoal ? canConfirmGoal(activeGoal) : false
  const modelFingerprints = useMemo(() => {
    if (!bindRecipients || !scopeValidation.scope) return undefined
    return Object.fromEntries(scopeValidation.scope.models.map((ref) =>
      [ref, setup.modelCapabilities?.[ref]?.fingerprint ?? '']))
  }, [bindRecipients, scopeValidation.scope, setup.modelCapabilities])
  const nativeDowngradeBlocked = activeGoal?.authScope?.engine === 'native' && !supportsNative

  const confirmIssues = useMemo(() => {
    const items: string[] = []
    if (!activeGoal) return items
    if (!confirmAllowed) items.push(tr('当前状态不支持确认授权。'))
    if (modelFingerprints && Object.values(modelFingerprints).some((value) => !value))
      items.push(tr('缺少模型配置'))
    if (nativeDowngradeBlocked) items.push(tr('当前服务不支持原生调度，已阻止降级提交。'))
    if (confirmUnknownReceipts || activeGoal.blocker === 'uncertain_in_flight')
      items.push(tr('存在未知回执，请先核对后再确认授权。'))
    if (draftStale) items.push(tr('目标版本已更新，请先采用最新版本。'))
    if (deep && members.length < 2) items.push(tr('深度研究至少需要两名协作者。'))
    // Native planning can deliver in a single request without dispatching the roster.
    const minimum = engine === 'native' ? 1 : members.length + (deep ? 3 : 1)
    if (
      confirmBudgetValidation.budgetCap - activeGoal.budgetSpent - confirmBudgetValidation.closeoutReserve <
      minimum
    )
      items.push(tr('扣除收尾预留后至少需要 {count} 次调用。').replace('{count}', String(minimum)))
    items.push(...confirmBudgetValidation.issues)
    items.push(
      ...(nativeDowngradeBlocked
        ? scopeValidation.issues.filter(
            (issue) => issue !== tr('当前服务暂不支持原生调度，请升级服务后再生成计划。'),
          )
        : scopeValidation.issues),
    )
    return items
  }, [
    activeGoal,
    confirmAllowed,
    modelFingerprints,
    nativeDowngradeBlocked,
    confirmUnknownReceipts,
    draftStale,
    confirmBudgetValidation,
    scopeValidation,
    engine,
    deep,
    members.length,
  ])

  const canSubmitConfirm =
    !!activeGoal &&
    confirmAllowed &&
    !confirmUnknownReceipts &&
    !draftStale &&
    !unknownOutcome &&
    !busy &&
    confirmIssues.length === 0 &&
    !!scopeValidation.scope

  async function submitConfirm(e: React.FormEvent) {
    e.preventDefault()
    if (!activeGoal || !canSubmitConfirm || nativeDowngradeBlocked || !scopeValidation.scope) return
    const ok = await sendCommand(activeGoal, 'confirm', {
      authScope: {
        ...scopeValidation.scope,
        ...(modelFingerprints ? { modelFingerprints } : {}),
        allowSupplement: engine === 'native' ? true : supplement,
        ...(offerCloseout && allowCloseout ? { allowCloseout: true } : {}),
      },
      budgetCap: confirmBudgetValidation.budgetCap,
      closeoutReserve: confirmBudgetValidation.closeoutReserve,
    })
    if (ok) {
      setMode('view')
      setStatusText(tr('已确认授权并更新目标状态。'))
    }
  }

  async function handleVerify(payload: {
    runId: string
    edition: number
    item: string
    reason: string
  }): Promise<boolean> {
    if (submittingRef.current || busy || unknownOutcome || draftStale || !activeGoal || !draftBase) {
      return false
    }
    setErrorText('')
    try {
      const latestList = await api.get<GoalsResponse>(endpoint)
      const latestGoal = (latestList.goals ?? []).find((g) => g.id === draftBase.goalId)
      if (
        !latestGoal ||
        latestGoal.version !== draftBase.version ||
        latestGoal.authVersion !== draftBase.authVersion
      ) {
        setErrorText(tr('目标版本已更新，请先采用最新版本后再核验。'))
        void list.refetch()
        return false
      }
      if (!canVerifyGoal(latestGoal) || !latestGoal.runIds.includes(payload.runId)) {
        setErrorText(tr('当前目标状态或关联研究已变化，不可执行核验。'))
        void list.refetch()
        return false
      }
      const ok = await sendCommand(latestGoal, 'verify', {
        runId: payload.runId,
        edition: payload.edition,
        item: payload.item,
        reason: payload.reason,
      })
      if (ok) {
        setMode('view')
      }
      return ok
    } catch (e) {
      setErrorText(err(e))
      return false
    }
  }

  function updateDocSelection(docId: string, patch: Partial<PageSelection>) {
    if (patch.selected === false) {
      setMemberFirstIds((prev) => prev.filter((sid) => sid !== docId))
    }
    setSelections((prev) => ({
      ...prev,
      [docId]: {
        sourceVersion: patch.selected
          ? docs.find((d) => d.id === docId)?.sourceVersion
          : prev[docId]?.sourceVersion,
        selected: prev[docId]?.selected ?? false,
        first: prev[docId]?.first ?? '1',
        last: prev[docId]?.last ?? '1',
        ...patch,
      },
    }))
  }

  function toggleMemberFirst(docId: string, checked: boolean) {
    setMemberFirstIds((prev) =>
      checked ? (prev.includes(docId) ? prev : [...prev, docId]) : prev.filter((sid) => sid !== docId),
    )
  }

  function toggleMember(memberId: string) {
    setMembers((prev) => (prev.includes(memberId) ? prev.filter((m) => m !== memberId) : [...prev, memberId]))
  }

  const mutationsDisabled = busy || !!unknownOutcome || list.isError
  const promptStale =
    !!prompt &&
    (!activeGoal ||
      prompt.base.goalId !== activeGoal.id ||
      prompt.base.version !== activeGoal.version ||
      prompt.base.authVersion !== activeGoal.authVersion ||
      !available(activeGoal, prompt.action))

  return (
    <Dialog title={tr('持续目标')} close={close} wide>
      <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
        <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
          <button
            type="button"
            className="secondary"
            disabled={list.isFetching}
            onClick={() => void handleRefresh()}
          >
            {list.isFetching ? <LoaderCircle className="spin" size={16} /> : <RefreshCw size={16} />}
            {unknownOutcome ? tr('刷新核对') : tr('刷新状态')}
          </button>
          <button type="button" className="primary" disabled={mutationsDisabled} onClick={() => openCreate()}>
            {tr('新建目标')}
          </button>
        </div>
        <span className="hint">
          {!online
            ? tr('网络已断开，重连后将自动只读刷新。')
            : list.isFetching
              ? tr('正在只读刷新…')
              : lastRefreshedAt
                ? tr('每 5 秒只读轮询 · 上次刷新 {time}').replace(
                    '{time}',
                    new Date(lastRefreshedAt).toLocaleTimeString(),
                  )
                : tr('每 5 秒只读轮询')}
        </span>
      </div>

      {list.isError && <Alert text={err(list.error)} />}
      {unknownOutcome && (
        <div role="alert" className="error">
          <AlertTriangle size={16} /> {unknownOutcome}
        </div>
      )}
      {errorText && <Alert text={errorText} />}
      {statusText && (
        <p role="status" className="positive">
          {statusText}
        </p>
      )}

      {promptAction && activeGoal && (
        <div role="alertdialog" aria-label={ACTION_LABELS[promptAction]} className="service-current">
          <p>
            <strong>{ACTION_LABELS[promptAction]}</strong> — {activeGoal.objective}
          </p>
          <p className="hint">{ACTION_CONFIRM_DESCRIPTIONS[promptAction]}</p>
          {promptStale && <Alert text={tr('目标版本已更新，请先核对最新内容。')} />}
          <div className="foot">
            <button type="button" className="secondary" disabled={busy} onClick={() => setPromptAction(null)}>
              {tr('取消')}
            </button>
            <button
              type="button"
              className="primary"
              disabled={mutationsDisabled || promptStale}
              onClick={() => !promptStale && void sendCommand(activeGoal, promptAction)}
            >
              {busy ? tr('处理中…') : tr('确认执行')}
            </button>
          </div>
        </div>
      )}

      {mode === 'create' && (
        <form onSubmit={(e) => void submitCreate(e)} className="service-current goal-form">
          <h3>{tr('新建目标')}</h3>
          <p className="hint">{tr('创建后需由你显式确认授权范围，不会自动开始运行或产生调用。')}</p>
          <fieldset disabled={mutationsDisabled}>
            <label>
              {tr('目标内容')}
              <textarea
                rows={3}
                maxLength={8000}
                value={objective}
                onChange={(e) => setObjective(e.target.value)}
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
                onChange={(e) => setBudgetCapText(e.target.value)}
              />
            </label>
            <details>
              <summary>{tr('更多')}</summary>
              <label>
                {tr('验收标准（每行一条）')}
                <textarea
                  rows={3}
                  value={acceptanceText}
                  onChange={(e) => setAcceptanceText(e.target.value)}
                  placeholder={tr('可以留空')}
                />
              </label>
              <label>
                {tr('必答项（可选，每行一条）')}
                <textarea rows={2} value={requiredText} onChange={(e) => setRequiredText(e.target.value)} />
              </label>
              <label>
                {tr('收尾预留')}
                <input
                  type="number"
                  step="1"
                  min="0"
                  value={reserveText}
                  onChange={(e) => setReserveText(e.target.value)}
                />
              </label>
            </details>
            {quickStartScope.scope && (
              <p className="hint">
                {tr('将自动使用当前项目 {count} 份可用材料，并在授权范围内自动推进（仅改题、扩材、加预算或外发时询问）。').replace(
                  '{count}',
                  String(quickStartMaterialCount),
                )}
              </p>
            )}
            <div className="foot">
              <button type="button" className="secondary" onClick={() => setMode('view')}>
                {tr('取消')}
              </button>
              <button type="submit" className={quickStartScope.scope ? 'secondary' : 'primary'}>
                {busy ? tr('处理中…') : tr('创建目标')}
              </button>
              {quickStartScope.scope && (
                <button
                  type="button"
                  className="primary"
                  disabled={!canQuickStart}
                  onClick={() => void submitCreateAndStart()}
                >
                  {busy ? tr('处理中…') : tr('确认并开始')}
                </button>
              )}
            </div>
          </fieldset>
        </form>
      )}

      {mode === 'edit' && activeGoal && (
        <form onSubmit={(e) => void submitEdit(e)} className="service-current goal-form">
          <h3>{tr('编辑目标')}</h3>
          {draftStale && (
            <div role="alert" className="error">
              <span>{tr('目标版本已更新，请先核对最新内容。')}</span>{' '}
              <button type="button" className="text-btn" onClick={syncDraftWithLatest}>
                {tr('采用最新版本')}
              </button>
            </div>
          )}
          <fieldset disabled={mutationsDisabled}>
            <label>
              {tr('目标内容')}
              <textarea
                rows={3}
                maxLength={8000}
                value={objective}
                onChange={(e) => setObjective(e.target.value)}
              />
            </label>
            <label>
              {tr('验收标准（每行一条）')}
              <textarea
                rows={3}
                value={acceptanceText}
                onChange={(e) => setAcceptanceText(e.target.value)}
                placeholder={tr('可以留空')}
              />
            </label>
            <div className="foot">
              <button
                type="button"
                className="secondary"
                onClick={() => {
                  setMode('view')
                  setDraftBase(null)
                }}
              >
                {tr('取消')}
              </button>
              <button type="submit" className="primary" disabled={draftStale}>
                {busy ? tr('处理中…') : tr('保存修改')}
              </button>
            </div>
          </fieldset>
        </form>
      )}

      {mode === 'confirm' && activeGoal && (
        <form onSubmit={(e) => void submitConfirm(e)} className="service-current goal-form">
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
              <button type="button" className="text-btn" onClick={syncDraftWithLatest}>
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
                  onChange={(e) => setBudgetCapText(e.target.value)}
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
                            onChange={(e) => updateDocSelection(doc.id, { selected: e.target.checked })}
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
                                onChange={(e) => updateDocSelection(doc.id, { first: e.target.value })}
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
                                onChange={(e) => updateDocSelection(doc.id, { last: e.target.value })}
                                style={{ width: 72 }}
                              />
                            </label>
                            {engine === 'native' && (
                              <label className="row" style={{ gap: 6 }}>
                                <input
                                  type="checkbox"
                                  aria-label={tr('先交成员查阅') + ' ' + doc.name}
                                  checked={memberFirstIds.includes(doc.id)}
                                  onChange={(e) => toggleMemberFirst(doc.id, e.target.checked)}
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
                            onChange={() => toggleMember(memberId)}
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
                      setReserveText(e.target.value)
                      if (!Number.isSafeInteger(e.target.valueAsNumber) || e.target.valueAsNumber <= 0)
                        setAllowCloseout(false)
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
                        setEngine(next)
                        if (next === 'native') setAllowCloseout(false)
                        if (next !== 'native') setMemberFirstIds([])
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
                              onChange={(e) => setSupplement(e.target.checked)}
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
                              onClick={() => setMembers([...setup.sisters])}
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
              <select value={deep ? 'deep' : 'standard'} onChange={(e) => setDeep(e.target.value === 'deep')}>
                <option value="standard">{tr('标准研究')}</option>
                <option value="deep">{tr('深度研究')}</option>
              </select>
            </label>
            <label>
              <input type="checkbox" checked={supplement} onChange={(e) => setSupplement(e.target.checked)} />
              {tr('允许在预算和授权范围内追加定向补证与复核')}
            </label>
            {offerCloseout && (
              <>
                <label>
                  <input
                    type="checkbox"
                    checked={allowCloseout}
                    aria-describedby="goal-closeout-description"
                    onChange={(e) => setAllowCloseout(e.target.checked)}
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
              {modelFingerprints && Object.keys(modelFingerprints).map((ref) => (
                <p key={ref}>{ref} · {setup.modelCapabilities?.[ref]?.endpoint || tr('缺少模型配置')}</p>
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
              <button
                type="button"
                className="secondary"
                onClick={() => {
                  setMode('view')
                  setDraftBase(null)
                }}
              >
                {tr('取消')}
              </button>
              <button type="submit" className="primary" disabled={!canSubmitConfirm}>
                {busy ? tr('处理中…') : tr('提交授权')}
              </button>
            </div>
          </fieldset>
        </form>
      )}

      {mode === 'verify' && activeGoal && (
        <GoalVerification
          key={activeGoal.id + ':' + draftBase?.version}
          w={w}
          goal={activeGoal}
          blocked={blocked}
          disabled={mutationsDisabled}
          draftStale={draftStale}
          onSyncGoal={syncDraftWithLatest}
          onCancel={() => {
            setMode('view')
            setDraftBase(null)
          }}
          onVerify={handleVerify}
        />
      )}

      {list.isLoading && !list.data && (
        <p className="hint">
          <LoaderCircle className="spin" size={16} /> {tr('正在加载目标列表…')}
        </p>
      )}

      {!list.isLoading && goals.length === 0 && (
        <p className="hint">{tr('当前项目暂无持续目标。可点击「新建目标」创建。')}</p>
      )}

      {goals.length > 0 && (
        <div className="doclist" aria-label={tr('目标列表')}>
          {goals.map((g) => {
            const isSelected = activeGoal?.id === g.id
            return (
              <div
                className="doc"
                key={g.id}
                aria-current={isSelected ? 'true' : undefined}
                style={{ justifyContent: 'space-between', gap: 8 }}
              >
                <button
                  type="button"
                  className="doc-title"
                  onClick={() => {
                    setSelectedId(g.id)
                    setMode('view')
                    setPromptAction(null)
                    setDraftBase(null)
                    setErrorText('')
                  }}
                >
                  <span>{g.objective}</span>
                  <small>
                    {STATUS_LABELS[g.status] ?? g.status}
                    {g.bound ? ' · ' + tr('当前绑定') : ''}
                  </small>
                </button>
                <span className="hint">
                  {g.budgetRemaining} / {g.budgetCap}
                </span>
              </div>
            )
          })}
        </div>
      )}

      {activeGoal && mode === 'view' && (
        <section aria-label={tr('目标详情')} className="service-current">
          <div className="row" style={{ justifyContent: 'space-between', flexWrap: 'wrap', gap: 8 }}>
            <h3>{activeGoal.objective}</h3>
            <span className="hint">
              {STATUS_LABELS[activeGoal.status] ?? activeGoal.status}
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
              onClick={() => openEdit(activeGoal)}
            >
              {tr('编辑目标')}
            </button>
            {canConfirmGoal(activeGoal) && (
              <button
                type="button"
                className="primary"
                disabled={mutationsDisabled}
                onClick={() => openConfirm(activeGoal)}
              >
                {tr('确认授权')}
              </button>
            )}
            {canVerifyGoal(activeGoal) && (
              <button
                type="button"
                className="primary"
                disabled={mutationsDisabled}
                onClick={() => openVerify(activeGoal)}
              >
                {tr('核验目标')}
              </button>
            )}
            {(Object.keys(ACTION_LABELS) as PromptAction[])
              .filter((action) => available(activeGoal, action))
              .map((action) => (
                <button
                  key={action}
                  type="button"
                  className={action === 'clear' ? 'text-btn' : 'secondary'}
                  disabled={mutationsDisabled}
                  onClick={() => setPromptAction(action)}
                >
                  {ACTION_LABELS[action]}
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
              {tr('调用次数')}：{activeGoal.budgetSpent} / {activeGoal.budgetCap} ·{' '}
              {tr('剩余预算')}：{activeGoal.budgetRemaining}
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
                    <button type="button" className="text-btn" onClick={() => openRun(runId)}>
                      {runId}
                    </button>
                    {activeGoal.authScope?.engine === 'native' &&
                      openStudy &&
                      runId === latestNativeRunId &&
                      !!validNativeStudy && (
                        <button type="button" className="secondary" onClick={() => openStudy(runId)}>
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
                    {entry.acceptance?.length > 0 && (
                      <div className="hint">{entry.acceptance.join('；')}</div>
                    )}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </section>
      )}
    </Dialog>
  )
}
