// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache, ServiceError, type Material, type Setup } from './api'
import { chooseLanguage } from './locale'
import { ResearchGraph } from './ResearchGraph'

vi.mock('./Panels', () => ({
  Dialog: ({ title, children }: { title: string; children: React.ReactNode }) => (
    <div>
      <h2>{title}</h2>
      {children}
    </div>
  ),
}))

beforeEach(() => {
  chooseLanguage('zh-CN')
  localStorage.clear()
  sessionStorage.clear()
})

afterEach(() => {
  cleanup()
  cache.clear()
  localStorage.clear()
  sessionStorage.clear()
  vi.restoreAllMocks()
  chooseLanguage('system')
})

const setup = {
  configured: true,
  coordinatorModel: 'test/coordinator',
  sisters: ['甲'],
  sisterModels: { 甲: 'test/member' },
  preferences: { limit: 100 },
} as unknown as Setup
const materials = [{ id: 'book', name: '县志.md', kind: 'md', pages: 6, size: 100 }] as Material[]

function mount(options: Partial<Parameters<typeof ResearchGraph>[0]> = {}) {
  const open = vi.fn()
  render(
    <ResearchGraph
      w="p"
      setup={setup}
      materials={materials}
      question="核对户数"
      close={() => {}}
      open={open}
      team={() => {}}
      {...options}
    />,
  )
  return open
}

function previewResponse(body: unknown, planApprovalOverride?: unknown) {
  const packet = body as { requestId?: string; planApproval?: boolean }
  const plan_approval =
    planApprovalOverride === undefined ? (packet.planApproval ?? true) : planApprovalOverride
  return {
    models: { model: 'test/coordinator', sisterModels: { 甲: 'test/member' } },
    excerpt: '授权摘录',
    digest: 'a'.repeat(64),
    maxCalls: 50,
    requestId: packet.requestId,
    limits: { plan_approval },
  }
}

it('sends standard mode and output language to both preview and launch', async () => {
  const post = vi.spyOn(api, 'post').mockImplementation(async (path, body) => {
    if (path === '/research/runs/preview') return previewResponse(body) as never
    return { id: 'run-1' } as never
  })
  const open = mount({
    initialMode: 'standard',
    initialOutputLanguage: 'en',
    initialLimits: { maxNodes: 6, maxDepth: 1, parallel: 1, sisterParallel: 2, maxCalls: 50 },
  })
  expect((screen.getByLabelText('研究模式') as HTMLSelectElement).value).toBe('standard')
  expect((screen.getByLabelText('输出语言') as HTMLSelectElement).value).toBe('en')
  fireEvent.click(screen.getByRole('button', { name: '预览实际摘录' }))
  await screen.findByText('授权摘录')
  expect(post.mock.calls[0][1]).toMatchObject({
    question: '核对户数',
    workspaceId: 'p',
    sourceIds: ['book'],
    mode: 'standard',
    outputLanguage: 'en',
    maxCalls: 50,
  })
  fireEvent.click(screen.getByRole('button', { name: '确认发起研究' }))
  await waitFor(() => expect(open).toHaveBeenCalledWith('run-1'))
  expect(post.mock.calls[1][1]).toMatchObject({
    mode: 'standard',
    outputLanguage: 'en',
    expectedModels: { model: 'test/coordinator', sisterModels: { 甲: 'test/member' } },
    previewDigest: 'a'.repeat(64),
  })
})

it('keeps the legacy deep default and omits an unspecified output language', async () => {
  const post = vi.spyOn(api, 'post').mockResolvedValue(previewResponse({}) as never)
  mount()
  expect((screen.getByLabelText('研究模式') as HTMLSelectElement).value).toBe('deep')
  expect((screen.getByLabelText('输出语言') as HTMLSelectElement).value).toBe('')
  expect((screen.getByLabelText('最多节点') as HTMLInputElement).value).toBe('3')
  fireEvent.click(screen.getByRole('button', { name: '预览实际摘录' }))
  await screen.findByText('授权摘录')
  expect(post.mock.calls[0][1]).toMatchObject({ mode: 'deep', maxNodes: 3 })
  expect(post.mock.calls[0][1]).not.toHaveProperty('outputLanguage')
})

