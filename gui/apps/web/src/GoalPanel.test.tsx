// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache, ServiceError, type Material, type Setup } from './api'
import { GoalPanel } from './GoalPanel'
import type { Goal } from './goalHelpers'

const baseSetup: Setup = {
  configured: true,
  provider: 'openai',
  model: 'gpt-4o',
  coordinatorModel: 'openai/gpt-4o',
  sisters: ['critic', 'reader'],
  sisterModels: { critic: 'openai/gpt-4o-mini', reader: 'openai/gpt-4o-mini' },
  providers: [{ id: 'openai', name: 'OpenAI', models: ['gpt-4o', 'gpt-4o-mini'], hasCredential: true }],
}

const docs: Material[] = [
  { id: 'doc-1', sourceVersion: 'v1.0', name: '史料甲.pdf', kind: 'pdf', size: 1024, pages: 10 },
  { id: 'doc-2', sourceVersion: 'v2.0', name: '私密乙.pdf', kind: 'pdf', size: 2048, pages: 5 },
  { id: 'doc-3', name: '无版本丙.txt', kind: 'txt', size: 512, pages: 3 },
]

function makeGoal(overrides: Partial<Goal> = {}): Goal {
  return {
    id: 'goal-1',
    workspaceId: 'ws-1',
    version: 3,
    objective: '梳理江南地方志水位记录',
    acceptance: ['核对年份一致', '列出反证'],
    status: 'waiting_decision',
    bound: true,
    authVersion: 2,
    authorizationActive: false,
    authScope: null,
    budgetCap: 20,
    budgetSpent: 4,
    budgetRemaining: 16,
    closeoutReserve: 3,
    runIds: ['run-abc'],
    taskIds: ['task-1'],
    evidenceVersions: ['ev-1'],
    manuscriptVersions: ['ms-1'],
    ownerInstanceId: 'inst-1',
    completedItems: ['初筛'],
    pendingItems: ['交叉核对'],
    lastProgressAt: 1700000000,
    lastProgressKind: 'evidence',
    stalledRounds: 1,
    blocker: null,
    nextStep: '等待确认范围',
    endReason: null,
    inFlightOnStop: false,
    unknownReceipts: 0,
    history: [
      {
        objective: '初版目标',
        acceptance: ['初版条件'],
        event: 'created',
        authVersion: 0,
      },
    ],
    ...overrides,
  }
}

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

afterEach(() => {
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
})

function mount({
  setup = baseSetup,
  blocked = ['doc-2'],
  command,
  openRun = vi.fn(),
  openStudy,
  supportsNative = false,
  bindRecipients = false,
  goalCloseout = false,
  close = vi.fn(),
  materials = docs,
}: {
  setup?: Setup
  blocked?: string[]
  command?: string
  openRun?: (id: string) => void
  openStudy?: (id: string) => void
  supportsNative?: boolean
  bindRecipients?: boolean
  goalCloseout?: boolean
  close?: () => void
  materials?: Material[]
} = {}) {
  return {
    openRun,
    openStudy,
    close,
    ...render(
      <QueryClientProvider client={cache}>
        <GoalPanel
          w="ws-1"
          docs={materials}
          setup={setup}
          blocked={blocked}
          close={close}
          openRun={openRun}
          openStudy={openStudy}
          supportsNative={supportsNative}
          bindRecipients={bindRecipients}
          goalCloseout={goalCloseout}
          command={command}
        />
      </QueryClientProvider>,
    ),
  }
}

it('renders goals list, details, history, and run links', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal()] })
  const { openRun } = mount()

  expect(await screen.findByText('梳理江南地方志水位记录', { selector: 'h3' })).toBeTruthy()
  expect(screen.getByText('核对年份一致')).toBeTruthy()
  expect(screen.getByText('已创建目标')).toBeTruthy()

  fireEvent.click(screen.getByRole('button', { name: 'run-abc' }))
  expect(openRun).toHaveBeenCalledWith('run-abc')
})

