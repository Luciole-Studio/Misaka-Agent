// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { cache, type Material, type Setup } from '../api'
import { chooseLanguage } from '../locale'
import { PlanCard } from './PlanCard'
import { RunPage } from './RunPage'
import type { DeskActions, DeskRun, DeskState, PrivateNote } from './service'

const doc: Material = { id: 'doc-1', name: '测试材料', pages: 10, kind: 'txt', size: 1024 }
const note: PrivateNote = {
  id: 'n1',
  version: 1,
  sourceId: doc.id,
  page: 2,
  parentId: null,
  runId: null,
  quote: '原文片段',
  text: '允许保留的批注',
  question: '关键问题是什么？',
}

function makeSetup(overrides: Partial<Setup> = {}): Setup {
  return {
    configured: true,
    model: 'p1/coord',
    coordinatorModel: 'p1/coord',
    provider: 'p1',
    providers: [
      {
        id: 'p1',
        name: 'Provider',
        hasCredential: true,
        baseUrl: 'https://example.test/v1',
        models: ['coord', 'm1', 'm2'],
      },
    ],
    sisters: ['协作者甲', '协作者乙'],
    sisterModels: { 协作者甲: 'p1/m1', 协作者乙: 'p1/m2' },
    ...overrides,
  }
}

function makeRun(overrides: Partial<DeskRun> = {}): DeskRun {
  return {
    id: 'run-1',
    sourceId: doc.id,
    first: 1,
    last: 10,
    planVersion: 2,
    question: '验证原生调度研究问题',
    mode: 'standard',
    practice: false,
    members: ['协作者甲', '协作者乙'],
    memberModels: { 协作者甲: 'p1/m1', 协作者乙: 'p1/m2' },
    independent: false,
    topic: '',
    model: 'p1/coord',
    limit: 10,
    chosen: [],
    used: 0,
    status: 'planned',
    phase: '待批准',
    error: '',
    findings: [],
    issues: [],
    pending: [],
    sources: [],
    versions: [],
    adopted: null,
    ...overrides,
  }
}

function makeActions(sendImpl?: DeskActions['send']): DeskActions {
  return {
    busy: false,
    send: sendImpl ?? vi.fn().mockResolvedValue(undefined),
    exportWord: vi.fn().mockResolvedValue(true),
  }
}

function renderPlan(props: Partial<Parameters<typeof PlanCard>[0]> = {}) {
  const actions = props.actions ?? makeActions()
  const notice = props.notice ?? vi.fn()
  const openRun = props.openRun ?? vi.fn()
  const view = render(
    <QueryClientProvider client={cache}>
      <PlanCard
        doc={doc}
        practice={false}
        initial="验证原生调度研究问题"
        notes={[note]}
        setup={makeSetup()}
        actions={actions}
        notice={notice}
        settings={vi.fn()}
        openRun={openRun}
        read={vi.fn()}
        {...props}
      />
    </QueryClientProvider>,
  )
  return { ...view, actions, notice, openRun }
}

beforeEach(() => {
  chooseLanguage('zh-CN')
  sessionStorage.clear()
  localStorage.clear()
  cache.clear()
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  chooseLanguage('system')
})

it('hides native scheduler selector when supportsNative is false or in practice mode', () => {
  const { unmount } = renderPlan({ supportsNative: false })
  expect(screen.queryByLabelText('调度引擎')).toBeNull()
  unmount()

  renderPlan({ supportsNative: true, practice: true })
  expect(screen.queryByLabelText('调度引擎')).toBeNull()
})

it('keeps default Desk plan payload untouched when native scheduler is not selected', async () => {
  const send = vi
    .fn()
    .mockResolvedValue({ revision: 1, notes: [], runs: [makeRun()], sampleId: null } satisfies DeskState)
  const { openRun } = renderPlan({ supportsNative: true, actions: makeActions(send) })

  fireEvent.change(screen.getByPlaceholderText(/次，必填/), { target: { value: '10' } })
  fireEvent.click(screen.getByRole('button', { name: '生成计划' }))

  await waitFor(() => expect(send).toHaveBeenCalledTimes(1))
  const payload = send.mock.calls[0][0] as Record<string, unknown>
  expect(payload.action).toBe('plan')
  expect(payload).not.toHaveProperty('engine')
  expect(payload).not.toHaveProperty('planApproval')
  expect(openRun).toHaveBeenCalledWith('run-1')
})

