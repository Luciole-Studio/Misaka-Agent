// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { App } from './App'
import { api, cache, paths, type Action, type Session, type Setup } from './api'
import { chooseLanguage } from './locale'

vi.mock('./desk/ResearchDesk', () => ({ ResearchDesk: () => <p>研究工作台</p> }))

const endpoint = 'https://co.air-outer.com/v1'
const setup: Setup = {
  configured: true,
  provider: 'step5-air',
  model: 'step-5',
  coordinatorModel: 'step5-air/step-5',
  sisters: ['甲', '乙'],
  sisterModels: { 甲: 'step5-air/step-5', 乙: 'step5-air/step-5' },
  providers: [
    { id: 'step5-air', name: 'Step-5', models: ['step-5'], hasCredential: true, baseUrl: endpoint },
  ],
  modelCapabilities: {
    'step5-air/step-5': {
      contextWindow: 32768,
      maxOutput: 4096,
      levels: ['low', 'high'],
      endpoint,
      fingerprint: 'fingerprint-1',
      researchDefault: 'low',
    },
  },
  preferences: {
    generationSettings: {},
    rolesGeneration: {},
    mode: 'standard',
    limit: 100,
    localOnly: false,
    stageModels: {},
    stageGeneration: {},
    recommendIndependent: true,
    model: 'step5-air/step-5',
    roles: {},
    readingSize: 'regular',
    readingFont: 'serif',
    textWidth: 'regular',
    terms: '',
    openLast: true,
    notify: false,
    warnRemaining: 10,
    sendKey: 'enter',
  },
  preferenceScopes: {
    app: { revision: 0, values: {} },
    project: { revision: 1, values: { roles: {}, rolesGeneration: {} } },
  },
}
const question = '当年领取粮食的有多少户？'
const reply = '户籍范围仍需核对'
const session: Session = {
  id: 's',
  workspaceId: 'w',
  title: '赈粮名册',
  revision: 1,
  ownerInstanceId: 'owner-1',
  allowedActions: ['input', 'extract', 'abort'],
  state: 'idle',
  messages: [
    { role: 'user', mode: 'input', text: question, sourceIds: ['book'] },
    { role: 'assistant', mode: 'input', text: reply, sourceIds: ['book'] },
  ],
}

function action(id: string, alias: string, parameters: Action['parameters'] = []): Action {
  return {
    id,
    alias,
    labels: {
      'zh-CN':
        (
          {
            thinking: '推理强度与窗口',
            skill: '使用研究方法',
            bundles: '方法组合',
            team: '成员与协作',
            'session.tree': '原生会话树',
            'session.fork': '从一轮对话分支',
          } as Record<string, string>
        )[id] || id,
      ja: id,
      en: id,
    },
    effect: id.startsWith('session.') ? 'session' : 'open',
    contractVersion: 1,
    parameters,
    modelPolicy: {
      requiresModel: false,
      allowedModels: 'none',
      allowModelOverride: id === 'team',
      allowReasoningOverride: id === 'team',
      allowContextWindowOverride: id === 'team',
      allowMaxOutputOverride: id === 'team',
      source: 'none',
    },
    permission: {
      capabilities: ['sessions'],
      workspace: 'required',
      materials: 'none',
      members: 'none',
      external: false,
    },
    cost: { kind: 'zero', modelCalls: 0, budgetSource: 'none', mayIncurProviderFee: false },
    recipient: { kind: 'local', selection: 'none' },
    guiPath: '/' + alias,
    execution: {
      mode: id === 'team' ? 'client' : 'native',
      preview: '/api/v1/actions/preview',
      execute: '/api/v1/actions/execute',
      handler: id.startsWith('session.') ? 'session' : 'client',
      sideEffects: id === 'team' ? 'none' : 'session-write',
      writes: id.startsWith('session.'),
      eventKind: id.startsWith('session.') ? 'session' : null,
      delegateRoute: id === 'team' ? '/api/v1/workspaces/{id}/team' : null,
    },
    recovery: {
      duplicateRequest: 'return-original-receipt',
      sameIdDifferentContent: 'conflict',
      unknownReceipt: 'inspect-before-manual-retry',
      staleRevision: 'refresh-and-preview',
      confirmation: 'digest-bound',
      receiptRoute: '/api/v1/receipts/{requestId}',
    },
  }
}
const parameter = (
  name: string,
  type: Action['parameters'][number]['type'],
  required = false,
  defaultValue: Action['parameters'][number]['default'] = null,
): Action['parameters'][number] => ({
  name,
  type,
  required,
  default: defaultValue,
  options: null,
  descriptionKey: 'actions.test.parameters.' + name + '.description',
  maxLength: type === 'string' ? 8000 : undefined,
})
const actions = [
  action('thinking', 'thinking', [parameter('generationSettings', 'settings', false, {})]),
  action('skill', 'skill', [parameter('methodId', 'identifier')]),
  action('bundles', 'bundles', [parameter('bundleId', 'identifier')]),
  action('team', 'create', [
    parameter('member', 'identifier'),
    parameter('title', 'string', false, ''),
    parameter('body', 'string', false, ''),
    parameter('model', 'string', false, null),
    parameter('generationSettings', 'settings', false, {}),
  ]),
  action('session.tree', 'tree'),
  action('session.fork', 'fork', [parameter('entryId', 'identifier', true)]),
  action('session.copy', 'copy'),
]

