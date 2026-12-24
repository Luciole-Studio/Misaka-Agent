// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, cleanup, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { App } from '../App'
import { api, cache, ServiceError, type Setup } from '../api'
import type { DeskState, DeskRun, Plan, PrivateNote } from './service'

const sample = { id: 'book', name: '安平县赈务摘录 · 甲版', pages: 6, kind: 'txt', size: 300 }
const note = {
  id: 'n',
  version: 1,
  sourceId: sample.id,
  page: 5,
  parentId: null,
  runId: null,
  quote: '外来流民因无本地户籍，不入领粮名册。',
  text: '编者可能故意隐瞒 · 私注 Q7X',
  question: '分母包含哪些人？',
}
const plan = {
  question: '凭这份材料能否说全县九成灾户领到了粮？',
  mode: 'standard',
  sourceId: sample.id,
  practice: true,
  limit: 0,
  members: [],
  memberModels: {},
  independent: false,
  topic: '',
  first: 1,
  last: 6,
  model: '演示',
  chosen: [],
} satisfies Plan
function run(extra: Partial<DeskRun> = {}): DeskRun {
  return {
    ...plan,
    id: 'r1',
    used: 0,
    error: '',
    status: 'planned',
    phase: '待确认',
    findings: [],
    versions: [],
    adopted: null,
    issues: [],
    pending: [],
    sources: [],
    ...extra,
  }
}
const done = run({
  status: 'done',
  phase: '已交稿',
  issues: [{ question: '其他渠道？', decision: '暂不立项', reason: '没有外部账簿' }],
  versions: [{ number: 1, by: '总管', body: '在册户的领取比例为 90%。[1:5]' }],
  sources: [{ label: '口径', version: '甲', page: 5, quote: note.quote }],
})
const path = '/workspaces/w/desk'
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
const press = async (name: string) => fireEvent.click(await screen.findByRole('button', { name }))
function fill(name: string, value: string) {
  fireEvent.change(screen.getByLabelText(name), { target: { value } })
}
let desk: DeskState
let setup: Setup
let noProject: boolean
let sent: Array<Record<string, unknown>>
let stale: boolean
beforeEach(() => {
  noProject = false
  stale = false
  sent = []
  setup = { configured: false, model: '', coordinatorModel: '', provider: '', providers: [], sisters: [] }
  desk = { revision: 4, sampleId: sample.id, notes: [], runs: [] }
  vi.stubGlobal('matchMedia', () => ({ addEventListener() {}, removeEventListener() {}, matches: false }))
  const workspace = { id: 'w', name: '本机项目', createdAt: '' }
  vi.spyOn(api, 'get').mockImplementation(async (url) => {
    if (url === '/workspaces') return { workspaces: noProject ? [] : [workspace] }
    if (url === '/setup') return setup
    if (url === '/workspaces/w/materials')
      return { materials: desk.sampleId || setup.configured ? [sample] : [] }
    if (url === path) return desk
    if (url === '/goals?workspaceId=w') return { currentId: null, goals: [] }
    if (url.startsWith('/actions')) return { actions: [] }
    if (url.startsWith('/sources/book/pages/')) {
      const page = Number(url.split('/').at(-1)?.split('?')[0])
      return { name: sample.name, pages: sample.pages, page, text: page === 5 ? note.quote : '原文' + page }
    }
    throw Error(url)
  })
  vi.spyOn(api, 'post').mockImplementation(async (url, data) => {
    if (url === '/workspaces') {
      noProject = false
      return workspace
    }
    const body = data as Record<string, unknown>
    sent.push(body)
    if (url === path + '/export') return { content: 'UEs=', filename: '成果.docx' }
    if (url !== path) throw Error(url)
    if (stale) {
      desk = { ...desk, revision: desk.revision + 1, runs: [done] }
      throw new ServiceError(409, '请核对最新版本')
    }
    let next: Partial<DeskState>
    switch (body.action) {
      case 'sample':
        next = { sampleId: sample.id }
        break
      case 'note':
        next = { notes: [{ ...note, ...(data as PrivateNote) }] }
        break
      case 'plan':
        next = { runs: [run({ ...(data as Plan), chosen: [] })] }
        break
      case 'approve':
        next = { runs: [done] }
        break
      case 'revise':
        next = {
          runs: [
            { ...done, versions: [...done.versions, { number: 2, by: '作者', body: String(body.body) }] },
          ],
        }
        break
      case 'adopt':
        next = { runs: [{ ...desk.runs[0], adopted: Number(body.version) }] }
        break
      case 'reread':
        next = { notes: [{ ...note, id: 'again', parentId: 'n', runId: done.id }, ...desk.notes] }
        break
      default:
        throw Error('意外操作')
    }
    desk = { ...desk, ...next, revision: desk.revision + 1 }
    return desk
  })
})
afterEach(() => {
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  localStorage.clear()
  sessionStorage.clear()
})
function open(withDesk = true, extra: string[] = []) {
  const capabilities = ['workspaces', 'reading', 'setup', ...(withDesk ? ['desk'] : []), ...extra]
  render(
    <QueryClientProvider client={cache}>
      <App
        hello={{ capabilities, apiMajors: [1], serverInstanceId: 's', agentVersion: '1' }}
        demo={false}
        exit={vi.fn()}
      />
    </QueryClientProvider>,
  )
}

