// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache, ServiceError, type Generation, type Setup } from './api'
import { chooseLanguage } from './locale'
import { TeamBoard } from './TeamBoard'
vi.mock('./Panels', () => ({
  Dialog: ({ title, children }: { title: string; children: React.ReactNode }) => (
    <div>
      <h2>{title}</h2>
      {children}
    </div>
  ),
}))
beforeEach(() => chooseLanguage('zh-CN'))
afterEach(() => {
  cleanup()
  cache.clear()
  chooseLanguage('zh-CN')
  vi.restoreAllMocks()
})
const setup = {
  configured: true,
  sisters: ['甲', '乙'],
  sisterModels: { 甲: 'a/one', 乙: 'b/two' },
  providers: [{ id: 'b', name: 'B', models: ['alternate'], hasCredential: true }],
  modelCapabilities: {
    'b/alternate': {
      contextWindow: 32768,
      maxOutput: 4096,
      levels: ['low', 'high'],
      endpoint: 'https://example.test',
      fingerprint: 'fingerprint-b',
      researchDefault: 'low',
    },
  },
  preferences: { generationSettings: {}, rolesGeneration: {} },
} as unknown as Setup
function open(
  initial: 'sister' | 'task',
  options: { model?: string; generationSettings?: Generation; taskId?: string } = {},
  snapshot: {
    tasks: Array<Record<string, unknown>>
    turns: Array<Record<string, unknown>>
    busy: boolean
  } = {
    tasks: [],
    turns: [],
    busy: false,
  },
) {
  const data = snapshot
  vi.spyOn(api, 'get').mockImplementation(async () => data)
  const post = vi.spyOn(api, 'post').mockImplementation(async (_path: string, value: unknown) => {
    const body = value as { action: string }
    return body.action === 'preview'
      ? {
          member: '乙',
          model: 'b/two',
          config: { endpoint: 'https://example.test' },
          prompt: '请核对',
          approval: 'permit',
        }
      : data
  })
  render(
    <QueryClientProvider client={cache}>
      <TeamBoard
        w="p"
        initial={initial}
        member="乙"
        question="请核对"
        setup={setup}
        model={options.model}
        generationSettings={options.generationSettings}
        taskId={options.taskId}
        close={() => {}}
      />
    </QueryClientProvider>,
  )
  return post
}
it('requires a new preview after a member change and restores only that member’s draft', async () => {
  const post = open('sister')
  fireEvent.click(await screen.findByText('预览投递'))
  await screen.findByText('确认投递一次')
  expect(post).toHaveBeenCalledTimes(1)
  fireEvent.change(screen.getByLabelText('选择成员'), { target: { value: '甲' } })
  expect(screen.queryByText('确认投递一次')).toBeNull()
  expect((screen.getByLabelText('单独留言') as HTMLTextAreaElement).value).toBe('')
  fireEvent.change(screen.getByLabelText('选择成员'), { target: { value: '乙' } })
  fireEvent.click(screen.getByText('预览投递'))
  fireEvent.click(await screen.findByText('确认投递一次'))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(3))
  expect(post.mock.calls[2][1]).toMatchObject({
    action: 'execute',
    text: '请核对',
    member: '乙',
    carry: false,
    approval: 'permit',
    requestId: (post.mock.calls[1][1] as { requestId: string }).requestId,
  })
})
it.each([
  ['zh-CN', '任务标题', '保存任务卡'],
  ['en', 'Task title', 'Save task'],
  ['ja', 'タスク名', 'タスクを保存'],
] as const)('creates an assignment without starting a model turn in %s', async (language, title, save) => {
  chooseLanguage(language)
  const post = open('task', { generationSettings: {} })
  fireEvent.change(await screen.findByLabelText(title), { target: { value: '复核口径' } })
  fireEvent.click(screen.getByText(save))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'create',
    title: '复核口径',
    member: '乙',
    body: '请核对',
    needs: [],
  })
  expect(post.mock.calls[0][1]).not.toHaveProperty('model')
  expect(post.mock.calls[0][1]).not.toHaveProperty('generationSettings')
})

