// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache, type Material, type Setup } from './api'
import { deskPath, type DeskRun, type DeskState } from './desk/service'
import { GoalPanel } from './GoalPanel'
import type { Goal } from './goalHelpers'
import { chooseLanguage } from './locale'

const baseSetup: Setup = {
  configured: true,
  provider: 'openai',
  model: 'gpt-4o',
  coordinatorModel: 'openai/gpt-4o',
  sisters: [],
  sisterModels: {},
  providers: [{ id: 'openai', name: 'OpenAI', models: ['gpt-4o'], hasCredential: true }],
}

const docs: Material[] = [
  { id: 'doc-1', sourceVersion: 'v1.0', name: '史料甲.pdf', kind: 'pdf', size: 1024, pages: 10 },
]

function makeGoal(overrides: Partial<Goal> = {}): Goal {
  return {
    id: 'goal-1',
    workspaceId: 'ws-1',
    version: 3,
    objective: '梳理江南地方志水位记录',
    acceptance: ['核对年份一致', '列出反证'],
    requiredAnswers: ['说明缺失年份原因'],
    verifiedAnswers: [
      '旧版已核验记录',
      { id: '列出反证', artifactId: 'run-old#v1', basis: '原表第 3 页记录反例' },
    ],
    status: 'bounded_closeout',
    bound: true,
    authVersion: 2,
    authorizationActive: false,
    authScope: null,
    budgetCap: 20,
    budgetSpent: 10,
    budgetRemaining: 10,
    closeoutReserve: 2,
    runIds: ['run-done'],
    taskIds: [],
    blocker: null,
    history: [],
    ...overrides,
  }
}

function makeRun(overrides: Partial<DeskRun> = {}): DeskRun {
  return {
    id: 'run-done',
    sourceId: 'doc-1',
    first: 1,
    last: 5,
    question: '核对水位年份',
    mode: 'standard',
    practice: false,
    members: [],
    memberModels: {},
    independent: false,
    topic: '江南水位',
    model: 'openai/gpt-4o',
    limit: 5,
    chosen: [],
    used: 2,
    status: 'done',
    phase: 'done',
    error: '',
    findings: [],
    issues: [],
    pending: [],
    sources: [{ label: 'S1', page: 2, quote: '光绪十二年水位三尺', version: 'v1.0' }],
    versions: [
      {
        number: 1,
        body: '第一版草稿正文',
        by: 'writer',
        sources: [{ label: 'S0', page: 1, quote: '旧引证', version: 'v1.0' }],
        pending: [],
        issues: [],
      },
      {
        number: 2,
        body: '最新第二版正文：光绪十二年水位已核实。',
        by: 'writer',
        sources: [{ label: 'S1', page: 2, quote: '光绪十二年水位三尺', version: 'v1.0' }],
        pending: [],
        issues: [],
      },
    ],
    draft: null,
    adopted: null,
    ...overrides,
  }
}

function makeDesk(runs: DeskRun[], localOnly: string[] = [], revision = 1): DeskState {
  return { revision, localOnly, notes: [], runs, sampleId: null }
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
  chooseLanguage('zh-CN')
  vi.restoreAllMocks()
})

function mount(blocked: string[] = []) {
  return render(
    <QueryClientProvider client={cache}>
      <GoalPanel w="ws-1" docs={docs} setup={baseSetup} blocked={blocked} close={vi.fn()} openRun={vi.fn()} />
    </QueryClientProvider>,
  )
}

it.each([
  ['zh-CN', '等待确认授权范围', '等待作者核验', '核验目标'],
  ['en', 'Awaiting scope approval', 'Awaiting author verification', 'Verify goal'],
  ['ja', '許可範囲の確認待ち', '著者による確認待ち', '目標を検証'],
] as const)(
  'displays localized authorization and verification states in %s',
  async (language, authorization, verification, label) => {
    chooseLanguage(language)
    const first = makeGoal({ status: 'waiting_decision', blocker: 'awaiting_authorization' })
    const second = makeGoal({
      id: 'other',
      bound: false,
      objective: '核对登记人数',
      status: 'waiting_decision',
      blocker: 'awaiting_verification',
    })
    vi.spyOn(api, 'get').mockResolvedValue({ currentId: first.id, goals: [first, second] })
    const post = vi.spyOn(api, 'post')
    mount()
    expect(await screen.findByText(new RegExp(authorization))).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /核对登记人数/ }))
    expect(screen.getByText(new RegExp(verification))).toBeTruthy()
    expect(screen.getByRole('button', { name: label })).toBeTruthy()
    expect(post).not.toHaveBeenCalled()
  },
)

