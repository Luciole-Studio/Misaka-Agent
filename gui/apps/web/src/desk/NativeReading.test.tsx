// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache, ServiceError, type Material } from '../api'
import { NativeReading, type ReadingOptions } from './NativeReading'
import { chooseLanguage } from '../locale'

beforeEach(() => chooseLanguage('zh-CN'))
afterEach(() => {
  cleanup()
  cache.clear()
  localStorage.clear()
  vi.restoreAllMocks()
  chooseLanguage('system')
})
const docs = ['甲', '乙', '丙'].map(
  (id) => ({ id, name: id + '县志.pdf', kind: 'pdf', size: 100, pages: 8 }) as Material,
)
const grants = [{ sourceId: '甲', name: '甲县志.pdf', number: 1, ranges: [{ first: 4, last: 4 }] }]
const root = {
  id: 'R1',
  revision: 0,
  question: '原题',
  current: 'N0',
  busy: false,
  limit: 12,
  used: 0,
  blocked: false,
  materials: grants,
  operations: [],
  nodes: [
    { id: 'N0', parents: [], question: '原题', summary: '', questions: [], concepts: [], sections: [] },
  ],
}
function mount(action = 'overview', options: Partial<ReadingOptions> = {}) {
  const read = vi.fn()
  const plan = vi.fn()
  render(
    <QueryClientProvider client={cache}>
      <NativeReading
        w="p"
        doc={docs[0]}
        documents={docs}
        page={4}
        blocked={['丙']}
        read={read}
        options={{ action, question: '原题', model: 'test/reader', plan, ...options }}
      />
    </QueryClientProvider>,
  )
  return { read, plan }
}
it('does not execute on open or preview, and invalidates the preview on a changed method', async () => {
  vi.spyOn(api, 'get').mockImplementation(async (path: string) =>
    path.includes('sourceId') ? { readings: [] } : root,
  )
  const post = vi.spyOn(api, 'post').mockImplementation(async (_path: string, body: unknown) => {
    if ((body as { action: string }).action === 'preview')
      return {
        calls: 1,
        prior: [],
        approval: 'token',
        model: 'test/reader',
        config: { endpoint: 'http://localhost', contextWindow: 4096 },
      }
    return root
  })
  mount()
  fireEvent.click(screen.getByText('建立领读'))
  await screen.findByText('预览本次领读')
  expect(post).toHaveBeenCalledTimes(1)
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'open',
    question: '原题',
    materials: [{ sourceId: '甲', ranges: [{ first: 4, last: 4 }] }],
  })
  fireEvent.click(screen.getByText('预览本次领读'))
  await screen.findByText('批准本次领读')
  expect(post).toHaveBeenCalledTimes(2)
  fireEvent.change(screen.getByLabelText('原生阅读动作'), { target: { value: 'reconstruct' } })
  expect(screen.queryByText('批准本次领读')).toBeNull()
  fireEvent.click(screen.getByText('预览本次领读'))
  fireEvent.click(await screen.findByText('批准本次领读'))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(4))
  expect(post.mock.calls[3][1]).toMatchObject({
    action: 'execute',
    requestId: (post.mock.calls[2][1] as { requestId: string }).requestId,
    operation: { method: 'reconstruct' },
    approval: 'token',
  })
})
it('reopens a graph from its source, follows a checked quotation and hands off just the selected question and grants', async () => {
  const graph = {
    ...root,
    revision: 1,
    used: 1,
    nodes: [
      {
        ...root.nodes[0],
        summary: '摘要',
        questions: ['入册标准是什么？'],
        sections: [
          {
            action: 'overview',
            mode: 'continue',
            at: '2026-01-01',
            model: 'test/reader',
            text: '研读正文',
            quotes: [{ material: 1, page: 4, quote: '十有其九' }],
            pending: 1,
          },
        ],
      },
    ],
  }
  vi.spyOn(api, 'get').mockImplementation(async (path: string) =>
    path.includes('sourceId') ? { readings: [graph] } : graph,
  )
  const post = vi.spyOn(api, 'post')
  const { read, plan } = mount()
  await screen.findByRole('option', { name: /原题/ })
  fireEvent.change(await screen.findByLabelText('领读记录'), { target: { value: 'R1' } })
  fireEvent.click(await screen.findByText(/十有其九/))
  expect(read).toHaveBeenCalledWith('甲', 4)
  fireEvent.click(screen.getByText('入册标准是什么？'))
  fireEvent.click(screen.getByText('带入正式研究'))
  expect(plan).toHaveBeenCalledWith('入册标准是什么？', grants)
  expect(post).not.toHaveBeenCalled()
})

const section = {
  action: 'overview',
  mode: 'continue',
  at: '2026-01-01',
  model: 'test/reader',
  text: '研读正文',
  quotes: [],
  pending: 0,
}
const branched = {
  ...root,
  revision: 4,
  nodes: [
    root.nodes[0],
    { ...root.nodes[0], id: 'N1', parents: ['N0'], summary: '分支一', sections: [section] },
    { ...root.nodes[0], id: 'N2', parents: ['N0'], summary: '分支二', sections: [section] },
  ],
}