it('creates a goal via POST /goals with seeded command objective and never mutates automatically', async () => {
  const get = vi.spyOn(api, 'get').mockResolvedValue({ currentId: null, goals: [] })
  const post = vi.spyOn(api, 'post').mockResolvedValue(makeGoal({ id: 'goal-new', objective: '新研究目标' }))

  mount({ command: '新研究目标' })
  await waitFor(() => expect(get).toHaveBeenCalled())
  expect(post).not.toHaveBeenCalled()

  const objectiveInput = screen.getByLabelText('目标内容') as HTMLTextAreaElement
  expect(objectiveInput.value).toBe('新研究目标')

  fireEvent.change(screen.getByLabelText('验收标准（每行一条）'), {
    target: { value: '条件一\n条件二' },
  })
  fireEvent.change(screen.getByLabelText('预算上限'), { target: { value: '15' } })
  fireEvent.change(screen.getByLabelText('收尾预留'), { target: { value: '2' } })
  fireEvent.click(screen.getByRole('button', { name: '创建目标' }))

  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][0]).toBe('/goals')
  expect(post.mock.calls[0][1]).toMatchObject({
    workspaceId: 'ws-1',
    objective: '新研究目标',
    acceptance: ['条件一', '条件二'],
    budgetCap: 15,
    closeoutReserve: 2,
  })
  expect(typeof (post.mock.calls[0][1] as { requestId?: string }).requestId).toBe('string')
})

it('creates an objective-only goal without granting permission or inventing checks', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: null, goals: [] })
  const post = vi.spyOn(api, 'post').mockResolvedValue(makeGoal({ acceptance: [] }))
  mount({ command: '阅读这篇文章' })
  fireEvent.click(await screen.findByRole('button', { name: '创建目标' }))
  expect(await screen.findByText('目标已创建，等待你显式确认授权。')).toBeTruthy()
  expect(post).toHaveBeenCalledTimes(1)
  expect(post.mock.calls[0][0]).toBe('/goals')
  expect(post.mock.calls[0][1]).toMatchObject({ objective: '阅读这篇文章', acceptance: [] })
  expect(post.mock.calls[0][1]).not.toHaveProperty('requiredAnswers')
  expect(post.mock.calls[0][1]).not.toHaveProperty('authScope')
})

it('allows explicitly clearing optional checks without sending an authorization command', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal()] })
  const post = vi.spyOn(api, 'post').mockResolvedValue(makeGoal({ version: 4, acceptance: [] }))
  mount({ command: 'edit' })
  fireEvent.change(await screen.findByLabelText('验收标准（每行一条）'), { target: { value: '  \n ' } })
  fireEvent.click(screen.getByRole('button', { name: '保存修改' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'edit',
    expectedVersion: 3,
    expectedAuthVersion: 2,
    acceptance: [],
  })
})

it('prefills edit on command="edit" and submits edit command', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal()] })
  const post = vi.spyOn(api, 'post').mockResolvedValue(makeGoal({ version: 4, objective: '修订后目标' }))

  mount({ command: 'edit' })
  const input = (await screen.findByLabelText('目标内容')) as HTMLTextAreaElement
  expect(input.value).toBe('梳理江南地方志水位记录')
  expect(post).not.toHaveBeenCalled()

  fireEvent.change(input, { target: { value: '修订后目标' } })
  fireEvent.click(screen.getByRole('button', { name: '保存修改' }))

  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][0]).toBe('/goals/goal-1/commands')
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'edit',
    expectedVersion: 3,
    expectedAuthVersion: 2,
    objective: '修订后目标',
    acceptance: ['核对年份一致', '列出反证'],
  })
})

it('prompts user confirmation for command="clear" without stopping or auto-mutating', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal({ status: 'running' })] })
  const post = vi.spyOn(api, 'post').mockResolvedValue(makeGoal({ bound: false, status: 'running' }))

  mount({ command: 'clear' })
  expect(await screen.findByRole('alertdialog', { name: '清除绑定' })).toBeTruthy()
  expect(screen.getByText(/清除绑定不会停止正在运行的目标/)).toBeTruthy()
  expect(post).not.toHaveBeenCalled()

  fireEvent.click(screen.getByRole('button', { name: '确认执行' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'clear',
    expectedVersion: 3,
    expectedAuthVersion: 2,
  })
})

it('hides confirm authorization button when goal is running', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal({ status: 'running' })] })
  mount()

  await screen.findByText('梳理江南地方志水位记录', { selector: 'h3' })
  expect(screen.queryByRole('button', { name: '确认授权' })).toBeNull()
})