it('happy path: opens verification with no writes on view, rechecks GET, submits verify and shows backend status', async () => {
  const goal = makeGoal()
  const desk = makeDesk([makeRun()])
  const get = vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
    if (path === deskPath('ws-1')) return desk
    return { currentId: goal.id, goals: [goal] }
  })
  const post = vi.spyOn(api, 'post').mockResolvedValue(makeGoal({ version: 4, status: 'achieved' }))

  mount()
  fireEvent.click(await screen.findByRole('button', { name: '核验目标' }))

  expect(await screen.findByText('最新第二版正文：光绪十二年水位已核实。')).toBeTruthy()
  expect(screen.getByText(/v2/)).toBeTruthy()
  expect(screen.getByText(/光绪十二年水位三尺/)).toBeTruthy()
  expect(screen.getByText(/旧版已核验记录/)).toBeTruthy()
  expect(screen.getByText(/run-old#v1/)).toBeTruthy()
  expect(screen.getByText(/原表第 3 页记录反例/)).toBeTruthy()

  // No writes on view
  expect(post).not.toHaveBeenCalled()

  // Submit disabled without human reason
  const submit = screen.getByRole('button', { name: '提交核验' })
  expect(submit.matches(':disabled')).toBe(true)

  // Choose requiredAnswer item and provide explicit human reason
  fireEvent.click(screen.getByLabelText(/说明缺失年份原因/))
  fireEvent.change(screen.getByLabelText('核验理由（必填）'), {
    target: { value: '已逐页核对原书第二页，理由充分。' },
  })
  expect(submit.matches(':disabled')).toBe(false)

  const getsBeforeSubmit = get.mock.calls.length
  fireEvent.click(submit)

  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  // Rechecked by GET before sending
  expect(get.mock.calls.length).toBeGreaterThanOrEqual(getsBeforeSubmit + 2)
  expect(post.mock.calls[0][0]).toBe('/goals/goal-1/commands')
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'verify',
    expectedVersion: 3,
    expectedAuthVersion: 2,
    runId: 'run-done',
    edition: 2,
    item: '说明缺失年份原因',
    reason: '已逐页核对原书第二页，理由充分。',
  })
  expect(typeof (post.mock.calls[0][1] as { requestId?: string }).requestId).toBe('string')
  expect(await screen.findByText(/核验已提交，当前状态：已达成/)).toBeTruthy()
})

it('permits waiting_decision with awaiting_verification and limited study, hides for other blockers', async () => {
  const otherGoal = makeGoal({ status: 'waiting_decision', blocker: 'budget_exhausted' })
  vi.spyOn(api, 'get').mockResolvedValue({ currentId: otherGoal.id, goals: [otherGoal] })
  mount()
  await screen.findByText('梳理江南地方志水位记录', { selector: 'h3' })
  expect(screen.queryByRole('button', { name: '核验目标' })).toBeNull()

  cleanup()
  cache.clear()
  vi.restoreAllMocks()

  const awaitingGoal = makeGoal({
    status: 'waiting_decision',
    blocker: 'awaiting_verification',
    runIds: ['run-limited'],
  })
  const limitedRun = makeRun({ id: 'run-limited', status: 'limited' })
  vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
    if (path === deskPath('ws-1')) return makeDesk([limitedRun])
    return { currentId: awaitingGoal.id, goals: [awaitingGoal] }
  })
  const post = vi.spyOn(api, 'post').mockResolvedValue(makeGoal({ version: 4, status: 'bounded_closeout' }))

  mount()
  fireEvent.click(await screen.findByRole('button', { name: '核验目标' }))
  expect(await screen.findByText(/受限交稿/, { selector: 'p' })).toBeTruthy()

  fireEvent.change(screen.getByLabelText('核验理由（必填）'), {
    target: { value: '受限交稿范围已人工核实无待核问题。' },
  })
  expect(screen.getByRole('button', { name: '提交核验' }).matches(':disabled')).toBe(false)
  expect(post).not.toHaveBeenCalled()
})