it('opens the project goal manager from the sidebar or composer without a chat request', async () => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
  open(true, ['goals', 'actions'])
  await screen.findAllByText('本机项目')
  await press('持续目标')
  await screen.findByRole('dialog')
  await waitFor(() =>
    expect(vi.mocked(api.get).mock.calls.map(([url]) => url)).toContain('/goals?workspaceId=w'),
  )
  click('关闭')
  const composer = screen.getByLabelText('研究问题')
  fireEvent.change(composer, { target: { value: '/goal 核对县志中的粮食发放记录' } })
  fireEvent.keyDown(composer, { key: 'Enter' })
  await screen.findByRole('dialog')
  expect(screen.getByDisplayValue('核对县志中的粮食发放记录')).toBeTruthy()
  expect(api.post).not.toHaveBeenCalled()
})

it('starts /goal directly from the composer when model and versioned materials are ready', async () => {
  setup = {
    configured: true,
    model: 'local/test',
    coordinatorModel: 'local/test',
    provider: 'local',
    providers: [],
    sisters: [],
  }
  const versionedSample = { ...sample, sourceVersion: 'sha-book-1' }
  const origGet = vi.mocked(api.get).getMockImplementation()!
  vi.mocked(api.get).mockImplementation(async (url) => {
    if (url === '/workspaces/w/materials') return { materials: [versionedSample] }
    return origGet(url)
  })
  const origPost = vi.mocked(api.post).getMockImplementation()!
  const postSpy = vi.mocked(api.post).mockImplementation(async (url, data) => {
    if (url === '/goals')
      return {
        id: 'goal-direct',
        workspaceId: 'w',
        version: 1,
        authVersion: 1,
        objective: '梳理清代漕运史料',
        acceptance: [],
        status: 'waiting_decision',
        bound: true,
        authorizationActive: false,
        budgetCap: 10,
        budgetSpent: 0,
        budgetRemaining: 10,
        closeoutReserve: 2,
        runIds: [],
        taskIds: [],
        history: [],
      }
    if (url === '/goals/goal-direct/commands')
      return {
        id: 'goal-direct',
        status: 'running',
        authorizationActive: true,
      }
    return origPost(url, data)
  })
  open(true, ['goals', 'actions'])
  await screen.findAllByText('本机项目')
  const composer = screen.getByLabelText('研究问题')
  fireEvent.change(composer, { target: { value: '/goal 梳理清代漕运史料' } })
  fireEvent.keyDown(composer, { key: 'Enter' })
  await waitFor(() =>
    expect(postSpy.mock.calls.map(([u]) => u)).toEqual(['/goals', '/goals/goal-direct/commands']),
  )
  expect(screen.queryByRole('dialog')).toBeNull()
})

it('warns about irreversible local-only revocation for all affected studies, including deliveries', async () => {
  desk.runs = [
    { ...done, practice: false },
    run({ id: 'partial', practice: false, status: 'limited' }),
    run({ id: 'planned', practice: false }),
    run({ id: 'practice' }),
    run({ id: 'revoked', practice: false, status: 'revoked' }),
    run({ id: 'other', practice: false, sourceId: 'other' }),
  ]
  open()
  await press('共读与研究')
  await press('原文与共读')
  await press('设为仅本机阅读')
  expect(screen.getByText(/3 项模型研究.*已交付.*2 项/)).toBeTruthy()
  expect(screen.getByText(/未采用的模型稿.*无法恢复/)).toBeTruthy()
  expect(screen.getByText(/手改稿.*已采用稿.*草稿.*本机/)).toBeTruthy()
  expect(sent).toEqual([])
  click('取消')
  expect(sent).toEqual([])
})