it('confirms authorization with exact authScope payload and disables invalid selections', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal()] })
  const post = vi
    .spyOn(api, 'post')
    .mockResolvedValue(makeGoal({ status: 'running', authorizationActive: true }))

  mount()
  fireEvent.click(await screen.findByRole('button', { name: '确认授权' }))

  // Select valid doc-1 and set pages 2..6
  fireEvent.click(screen.getByLabelText('授权材料 史料甲.pdf'))
  fireEvent.change(screen.getByLabelText('史料甲.pdf 起始页'), { target: { value: '2' } })
  fireEvent.change(screen.getByLabelText('史料甲.pdf 结束页'), { target: { value: '6' } })
  fireEvent.click(screen.getByLabelText('授权成员 critic'))

  // Blocked doc disables confirm
  const blockedBox = screen.getByLabelText('授权材料 私密乙.pdf')
  fireEvent.click(blockedBox)
  expect(screen.getByRole('button', { name: '提交授权' }).matches(':disabled')).toBe(true)
  fireEvent.click(blockedBox)

  // Unversioned doc disables confirm
  const unversionedBox = screen.getByLabelText('授权材料 无版本丙.txt')
  fireEvent.click(unversionedBox)
  expect(screen.getByRole('button', { name: '提交授权' }).matches(':disabled')).toBe(true)
  fireEvent.click(unversionedBox)

  // Invalid page disables confirm
  fireEvent.change(screen.getByLabelText('史料甲.pdf 结束页'), { target: { value: '99' } })
  expect(screen.getByRole('button', { name: '提交授权' }).matches(':disabled')).toBe(true)
  fireEvent.change(screen.getByLabelText('史料甲.pdf 结束页'), { target: { value: '6' } })

  // Invalid budget (cap <= spent + reserve) disables confirm
  fireEvent.change(screen.getByLabelText('预算上限'), { target: { value: '7' } })
  expect(screen.getByRole('button', { name: '提交授权' }).matches(':disabled')).toBe(true)
  fireEvent.change(screen.getByLabelText('预算上限'), { target: { value: '20' } })

  // Now valid -> submit
  const submitBtn = screen.getByRole('button', { name: '提交授权' })
  expect(submitBtn.matches(':disabled')).toBe(false)
  fireEvent.click(submitBtn)

  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][0]).toBe('/goals/goal-1/commands')
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'confirm',
    expectedVersion: 3,
    expectedAuthVersion: 2,
    budgetCap: 20,
    closeoutReserve: 3,
    authScope: {
      materials: [{ sourceId: 'doc-1', sourceVersion: 'v1.0', ranges: [{ first: 2, last: 6 }] }],
      models: ['openai/gpt-4o', 'openai/gpt-4o-mini'],
      tools: ['read'],
      mode: 'standard',
      members: ['critic'],
      memberModels: { critic: 'openai/gpt-4o-mini' },
    },
  })
})

it('disables confirm authorization when unknownReceipts is present', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({
    currentId: 'goal-1',
    goals: [makeGoal({ unknownReceipts: 1 })],
  })
  mount()

  fireEvent.click(await screen.findByRole('button', { name: '确认授权' }))
  expect(screen.getByRole('button', { name: '提交授权' }).matches(':disabled')).toBe(true)
  expect(screen.getByText('存在未知回执，请先核对后再确认授权。')).toBeTruthy()
})

it('disables confirm authorization when member model is missing', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal()] })
  mount({
    setup: { ...baseSetup, sisterModels: { critic: '', reader: 'openai/gpt-4o-mini' } },
  })

  fireEvent.click(await screen.findByRole('button', { name: '确认授权' }))
  fireEvent.click(screen.getByLabelText('授权成员 critic'))
  expect(screen.getByRole('button', { name: '提交授权' }).matches(':disabled')).toBe(true)
})

it('marks confirm draft stale when polled version advances', async () => {
  const get = vi
    .spyOn(api, 'get')
    .mockResolvedValueOnce({ currentId: 'goal-1', goals: [makeGoal({ version: 3 })] })
    .mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal({ version: 4 })] })
  mount()

  fireEvent.click(await screen.findByRole('button', { name: '确认授权' }))
  fireEvent.click(screen.getByRole('button', { name: '刷新状态' }))

  await waitFor(() => expect(get.mock.calls.length).toBeGreaterThanOrEqual(2))
  expect(await screen.findByText('目标版本已更新，授权草稿已过期。')).toBeTruthy()
  expect(screen.getByRole('button', { name: '提交授权' }).matches(':disabled')).toBe(true)

  fireEvent.click(screen.getByRole('button', { name: '采用最新版本' }))
  expect(screen.queryByText('目标版本已更新，授权草稿已过期。')).toBeNull()
})

it('pauses retries on unknown mutation outcome until read-only refresh succeeds', async () => {
  const get = vi
    .spyOn(api, 'get')
    .mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal({ status: 'running' })] })
  vi.spyOn(api, 'post').mockRejectedValue(new TypeError('Failed to fetch'))
  mount({ command: 'pause' })

  fireEvent.click(await screen.findByRole('button', { name: '确认执行' }))
  expect(await screen.findByText(/操作结果未知，已暂停重试/)).toBeTruthy()
  expect(screen.getByRole('button', { name: '确认执行' }).matches(':disabled')).toBe(true)

  fireEvent.click(screen.getByRole('button', { name: '刷新核对' }))
  await waitFor(() => expect(get.mock.calls.length).toBeGreaterThanOrEqual(2))
  expect(await screen.findByText('已刷新核对最新状态，请确认结果后再操作。')).toBeTruthy()
  expect(screen.getByRole('button', { name: '确认执行' }).matches(':disabled')).toBe(false)
})