it('normalizes standard scope and does not launch after a permission denial', async () => {
  const post = vi.spyOn(api, 'post').mockRejectedValue(new ServiceError(403, '项目仅允许指定的本机模型。'))
  mount()
  fireEvent.change(screen.getByLabelText('研究模式'), { target: { value: 'standard' } })
  expect((screen.getByLabelText('最多节点') as HTMLInputElement).value).toBe('6')
  expect((screen.getByLabelText('最大深度') as HTMLInputElement).value).toBe('1')
  expect((screen.getByLabelText('并行分支') as HTMLInputElement).value).toBe('1')
  fireEvent.click(screen.getByRole('button', { name: '预览实际摘录' }))
  expect(await screen.findByText('项目仅允许指定的本机模型。')).toBeTruthy()
  expect(screen.queryByRole('button', { name: '确认发起研究' })).toBeNull()
  expect(post).toHaveBeenCalledTimes(1)
})

const material: Material = { id: 'source-a', name: 'Source A', kind: 'txt', pages: 6, size: 100 }
const i18nSetup = { sisters: ['reader'], preferences: { limit: 12 } } as Setup
const i18nPreview = {
  models: { model: 'p/lead', sisterModels: { reader: 'p/reader' } },
  excerpt: 'Original excerpt',
  digest: 'digest',
  maxCalls: 3,
  limits: { plan_approval: false },
}

beforeEach(() => {
  chooseLanguage('zh-CN')
  localStorage.clear()
  sessionStorage.clear()
})

afterEach(() => {
  cleanup()
  cache.clear()
  localStorage.clear()
  sessionStorage.clear()
  vi.restoreAllMocks()
  chooseLanguage('system')
})

it.each([
  [
    'zh-CN',
    '多分支研究与并行复核',
    ['最多节点', '最大深度', '并行分支', '成员并发', '最多模型请求'],
    '研究问题',
    '审批策略',
    '每步手动审批',
    '范围内自动执行',
    '预览实际摘录',
    '确认发起研究',
    '最多 3 次调用',
  ],
  [
    'en',
    'Research graph and parallel review',
    ['Node limit', 'Max depth', 'Parallel branches', 'Parallel members', 'Model call limit'],
    'Research question',
    'Approval policy',
    'Manual approval per step',
    'Auto-execute within scope',
    'Preview excerpts',
    'Start research',
    'Up to 3 calls',
  ],
  [
    'ja',
    '分岐調査と並列レビュー',
    ['最大ノード数', '最大深度', '並列分岐数', '並列メンバー数', '呼び出し上限'],
    '調査課題',
    '承認ポリシー',
    '各手順を手動承認',
    '範囲内で自動実行',
    '抜粋を確認',
    '調査開始を承認',
    '最大3回',
  ],
] as const)(
  'renders and submits the research graph in %s without changing request values',
  async (
    language,
    title,
    labels,
    question,
    policyLabel,
    manualLabel,
    autoLabel,
    previewLabel,
    startLabel,
    calls,
  ) => {
    chooseLanguage(language)
    const open = vi.fn()
    const post = vi
      .spyOn(api, 'post')
      .mockResolvedValueOnce(i18nPreview)
      .mockResolvedValueOnce({ id: 'run-1' })
    render(
      <ResearchGraph
        w="workspace-a"
        setup={i18nSetup}
        materials={[material]}
        question="Original question"
        close={vi.fn()}
        open={open}
        team={vi.fn()}
      />,
    )

    expect(screen.getByRole('heading', { name: title })).toBeTruthy()
    expect(screen.getByLabelText(question)).toBeTruthy()
    expect(screen.getByLabelText(policyLabel)).toBeTruthy()
    expect(screen.getByRole('option', { name: manualLabel })).toBeTruthy()
    expect(screen.getByRole('option', { name: autoLabel })).toBeTruthy()
    for (const label of labels) expect(screen.getByLabelText(label)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: previewLabel }))
    expect(await screen.findByText(startLabel)).toBeTruthy()
    expect(document.body.textContent).toContain(calls)
    expect(document.body.textContent).toContain(autoLabel)
    expect(screen.getByText('Original excerpt')).toBeTruthy()
    expect(screen.getByText(/p\/lead/)).toBeTruthy()
    expect(screen.getByText('reader · p/reader')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: startLabel }))
    await waitFor(() => expect(open).toHaveBeenCalledWith('run-1'))
    expect(post.mock.calls[0][1]).toMatchObject({
      question: 'Original question',
      workspaceId: 'workspace-a',
      sourceIds: ['source-a'],
      maxDepth: 1,
      maxNodes: 3,
      parallel: 1,
      sisterParallel: 2,
      maxCalls: 12,
    })
    expect(post.mock.calls[1][1]).toMatchObject({
      expectedModels: i18nPreview.models,
      previewDigest: 'digest',
      planApproval: false,
    })
  },
)