it('sends engine native, planApproval, allowSupplement=true, and allows chosen selections', async () => {
  const send = vi.fn().mockResolvedValue({
    revision: 2,
    notes: [note],
    runs: [makeRun({ id: 'native-plan', driver: 'native', engine: 'native', planApproval: false })],
    sampleId: null,
  } satisfies DeskState)
  const { openRun, notice } = renderPlan({
    supportsNative: true,
    allowControl: true,
    actions: makeActions(send),
  })

  // Select native scheduler and verify default policy is within-scope auto approval
  fireEvent.change(screen.getByLabelText('调度引擎'), { target: { value: 'native' } })
  expect((screen.getByLabelText('审批策略') as HTMLSelectElement).value).toBe('auto')

  // Verify user can switch to manual approval and back to within-scope auto approval
  fireEvent.change(screen.getByLabelText('审批策略'), { target: { value: 'manual' } })
  expect((screen.getByLabelText('审批策略') as HTMLSelectElement).value).toBe('manual')
  fireEvent.change(screen.getByLabelText('审批策略'), { target: { value: 'auto' } })

  // Select all configured members and fill budget
  fireEvent.click(screen.getByRole('button', { name: '勾选全部已配置协作者' }))
  fireEvent.click(screen.getByLabelText('提交批注 · 第 2 页'))
  fireEvent.change(screen.getByPlaceholderText(/次，必填/), { target: { value: '10' } })

  const submit = screen.getByRole('button', { name: '生成计划' })
  expect((submit as HTMLButtonElement).disabled).toBe(false)
  fireEvent.click(submit)

  await waitFor(() => expect(send).toHaveBeenCalledTimes(1))
  expect(send.mock.calls[0][0]).toMatchObject({
    action: 'plan',
    engine: 'native',
    planApproval: false,
    allowSupplement: true,
    members: ['协作者甲', '协作者乙'],
    chosen: [{ noteId: 'n1', noteVersion: 1, part: 'text', value: '允许保留的批注' }],
  })
  expect(notice).not.toHaveBeenCalled()
  expect(openRun).toHaveBeenCalledWith('native-plan')
})

it('shows actionable hints when native requirements are unmet', () => {
  const { unmount } = renderPlan({
    supportsNative: true,
    setup: makeSetup({
      preferences: {
        stageModels: { review: 'p1/other' },
        mode: 'deep',
        limit: 10,
        localOnly: false,
        recommendIndependent: false,
        model: 'p1/coord',
        roles: {},
        readingSize: 'regular',
        readingFont: 'sans',
        textWidth: 'regular',
        terms: '',
        openLast: true,
        notify: true,
        warnRemaining: 1,
        sendKey: 'enter',
      },
    }),
    editing: makeRun({
      driver: 'native',
      engine: 'native',
      planApproval: true,
      mode: 'deep',
      allowSupplement: false,
      members: ['协作者甲', '协作者乙'],
    }),
  })

  // Missing allowSupplement=true hint
  expect(screen.getByRole('status').textContent).toContain('定向补证')
  expect((screen.getByRole('button', { name: '生成计划' }) as HTMLButtonElement).disabled).toBe(true)

  // Enable allowSupplement, then member model mismatch hint appears
  fireEvent.click(screen.getByRole('checkbox', { name: '开启定向补证以启用原生调度' }))
  expect(screen.getByRole('status').textContent).toContain('模型与当前配置一致')
  expect((screen.getByRole('button', { name: '生成计划' }) as HTMLButtonElement).disabled).toBe(true)
  unmount()

  // Independent reading blocked
  renderPlan({
    supportsNative: true,
    editing: makeRun({
      driver: 'native',
      engine: 'native',
      independent: true,
      topic: '中性主题',
      allowSupplement: true,
      members: ['协作者甲', '协作者乙'],
    }),
  })
  expect(screen.getByRole('status').textContent).toContain('独立初读')
  expect((screen.getByRole('button', { name: '生成计划' }) as HTMLButtonElement).disabled).toBe(true)
})

it('blocks silent downgrade if server does not echo driver native or planApproval', async () => {
  const send = vi.fn().mockResolvedValue({
    revision: 3,
    notes: [],
    runs: [makeRun({ id: 'downgraded', driver: undefined, planApproval: true })],
    sampleId: null,
  } satisfies DeskState)
  const { openRun, notice } = renderPlan({
    supportsNative: true,
    actions: makeActions(send),
    editing: makeRun({
      driver: 'native',
      engine: 'native',
      planApproval: false,
      allowSupplement: true,
    }),
  })

  expect((screen.getByLabelText('调度引擎') as HTMLSelectElement).value).toBe('native')
  expect((screen.getByLabelText('审批策略') as HTMLSelectElement).value).toBe('auto')

  fireEvent.click(screen.getByRole('button', { name: '生成计划' }))

  await waitFor(() => expect(send).toHaveBeenCalledTimes(1))
  expect(openRun).not.toHaveBeenCalled()
  expect(notice).toHaveBeenCalledWith(expect.stringContaining('已阻止自动降级'), true)
  expect(screen.getByRole('alert').textContent).toContain('已阻止自动降级')
})