it('allows retry immediately on 4xx ServiceError rejection', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal({ status: 'running' })] })
  vi.spyOn(api, 'post').mockRejectedValue(new ServiceError(409, '版本冲突'))
  mount({ command: 'pause' })

  fireEvent.click(await screen.findByRole('button', { name: '确认执行' }))
  expect(await screen.findByText('版本冲突')).toBeTruthy()
  expect(screen.queryByText(/操作结果未知/)).toBeNull()
  expect(screen.getByRole('button', { name: '确认执行' }).matches(':disabled')).toBe(false)
})

it('refetches read-only on online reconnect event', async () => {
  const get = vi.spyOn(api, 'get').mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal()] })
  const post = vi.spyOn(api, 'post')
  mount()

  await screen.findByText('梳理江南地方志水位记录', { selector: 'h3' })
  const callsBefore = get.mock.calls.length

  window.dispatchEvent(new Event('online'))
  await waitFor(() => expect(get.mock.calls.length).toBeGreaterThan(callsBefore))
  expect(post).not.toHaveBeenCalled()
})

it('does not turn a stale pause confirmation into a command against a different goal', async () => {
  const original = makeGoal({ status: 'running' })
  const replacement = makeGoal({ id: 'goal-2', objective: '另一次研究', status: 'running' })
  vi.spyOn(api, 'get')
    .mockResolvedValueOnce({ currentId: original.id, goals: [original] })
    .mockResolvedValue({ currentId: replacement.id, goals: [replacement] })
  const post = vi.spyOn(api, 'post')
  mount({ command: 'pause' })
  const submit = await screen.findByRole('button', { name: '确认执行' })
  fireEvent.click(screen.getByRole('button', { name: '刷新状态' }))
  await screen.findByText('目标版本已更新，请先核对最新内容。')
  expect(submit.matches(':disabled')).toBe(true)
  fireEvent.click(submit)
  expect(post).not.toHaveBeenCalled()
})

it('requires an explicit selection after clear, even when the first historical goal is running', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({
    currentId: null,
    goals: [makeGoal({ bound: false, status: 'running' })],
  })
  const post = vi.spyOn(api, 'post')
  mount({ command: 'stop' })
  await screen.findByText('当前没有绑定目标，请从列表选择。')
  expect(screen.queryByRole('alertdialog')).toBeNull()
  expect(post).not.toHaveBeenCalled()
})

it.each(['pause', 'resume', 'stop', 'revoke'] as const)(
  'confirms %s only on an explicit versioned command',
  async (action) => {
    const goal = makeGoal({ status: action === 'resume' ? 'paused' : 'running', authorizationActive: true })
    vi.spyOn(api, 'get').mockResolvedValue({ currentId: goal.id, goals: [goal] })
    const post = vi.spyOn(api, 'post').mockResolvedValue({ ...goal, version: goal.version + 1 })
    mount({ command: action })
    const submit = await screen.findByRole('button', { name: '确认执行' })
    expect(post).not.toHaveBeenCalled()
    fireEvent.click(submit)
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith('/goals/goal-1/commands', {
        action,
        expectedVersion: 3,
        expectedAuthVersion: 2,
        requestId: expect.any(String),
      }),
    )
  },
)

it('allows resume on a reserved final only when the server offers that action', async () => {
  const goal = makeGoal({ status: 'paused', authorizationActive: true, budgetCap: 2, budgetSpent: 1,
    budgetRemaining: 1, closeoutReserve: 1, canResumeCloseout: true })
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: goal.id, goals: [goal] })
  const post = vi.spyOn(api, 'post').mockResolvedValue({ ...goal, status: 'running', version: 4 })
  mount({ command: 'resume' })
  fireEvent.click(await screen.findByRole('button', { name: '确认执行' }))
  await waitFor(() => expect(post).toHaveBeenCalledWith('/goals/goal-1/commands',
    expect.objectContaining({ action: 'resume', expectedVersion: 3, expectedAuthVersion: 2 })))
})

