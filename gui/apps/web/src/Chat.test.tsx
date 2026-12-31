// @vitest-environment jsdom
import { expect, it, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, render, screen, cleanup, waitFor, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { App } from './App'
import { Reader, Settings } from './Panels'
import { api, cache, paths, refresh, type Setup, type Session } from './api'
import { RichText } from './RichText'
import { isSend } from './Composer'
import { ResearchStatusBadge } from './community/ResearchStatusBadge'
import { researchStopPresentation } from './community/researchPresentation'
vi.mock('./desk/ResearchDesk', () => ({
  ResearchDesk: ({ launch }: { launch: { sourceId?: string } }) => <p>工作台材料 {launch.sourceId}</p>,
}))
beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({ addEventListener() {}, removeEventListener() {}, matches: false }))
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
  HTMLElement.prototype.scrollTo = vi.fn()
})
afterEach(() => {
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  localStorage.clear()
  sessionStorage.clear()
})
it('webLinksOpen', () => {
  render(
    <RichText
      text={'[安全链接](https://example.org) ![remote](https://example.org/a) <script>alert(1)</script>'}
    />,
  )
  expect(screen.getByRole('link').getAttribute('href')).toBe('https://example.org')
  expect(document.querySelector('img,script')).toBeNull()
})
it('returns specific page by button in Markdown', () => {
  const read = vi.fn()
  render(<RichText text={'据原文 **[1:12]**'} sources={['AA']} onRead={read} />)
  fireEvent.click(screen.getByRole('button'))
  expect(read).toHaveBeenCalledWith('AA', 12)
})
it('imeEnterDoesNotSend', () => {
  expect(isSend('Enter', true, false, 229)).toBeFalsy()
  expect(isSend('Enter', false, true, 13)).toBeFalsy()
  expect(isSend('Enter', false, false, 13)).toBeTruthy()
})
it('stop ACK alone never confirms quit', () => {
  expect(researchStopPresentation('stopped', undefined, false, true)).toBe('unconfirmed')
  render(<ResearchStatusBadge status="awaiting_approval" />)
  expect(screen.getByText('待审批')).toBeTruthy()
})

const endpoint = 'https://co.air-outer.com/v1'
const step = {
  id: 'step5-air',
  name: 'Step-5 · Air Outer',
  models: ['step-5'],
  hasCredential: true,
  baseUrl: endpoint,
  credentialEnv: 'STEP_5_API',
  envAvailable: true,
}
const legacy = { id: 'deepseek', name: 'DeepSeek', models: ['chat'], hasCredential: false }
const setup: Setup = {
  configured: false,
  provider: 'deepseek',
  model: 'chat',
  providers: [legacy, step],
  coordinatorModel: 'deepseek/chat',
  sisters: ['A'],
  sisterModels: { A: 'deepseek/reader' },
}
const enabled = { ...setup, configured: true, provider: step.id, model: step.models[0] }
const button = (name: string) => screen.getByRole('button', { name })
const click = (name: string) => fireEvent.click(button(name))