it('maps reading identity, node, focus and using into the versioned operation', async () => {
  vi.spyOn(api, 'get').mockImplementation(async (path: string) =>
    path.includes('sourceId') ? { readings: [branched] } : branched,
  )
  const post = vi.spyOn(api, 'post').mockResolvedValue({
    calls: 1,
    prior: ['N2'],
    approval: 'token',
    model: 'test/reader',
    config: { endpoint: 'http://localhost', contextWindow: 4096 },
  } as never)
  mount('reread', {
    readingId: 'R1',
    nodeId: 'N1',
    using: ['N2'],
    focus: '只看户籍边界',
    question: '重读后的结论',
  })
  fireEvent.click(await screen.findByText('预览本次领读'))
  await screen.findByText('批准本次领读')
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'preview',
    readingId: 'R1',
    revision: 4,
    operation: {
      method: 'reread',
      nodeId: 'N1',
      using: ['N2'],
      lenses: [],
      question: '重读后的结论',
      focus: '只看户籍边界',
    },
  })
})

it('maps lenses into independent branches and rejects nodes outside the current graph', async () => {
  vi.spyOn(api, 'get').mockImplementation(async (path: string) =>
    path.includes('sourceId') ? { readings: [branched] } : branched,
  )
  const post = vi.spyOn(api, 'post').mockResolvedValue({
    calls: 2,
    prior: [],
    approval: 'token',
    model: 'test/reader',
    config: { endpoint: 'http://localhost', contextWindow: 4096 },
  } as never)
  mount('reconstruct', {
    readingId: 'R1',
    nodeId: 'N1',
    lenses: ['经济角度', '社会角度'],
    focus: '独立核对',
  })
  fireEvent.click(await screen.findByText('预览本次领读'))
  await screen.findByText('批准本次领读')
  expect(post.mock.calls[0][1]).toMatchObject({
    operation: {
      method: 'reconstruct',
      nodeId: 'N1',
      lenses: ['经济角度', '社会角度'],
      using: [],
      focus: '独立核对',
    },
  })

  cleanup()
  post.mockClear()
  const rejected = vi.spyOn(api, 'post')
  mount('generate', { readingId: 'R1', nodeId: 'N99' })
  expect(await screen.findByText(/指定节点不属于当前阅读图/)).toBeTruthy()
  expect((screen.getByText('预览本次领读') as HTMLButtonElement).disabled).toBe(true)
  expect(rejected).not.toHaveBeenCalled()
})

it('keeps material and model permission denials inside the reading preview', async () => {
  vi.spyOn(api, 'get').mockImplementation(async (path: string) =>
    path.includes('sourceId') ? { readings: [branched] } : branched,
  )
  const post = vi.spyOn(api, 'post').mockRejectedValue(new ServiceError(403, '材料授权已变化，不能发送。'))
  mount('generate', { readingId: 'R1', nodeId: 'N1' })
  fireEvent.click(await screen.findByText('预览本次领读'))
  expect(await screen.findByText('材料授权已变化，不能发送。')).toBeTruthy()
  expect(screen.queryByText('批准本次领读')).toBeNull()
  expect(post).toHaveBeenCalledTimes(1)
})

it.each([
  [
    'zh-CN',
    '领读与分支',
    '领读记录',
    '领读问题',
    '建立领读',
    '文件页可填 2-4,7。仅建立本机阅读图，逐次批准后才发送。',
  ],
  [
    'en',
    'Guided reading and branches',
    'Reading history',
    'Reading question',
    'Create reading',
    'Use pages such as 2-4,7. Creating a map stays local. Approve each reading separately.',
  ],
  [
    'ja',
    '精読と分岐',
    '精読履歴',
    '精読の問い',
    '精読を開始',
    'ページは 2-4,7 のように指定できます。マップはローカルに作成し、精読のたびに送信を確認します。',
  ],
] as const)(
  'renders native reading controls and local-only guidance in %s',
  (language, heading, history, question, create, guidance) => {
    chooseLanguage(language)
    vi.spyOn(api, 'get').mockResolvedValue({ readings: [] })
    mount()
    expect(screen.getByText(heading)).toBeTruthy()
    expect(screen.getByRole('combobox', { name: history })).toBeTruthy()
    expect(screen.getByLabelText(question)).toBeTruthy()
    expect(screen.getByRole('button', { name: create })).toBeTruthy()
    expect(screen.getByText(guidance)).toBeTruthy()
  },
)

it('updates native reading controls when the language changes', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ readings: [] })
  mount()
  expect(screen.getByRole('button', { name: '建立领读' })).toBeTruthy()
  chooseLanguage('en')
  await waitFor(() => expect(screen.getByRole('button', { name: 'Create reading' })).toBeTruthy())
  chooseLanguage('ja')
  await waitFor(() => expect(screen.getByRole('button', { name: '精読を開始' })).toBeTruthy())
})