it('includes the displayed receiver binding in the authorization', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal()] })
  const post = vi.spyOn(api, 'post').mockResolvedValue(makeGoal({ version: 4, status: 'running' }))
  const fingerprint = 'a'.repeat(64)
  const caps = { contextWindow: 32000, maxOutput: 4096, levels: [], researchDefault: 'auto',
    fingerprint, endpoint: 'https://gateway.example' }
  mount({ bindRecipients: true, setup: { ...baseSetup, modelCapabilities: { 'openai/gpt-4o': caps } } })
  fireEvent.click(await screen.findByRole('button', { name: '确认授权' }))
  fireEvent.click(screen.getByLabelText('授权材料 史料甲.pdf'))
  expect(screen.getByText(/gateway\.example/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '提交授权' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({ authScope: { modelFingerprints: { 'openai/gpt-4o': fingerprint } } })
})

it.each([
  { grant: 'first grant', supported: true, fresh: true, optOut: false },
  { grant: 'opt out', supported: true, fresh: true, optOut: true },
  { grant: 'old service', supported: false, fresh: true, optOut: false },
  { grant: 'reauthorization', supported: true, fresh: false, optOut: false },
])('gates the one-call closeout on consent for $grant', async ({ supported, fresh, optOut }) => {
  const goal = makeGoal(fresh ? { authVersion: 1, budgetSpent: 0, runIds: [] } : {})
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: goal.id, goals: [goal] })
  const post = vi.spyOn(api, 'post').mockResolvedValue(makeGoal({ version: 4, status: 'running' }))
  mount({ goalCloseout: supported })
  fireEvent.click(await screen.findByRole('button', { name: '确认授权' }))
  fireEvent.click(screen.getByLabelText('授权材料 史料甲.pdf'))
  const box = screen.queryByLabelText('允许使用收尾预留') as HTMLInputElement | null
  if (supported) {
    expect(box?.checked).toBe(fresh)
    if (optOut) fireEvent.click(box!)
  } else {
    expect(box).toBeNull()
  }
  fireEvent.click(screen.getByRole('button', { name: '提交授权' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  const { authScope } = post.mock.calls[0][1] as { authScope: Record<string, unknown> }
  if (supported && fresh && !optOut) expect(authScope.allowCloseout).toBe(true)
  else expect(authScope).not.toHaveProperty('allowCloseout')
})

it('clears consent when switching to native or removing the reserve', async () => {
  const goal = makeGoal({ authVersion: 1, budgetSpent: 0, runIds: [] })
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: goal.id, goals: [goal] })
  mount({ goalCloseout: true, supportsNative: true })
  fireEvent.click(await screen.findByRole('button', { name: '确认授权' }))
  const box = () => screen.queryByLabelText('允许使用收尾预留') as HTMLInputElement | null
  expect(box()?.checked).toBe(true)
  fireEvent.change(screen.getByLabelText('调度引擎'), { target: { value: 'native' } })
  expect(box()).toBeNull()
  fireEvent.change(screen.getByLabelText('调度引擎'), { target: { value: '' } })
  expect(box()?.checked).toBe(false)
  fireEvent.click(box()!)
  fireEvent.change(screen.getByLabelText('收尾预留'), { target: { value: '0' } })
  expect(box()).toBeNull()
  fireEvent.change(screen.getByLabelText('收尾预留'), { target: { value: '1' } })
  expect(box()?.checked).toBe(false)
})

it('checks membership and call reserve before authorizing deep research with follow-up', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal()] })
  const post = vi.spyOn(api, 'post').mockResolvedValue(makeGoal({ version: 4, status: 'running' }))
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '确认授权' }))
  fireEvent.click(screen.getByLabelText('授权材料 史料甲.pdf'))
  fireEvent.change(screen.getByRole('combobox', { name: /研究模式/ }), { target: { value: 'deep' } })
  fireEvent.click(screen.getByLabelText('允许在预算和授权范围内追加定向补证与复核'))
  const submit = screen.getByRole('button', { name: '提交授权' })
  expect(submit.matches(':disabled')).toBe(true)
  fireEvent.click(screen.getByLabelText('授权成员 critic'))
  fireEvent.click(screen.getByLabelText('授权成员 reader'))
  fireEvent.change(screen.getByLabelText('预算上限'), { target: { value: '11' } })
  expect(submit.matches(':disabled')).toBe(true)
  fireEvent.change(screen.getByLabelText('预算上限'), { target: { value: '12' } })
  fireEvent.click(submit)
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'confirm',
    authScope: {
      models: ['openai/gpt-4o', 'openai/gpt-4o-mini'],
      mode: 'deep',
      allowSupplement: true,
      members: ['critic', 'reader'],
    },
  })
  expect(
    (post.mock.calls[0][1] as { authScope: Record<string, unknown> }).authScope,
  ).not.toHaveProperty('engine')
  expect(
    (post.mock.calls[0][1] as { authScope: Record<string, unknown> }).authScope,
  ).not.toHaveProperty('memberFirstSourceIds')
})

