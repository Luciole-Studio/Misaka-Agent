// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache, ServiceError } from './api'
import { WebServices } from './WebServices'

import { chooseLanguage } from './locale'

beforeEach(() => chooseLanguage('zh-CN'))

const webIds = [
  'web.configure',
  'web.status',
  'web.set',
  'web.unset',
  'web.providers',
  'web.setup',
  'web.enable',
  'web.disable',
  'web.accounts',
  'web.login',
  'web.logout',
  'web.browser-status',
  'web.browser-providers',
  'web.browser-setup',
  'web.browser-install',
  'web.browser-connect',
  'web.browser-disconnect',
  'web.gateway-login',
  'web.gateway-logout',
  'web.gateway-status',
]
const restricted = new Set(webIds.slice(11))
const operations = webIds.map((id) => ({
  id,
  service: 'web',
  parameters: [],
  permission: id === 'web.login' ? 'oauth' : restricted.has(id) ? 'restricted' : 'local-read',
  cost: { billing: 'none', confirmation: !restricted.has(id), note: '' },
  recipients: ['local'],
  guiPath: '/connections',
  executionMode: restricted.has(id) ? 'restricted' : id === 'web.login' ? 'oauth' : 'read',
  recovery: restricted.has(id) ? '桌面不接管外部浏览器或网关会话。' : '本机操作。',
  status: restricted.has(id) ? 'restricted' : 'supported',
}))
const providers = [
  {
    id: 'github',
    accounts: ['add', 'list', 'select', 'reconnect', 'revoke'],
    tools: ['search_repositories'],
    defaultAccess: 'read-only',
    writeApproval: true,
    offline: 'unavailable',
    credentialStorage: 'system-vault',
    recovery: '只读。',
  },
  {
    id: 'notion',
    accounts: ['add', 'list', 'select', 'reconnect', 'revoke'],
    tools: ['notion-search'],
    defaultAccess: 'read-only',
    writeApproval: true,
    offline: 'unavailable',
    credentialStorage: 'system-vault',
    recovery: 'OAuth。',
  },
  {
    id: 'obsidian',
    accounts: ['add', 'list', 'select', 'reconnect', 'revoke'],
    tools: ['search_notes'],
    defaultAccess: 'read-only',
    writeApproval: true,
    offline: 'local-only',
    credentialStorage: 'local-reference',
    recovery: '本机。',
  },
  {
    id: 'zotero',
    accounts: ['add', 'list', 'select', 'reconnect', 'revoke'],
    tools: ['zotero.read'],
    defaultAccess: 'read-only',
    writeApproval: true,
    offline: 'local-only',
    credentialStorage: 'local-reference',
    recovery: '本机。',
  },
  {
    id: 'folder',
    accounts: ['add', 'list', 'select', 'reconnect', 'revoke'],
    tools: ['search_files'],
    defaultAccess: 'read-only',
    writeApproval: true,
    offline: 'local-only',
    credentialStorage: 'local-reference',
    recovery: '本机。',
  },
  {
    id: 'generic',
    accounts: ['add', 'list', 'select', 'reconnect', 'revoke'],
    tools: ['server-declared-read'],
    defaultAccess: 'read-only',
    writeApproval: true,
    offline: 'unavailable',
    credentialStorage: 'system-vault',
    recovery: '只读。',
  },
]
const status = {
  action: 'status',
  offline: false,
  backends: {
    search: { backend: 'tavily', ready: true, mode: 'provider-direct', error: '' },
    extract: { backend: 'none', ready: false, mode: 'provider-direct', error: '' },
  },
  keyless: { fallback: false, rescue: false },
  credentials: [{ name: 'TAVILY_API_KEY', present: true, source: 'env' }],
  settings: { backend: 'tavily', env: { TAVILY_API_KEY: '<redacted>' } },
  calls: 0,
}
const response = {
  catalog: {
    web: operations,
    mcp: [],
    providers,
    coverage: {
      web: { total: 20, supported: 11, restricted: 9, read: 7, write: 13 },
      mcp: { total: 0, supported: 0, restricted: 0, read: 0, write: 0 },
    },
    defaultAccess: 'read-only',
    writeFlow: ['preview', 'confirmation', 'execute'],
    unknownResultPolicy: '不自动重发。',
  },
  status,
  calls: 0,
}
const reads: Record<string, unknown> = {
  configure: {
    action: 'configure',
    mode: 'interactive-cli-or-typed-service',
    editable: { scalar: ['backend'], sections: ['provider_tier'], providers: ['tavily'] },
    status,
    calls: 0,
  },
  providers: {
    action: 'providers',
    providers: [
      {
        name: 'tavily',
        displayName: 'Tavily',
        capabilities: ['search'],
        enabled: true,
        ready: true,
        owner: 'builtin',
        setup: [{ name: 'Tavily', badge: '', tier: 'free', credentialRefs: ['TAVILY_API_KEY'] }],
      },
    ],
    calls: 0,
  },
  accounts: {
    action: 'accounts',
    accounts: [{ account: 'work', type: 'oauth', key: 'xai:work' }],
    calls: 0,
  },
}