function settings(initial = setup) {
  const connected = vi.fn()
  render(<Settings setup={initial} close={vi.fn()} notice={vi.fn()} onConnected={connected} />)
  return connected
}
it('shows a local Step-5 check without sending anything or requesting the key', async () => {
  const post = vi.spyOn(api, 'post').mockResolvedValueOnce({ verified: true }).mockResolvedValueOnce(enabled)
  const connected = settings()
  expect(screen.getByText(endpoint)).toBeTruthy()
  expect(screen.getByText(/已检测到 STEP_5_API/)).toBeTruthy()
  expect(document.querySelector('input[type=password]')).toBeNull()
  expect(post).not.toHaveBeenCalled()
  click('验证连接')
  expect(await screen.findByText(/已验证连接/)).toBeTruthy()
  expect(connected).not.toHaveBeenCalled()
  click('保存设置')
  await waitFor(() => expect(connected).toHaveBeenCalledOnce())
  const body = { provider: step.id, model: 'step-5' }
  expect(post.mock.calls).toEqual([
    ['/setup/model/verify', body],
    ['/setup/apply', body],
  ])
})
it('does not claim verification or activation when a response disagrees with the choice', async () => {
  vi.spyOn(api, 'post').mockResolvedValueOnce({ verified: false }).mockResolvedValueOnce(setup)
  const connected = settings()
  click('验证连接')
  await screen.findByRole('alert')
  expect(screen.queryByText(/已验证连接/)).toBeNull()
  click('保存设置')
  await waitFor(() => expect(screen.getByRole('alert').textContent).toContain('未生效'))
  expect(connected).not.toHaveBeenCalled()
})
it('explains a missing environment value, checks locally again and keeps the chosen model', async () => {
  const absent = { ...step, hasCredential: false, envAvailable: false }
  const get = vi.spyOn(api, 'get').mockResolvedValue(setup)
  const post = vi.spyOn(api, 'post')
  settings({ ...setup, providers: [legacy, absent] })
  expect((screen.getByLabelText('模型服务') as HTMLSelectElement).value).toBe('deepseek')
  fireEvent.change(screen.getByLabelText('模型服务'), { target: { value: step.id } })
  expect(screen.getByText(/未检测到 STEP_5_API/)).toBeTruthy()
  expect(button('验证连接').matches(':disabled')).toBe(true)
  click('重新检查')
  await screen.findByText(/已检测到 STEP_5_API/)
  expect(get).toHaveBeenCalledWith('/setup')
  expect(post).not.toHaveBeenCalled()
})
it('shows the actual default and role overrides separately from a pending edit', () => {
  settings({ ...setup, configured: true })
  fireEvent.change(screen.getByLabelText('模型服务'), { target: { value: step.id } })
  expect(screen.getByText('deepseek/chat')).toBeTruthy()
  expect(screen.getByText(/deepseek\/reader/)).toBeTruthy()
  expect(screen.getByText(endpoint)).toBeTruthy()
})
it('rejects a Step-5 gateway mismatch before either command', () => {
  const post = vi.spyOn(api, 'post')
  settings({ ...setup, providers: [{ ...step, baseUrl: 'https://example.invalid/v1' }] })
  expect(screen.getByRole('alert').textContent).toContain('网关')
  expect(button('验证连接').matches(':disabled')).toBe(true)
  expect(button('保存设置').matches(':disabled')).toBe(true)
  expect(post).not.toHaveBeenCalled()
})

it('anchors a PDF by code point on the quoted page and reports stale text without highlighting', async () => {
  const page = { name: '摘录', page: 1, pages: 2, text: '𠮷县九成不含外来户。' }
  vi.spyOn(api, 'get').mockResolvedValue(page)
  const blob = vi.spyOn(api, 'blob')
  const reader = (quote: string) => (
    <QueryClientProvider client={cache}>
      <Reader
        start={1}
        w="w"
        id="a"
        close={vi.fn()}
        doc={{ id: 'a', name: '摘录', pages: 2, kind: 'pdf', size: 10 }}
        anchor={{ start: 4, end: 9, quote }}
      />
    </QueryClientProvider>
  )
  const view = render(reader('不含外来户'))
  expect(await screen.findByText('不含外来户', { selector: 'mark' })).toBeTruthy()
  expect(blob).not.toHaveBeenCalled()
  click('下一页')
  expect(document.querySelector('mark')).toBeNull()
  click('上一页')
  view.rerender(reader('包括外来户'))
  expect(document.querySelector('mark')).toBeNull()
  expect(screen.getByRole('alert').textContent).toContain('核对')
})