it('hides native scheduler selector when goalNative is absent and blocks downgrading an existing native goal', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({
    currentId: 'goal-1',
    goals: [
      makeGoal({
        authScope: {
          materials: [{ sourceId: 'doc-1', sourceVersion: 'v1.0', ranges: [{ first: 1, last: 3 }] }],
          models: ['openai/gpt-4o', 'openai/gpt-4o-mini'],
          tools: ['read'],
          mode: 'standard',
          allowSupplement: true,
          engine: 'native',
          members: ['critic', 'reader'],
          memberModels: { critic: 'openai/gpt-4o-mini', reader: 'openai/gpt-4o-mini' },
        },
      }),
    ],
  })
  mount({ supportsNative: false })

  fireEvent.click(await screen.findByRole('button', { name: '确认授权' }))
  expect(screen.getAllByText('当前服务不支持原生调度，已阻止降级提交。')).toHaveLength(1)
  expect((screen.getByLabelText('调度引擎') as HTMLSelectElement).disabled).toBe(true)
  expect((screen.getByRole('button', { name: '提交授权' }) as HTMLButtonElement).disabled).toBe(true)
})

it('hides native scheduler selector when goalNative is absent and goal has no native scope', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal()] })
  mount({ supportsNative: false })

  fireEvent.click(await screen.findByRole('button', { name: '确认授权' }))
  expect(screen.queryByLabelText('调度引擎')).toBeNull()
})

it.each([20, 8])('allows native scheduling with full team and supplement at budget %i', async (budgetCap) => {
  // With 4 spent and 3 reserved, cap 8 permits exactly one native request.
  const goal = makeGoal({ budgetCap, budgetRemaining: budgetCap - 4 })
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: 'goal-1', goals: [goal] })
  const post = vi
    .spyOn(api, 'post')
    .mockResolvedValue(makeGoal({ status: 'running', authorizationActive: true }))

  mount({ supportsNative: true })
  fireEvent.click(await screen.findByRole('button', { name: '确认授权' }))
  fireEvent.click(screen.getByLabelText('授权材料 史料甲.pdf'))
  fireEvent.change(screen.getByLabelText('调度引擎'), { target: { value: 'native' } })

  const submit = screen.getByRole('button', { name: '提交授权' }) as HTMLButtonElement
  expect(submit.disabled).toBe(true)
  expect(screen.getByText('原生调度需要开启定向补证（允许追加补证）。')).toBeTruthy()
  expect(screen.getByText('原生调度至少需要选择 1 名协作者。')).toBeTruthy()

  // Enable supplement only -> still blocked without full team
  fireEvent.click(screen.getByLabelText('开启定向补证以启用原生调度'))
  expect(submit.disabled).toBe(true)

  // Select one member only -> still blocked without full team
  fireEvent.click(screen.getByLabelText('授权成员 critic'))
  expect(screen.getByText('原生调度需要勾选全部已配置协作者。')).toBeTruthy()
  expect(submit.disabled).toBe(true)

  // Select all configured collaborators -> valid
  fireEvent.click(screen.getByRole('button', { name: '勾选全部已配置协作者' }))
  expect(submit.disabled).toBe(false)

  fireEvent.click(submit)
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'confirm',
    budgetCap,
    authScope: {
      engine: 'native',
      mode: 'standard',
      allowSupplement: true,
      members: ['critic', 'reader'],
    },
  })
  expect(
    (post.mock.calls[0][1] as { authScope: Record<string, unknown> }).authScope,
  ).not.toHaveProperty('memberFirstSourceIds')
})