it('blocks submission when manuscript version advances during polling or pre-send GET', async () => {
  const goal = makeGoal()
  let deskState = makeDesk([makeRun()])
  vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
    if (path === deskPath('ws-1')) return deskState
    return { currentId: goal.id, goals: [goal] }
  })
  const post = vi.spyOn(api, 'post')

  mount()
  fireEvent.click(await screen.findByRole('button', { name: '核验目标' }))
  await screen.findByText('最新第二版正文：光绪十二年水位已核实。')

  fireEvent.change(screen.getByLabelText('核验理由（必填）'), {
    target: { value: '核对第二版内容。' },
  })

  // Advance manuscript edition before submit -> pre-send GET catches it
  deskState = makeDesk(
    [
      makeRun({
        versions: [
          {
            number: 3,
            body: '最新第三版正文',
            by: 'writer',
            sources: [{ label: 'S1', page: 2, quote: '光绪十二年水位三尺', version: 'v1.0' }],
            pending: [],
            issues: [],
          },
        ],
      }),
    ],
    [],
    2,
  )

  fireEvent.click(screen.getByRole('button', { name: '提交核验' }))
  expect(await screen.findByText(/稿件版本已更新，请先采用最新版本后再核验/)).toBeTruthy()
  expect(post).not.toHaveBeenCalled()

  // After refresh detects v3, submit stays disabled until author explicitly adopts latest manuscript
  fireEvent.click(screen.getByRole('button', { name: '刷新研究' }))
  expect(await screen.findByText(/稿件版本已更新，请先核对最新稿件后再核验/)).toBeTruthy()
  expect(screen.getByRole('button', { name: '提交核验' }).matches(':disabled')).toBe(true)
  expect(post).not.toHaveBeenCalled()
})

it('rechecks the full manuscript when there are no individual criteria', async () => {
  const goal = makeGoal({ acceptance: [], requiredAnswers: [] })
  vi.spyOn(api, 'get').mockImplementation(async (path: string) =>
    path === deskPath('ws-1')
      ? makeDesk([makeRun({ status: 'limited', pending: ['核对出处'] })])
      : { currentId: goal.id, goals: [goal] },
  )
  const post = vi
    .spyOn(api, 'post')
    .mockResolvedValue({ ...goal, version: 4, status: 'waiting_decision', blocker: 'awaiting_verification' })
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '核验目标' }))
  await screen.findByText(/本次核验可以留档/)
  expect(screen.getByText(/请核对整份稿件/)).toBeTruthy()
  fireEvent.change(screen.getByLabelText('核验理由（必填）'), {
    target: { value: '全文逐段核实，原始材料仍待复核。' },
  })
  fireEvent.click(screen.getByRole('button', { name: '提交核验' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({ action: 'verify', item: '', edition: 2 })
  expect(await screen.findByText(/核验已提交，当前状态：待确认/)).toBeTruthy()
})

it('blocks submission when goal version advances before sending', async () => {
  let goal = makeGoal({ version: 3 })
  vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
    if (path === deskPath('ws-1')) return makeDesk([makeRun()])
    return { currentId: goal.id, goals: [goal] }
  })
  const post = vi.spyOn(api, 'post')

  mount()
  fireEvent.click(await screen.findByRole('button', { name: '核验目标' }))
  await screen.findByText('最新第二版正文：光绪十二年水位已核实。')

  fireEvent.change(screen.getByLabelText('核验理由（必填）'), {
    target: { value: '核对完成。' },
  })

  goal = makeGoal({ version: 4 })
  fireEvent.click(screen.getByRole('button', { name: '提交核验' }))
  expect(await screen.findByText(/目标版本已更新，请先采用最新版本后再核验/)).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
})