beforeEach(() => {
  chooseLanguage('zh-CN')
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

async function launch(current: Session = session, currentSetup: Setup = setup) {
  localStorage.setItem('misaka:workspace', 'w')
  localStorage.setItem('misaka:view', JSON.stringify({ kind: 'session', id: current.id }))
  vi.spyOn(api, 'get').mockImplementation(async (path) => {
    if (path === paths.setup || path === '/setup?workspaceId=w') return currentSetup
    if (path === paths.projects) return { workspaces: [{ id: 'w', name: '地方志', createdAt: '' }] }
    if (path === paths.sessions('w'))
      return { sessions: [{ id: current.id, workspaceId: 'w', title: current.title }] }
    if (path === paths.questions('w')) return { interactions: [] }
    if (path === paths.sources('w'))
      return { materials: [{ id: 'book', name: '县志.md', kind: 'md', pages: 6, size: 100 }] }
    if (path === paths.studies('w')) return { runs: [] }
    if (path === '/workspaces/w/desk')
      return { revision: 1, notes: [], runs: [], sampleId: null, localOnly: [] }
    if (path.startsWith('/actions?')) return { actions }
    if (path === '/workspaces/w/market')
      return {
        revision: 1,
        catalog: [
          {
            id: 'enabled-method',
            title: '已启用方法',
            category: 'reading',
            inputs: '',
            result: '',
            example: '',
            instruction: '',
            revision: '',
            latest: '',
            hashes: {},
            requires: [],
          },
          {
            id: 'disabled-method',
            title: '已停用方法',
            category: 'reading',
            inputs: '',
            result: '',
            example: '',
            instruction: '',
            revision: '',
            latest: '',
            hashes: {},
            requires: [],
          },
        ],
        installed: {
          'enabled-method': { version: '1.0.0', digest: 'digest-enabled', enabled: true, role: '总管' },
          'disabled-method': { version: '1.0.0', digest: 'digest-disabled', enabled: false, role: '总管' },
        },
        history: [],
      }
    if (path === '/workspaces/w/drafts') return {}
    if (path === '/workspaces/w/team') return { tasks: [], turns: [], busy: false }
    if (path === paths.session(current.id)) return current
    throw Error(path)
  })
  const post = vi.spyOn(api, 'post').mockImplementation(async (path, body) => {
    if (path === '/actions/preview') {
      const packet = body as { requestId: string; action: string; parameters: Record<string, unknown> }
      return {
        requestId: packet.requestId,
        action: packet.action,
        parameters: packet.parameters,
        calls: 0,
        executionPlan: {
          mode: packet.action === 'team' ? 'client' : 'native',
          handler: packet.action.startsWith('session.') ? 'session' : 'client',
          steps: ['validate-parameters'],
          sideEffects: 'none',
          delegateRoute: null,
          guiPath: '/' + packet.action,
        },
        cost: { kind: 'zero', modelCalls: 0, budgetSource: 'none', mayIncurProviderFee: false },
        permission: {
          capabilities: [],
          workspace: 'required',
          materials: 'none',
          members: 'none',
          external: false,
        },
        recipient: { kind: 'local', selection: 'none' },
        guiPath: '/' + packet.action,
        confirmationDigest: 'a'.repeat(64),
        confirmation: 'b'.repeat(64),
        ...(packet.action === 'session.tree'
          ? { entries: [{ id: 'entry-1', label: reply, local: false }] }
          : {}),
      } as never
    }
    if (path === '/actions/execute') {
      const packet = body as { requestId: string; action: string }
      return {
        requestId: packet.requestId,
        action: packet.action,
        status: 'completed',
        ...(packet.action === 'team' ? { clientRequired: true } : {}),
      } as never
    }
    if (path === '/workspaces/w/team') return { tasks: [], turns: [], busy: false }
    throw Error(path)
  })
  render(
    <QueryClientProvider client={cache}>
      <App
        demo={false}
        exit={vi.fn()}
        hello={{
          apiMajors: [1],
          serverInstanceId: 'server-1',
          agentVersion: '1',
          capabilities: [
            'setup',
            'workspaces',
            'sessions',
            'reading',
            'desk',
            'actions',
            'modelControls',
            'generationSettings',
            'market',
            'preferences',
            'teamActions',
          ],
        }}
      />
    </QueryClientProvider>,
  )
  await screen.findByText(reply)
  return { post }
}

async function command(value: string) {
  const input = screen.getByLabelText(/^(研究问题|Research question|調査課題)$/)
  fireEvent.change(input, { target: { value } })
  fireEvent.keyDown(input, { key: 'Enter', keyCode: 13 })
}

it('/thinking opens generation controls directly without a model call', async () => {
  const { post } = await launch()
  await command('/thinking')
  expect(await screen.findByRole('complementary', { name: '本次模型参数' })).toBeTruthy()
  expect(screen.getByLabelText('上下文窗口')).toBeTruthy()
  expect(screen.getByLabelText('最大输出')).toBeTruthy()
  expect(screen.getByLabelText('推理强度')).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
})

it('/skill lists only enabled methods and /bundles opens the bundle entry without posting', async () => {
  const { post } = await launch()
  await command('/skill')
  expect(await screen.findByRole('complementary', { name: '技能与方法' })).toBeTruthy()
  expect(await screen.findByText('已启用方法')).toBeTruthy()
  expect(screen.queryByText('已停用方法')).toBeNull()
  fireEvent.click(screen.getByText('已启用方法'))
  await waitFor(() => expect(screen.queryByRole('complementary', { name: '技能与方法' })).toBeNull())
  expect(post).not.toHaveBeenCalled()

  await command('/bundles')
  expect(await screen.findByRole('complementary', { name: '技能与方法' })).toBeTruthy()
  expect(screen.getByRole('tab', { name: '方法组合', selected: true })).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
})

it('/create carries typed parameters into the action receipt before opening member model and reasoning controls', async () => {
  const { post } = await launch()
  await command('/create')
  expect(await screen.findByRole('dialog', { name: '成员与协作' })).toBeTruthy()
  fireEvent.change(screen.getByLabelText('成员'), { target: { value: '甲' } })
  fireEvent.change(screen.getByLabelText('标题'), { target: { value: '核对名册' } })
  fireEvent.change(screen.getByLabelText('正文'), { target: { value: '核对户数口径' } })
  fireEvent.change(screen.getByLabelText('模型'), { target: { value: 'step5-air/step-5' } })
  fireEvent.change(screen.getByLabelText('推理强度'), { target: { value: 'high' } })
  fireEvent.click(screen.getByRole('button', { name: '预览动作' }))
  await screen.findByText('b'.repeat(64))
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'team',
    parameters: {
      member: '甲',
      title: '核对名册',
      body: '核对户数口径',
      model: 'step5-air/step-5',
      generationSettings: { reasoning: 'high' },
    },
  })
  fireEvent.click(screen.getByRole('button', { name: '确认执行' }))
  expect(await screen.findByRole('dialog', { name: '成员与任务' })).toBeTruthy()
  expect(await screen.findByText('成员模型与推理')).toBeTruthy()
  expect((screen.getByLabelText('成员模型') as HTMLSelectElement).value).toBe('step5-air/step-5')
  expect((screen.getByLabelText('甲 推理强度') as HTMLSelectElement).value).toBe('high')
  fireEvent.click(screen.getByRole('button', { name: '保存任务卡' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(3))
  expect(post.mock.calls[2][1]).toMatchObject({
    action: 'create',
    member: '甲',
    model: 'step5-air/step-5',
    generationSettings: { reasoning: 'high' },
  })
})

it('/create without a model keeps the member role preference and omits request overrides', async () => {
  const memberSetup: Setup = {
    ...setup,
    sisterModels: { ...setup.sisterModels, 甲: 'step5-air/member-model' },
    providers: setup.providers.map((provider) => ({
      ...provider,
      models: [...provider.models, 'member-model'],
    })),
    modelCapabilities: {
      ...setup.modelCapabilities,
      'step5-air/member-model': { ...setup.modelCapabilities!['step5-air/step-5'] },
    },
  }
  const { post } = await launch(session, memberSetup)
  await command('/create')
  expect(await screen.findByRole('dialog', { name: '成员与协作' })).toBeTruthy()
  fireEvent.change(screen.getByLabelText('成员'), { target: { value: '甲' } })
  fireEvent.change(screen.getByLabelText('标题'), { target: { value: '沿用成员偏好' } })
  fireEvent.change(screen.getByLabelText('正文'), { target: { value: '不指定模型和生成设置' } })
  expect((screen.getByLabelText('模型') as HTMLInputElement).value).toBe('')
  fireEvent.click(screen.getByRole('button', { name: '预览动作' }))
  await screen.findByText('b'.repeat(64))
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'team',
    parameters: { member: '甲', model: null, generationSettings: {} },
  })
  fireEvent.click(screen.getByRole('button', { name: '确认执行' }))
  expect(await screen.findByRole('dialog', { name: '成员与任务' })).toBeTruthy()
  expect(((await screen.findByLabelText('成员模型')) as HTMLSelectElement).value).toBe(
    'step5-air/member-model',
  )
  fireEvent.click(screen.getByRole('button', { name: '保存任务卡' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(3))
  expect(post.mock.calls[2][1]).toMatchObject({ action: 'create', member: '甲' })
  expect(post.mock.calls[2][1]).not.toHaveProperty('model')
  expect(post.mock.calls[2][1]).not.toHaveProperty('generationSettings')
})

it('/fork labels the branch with the original user question and sends the selected entry ID', async () => {
  const { post } = await launch()
  await command('/fork')
  expect(await screen.findByRole('dialog', { name: '原生会话树' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '预览动作' }))
  expect(await screen.findByText('用户原问题 · ' + question)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: /用户原问题/ }))
  expect(await screen.findByRole('dialog', { name: '从一轮对话分支' })).toBeTruthy()
  expect((screen.getByLabelText('条目编号') as HTMLInputElement).value).toBe('entry-1')
  fireEvent.click(screen.getByRole('button', { name: '预览动作' }))
  await screen.findByText('b'.repeat(64))
  expect(post.mock.calls.at(-1)?.[1]).toMatchObject({
    action: 'session.fork',
    parameters: { entryId: 'entry-1' },
  })
})