it('enforces native full team, supplement, and at least one coordinator-first material', async () => {
  const twoVersionedDocs: Material[] = [
    ...docs,
    { id: 'doc-4', sourceVersion: 'v1.0', name: '附录丁.pdf', kind: 'pdf', size: 1024, pages: 6 },
  ]
  vi.spyOn(api, 'get').mockResolvedValue({
    currentId: 'goal-1',
    goals: [
      makeGoal({
        authScope: {
          materials: [
            { sourceId: 'doc-1', sourceVersion: 'v1.0', ranges: [{ first: 1, last: 3 }] },
            { sourceId: 'doc-4', sourceVersion: 'v1.0', ranges: [{ first: 1, last: 6 }] },
          ],
          models: ['openai/gpt-4o', 'openai/gpt-4o-mini'],
          tools: ['read'],
          mode: 'standard',
          allowSupplement: true,
          engine: 'native',
          memberFirstSourceIds: ['doc-4'],
          members: ['critic', 'reader'],
          memberModels: { critic: 'openai/gpt-4o-mini', reader: 'openai/gpt-4o-mini' },
        },
      }),
    ],
  })
  const post = vi
    .spyOn(api, 'post')
    .mockResolvedValue(makeGoal({ status: 'running', authorizationActive: true }))

  mount({ supportsNative: true, materials: twoVersionedDocs })
  fireEvent.click(await screen.findByRole('button', { name: '确认授权' }))

  // Existing appendix selection is restored and explanation is visible
  expect(
    screen.getByText('总管先看其余材料拟定计划，附录由成员先查阅。汇合时总管可查阅全部材料。'),
  ).toBeTruthy()
  const doc1First = screen.getByLabelText('先交成员查阅 史料甲.pdf') as HTMLInputElement
  const doc4First = screen.getByLabelText('先交成员查阅 附录丁.pdf') as HTMLInputElement
  expect(doc1First.checked).toBe(false)
  expect(doc4First.checked).toBe(true)

  // Marking all selected materials as member-first blocks submit
  fireEvent.click(doc1First)
  expect(screen.getByText('请至少保留一份非附录材料供总管先查阅。')).toBeTruthy()
  const submit = screen.getByRole('button', { name: '提交授权' }) as HTMLButtonElement
  expect(submit.disabled).toBe(true)

  // Uncheck doc1First only (keep doc4First checked), then uncheck doc-4 authorization
  fireEvent.click(doc1First)
  expect(doc4First.checked).toBe(true)
  fireEvent.click(screen.getByLabelText('授权材料 附录丁.pdf'))
  expect(screen.queryByLabelText('先交成员查阅 附录丁.pdf')).toBeNull()

  // Re-select doc-4 authorization -> appendix checkbox returns unchecked; check and submit
  fireEvent.click(screen.getByLabelText('授权材料 附录丁.pdf'))
  expect((screen.getByLabelText('先交成员查阅 附录丁.pdf') as HTMLInputElement).checked).toBe(false)
  fireEvent.click(screen.getByLabelText('先交成员查阅 附录丁.pdf'))

  expect(submit.disabled).toBe(false)
  fireEvent.click(submit)
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'confirm',
    authScope: {
      engine: 'native',
      mode: 'standard',
      allowSupplement: true,
      memberFirstSourceIds: ['doc-4'],
      members: ['critic', 'reader'],
      materials: [
        { sourceId: 'doc-1', sourceVersion: 'v1.0', ranges: [{ first: 1, last: 3 }] },
        { sourceId: 'doc-4', sourceVersion: 'v1.0', ranges: [{ first: 1, last: 6 }] },
      ],
    },
  })
})

it('does not show research graph button for non-native goals', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: 'goal-1', goals: [makeGoal()] })
  mount({ supportsNative: true, openStudy: vi.fn() })

  await screen.findByText('梳理江南地方志水位记录', { selector: 'h3' })
  expect(screen.queryByRole('button', { name: '打开研究图' })).toBeNull()
  expect(screen.getByRole('button', { name: 'run-abc' })).toBeTruthy()
})

it('shows real matching Study approval status and opens research graph only when verified', async () => {
  const nativeGoal = makeGoal({
    authorizationActive: true,
    runIds: ['native-run-1'],
    authScope: {
      materials: [{ sourceId: 'doc-1', sourceVersion: 'v1.0', ranges: [{ first: 1, last: 3 }] }],
      models: ['openai/gpt-4o', 'openai/gpt-4o-mini'],
      tools: ['read'],
      mode: 'standard',
      allowSupplement: true,
      engine: 'native',
      members: ['critic', 'reader'],
      memberModels: { critic: 'openai/gpt-4o-mini', reader: 'openai/gpt-4o-mini' },
    },
  })
  vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
    if (path.startsWith('/research/runs/')) {
      return {
        id: 'native-run-1',
        workspaceId: 'ws-1',
        question: '核对水位记录',
        status: 'waiting',
        phase: 'waiting',
        ownerInstanceId: 'inst-1',
        revision: 2,
        allowedActions: ['approve', 'revise', 'reject'],
        limits: { planApproval: true },
        waitingReason: 'reconcile_approval',
        reviews: [
          {
            toolCallId: 'tc-1',
            kind: 'reconcile',
            round: 2,
            summary: '汇总变更方案',
          },
        ],
        nodes: [{ id: 'n-1', depth: 0, question: '分支一', status: 'done', parents: [], cards: [], artifacts: [] }],
        memberObjections: [
          {
            id: 'obj-1',
            taskId: 't-1',
            nodeId: 'n-1',
            by: 'critic',
            claim: '年份不一致',
            evidence: '第 2 页',
            impact: '核心结论',
            minimalCheck: '复核第 2 页',
            changeCondition: '若有勘误则改判',
            demonstratedError: false,
            late: false,
            disposition: 'supplement_evidence',
          },
        ],
        questions: [],
        sourceIds: ['doc-1'],
      }
    }
    return { currentId: 'goal-1', goals: [nativeGoal] }
  })

  const openRun = vi.fn()
  const openStudy = vi.fn()
  mount({ supportsNative: true, openRun, openStudy })

  const approvalCard = await screen.findByLabelText('原生研究审批状态')
  expect(approvalCard.textContent).toContain('每步手动审批')
  expect(approvalCard.textContent).toContain('等待汇总方案批准')
  expect(approvalCard.textContent).toContain('待处理审批：1')
  expect(approvalCard.textContent).toContain('研究分支：1')
  expect(approvalCard.textContent).toContain('成员异议：1')

  fireEvent.click(screen.getByRole('button', { name: 'native-run-1' }))
  expect(openRun).toHaveBeenCalledWith('native-run-1')

  fireEvent.click(screen.getByRole('button', { name: '打开研究图' }))
  expect(openStudy).toHaveBeenCalledWith('native-run-1')
})