it('defaults to automatic approval and sends the same planApproval to preview and launch', async () => {
  const post = vi.spyOn(api, 'post').mockImplementation(async (path, body) => {
    if (path === '/research/runs/preview') return previewResponse(body) as never
    return { id: 'run-auto' } as never
  })
  const open = mount()
  const select = screen.getByLabelText('审批策略') as HTMLSelectElement
  expect(select.value).toBe('auto')
  fireEvent.click(screen.getByRole('button', { name: '预览实际摘录' }))
  await screen.findByText('授权摘录')
  expect(post.mock.calls[0][1]).toMatchObject({ planApproval: false })
  expect(document.body.textContent).toContain('范围内自动执行')
  fireEvent.click(screen.getByRole('button', { name: '确认发起研究' }))
  await waitFor(() => expect(open).toHaveBeenCalledWith('run-auto'))
  expect(post.mock.calls[1][1]).toMatchObject({
    planApproval: false,
    expectedModels: { model: 'test/coordinator', sisterModels: { 甲: 'test/member' } },
    previewDigest: 'a'.repeat(64),
  })
})

it('allows manual launch only when preview confirms plan_approval is true', async () => {
  const post = vi.spyOn(api, 'post').mockImplementation(async (path, body) => {
    if (path === '/research/runs/preview') return previewResponse(body, true) as never
    return { id: 'run-manual' } as never
  })
  const open = mount()
  const select = screen.getByLabelText('审批策略') as HTMLSelectElement
  fireEvent.change(select, { target: { value: 'manual' } })
  expect(select.value).toBe('manual')
  fireEvent.click(screen.getByRole('button', { name: '预览实际摘录' }))
  await screen.findByText('授权摘录')
  expect(document.body.textContent).toContain('每步手动审批')
  const start = screen.getByRole('button', { name: '确认发起研究' }) as HTMLButtonElement
  expect(start.disabled).toBe(false)
  fireEvent.click(start)
  await waitFor(() => expect(open).toHaveBeenCalledWith('run-manual'))
  expect(post.mock.calls[1][1]).toMatchObject({ planApproval: true })
})

it.each([
  ['missing limits', undefined],
  ['missing plan_approval', {}],
  ['non-boolean plan_approval', { plan_approval: 'false' }],
] as const)('blocks launch and shows unknown policy when preview returns %s', async (_, limits) => {
  const post = vi.spyOn(api, 'post').mockResolvedValue({
    models: { model: 'test/coordinator', sisterModels: { 甲: 'test/member' } },
    excerpt: '授权摘录',
    digest: 'a'.repeat(64),
    maxCalls: 50,
    ...(limits === undefined ? {} : { limits }),
  } as never)
  const open = mount()
  fireEvent.click(screen.getByRole('button', { name: '预览实际摘录' }))
  await screen.findByText('授权摘录')
  expect(document.body.textContent).toContain('审批策略未知')
  expect(screen.getByRole('alert').textContent).toContain('缺少有效的审批策略')
  const start = screen.getByRole('button', { name: '确认发起研究' }) as HTMLButtonElement
  expect(start.disabled).toBe(true)
  fireEvent.click(start)
  expect(post).toHaveBeenCalledTimes(1)
  expect(open).not.toHaveBeenCalled()
})

it.each([
  ['manual', false, '范围内自动执行'],
  ['auto', true, '每步手动审批'],
] as const)(
  'blocks launch when requested %s conflicts with preview plan_approval=%s',
  async (requested, serverValue, actualLabel) => {
    const post = vi
      .spyOn(api, 'post')
      .mockImplementation(async (_path, body) => previewResponse(body, serverValue) as never)
    const open = mount({ initialLimits: { planApproval: requested === 'manual' } })
    fireEvent.click(screen.getByRole('button', { name: '预览实际摘录' }))
    await screen.findByText('授权摘录')
    expect(document.body.textContent).toContain(actualLabel)
    expect(screen.getByRole('alert').textContent).toContain('审批策略与请求不一致')
    const start = screen.getByRole('button', { name: '确认发起研究' }) as HTMLButtonElement
    expect(start.disabled).toBe(true)
    fireEvent.click(start)
    expect(post).toHaveBeenCalledTimes(1)
    expect(open).not.toHaveBeenCalled()
  },
)
