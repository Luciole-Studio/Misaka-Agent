// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { chooseLanguage } from '../locale'
import { Inquiries, Progress, Records } from './Records'
import type { DeskActions, DeskRun } from './service'

const base: DeskRun = {
  id: 'run-1',
  question: 'Research question',
  mode: 'standard',
  sourceId: 'source-a',
  sourceVersion: 'source-v1',
  planVersion: 1,
  practice: false,
  limit: 10,
  members: ['Reader A'],
  memberModels: {},
  independent: false,
  topic: '',
  first: 1,
  last: 6,
  model: 'provider/model',
  chosen: [],
  used: 1,
  error: '',
  status: 'planned',
  phase: '',
  findings: [{ by: 'Reader A', text: 'Finding', kind: 'evidence' }],
  versions: [],
  adopted: null,
  issues: [],
  pending: [],
  sources: [],
  stages: [{ kind: 'evidence', by: 'Reader A', label: 'Evidence' }],
  receipts: [
    {
      id: 'receipt-1',
      by: 'Reader A',
      model: 'provider/model',
      kind: 'evidence',
      pages: [2],
      status: 'completed',
      tokens: 123,
      requestId: 'req-1',
      taskId: 'task-1',
      sequence: 1,
      stageIndex: 0,
      inputChars: 42,
      responseModel: 'provider/response',
      pageCoverage: [
        {
          sourceNumber: 1,
          page: 2,
          length: 100,
          ranges: [
            [0, 10],
            [20, 30],
          ],
        },
      ],
      firstPages: [2],
      directoryPages: [1],
      selectedPages: [2],
      truncated: true,
    },
  ],
  inquiries: [
    { id: 'inquiry-1', by: 'Reader A', question: 'What should be checked?', page: 2, status: 'queued' },
  ],
}

afterEach(() => {
  cleanup()
  localStorage.clear()
  sessionStorage.clear()
  chooseLanguage('zh-CN')
  vi.restoreAllMocks()
})

it('updates record labels when the language changes', () => {
  chooseLanguage('zh-CN')
  const { rerender } = render(<Progress run={base} />)
  expect(screen.getByText('研究进度')).toBeTruthy()
  chooseLanguage('en')
  rerender(<Progress run={base} />)
  expect(screen.getByText('Progress')).toBeTruthy()
  chooseLanguage('ja')
  rerender(<Progress run={base} />)
  expect(screen.getByText('調査の進捗')).toBeTruthy()
})

it.each([
  ['zh-CN', '研究进度', '1 / 1 步有完成回执', '材料覆盖', '已完成', '等待投递', '调用记录 · 1'],
  [
    'en',
    'Progress',
    'Completion receipts for 1 of 1 steps',
    'Material coverage',
    'Completed',
    'Queued for delivery',
    'Request records · 1',
  ],
  [
    'ja',
    '調査の進捗',
    '1 ステップ中 1 ステップの完了受領を確認',
    '資料のカバー範囲',
    '完了',
    '送信待ち',
    'リクエスト記録 · 1',
  ],
] as const)(
  'renders research progress, receipts and inquiries in %s',
  (language, progress, steps, coverage, completed, queued, records) => {
    chooseLanguage(language)
    render(
      <>
        <Progress run={base} />
        <Records run={base} read={vi.fn()} />
        <Inquiries
          run={base}
          actions={{ busy: false, send: vi.fn() } as unknown as DeskActions}
          read={vi.fn()}
        />
      </>,
    )
    expect(screen.getByText(progress)).toBeTruthy()
    expect(screen.getByText(steps)).toBeTruthy()
    expect(screen.getByText(coverage)).toBeTruthy()
    expect(document.body.textContent).toContain(completed)
    expect(document.body.textContent).toContain(queued)
    expect(screen.getByText(records)).toBeTruthy()
  },
)

it.each([
  ['zh-CN', '哪条反证会影响判断？请说明需要核查的地方。', '加入追问'],
  [
    'en',
    'What counterevidence would affect the judgment? Specify what needs checking.',
    'Add follow-up question',
  ],
  ['ja', '判断を左右する反証は何ですか？確認が必要な点を明記してください。', '質問を追加'],
] as const)('queues the same follow-up payload in %s', async (language, placeholder, add) => {
  chooseLanguage(language)
  const send = vi.fn().mockResolvedValue(base)
  const actions = { busy: false, send } as unknown as DeskActions
  const run: DeskRun = { ...base, receipts: [], inquiries: [] }
  render(<Inquiries run={run} actions={actions} read={vi.fn()} />)
  fireEvent.change(screen.getByPlaceholderText(placeholder), {
    target: { value: 'Check the counterevidence' },
  })
  fireEvent.click(screen.getByRole('button', { name: add }))
  await waitFor(() =>
    expect(send).toHaveBeenCalledWith({
      action: 'ask',
      runId: 'run-1',
      by: 'Reader A',
      page: 1,
      question: 'Check the counterevidence',
    }),
  )
})