it('hides research graph and approval status when native Study response mismatches or fails', async () => {
  const nativeGoal = makeGoal({
    authorizationActive: true,
    runIds: ['native-run-1'],
    authScope: {
      materials: [{ sourceId: 'doc-1', sourceVersion: 'v1.0', ranges: [{ first: 1, last: 3 }] }],
      models: ['openai/gpt-4o', 'openai/gpt-4o-mini'],
      tools: ['read'],
      mode: 'standard',
      allowSupplement: true,
      engine: 'native',
      members: ['critic', 'reader'],
      memberModels: { critic: 'openai/gpt-4o-mini', reader: 'openai/gpt-4o-mini' },
    },
  })
  vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
    if (path.startsWith('/research/runs/')) {
      return {
        id: 'other-run',
        workspaceId: 'ws-other',
        question: '不匹配的研究',
        status: 'waiting',
        phase: 'waiting',
        ownerInstanceId: 'inst-1',
        revision: 1,
        allowedActions: [],
        limits: { planApproval: true },
        waitingReason: 'plan_approval',
        reviews: [],
        nodes: [],
        memberObjections: [],
        questions: [],
        sourceIds: [],
      }
    }
    return { currentId: 'goal-1', goals: [nativeGoal] }
  })

  mount({ supportsNative: true, openStudy: vi.fn() })
  expect(await screen.findByText('研究状态暂不可用或与当前目标不匹配。')).toBeTruthy()
  expect(screen.queryByLabelText('原生研究审批状态')).toBeNull()
  expect(screen.queryByRole('button', { name: '打开研究图' })).toBeNull()
})

it('creates and confirms a goal in one click using available project materials', async () => {
  const created = makeGoal({
    id: 'goal-quick',
    objective: '一键核对水灾记载',
    status: 'waiting_decision',
    authorizationActive: false,
    version: 1,
    authVersion: 1,
    budgetCap: 10,
    closeoutReserve: 2,
    budgetRemaining: 10,
  })
  const running = makeGoal({
    ...created,
    status: 'running',
    authorizationActive: true,
    version: 2,
    authVersion: 2,
  })
  let currentList: Goal[] = []
  vi.spyOn(api, 'get').mockImplementation(async () => ({ currentId: currentList[0]?.id ?? null, goals: currentList }))
  const postSpy = vi.spyOn(api, 'post').mockImplementation(async (path: string) => {
    if (path === '/goals') {
      currentList = [created]
      return created
    }
    if (path === '/goals/goal-quick/commands') {
      currentList = [running]
      return running
    }
    throw new Error('unexpected POST ' + path)
  })

  mount()
  await screen.findByText(/当前项目暂无持续目标/)
  fireEvent.click(screen.getByRole('button', { name: '新建目标' }))
  fireEvent.change(screen.getByLabelText('目标内容'), { target: { value: '一键核对水灾记载' } })
  fireEvent.click(screen.getByRole('button', { name: '确认并开始' }))

  await waitFor(() => expect(postSpy).toHaveBeenCalledTimes(2))
  expect(postSpy.mock.calls[0][0]).toBe('/goals')
  expect(postSpy.mock.calls[1][0]).toBe('/goals/goal-quick/commands')
  expect(postSpy.mock.calls[1][1]).toMatchObject({
    action: 'confirm',
    expectedVersion: 1,
    expectedAuthVersion: 1,
    budgetCap: 10,
    closeoutReserve: 2,
  })
  expect(await screen.findByText('已确认授权并更新目标状态。')).toBeTruthy()
})