function mockWeb(overrides: { offline?: boolean; execute?: unknown } = {}) {
  const snapshot = overrides.offline ? { ...response, status: { ...status, offline: true } } : response
  vi.spyOn(api, 'get').mockResolvedValue(snapshot)
  return vi.spyOn(api, 'post').mockImplementation(async (path: string, body?: unknown) => {
    const command = body as { action?: string; requestId?: string }
    if (path === '/web') return reads[command.action ?? ''] as never
    if (path === '/web/preview')
      return {
        requestId: command.requestId,
        digest: 'a'.repeat(64),
        state: 'preview',
        action: command.action,
        key: command.action === 'set' ? 'backend' : undefined,
      } as never
    if (path === '/web/execute') return (overrides.execute ?? { state: 'done' }) as never
    throw Error('unexpected path ' + path)
  })
}
const wrap = (children: React.ReactNode) => (
  <QueryClientProvider client={cache}>{children}</QueryClientProvider>
)
afterEach(() => {
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
  chooseLanguage('system')
})

it('shows all twenty Web operations with eleven supported and nine explicitly restricted', async () => {
  mockWeb()
  render(wrap(<WebServices />))
  expect(await screen.findByText(/20.*11.*9/)).toBeTruthy()
  expect(screen.getAllByRole('row')).toHaveLength(21)
  expect(screen.getByText('web.browser-connect')).toBeTruthy()
  expect(screen.getByText('web.gateway-status')).toBeTruthy()
  expect(screen.queryByRole('button', { name: /接管浏览器|网关登录|Browser attach|Gateway sign/ })).toBeNull()
  expect((await screen.findAllByText('Tavily')).length).toBeGreaterThan(0)
  expect(await screen.findByText('work')).toBeTruthy()
  expect(screen.getAllByText(/TAVILY_API_KEY/).length).toBeGreaterThan(0)
  expect(screen.getAllByText(/已存在/).length).toBeGreaterThan(0)
})

it('previews a secret set, clears the input, and executes only with the preview digest', async () => {
  const post = mockWeb()
  render(wrap(<WebServices />))
  await screen.findAllByText('Tavily')
  fireEvent.click(screen.getByText('设置或移除配置'))
  fireEvent.change(screen.getByLabelText('Web 配置键'), { target: { value: 'backend' } })
  fireEvent.change(screen.getByLabelText('Web 配置新值'), { target: { value: 'private-value' } })
  fireEvent.click(screen.getByText('预览设置'))
  expect(await screen.findByText(/确认 Web 操作/)).toBeTruthy()
  expect(screen.queryByDisplayValue('private-value')).toBeNull()
  expect(document.body.textContent).not.toContain('private-value')
  fireEvent.click(screen.getByText('确认执行'))
  await waitFor(() => expect(post.mock.calls.some(([path]) => path === '/web/execute')).toBe(true))
  const preview = post.mock.calls.find(
    ([path, body]) => path === '/web/preview' && (body as { action: string }).action === 'set',
  )
  const execute = post.mock.calls.find(
    ([path, body]) => path === '/web/execute' && (body as { action: string }).action === 'set',
  )
  expect(preview?.[1]).toMatchObject({ action: 'set', key: 'backend', value: 'private-value' })
  expect(execute?.[1]).toMatchObject({
    action: 'set',
    key: 'backend',
    value: 'private-value',
    digest: 'a'.repeat(64),
  })
  expect(document.body.textContent).not.toContain('private-value')
})