it('keeps the existing stop control wired to the active session command', async () => {
  const { post } = await launch({ ...session, state: 'working', allowedActions: ['abort'] })
  post.mockResolvedValueOnce({ requestId: 'stop-1', status: 'completed' } as never)
  fireEvent.click(screen.getByRole('button', { name: '停止回答' }))
  await waitFor(() => expect(post).toHaveBeenCalledOnce())
  expect(post.mock.calls[0][0]).toBe(paths.session('s') + '/commands')
  expect(post.mock.calls[0][1]).toMatchObject({ action: 'abort', ownerInstanceId: 'owner-1', revision: 1 })
})

it('shows ActionCard hint copy per action in English and Japanese', async () => {
  chooseLanguage('en')
  await launch()
  await command('/tree')
  expect(await screen.findByRole('dialog', { name: 'session.tree' })).toBeTruthy()
  expect(screen.getByText('Pick a completed reply and continue in a new conversation.')).toBeTruthy()
  cleanup()
  chooseLanguage('ja')
  await launch()
  await command('/copy')
  expect(await screen.findByRole('dialog', { name: 'session.copy' })).toBeTruthy()
  expect(
    screen.getByText('このカードを開いてもモデルは呼び出されません。プレビューはパラメーターの正規化と確認証の発行のみです。'),
  ).toBeTruthy()
})