it('shows effective native driver and policy in RunPage, keeps approve action unchanged, and opens Study', async () => {
  const planned = makeRun({
    id: 'n-123',
    driver: 'native',
    engine: 'native',
    planApproval: false,
  })
  const launched = makeRun({
    ...planned,
    status: 'running',
    phase: '研究中',
    nativeRunId: 'n-123',
  })
  const send = vi.fn().mockResolvedValue({
    revision: 5,
    notes: [],
    runs: [launched],
    sampleId: null,
  } satisfies DeskState)
  const openStudy = vi.fn()

  render(
    <RunPage
      run={planned}
      name={doc.name}
      actions={makeActions(send)}
      notice={vi.fn()}
      read={vi.fn()}
      reread={vi.fn()}
      openStudy={openStudy}
    />,
  )

  expect(screen.getByText('调度引擎').nextElementSibling?.textContent).toBe('原生调度')
  expect(screen.getByText('审批策略').nextElementSibling?.textContent).toBe('范围内自动执行')

  fireEvent.click(screen.getByRole('button', { name: '批准并开始' }))

  await waitFor(() => expect(send).toHaveBeenCalledTimes(1))
  expect(send.mock.calls[0][0]).toEqual({
    action: 'approve',
    runId: 'n-123',
    planVersion: 2,
  })
  expect(openStudy).toHaveBeenCalledWith('n-123')
})

it('blocks approval in RunPage when server fails to echo driver or policy', () => {
  const mismatched = makeRun({
    id: 'n-404',
    engine: 'native',
    driver: undefined,
    planApproval: undefined,
  })
  render(
    <RunPage
      run={mismatched}
      name={doc.name}
      actions={makeActions()}
      notice={vi.fn()}
      read={vi.fn()}
      reread={vi.fn()}
      openStudy={vi.fn()}
    />,
  )

  expect(screen.getByRole('alert').textContent).toContain('已阻止批准以避免自动降级')
  expect((screen.getByRole('button', { name: '批准并开始' }) as HTMLButtonElement).disabled).toBe(true)
})

it('keeps two-step revocation available without exposing stale Desk controls for a native study', () => {
  const launched = makeRun({
    id: 'n-999',
    nativeRunId: 'n-999',
    driver: 'native',
    engine: 'native',
    planApproval: true,
    status: 'running',
    phase: '研究中',
    allowSupplement: true,
    stages: [{ kind: 'evidence', by: '协作者甲', label: '取证' }],
  })
  const openStudy = vi.fn()
  const actions = makeActions()

  render(
    <QueryClientProvider client={cache}>
      <RunPage
        run={launched}
        name={doc.name}
        actions={actions}
        notice={vi.fn()}
        read={vi.fn()}
        reread={vi.fn()}
        openStudy={openStudy}
      />
    </QueryClientProvider>,
  )

  expect(screen.queryByRole('button', { name: '停止研究' })).toBeNull()
  expect(screen.queryByRole('button', { name: '拒绝追加补证' })).toBeNull()

  fireEvent.click(screen.getByRole('button', { name: '前往原生研究视图' }))
  expect(openStudy).toHaveBeenCalledWith('n-999')
  fireEvent.click(screen.getByRole('button', { name: '撤回授权' }))
  fireEvent.click(screen.getByRole('button', { name: '取消' }))
  expect(actions.send).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '撤回授权' }))
  fireEvent.click(screen.getByRole('button', { name: '确认撤回' }))
  expect(actions.send).toHaveBeenCalledExactlyOnceWith({ action: 'revoke', runId: 'n-999' })
})

it.each(['interrupted', 'planned', 'running'] as const)(
  'routes %s goal-owned runs to goal controls only',
  (status) => {
    const actions = makeActions()
    const openGoal = vi.fn()
    render(
      <RunPage
        run={makeRun({
          status,
          goalId: 'bound-goal',
          canClose: true,
          allowSupplement: true,
          stages: [{ kind: 'evidence', by: '协作者甲', label: '取证' }],
        })}
        name={doc.name}
        actions={actions}
        notice={vi.fn()}
        read={vi.fn()}
        reread={vi.fn()}
        expandable
        openGoal={openGoal}
        editPlan={vi.fn()}
      />,
    )
    for (const name of [
      '批准并开始',
      '修改计划',
      '停止研究',
      '按原计划继续',
      '结束研究并取回阶段稿',
      '拒绝追加补证',
      '撤回授权',
    ])
      expect(screen.queryByRole('button', { name })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '打开关联目标' }))
    expect(openGoal).toHaveBeenCalledWith('bound-goal')
    expect(actions.send).not.toHaveBeenCalled()
  },
)
