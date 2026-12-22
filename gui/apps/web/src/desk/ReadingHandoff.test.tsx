// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { api, cache, type Material, type Setup } from '../api'
import { chooseLanguage } from '../locale'
import { NativeReading } from './NativeReading'
import { PlanCard } from './PlanCard'
import { RunPage } from './RunPage'
import { ResearchDesk } from './ResearchDesk'
import { readingParagraphs, type DeskActions, type DeskRun, type DeskState } from './service'

const doc: Material = { id: '甲', name: '甲县志.pdf', kind: 'pdf', size: 100, pages: 8 }
const doc2: Material = { id: '乙', name: '乙县志.pdf', kind: 'pdf', size: 100, pages: 6 }
const grants = [{ sourceId: '甲', name: '甲县志.pdf', number: 1, ranges: [{ first: 2, last: 5 }] }]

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
    sisters: ['初读员', '复核员'],
    sisterModels: { 初读员: 'p1/m1', 复核员: 'p1/m2' },
    ...overrides,
  }
}

function makeRun(overrides: Partial<DeskRun> = {}): DeskRun {
  return {
    id: 'run-1',
    sourceId: doc.id,
    first: 2,
    last: 5,
    ranges: [{ first: 2, last: 5 }],
    planVersion: 1,
    question: '原题核对',
    mode: 'standard',
    practice: false,
    members: ['初读员'],
    memberModels: { 初读员: 'p1/m1' },
    independent: true,
    topic: '赈灾核对',
    model: 'p1/coord',
    limit: 6,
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

function makeGraph(revision = 2, text = '第一段\n\n  第二段  \n   \n第三段第一行\n第三段第二行\n\n') {
  return {
    id: 'R1',
    revision,
    question: '原题',
    current: 'N1',
    busy: false,
    limit: 12,
    used: 1,
    blocked: false,
    materials: grants,
    operations: [],
    nodes: [
      {
        id: 'N0',
        parents: [],
        question: '原题',
        summary: '起点',
        questions: [],
        concepts: [],
        sections: [],
      },
      {
        id: 'N1',
        parents: ['N0'],
        question: '细读',
        summary: '摘要',
        questions: [],
        concepts: [],
        sections: [
          {
            action: 'overview',
            mode: 'continue',
            at: '2026-01-01',
            model: 'test/reader',
            text,
            quotes: [],
            pending: 0,
          },
        ],
      },
    ],
  }
}

function makeActions(sendImpl?: DeskActions['send']): DeskActions {
  return {
    busy: false,
    send: sendImpl ?? vi.fn().mockResolvedValue(undefined),
    exportWord: vi.fn().mockResolvedValue(true),
  }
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

it('splits section text by blank lines, trims, and filters empty paragraphs', () => {
  expect(readingParagraphs('\n\n第一段\n\n  第二段  \n   \n第三段A\n第三段B\n\n')).toEqual([
    '第一段',
    '第二段',
    '第三段A\n第三段B',
  ])
  expect(readingParagraphs('   \n\n  ')).toEqual([])
})

it('gates paragraph selection on supportsReadingSelections and defaults to none', async () => {
  const graph = makeGraph()
  vi.spyOn(api, 'get').mockImplementation(async (path: string) =>
    path.includes('sourceId') ? { readings: [graph] } : graph,
  )
  const plan = vi.fn()
  const { unmount } = render(
    <QueryClientProvider client={cache}>
      <NativeReading
        w="p"
        doc={doc}
        documents={[doc, doc2]}
        page={2}
        blocked={[]}
        read={vi.fn()}
        options={{
          action: 'overview',
          readingId: 'R1',
          nodeId: 'N1',
          model: 'test/reader',
          supportsReadingSelections: false,
          plan,
        }}
      />
    </QueryClientProvider>,
  )
  await screen.findByText('带入正式研究')
  expect(screen.queryByRole('checkbox', { name: /带入研究段落/ })).toBeNull()
  fireEvent.click(screen.getByText('带入正式研究'))
  expect(plan).toHaveBeenCalledWith('细读', grants)
  unmount()

  plan.mockClear()
  render(
    <QueryClientProvider client={cache}>
      <NativeReading
        w="p"
        doc={doc}
        documents={[doc, doc2]}
        page={2}
        blocked={[]}
        read={vi.fn()}
        options={{
          action: 'overview',
          readingId: 'R1',
          nodeId: 'N1',
          model: 'test/reader',
          supportsReadingSelections: true,
          plan,
        }}
      />
    </QueryClientProvider>,
  )
  const boxes = await screen.findAllByRole('checkbox', { name: /带入研究段落/ })
  expect(boxes).toHaveLength(3)
  expect(boxes.every((b) => !(b as HTMLInputElement).checked)).toBe(true)

  fireEvent.click(boxes[0])
  fireEvent.click(boxes[2])
  fireEvent.click(screen.getByText('带入正式研究'))
  expect(plan).toHaveBeenCalledWith('细读', grants, {
    readingId: 'R1',
    revision: 2,
    materials: grants,
    selections: [
      { readingId: 'R1', revision: 2, nodeId: 'N1', sectionIndex: 0, value: '第一段' },
      { readingId: 'R1', revision: 2, nodeId: 'N1', sectionIndex: 0, value: '第三段第一行\n第三段第二行' },
    ],
  })
})

it('enforces max 12 paragraphs, max 4000 chars, and revision scoping', async () => {
  const longParagraph = '甲'.repeat(4001)
  const many = Array.from({ length: 13 }, (_, i) => `段落${i + 1}`).join('\n\n')
  const graph = makeGraph(2, `${many}\n\n${longParagraph}`)
  vi.spyOn(api, 'get').mockImplementation(async (path: string) =>
    path.includes('sourceId') ? { readings: [graph] } : graph,
  )
  const plan = vi.fn()
  const { rerender } = render(
    <QueryClientProvider client={cache}>
      <NativeReading
        w="p"
        doc={doc}
        documents={[doc]}
        page={2}
        blocked={[]}
        read={vi.fn()}
        options={{
          action: 'overview',
          readingId: 'R1',
          nodeId: 'N1',
          model: 'test/reader',
          supportsReadingSelections: true,
          plan,
        }}
      />
    </QueryClientProvider>,
  )
  const boxes = (await screen.findAllByRole('checkbox', { name: /带入研究段落/ })) as HTMLInputElement[]
  expect(boxes).toHaveLength(14)
  expect(boxes[13].disabled).toBe(true)
  expect(screen.getByText('超过 4000 字，不能单独带入。')).toBeTruthy()

  for (let i = 0; i < 12; i++) fireEvent.click(boxes[i])
  expect(boxes[12].disabled).toBe(true)

  // Simulate graph revision bump in cache
  const updated = makeGraph(3, `${many}\n\n${longParagraph}`)
  cache.setQueryData(['/workspaces/p/reading-graph?readingId=R1'], updated)
  rerender(
    <QueryClientProvider client={cache}>
      <NativeReading
        w="p"
        doc={doc}
        documents={[doc]}
        page={2}
        blocked={[]}
        read={vi.fn()}
        options={{
          action: 'overview',
          readingId: 'R1',
          nodeId: 'N1',
          model: 'test/reader',
          supportsReadingSelections: true,
          plan,
        }}
      />
    </QueryClientProvider>,
  )
  await waitFor(() => {
    const freshBoxes = screen.getAllByRole('checkbox', { name: /带入研究段落/ }) as HTMLInputElement[]
    expect(freshBoxes.slice(0, 12).every((b) => !b.checked)).toBe(true)
  })
  fireEvent.click(screen.getByText('带入正式研究'))
  expect(plan).toHaveBeenCalledWith('细读', grants)
})

it('shows reading handoff in PlanCard, blocks narrowed grants without expanding, and omits on ordinary plans', async () => {
  const send = vi.fn().mockResolvedValue({ revision: 2, notes: [], runs: [makeRun()], sampleId: null })
  const actions = makeActions(send)

  // Ordinary plan sends no readingSelections field
  const { unmount } = render(
    <QueryClientProvider client={cache}>
      <PlanCard
        doc={doc}
        practice={false}
        initial="普通研究问题"
        notes={[]}
        setup={makeSetup()}
        actions={actions}
        notice={vi.fn()}
        settings={vi.fn()}
        openRun={vi.fn()}
        read={vi.fn()}
        supportsReadingSelections
      />
    </QueryClientProvider>,
  )
  expect(screen.queryByRole('region', { name: '领读交接' })).toBeNull()
  fireEvent.click(screen.getByText(/填写最低上限/))
  fireEvent.click(screen.getByRole('button', { name: '生成计划' }))
  await waitFor(() => expect(send).toHaveBeenCalledTimes(1))
  expect(send.mock.calls[0][0]).not.toHaveProperty('readingSelections')
  unmount()

  send.mockClear()
  const handoff = {
    readingId: 'R1',
    revision: 2,
    materials: grants,
    selections: [
      { readingId: 'R1', revision: 2, nodeId: 'N1', sectionIndex: 0, value: '第一段' },
      { readingId: 'R1', revision: 2, nodeId: 'N1', sectionIndex: 1, value: '第二段' },
    ],
  }
  render(
    <QueryClientProvider client={cache}>
      <PlanCard
        draftKey="handoff-1"
        doc={doc}
        practice={false}
        initial="带领读的研究"
        notes={[]}
        setup={makeSetup()}
        actions={actions}
        notice={vi.fn()}
        settings={vi.fn()}
        openRun={vi.fn()}
        read={vi.fn()}
        supportsReadingSelections
        readingHandoff={handoff}
      />
    </QueryClientProvider>,
  )
  expect(screen.getByRole('region', { name: '领读交接' })).toBeTruthy()
  expect(screen.getByText(/独立初读者不会提前收到这些段落/)).toBeTruthy()

  // Narrow grant range below original [2..5] -> must NOT expand, must block submit
  fireEvent.change(screen.getByLabelText('结束页'), { target: { value: '3' } })
  expect((screen.getByLabelText('结束页') as HTMLInputElement).value).toBe('3')
  expect(await screen.findByRole('alert')).toBeTruthy()
  expect(screen.getByRole('alert').textContent).toContain(
    '当前授权范围未覆盖所选领读段落对应的全部原始材料页段',
  )
  expect((screen.getByRole('button', { name: '生成计划' }) as HTMLButtonElement).disabled).toBe(true)

  // Restore grant manually and remove one item
  fireEvent.change(screen.getByLabelText('结束页'), { target: { value: '5' } })
  fireEvent.click(screen.getByRole('button', { name: '移除领读交接 2' }))
  fireEvent.click(screen.getByText(/填写最低上限/))
  fireEvent.click(screen.getByRole('button', { name: '生成计划' }))
  await waitFor(() => expect(send).toHaveBeenCalledTimes(1))
  expect(send.mock.calls[0][0]).toMatchObject({
    readingSelections: [{ readingId: 'R1', revision: 2, nodeId: 'N1', sectionIndex: 0, value: '第一段' }],
  })
})

it('preserves version and provenance when editing a planned run with readingSelections', async () => {
  const send = vi
    .fn()
    .mockResolvedValue({ revision: 3, notes: [], runs: [makeRun({ id: 'run-2' })], sampleId: null })
  const editing = makeRun({
    planVersion: 2,
    readingSelections: [
      {
        readingId: 'R1',
        revision: 4,
        nodeId: 'N2',
        sectionIndex: 1,
        value: '保留的领读段落',
        originNumbers: [1, 2],
      },
    ],
  })
  render(
    <QueryClientProvider client={cache}>
      <PlanCard
        draftKey="edit-handoff"
        doc={doc}
        practice={false}
        initial={editing.question}
        notes={[]}
        setup={makeSetup()}
        actions={makeActions(send)}
        notice={vi.fn()}
        settings={vi.fn()}
        openRun={vi.fn()}
        read={vi.fn()}
        editing={editing}
        supportsReadingSelections
      />
    </QueryClientProvider>,
  )
  expect(screen.getByText(/领读 R1 · 版本 4 · 节点 N2 · 第 2 节 · 材料 1、2/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '生成计划' }))
  await waitFor(() => expect(send).toHaveBeenCalledTimes(1))
  expect(send.mock.calls[0][0]).toMatchObject({
    replacesRunId: 'run-1',
    readingSelections: [
      { readingId: 'R1', revision: 4, nodeId: 'N2', sectionIndex: 1, value: '保留的领读段落' },
    ],
  })
  expect(send.mock.calls[0][0].readingSelections[0]).not.toHaveProperty('originNumbers')
})

it('shows originNumbers and allows removal in RunPage before approval', async () => {
  const run = makeRun({
    materials: grants,
    readingSelections: [
      {
        readingId: 'R1',
        revision: 2,
        nodeId: 'N1',
        sectionIndex: 0,
        value: '段落甲',
        originNumbers: [1],
      },
      {
        readingId: 'R1',
        revision: 2,
        nodeId: 'N1',
        sectionIndex: 1,
        value: '段落乙',
        originNumbers: [1, 2],
      },
    ],
  })
  const nextRun = makeRun({
    id: 'run-2',
    planVersion: 2,
    readingSelections: [run.readingSelections![0]],
  })
  const send = vi.fn().mockResolvedValue({ revision: 2, notes: [], runs: [nextRun], sampleId: null })
  const openRun = vi.fn()
  const { unmount } = render(
    <QueryClientProvider client={cache}>
      <RunPage
        run={run}
        name={doc.name}
        actions={makeActions(send)}
        notice={vi.fn()}
        read={vi.fn()}
        openRun={openRun}
        reread={vi.fn()}
      />
    </QueryClientProvider>,
  )
  expect(screen.getByText(/领读 R1 · 版本 2 · 节点 N1 · 第 1 节 · 材料 1/)).toBeTruthy()
  expect(screen.getByText(/领读 R1 · 版本 2 · 节点 N1 · 第 2 节 · 材料 1、2/)).toBeTruthy()
  expect(screen.getByText(/独立初读者不会提前收到这些段落/)).toBeTruthy()

  fireEvent.click(screen.getByRole('button', { name: '移除领读交接 2' }))
  await waitFor(() => expect(send).toHaveBeenCalledTimes(1))
  expect(send.mock.calls[0][0]).toMatchObject({
    action: 'plan',
    replacesRunId: 'run-1',
    planVersion: 1,
    readingSelections: [{ readingId: 'R1', revision: 2, nodeId: 'N1', sectionIndex: 0, value: '段落甲' }],
  })
  expect(send.mock.calls[0][0].materials).toEqual([{ sourceId: '甲', ranges: [{ first: 2, last: 5 }] }])
  expect(openRun).toHaveBeenCalledWith('run-2')
  unmount()

  // Approved/running run shows provenance without removal controls
  render(
    <QueryClientProvider client={cache}>
      <RunPage
        run={{ ...run, status: 'done', phase: '已交稿' }}
        name={doc.name}
        actions={makeActions(vi.fn())}
        notice={vi.fn()}
        read={vi.fn()}
        reread={vi.fn()}
      />
    </QueryClientProvider>,
  )
  expect(screen.queryByRole('button', { name: /移除领读交接/ })).toBeNull()
})

it('wires readingSelections capability through ResearchDesk without extra calls', async () => {
  const graph = makeGraph()
  vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
    if (path.includes('reading-graph') && path.includes('sourceId')) return { readings: [graph] }
    if (path.includes('reading-graph')) return graph
    return { text: '第 2 页原文', printedPage: null }
  })
  const post = vi.spyOn(api, 'post')
  const desk: DeskState = { revision: 1, notes: [], runs: [], sampleId: null }

  render(
    <QueryClientProvider client={cache}>
      <ResearchDesk
        w="p"
        launch={{ readAction: 'overview', readingId: 'R1', readingNodeId: 'N1', sourceId: '甲', page: 2 }}
        capabilities={['nativeReading', 'readingSelections', 'deskMaterials', 'drafts']}
        setup={makeSetup()}
        docs={[doc, doc2]}
        desk={desk}
        notice={vi.fn()}
        read={vi.fn()}
        upload={vi.fn()}
        settings={vi.fn()}
      />
    </QueryClientProvider>,
  )
  const boxes = await screen.findAllByRole('checkbox', { name: /带入研究段落/ })
  fireEvent.click(boxes[0])
  fireEvent.click(screen.getByText('带入正式研究'))
  const region = await screen.findByRole('region', { name: '领读交接' })
  expect(within(region).getByText('第一段')).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
})