it('sends action model and reasoning as top-level create and delivery overrides', async () => {
  const generationSettings = { reasoning: 'high', contextWindow: 8192, maxOutput: 1200 }
  const post = open('task', { model: 'b/alternate', generationSettings })
  expect(((await screen.findByLabelText('成员模型')) as HTMLSelectElement).value).toBe('b/alternate')
  expect((screen.getByLabelText('乙 上下文窗口') as HTMLInputElement).value).toBe('8192')
  expect((screen.getByLabelText('乙 推理强度') as HTMLSelectElement).value).toBe('high')
  expect(screen.getByText(/窗口 8,192 · 输出 1,200 · 推理 高/)).toBeTruthy()
  fireEvent.change(await screen.findByLabelText('任务标题'), { target: { value: '复核模型' } })
  fireEvent.click(screen.getByText('保存任务卡'))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'create',
    model: 'b/alternate',
    generationSettings,
  })

  cleanup()
  const delivery = open('sister', { model: 'b/alternate', generationSettings })
  delivery.mockClear()
  fireEvent.click(await screen.findByText('预览投递'))
  await screen.findByText('确认投递一次')
  expect(delivery.mock.calls[0][1]).toMatchObject({
    action: 'preview',
    model: 'b/alternate',
    generationSettings,
  })
  fireEvent.click(screen.getByText('确认投递一次'))
  await waitFor(() => expect(delivery).toHaveBeenCalledTimes(2))
  expect(delivery.mock.calls[1][1]).toMatchObject({
    action: 'execute',
    model: 'b/alternate',
    generationSettings,
    approval: 'permit',
  })
})

it('keeps a bound task model in the assignment preview and surfaces permission denials', async () => {
  const task = {
    id: 't1',
    member: '乙',
    model: 'b/bound',
    title: '已建任务',
    body: '只核对指定材料',
    needs: [],
    status: 'ready',
    version: 0,
    dependency: '',
  }
  const post = open(
    'task',
    {},
    {
      tasks: [task],
      turns: [],
      busy: false,
    },
  )
  fireEvent.click(await screen.findByText('核对任务并指派'))
  await screen.findByText('确认投递一次')
  expect(post.mock.calls[0][1]).toMatchObject({ action: 'preview', taskId: 't1', model: 'b/bound' })

  cleanup()
  const denied = open('sister')
  denied.mockClear()
  denied.mockRejectedValueOnce(new ServiceError(403, '项目仅允许指定的本机模型。'))
  fireEvent.click(await screen.findByText('预览投递'))
  expect(await screen.findByText('项目仅允许指定的本机模型。')).toBeTruthy()
  expect(screen.queryByText('确认投递一次')).toBeNull()
  expect(denied).toHaveBeenCalledTimes(1)
})

it.each([
  [
    'zh-CN',
    '成员与任务',
    '项目任务板',
    '单独联系',
    '选择成员',
    '任务标题',
    '交给成员的要求',
    '保存任务卡',
    '可指派',
  ],
  [
    'en',
    'Team and tasks',
    'Task board',
    'Direct messages',
    'Select member',
    'Task title',
    'Assignment',
    'Save task',
    'Ready to assign',
  ],
  [
    'ja',
    'メンバーとタスク',
    'タスクボード',
    '個別メッセージ',
    'メンバーを選択',
    'タスク名',
    '依頼内容',
    'タスクを保存',
    '割り当て可能',
  ],
] as const)(
  'renders team controls and status labels in %s',
  async (language, dialog, board, messages, member, title, assignment, save, status) => {
    chooseLanguage(language)
    const data = {
      tasks: [
        {
          id: 'task-1',
          member: '甲',
          title: 'Task A',
          body: 'Task body',
          needs: [],
          status: 'ready',
          version: 1,
          dependency: '',
        },
      ],
      turns: [],
      busy: false,
    }
    vi.spyOn(api, 'get').mockResolvedValue(data)
    render(
      <QueryClientProvider client={cache}>
        <TeamBoard w="p" initial="task" member="甲" setup={setup} close={() => {}} />
      </QueryClientProvider>,
    )
    expect(await screen.findByRole('heading', { name: dialog })).toBeTruthy()
    expect(screen.getByRole('button', { name: board })).toBeTruthy()
    expect(screen.getByRole('button', { name: messages })).toBeTruthy()
    expect(await screen.findByRole('combobox', { name: member })).toBeTruthy()
    expect(screen.getByLabelText(title)).toBeTruthy()
    expect(screen.getByLabelText(assignment)).toBeTruthy()
    expect(screen.getByRole('button', { name: save })).toBeTruthy()
    expect(screen.getByText('Task A')).toBeTruthy()
    expect(document.body.textContent).toContain(status)
  },
)