it('opens a local project without setup and sends just the selected question after explicit review', async () => {
  noProject = true
  desk.sampleId = null
  open()
  await press('共读与研究')
  await press('打开六页示例')
  await press('第 5 页')
  await screen.findByText(note.quote)
  fill('个人批注', note.text)
  fill('我的问题', note.question)
  click('保存私注')
  await press('请研究组考虑')
  const submit = screen.getByRole('checkbox', { name: '提交问题 · 第 5 页' }) as HTMLInputElement
  expect(submit.checked).toBe(false)
  fireEvent.click(submit)
  click('生成计划')
  await screen.findByRole('button', { name: '批准并开始' })
  expect(sent.map((s) => s.action)).toEqual(['sample', 'note', 'plan'])
  expect(sent[1]).toMatchObject({ page: 5, quote: note.quote, text: note.text, question: note.question })
  expect(sent[2]).toMatchObject({
    revision: 6,
    mode: 'standard',
    limit: 0,
    practice: true,
    members: [],
    independent: false,
    first: 1,
    last: 6,
    chosen: [{ noteId: 'n', part: 'question', value: note.question }],
  })
  expect(JSON.stringify(sent[2])).not.toContain('Q7X')
  expect(new Set(sent.map((s) => s.requestId)).size).toBe(3)
  click('批准并开始')
  await screen.findByText('没有外部账簿')
  expect(sent[3]).toMatchObject({ action: 'approve', runId: 'r1', revision: 7 })
})

it('discards excluded choices permanently, validates exact substrings and allows opting out of independent review', async () => {
  desk.notes = [note]
  open()
  await press('共读与研究')
  await press('请研究组考虑')
  const label = '提交批注 · 第 5 页'
  fireEvent.click(screen.getByLabelText(label))
  fill('提交的批注片段 · 第 5 页', '伪造内容')
  expect((screen.getByRole('button', { name: '生成计划' }) as HTMLButtonElement).disabled).toBe(true)
  fill('提交的批注片段 · 第 5 页', '编者')
  click('深度')
  const independent = screen.getByLabelText('独立初读') as HTMLInputElement
  expect(independent.checked).toBe(true)
  fireEvent.click(independent)
  fill('结束页', '4')
  expect(screen.queryByLabelText(label)).toBeNull()
  fill('结束页', '6')
  expect((screen.getByLabelText(label) as HTMLInputElement).checked).toBe(false)
  expect(independent.checked).toBe(false)
  fill('结束页', '4')
  click('生成计划')
  await waitFor(() => expect(sent).toHaveLength(1))
  expect(sent[0]).toMatchObject({
    action: 'plan',
    mode: 'deep',
    last: 4,
    chosen: [],
    independent: false,
    topic: '',
  })
  expect(JSON.stringify(sent[0])).not.toContain('Q7X')
})

it('routes real composer requests through an explicit finite cap, even with no sisters', async () => {
  desk.sampleId = null
  setup = { ...setup, configured: true, model: 'main', coordinatorModel: 'provider/main' }
  open()
  await screen.findByText('本机项目', { selector: '.project-picker span' })
  click('切换模式')
  click('新建研究')
  fill('研究问题', '谁在名册上？')
  click('发送')
  await screen.findByLabelText('本次调用上限')
  expect((screen.getByLabelText('研究问题') as HTMLTextAreaElement).value).toBe('谁在名册上？')
  for (const limit of ['', '0', '5001', '1.5']) {
    fill('本次调用上限', limit)
    expect((screen.getByRole('button', { name: '生成计划' }) as HTMLButtonElement).disabled).toBe(true)
  }
  fill('本次调用上限', '12')
  click('生成计划')
  await waitFor(() => expect(sent).toHaveLength(1))
  expect(sent[0]).toMatchObject({
    model: setup.coordinatorModel,
    limit: 12,
    members: [],
    memberModels: {},
    mode: 'standard',
    practice: false,
    chosen: [],
  })
})

it('saves on top of the displayed draft and adopts, exports and rereads the exact version', async () => {
  desk.runs = [done]
  const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: vi.fn(() => 'blob:local') })
  open()
  await press('共读与研究')
  await press('编辑正文')
  fill('稿件正文', '改正后的口径 [1:5]')
  click('保存新版本')
  await screen.findByText('改正后的口径')
  click('采用此版')
  await waitFor(() => expect(desk.runs[0].adopted).toBe(2))
  await press('导出 Word')
  await waitFor(() => expect(download).toHaveBeenCalledOnce())
  expect(sent[0]).toMatchObject({ action: 'revise', version: 1, body: '改正后的口径 [1:5]' })
  expect(sent[1]).toMatchObject({ action: 'adopt', version: 2 })
  expect(sent[2]).toEqual({ runId: 'r1', revision: 6, version: 2 })
  click('材料 1 · 第 5 页')
  await screen.findByLabelText('原文预览')
  click('关闭原文')
  click('带回重读')
  await waitFor(() => expect(sent[3]).toMatchObject({ action: 'reread', version: 2 }))
})

it('refreshes stale approvals without replaying a command', async () => {
  desk.runs = [run()]
  stale = true
  open()
  await press('共读与研究')
  await press('批准并开始')
  await screen.findByText('没有外部账簿')
  expect(sent).toHaveLength(1)
  expect(screen.queryByRole('button', { name: '批准并开始' })).toBeNull()
})