it('shows the official login URL, user code and polling ticket without an access token', async () => {
  mockWeb({
    execute: {
      action: 'login',
      account: 'work',
      ticket: 'poll-ticket',
      url: 'https://auth.x.ai/device',
      userCode: 'ABCD-EFGH',
      state: 'waiting',
      calls: 0,
    },
  })
  render(wrap(<WebServices />))
  await screen.findAllByText('Tavily')
  fireEvent.change(screen.getByLabelText('xAI 账户标签'), { target: { value: 'work' } })
  fireEvent.click(screen.getByText('开始官方设备登录'))
  expect(await screen.findByText('https://auth.x.ai/device')).toBeTruthy()
  expect(screen.getByText('ABCD-EFGH')).toBeTruthy()
  expect(screen.getByText('poll-ticket')).toBeTruthy()
  expect(document.body.textContent).not.toContain('access-token')
})

it('disables official login offline while retaining local reads', async () => {
  mockWeb({ offline: true })
  render(wrap(<WebServices />))
  await screen.findAllByText('Tavily')
  const button = screen.getByRole('button', { name: '开始官方设备登录' }) as HTMLButtonElement
  expect(button.disabled).toBe(true)
  expect(screen.getByText(/当前离线/)).toBeTruthy()
  expect(screen.getAllByText(/TAVILY_API_KEY/).length).toBeGreaterThan(0)
})

it('keeps old services compatible when the Web catalog route is absent', async () => {
  vi.spyOn(api, 'get').mockRejectedValue(new ServiceError(404, 'missing'))
  const post = vi.spyOn(api, 'post')
  render(wrap(<WebServices />))
  expect(await screen.findByText(/当前服务版本未提供 Web 20 项目录/)).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
})

it('localizes the new Web labels in English and Japanese', async () => {
  mockWeb()
  chooseLanguage('en')
  const view = render(wrap(<WebServices />))
  expect(await screen.findByText('Web services')).toBeTruthy()
  expect(screen.getAllByText('Supported').length).toBeGreaterThan(0)
  expect(screen.getAllByText('Restricted').length).toBeGreaterThan(0)
  view.unmount()
  chooseLanguage('ja')
  render(wrap(<WebServices />))
  expect(await screen.findByText('Web サービス')).toBeTruthy()
  expect(screen.getAllByText('対応').length).toBeGreaterThan(0)
  expect(screen.getAllByText('制限').length).toBeGreaterThan(0)
})

it('localizes all twenty Web operation names in English and Japanese without mixed script', async () => {
  mockWeb()
  chooseLanguage('en')
  const view = render(wrap(<WebServices />))
  expect(await screen.findByText('Web services')).toBeTruthy()
  for (const label of [
    'View editable catalog',
    'View local status',
    'Set configuration',
    'Remove configuration',
    'View providers',
    'Enable provider',
    'Disable provider',
    'View local accounts',
    'Official sign-in',
    'Browser status',
    'Browser providers',
    'Browser setup',
    'Install browser',
    'Attach browser',
    'Detach browser',
    'Gateway sign-in',
    'Gateway sign-out',
    'Gateway status',
  ])
    expect(screen.getAllByText(label).length).toBeGreaterThan(0)
  expect(screen.getAllByText('View providers').length).toBeGreaterThan(0)
  expect(screen.getAllByText('Set up provider').length).toBeGreaterThan(0)
  expect(screen.getAllByText('Remove local sign-in').length).toBeGreaterThan(0)
  view.unmount()
  chooseLanguage('ja')
  render(wrap(<WebServices />))
  expect(await screen.findByText('Web サービス')).toBeTruthy()
  for (const label of [
    '編集可能なディレクトリを表示',
    'ローカル状態を表示',
    '設定を変更',
    '設定を削除',
    'プロバイダーを表示',
    '公式ログイン',
    'ブラウザーの状態',
    'ゲートウェイの状態',
    'ゲートウェイを解除',
  ])
    expect(screen.getAllByText(label).length).toBeGreaterThan(0)
  expect(screen.queryByText(/目录/)).toBeNull()
})