const inquiry = '当年领取粮食的有多少户？'
const reply = '户籍范围仍需核对'
const current: Session = {
  workspaceId: 'w',
  id: 'a',
  title: '赈粮名册',
  revision: 1,
  ownerInstanceId: 'instance',
  allowedActions: ['input', 'extract'],
  state: 'idle',
  messages: [
    { role: 'user', mode: 'input', text: inquiry, sourceIds: ['book'] },
    { role: 'assistant', mode: 'input', text: reply, sourceIds: ['book'] },
  ],
}
function launch() {
  render(
    <QueryClientProvider client={cache}>
      <App
        demo={false}
        exit={vi.fn()}
        hello={{
          apiMajors: [1],
          serverInstanceId: 's',
          agentVersion: '1',
          capabilities: ['setup', 'workspaces', 'sessions', 'reading', 'desk'],
        }}
      />
    </QueryClientProvider>,
  )
}
async function openChat(state: Session = current) {
  const server = { session: state, config: enabled, privacy: [] as string[] }
  const fork = { ...current, id: 'b', title: '新分支', messages: [] }
  vi.spyOn(api, 'get').mockImplementation(async (url) => {
    if (url === paths.setup) return server.config
    if (url === paths.projects) return { workspaces: [{ id: 'w', name: '地方志', createdAt: '' }] }
    if (url === paths.sessions('w'))
      return { sessions: [{ id: 'a', workspaceId: 'w', title: current.title }] }
    if (url === paths.questions('w')) return { interactions: [] }
    if (url === paths.sources('w'))
      return { materials: [{ id: 'book', name: '县志.md', kind: 'md', pages: 6, size: 100 }] }
    if (url === '/workspaces/w/desk')
      return { revision: 1, notes: [], runs: [], sampleId: null, localOnly: server.privacy }
    if (url === paths.session('a')) return server.session
    if (url === paths.session('b')) return fork
    if (url === '/receipts/request')
      return { status: server.session.state === 'working' ? 'accepted' : 'completed', requestId: 'request' }
    if (url === '/receipts/uncertain') return { status: 'unknown', requestId: 'uncertain' }
    throw Error(url)
  })
  const post = vi.spyOn(api, 'post').mockImplementation(async (url) => {
    if (url === '/sessions') return fork
    throw Error(url)
  })
  launch()
  fireEvent.click(await screen.findByRole('button', { name: current.title }))
  await screen.findByText(reply)
  return { server, post }
}
const write = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
it('keeps the first imported material selected when a new workspace renders', async () => {
  let created = false
  const material = { id: 'book', name: '县志.md', kind: 'md', pages: 1, size: 100 }
  vi.spyOn(api, 'get').mockImplementation(async (url) => {
    if (url === paths.setup) return setup
    if (url === paths.projects)
      return { workspaces: created ? [{ id: 'w', name: '我的书房', createdAt: '' }] : [] }
    if (url === paths.sources('w')) return { materials: [material] }
    if (url === paths.sessions('w')) return { sessions: [] }
    if (url === paths.questions('w')) return { interactions: [] }
    if (url === paths.studies('w')) return { runs: [] }
    if (url === '/workspaces/w/desk')
      return { revision: 1, notes: [], runs: [], sampleId: null, localOnly: [] }
    throw Error(url)
  })
  vi.spyOn(api, 'post').mockImplementation(async (url) => {
    if (url === paths.projects) {
      created = true
      return { id: 'w', name: '我的书房', createdAt: '' }
    }
    throw Error(url)
  })
  vi.spyOn(api, 'file').mockResolvedValue(material)
  launch()
  await waitFor(() => expect(cache.getQueryState([paths.projects])?.status).toBe('success'))
  fireEvent.change(screen.getByLabelText('导入文件'), {
    target: { files: [new File(['七月初三大雨。'], '县志.md', { type: 'text/markdown' })] },
  })
  await screen.findByText('已导入 1 份材料')
  await waitFor(() => expect(document.querySelector('.composer .file-chip')?.textContent).toContain('县志.md'))
  await waitFor(() =>
    expect(JSON.parse(sessionStorage.getItem('choice:w:home:')!).sourceIds).toEqual(['book']),
  )
})
it('archives by project without persisting any message text and restores via search', async () => {
  const { post } = await openChat()
  write('研究问题', '还有另一本册子')
  click('更多')
  click('归档此对话')
  expect(localStorage.getItem('misaka:archive:w')).toBe('["a"]')
  const nav = within(screen.getByRole('navigation'))
  expect(nav.queryByRole('button', { name: current.title })).toBeNull()
  click('搜索')
  click('已归档')
  write('搜索内容', '另一本')
  click('恢复对话 赈粮名册')
  expect(nav.getByRole('button', { name: current.title })).toBeTruthy()
  expect(localStorage.getItem('misaka:archive:w')).toBeNull()
  expect(post).not.toHaveBeenCalled()
})
it('finds the visible text of a conversation and closes search at that message', async () => {
  await openChat()
  click('搜索')
  write('搜索内容', '户籍范围')
  const dialog = within(screen.getByRole('dialog'))
  fireEvent.click(dialog.getByRole('button', { name: /户籍范围仍需核对/ }))
  expect(screen.queryByRole('dialog')).toBeNull()
  await waitFor(() => expect(document.activeElement?.id).toBe('chat-message-1'))
  expect(document.activeElement?.textContent).toContain(reply)
})
it('creates an editable branch from one message without inheriting the main draft or sending it', async () => {
  const { post } = await openChat()
  write('研究问题', '保留旧草稿')
  click('从第 2 条消息另开对话')
  const text = screen.getByLabelText('分支草稿') as HTMLTextAreaElement
  expect(text.value).toBe(reply)
  expect(screen.getByRole('dialog').textContent).not.toContain(inquiry)
  expect(post).not.toHaveBeenCalled()
  click('创建分支')
  await waitFor(() => expect((screen.getByLabelText('研究问题') as HTMLTextAreaElement).value).toBe(reply))
  expect(post.mock.calls).toEqual([
    ['/sessions', { workspaceId: 'w', title: expect.stringContaining('分支') }],
  ])
  expect(sessionStorage.getItem('draft:w:session:a')).toBe('保留旧草稿')
  expect(JSON.parse(sessionStorage.getItem('choice:w:session:b')!).sourceIds).toEqual([])
})
it('keeps a queued draft through reload and clears only the acknowledged original input', async () => {
  sessionStorage.setItem('pending:a', 'request')
  sessionStorage.setItem('draft:w:session:a', '上一条正在发送')
  const { server, post } = await openChat({ ...current, state: 'working', allowedActions: ['abort'] })
  write('下一条消息', '补查附注')
  click('排到下一条')
  expect(sessionStorage.getItem('draft:w:session:a')).toBe('上一条正在发送')
  expect(sessionStorage.getItem('queue:w:session:a')).toBe('补查附注')
  cleanup()
  launch()
  await screen.findByText(reply)
  server.session = { ...current, revision: 2 }
  await act(async () => {
    await refresh(paths.session('a'))
  })
  await waitFor(() => expect(sessionStorage.getItem('draft:w:session:a')).toBeNull())
  fireEvent.click(await screen.findByRole('button', { name: '放入输入框' }))
  expect((screen.getByLabelText('研究问题') as HTMLTextAreaElement).value).toBe('补查附注')
  expect(sessionStorage.getItem('queue:w:session:a')).toBeNull()
  click('清空草稿')
  expect(sessionStorage.getItem('draft:w:session:a')).toBeNull()
  expect(post).not.toHaveBeenCalled()
})
it('shows explicit destination, known scope and missing billing separately, requires renewed consent after model change', async () => {
  const { post, server } = await openChat()
  click('上下文与费用')
  const drawer = screen.getByRole('complementary', { name: '上下文与费用' })
  expect(drawer.textContent).toContain('费用未知')
  expect(drawer.textContent).toContain('2 条')
  click('关闭')
  write('研究问题', '补一条数字')
  click('发送')
  expect(screen.getByRole('dialog').textContent).toContain(endpoint)
  server.config = { ...setup, configured: true }
  await act(async () => {
    await refresh(paths.setup)
  })
  await waitFor(() => expect(button('确认发送').matches(':disabled')).toBe(true))
  expect(post).not.toHaveBeenCalled()
})
it('appends a reading method to the current draft without a model call', async () => {
  const { post } = await openChat()
  write('研究问题', '已有问题')
  click('技能与方法')
  fireEvent.click(screen.getByRole('tab', { name: '常用提问模板' }))
  click('追问前提')
  const draft = screen.getByLabelText('研究问题') as HTMLTextAreaElement
  expect(draft.value).toMatch(/^已有问题.*前提/s)
  expect(post).not.toHaveBeenCalled()
})
it('allows editing a held draft only after acknowledging an uncertain delivery', async () => {
  sessionStorage.setItem('pending:a', 'uncertain')
  sessionStorage.setItem('draft:w:session:a', '核对过再发')
  const { post } = await openChat()
  const acknowledge = await screen.findByRole('button', { name: '我已核对' })
  const field = screen.getByLabelText('研究问题') as HTMLTextAreaElement
  expect(field.readOnly).toBe(true)
  fireEvent.click(acknowledge)
  expect(field.readOnly).toBe(false)
  expect(field.value).toBe('核对过再发')
  expect(post).not.toHaveBeenCalled()
})
it('keeps the edited branch in place after a failed create', async () => {
  const { post } = await openChat()
  post.mockRejectedValueOnce(new Error('未能创建分支'))
  click('从第 2 条消息另开对话')
  write('分支草稿', '我修改过的版本')
  click('创建分支')
  await screen.findByText(/未能创建分支/)
  expect((screen.getByLabelText('分支草稿') as HTMLTextAreaElement).value).toBe('我修改过的版本')
  expect(sessionStorage.getItem('draft:w:session:a')).toBeNull()
})
it('does not persist likely credentials from the editor or the next-message queue', async () => {
  const { server } = await openChat()
  const sample = 'STEP_5_API=example-only'
  write('研究问题', sample)
  expect(sessionStorage.getItem('draft:w:session:a')).toBeNull()
  expect((screen.getByLabelText('研究问题') as HTMLTextAreaElement).value).toBe(sample)
  server.session = { ...current, state: 'working', revision: 2 }
  await act(async () => {
    await refresh(paths.session('a'))
  })
  await screen.findByLabelText('下一条消息')
  write('下一条消息', sample)
  expect(sessionStorage.getItem('queue:w:session:a')).toBeNull()
  expect(button('排到下一条').matches(':disabled')).toBe(true)
})
it('shows how to set up Step-5 while keeping a non-Step default if the environment is missing', () => {
  settings({ ...setup, providers: [legacy, { ...step, envAvailable: false, hasCredential: false }] })
  click('查看 Step-5 设置')
  expect(screen.getByText(/未检测到 STEP_5_API/)).toBeTruthy()
  expect(screen.getByText(endpoint)).toBeTruthy()
})
it('opens the desk at the selected material while preserving the home draft', async () => {
  const { post } = await openChat()
  click('后退')
  write('研究问题', '我还要核对的草稿')
  click('材料库')
  fireEvent.click(await screen.findByLabelText('选择 县志.md'))
  click('完成')
  fireEvent.click(screen.getAllByRole('button', { name: '共读与研究' })[0])
  expect(await screen.findByText('工作台材料 book')).toBeTruthy()
  click('返回工作台')
  expect((screen.getByLabelText('研究问题') as HTMLTextAreaElement).value).toBe('我还要核对的草稿')
  expect(post).not.toHaveBeenCalled()
})
it('blocks a cloud send after a current selection becomes local-only', async () => {
  const { post, server } = await openChat()
  write('研究问题', '核对数字')
  click('材料库')
  fireEvent.click(await screen.findByLabelText('选择 县志.md'))
  click('完成')
  click('发送')
  expect(screen.getByRole('dialog').textContent).toContain('县志.md')
  server.privacy = ['book']
  await act(async () => {
    await refresh('/workspaces/w/desk')
  })
  await waitFor(() => expect(button('确认发送').matches(':disabled')).toBe(true))
  expect(post).not.toHaveBeenCalled()
})
it('a late command result cannot erase an unrelated home draft after navigation', async () => {
  sessionStorage.setItem('draft:w:home:', '保留独立的研究问题')
  const { post } = await openChat()
  let respond!: () => void
  post.mockImplementationOnce(
    async () =>
      new Promise((resolve) => {
        respond = () => resolve({ status: 'accepted', requestId: 'held' })
      }),
  )
  write('研究问题', '只在名册里统计')
  click('发送')
  click('确认发送')
  await waitFor(() => expect(post).toHaveBeenCalledOnce())
  click('后退')
  const field = screen.getByLabelText('研究问题') as HTMLTextAreaElement
  expect(field.value).toBe('保留独立的研究问题')
  await act(async () => respond())
  await waitFor(() => expect(field.readOnly).toBe(false))
  expect(field.value).toBe('保留独立的研究问题')
})