it('keeps older services read-only for new research', async () => {
  open(false)
  await screen.findByText('本机项目', { selector: '.project-picker span' })
  expect(screen.queryByRole('button', { name: '共读与研究' })).toBeNull()
  click('切换模式')
  click('新建研究')
  fill('研究问题', '安全上限')
  click('发送')
  await screen.findByText(/请升级配套服务/)
  expect(api.post).not.toHaveBeenCalled()
})

it('binds selected member models, validates the full stage budget and sends only the marked fragment', async () => {
  desk.sampleId = null
  desk.notes = [note]
  setup = {
    ...setup,
    configured: true,
    coordinatorModel: 'p/m',
    sisters: ['甲', '乙'],
    sisterModels: { 甲: 'p/a', 乙: 'p/b' },
  }
  open()
  await press('共读与研究')
  await press('请研究组考虑')
  fill('研究问题', '有人未入册吗？')
  fireEvent.click(screen.getByLabelText('提交批注 · 第 5 页'))
  fill('提交的批注片段 · 第 5 页', '编者')
  click('深度')
  expect((screen.getByLabelText('独立初读') as HTMLInputElement).checked).toBe(false)
  fireEvent.click(screen.getByLabelText('需要对整份材料作出判断'))
  fill('中性主题', '本县赈务')
  fill('本次调用上限', '4')
  expect((screen.getByRole('button', { name: '生成计划' }) as HTMLButtonElement).disabled).toBe(true)
  fill('本次调用上限', '5')
  expect((screen.getByRole('button', { name: '生成计划' }) as HTMLButtonElement).disabled).toBe(true)
  fill('本次调用上限', '6')
  click('生成计划')
  await waitFor(() => expect(sent).toHaveLength(1))
  expect(sent[0]).toMatchObject({
    independent: true,
    topic: '本县赈务',
    limit: 6,
    planVersion: 1,
    members: ['甲', '乙'],
    memberModels: setup.sisterModels,
    chosen: [{ noteId: 'n', part: 'text', value: '编者' }],
  })
  expect(JSON.stringify(sent[0])).not.toContain('Q7X')
})

it('keeps per-version references and pending warnings when revisiting a previous edition', async () => {
  desk.runs = [
    {
      ...done,
      versions: [
        {
          number: 1,
          by: '总管',
          body: '原判断 [1:2]',
          pending: ['原判断需核'],
          sources: [{ label: '甲版', version: '甲', page: 2, quote: '在册一百户。' }],
        },
        { ...done.versions[0], number: 2, pending: [], sources: done.sources },
      ],
    },
  ]
  open()
  await press('共读与研究')
  await screen.findByLabelText('稿件版本')
  fill('稿件版本', '1')
  expect(screen.getByText('原判断需核')).toBeTruthy()
  expect(screen.getByText('在册一百户。')).toBeTruthy()
  expect(screen.getByRole('button', { name: '采用此版' })).toBeTruthy()
  click('材料 1 · 第 2 页')
  await screen.findByLabelText('原文预览')
  expect(sent).toHaveLength(0)
})

it('keeps evidence concerns separate from the author’s adoption decision', async () => {
  desk.runs = [{ ...done, status: 'limited', pending: ['第 4 页需核对'] }]
  open()
  await press('共读与研究')
  await screen.findByText('第 4 页需核对')
  expect(screen.getByRole('complementary', { name: '本版待核对' })).toBeTruthy()
  click('采用此版')
  await waitFor(() => expect(desk.runs[0].adopted).toBe(1))
  expect(await screen.findByText('已采用的版本需要复核')).toBeTruthy()
  expect(screen.getByText('第 4 页需核对')).toBeTruthy()
  click('编辑正文')
  expect(screen.getByLabelText('稿件正文')).toBeTruthy()
  expect(sent).toHaveLength(1)
})

it('opens a returned exact quotation and its original manuscript version without changing the latest edition', async () => {
  desk.runs = [
    {
      ...done,
      versions: [
        { ...done.versions[0], sources: done.sources, pending: [] },
        { ...done.versions[0], number: 2, body: '最新版另有说明 [1:5]' },
      ],
    },
  ]
  desk.notes = [
    {
      ...note,
      id: 'again',
      runId: done.id,
      runVersion: 1,
      quote: '外来流民',
      start: 0,
      end: 4,
      text: '对应稿件',
    },
  ]
  open()
  await press('共读与研究')
  await press('原文与共读')
  await press('第 5 页 · 第 1 版')
  expect(await screen.findByText('外来流民', { selector: 'mark' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: /重读来源 · 第 1 版/ }))
  expect(((await screen.findByLabelText('稿件版本')) as HTMLSelectElement).value).toBe('1')
  expect(sent).toHaveLength(0)
})
