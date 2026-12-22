// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import {
  api,
  cache,
  ServiceError,
  skillOperationIds,
  type SkillCatalog,
  type SkillOperation,
  type SkillParameter,
  type SkillReceipt,
  type SkillRequest,
} from './api'
import { SkillOperations } from './SkillOperations'
import { chooseLanguage } from './locale'

const readOnly = new Set([
  'list',
  'scan',
  'pending',
  'ledger',
  'usage',
  'audit',
  'setup',
  'hub-browse',
  'hub-search',
  'hub-inspect',
  'hub-installed',
  'hub-update-check',
  'hub-snapshot-export',
  'tap-list',
  'bundled-diff',
  'bundled-modified',
  'optional-list',
  'sync-status',
  'curator-status',
  'generation-status',
  'backups',
])
const parameter = (name: string, required = false, type: SkillParameter['type'] = 'string'): SkillParameter => ({
  name,
  required,
  type,
  description: '',
})
const parameters: Record<string, SkillParameter[]> = {
  pin: [parameter('name', true)],
  unpin: [parameter('name', true)],
  adopt: [parameter('name', true)],
  archive: [parameter('name', true)],
  restore: [parameter('name', true)],
  rollback: [parameter('name', true)],
  approve: [parameter('name', true)],
  reject: [parameter('name', true)],
  setup: [parameter('name', true)],
  audit: [parameter('name', true)],
  'hub-search': [parameter('query', true), parameter('online', false, 'boolean')],
  'hub-inspect': [parameter('name'), parameter('location')],
  'hub-install': [parameter('name', true), parameter('version'), parameter('force', false, 'boolean')],
  'hub-snapshot-import': [parameter('snapshot', true, 'object'), parameter('force', false, 'boolean')],
  'hub-publish': [parameter('name', true), parameter('repo', true)],
  'generation-activate': [parameter('expected_digest', true)],
  'restore-backup': [parameter('name', true)],
  backup: [parameter('reason'), parameter('protect_ids', false, 'string_list')],
  'curator-run': [parameter('dry_run', false, 'boolean'), parameter('consolidate', false, 'boolean')],
  mode: [parameter('name')],
  'sync-device': [parameter('name', true)],
  'sync-pull': [parameter('remote_origin')],
  'sync-push': [parameter('remote_origin')],
  'org-pull': [parameter('remote_origin')],
  'org-propose': [parameter('name', true), parameter('remote_origin')],
  'tap-add': [parameter('name', true), parameter('category')],
  'tap-remove': [parameter('name', true)],
  'bundled-reset': [parameter('name', true), parameter('restore', false, 'boolean')],
  'optional-restore': [parameter('name', true), parameter('restore', false, 'boolean')],
  'bundled-remove': [parameter('dry_run', false, 'boolean')],
}

function catalog(): SkillCatalog {
  return {
    scope: { workspaceId: 'project', role: 'last_order', storage: 'core-role-skills' },
    operations: skillOperationIds.map((id): SkillOperation => {
      const restricted = id === 'hub-publish'
      const partial = id === 'hub-browse' || id === 'setup'
      const networkWrite = id === 'hub-publish' || id === 'sync-push' || id === 'org-propose'
      const networkRead = [
        'hub-search',
        'hub-inspect',
        'hub-install',
        'hub-update',
        'hub-update-check',
        'hub-snapshot-import',
        'sync-pull',
        'org-pull',
      ].includes(id)
      return {
        id,
        parameters: parameters[id] || [],
        permissions: restricted
          ? ['local.read', 'local.write', 'network.read', 'network.write']
          : networkWrite
            ? ['local.read', 'local.write', 'network.read', 'network.write']
            : networkRead
              ? ['local.read', 'network.read']
              : readOnly.has(id)
                ? ['local.read']
                : ['local.read', 'local.write'],
        cost: {
          network: networkWrite ? 'write' : networkRead ? 'read' : 'none',
          model: id === 'curator-run' ? 'optional' : 'none',
          billing: networkWrite ? 'remote' : id === 'curator-run' ? 'provider' : 'none',
        },
        recipient: restricted
          ? 'github-public'
          : id.startsWith('org-')
            ? 'configured-organization'
            : id.startsWith('sync-')
              ? 'configured-sync-service'
              : 'local',
        guiPath: id === 'mode' ? '/settings' : '/skills',
        executionMode: id === 'mode' ? 'read-or-preview-execute' : readOnly.has(id) ? 'read' : 'preview-execute',
        recovery: readOnly.has(id) ? 'none' : restricted ? 'remote-manual' : 'ledger-rollback',
        support: restricted ? 'restricted' : partial ? 'partial' : 'supported',
        reason: restricted
          ? '服务不执行第三方代码，也不替作者公开投稿；仅保留 CLI 的受限登记。'
          : partial
            ? '桌面只提供本机缓存或只读检查，不运行安装脚本。'
            : '',
      }
    }),
  }
}

function mockGet(value: SkillCatalog = catalog()) {
  return vi.spyOn(api, 'get').mockImplementation(async <T,>(path: string) => {
    if (path.includes('/receipts/')) throw new Error('unexpected receipt lookup')
    return value as T
  })
}

function mount(props: { w?: string; localOnly?: boolean; initialOperation?: string } = {}) {
  render(
    <QueryClientProvider client={cache}>
      <SkillOperations w={props.w || 'project'} localOnly={props.localOnly} initialOperation={props.initialOperation} />
    </QueryClientProvider>,
  )
}

async function open(id: string) {
  fireEvent.click(await screen.findByText(id))
  await screen.findByRole('button', { name: /返回操作目录|Back to operation catalog|操作カタログに戻る/ })
}

function fill(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
}

function previewed(body: SkillRequest, remoteOrigin = ''): SkillReceipt {
  return {
    requestId: body.requestId,
    operation: body.operation,
    status: 'previewed',
    confirmation: 'confirmation-token',
    preview: {
      scope: { workspaceId: 'project', role: 'last_order', storage: 'core-role-skills' },
      target: { ...body.arguments },
      baseDigest: 'base-digest',
      remoteOrigin,
      permissions: ['local.read', 'local.write'],
      cost: { network: remoteOrigin ? 'write' : 'none', model: 'none', billing: remoteOrigin ? 'remote' : 'none' },
      recipient: remoteOrigin ? 'configured-sync-service' : 'local',
      recovery: 'ledger-rollback',
    },
  }
}

function completed(body: SkillRequest, result: Record<string, unknown>): SkillReceipt {
  return { requestId: body.requestId, operation: body.operation, status: 'completed', result }
}

afterEach(() => {
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
  chooseLanguage('system')
})

it('renders all 57 operations by support state and keeps hub-publish restricted', async () => {
  mockGet()
  const post = vi.spyOn(api, 'post')
  mount()
  expect(await screen.findByText(/57 项 · 54 支持 · 2 局部 · 1 受限/)).toBeTruthy()
  expect(document.querySelectorAll('.skill-operation-card')).toHaveLength(57)
  for (const id of skillOperationIds) expect(screen.getByText(id)).toBeTruthy()
  fireEvent.click(screen.getByText('hub-publish'))
  expect(await screen.findByText(/服务不执行第三方代码/)).toBeTruthy()
  expect(screen.getByRole('button', { name: '受限操作 · 不执行' }).matches(':disabled')).toBe(true)
  expect(screen.getByText('github-public')).toBeTruthy()
  expect(screen.getByText('remote-manual')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '受限操作 · 不执行' }))
  expect(post).not.toHaveBeenCalled()
})

it('executes read-only operations directly without a preview or model call', async () => {
  mockGet()
  const post = vi.spyOn(api, 'post').mockImplementation(async <T,>(_path: string, body: unknown) => {
    return completed(body as SkillRequest, { success: true, skills: [] }) as T
  })
  mount()
  await open('list')
  expect(screen.getAllByText('无').length).toBeGreaterThan(0)
  fireEvent.click(screen.getByRole('button', { name: '执行只读操作' }))
  await screen.findByText(/回执 completed/)
  expect(post).toHaveBeenCalledTimes(1)
  expect(post.mock.calls[0][0]).toBe('/workspaces/project/skills/execute')
  expect(post.mock.calls[0][1]).toMatchObject({ operation: 'list', arguments: {} })
  expect(post.mock.calls.some(([path]) => path.endsWith('/preview'))).toBe(false)
})

it('requires preview confirmation, reuses the preview request id, and executes once', async () => {
  mockGet()
  const post = vi.spyOn(api, 'post').mockImplementation(async <T,>(path: string, body: unknown) => {
    const request = body as SkillRequest
    return (path.endsWith('/preview')
      ? previewed(request)
      : completed(request, { success: true, message: 'pinned' })) as T
  })
  mount()
  await open('pin')
  fill('名称 / 标识', 'demo')
  fireEvent.click(screen.getByRole('button', { name: '预览变更' }))
  await screen.findByRole('button', { name: '确认执行' })
  const first = post.mock.calls[0][1] as SkillRequest
  expect(first).toMatchObject({ operation: 'pin', arguments: { name: 'demo' } })
  fireEvent.click(screen.getByRole('button', { name: /重新读取预览/ }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
  expect((post.mock.calls[1][1] as SkillRequest).requestId).toBe(first.requestId)
  expect(post.mock.calls.some(([path]) => path.endsWith('/execute'))).toBe(false)
  fireEvent.click(screen.getByLabelText(/我已核对目标参数/))
  fireEvent.click(screen.getByRole('button', { name: '确认执行' }))
  await screen.findByText(/回执 completed/)
  expect(post).toHaveBeenCalledTimes(3)
  expect(post.mock.calls[2][1]).toMatchObject({
    operation: 'pin',
    arguments: { name: 'demo' },
    confirmation: 'confirmation-token',
  })
  expect((post.mock.calls[2][1] as SkillRequest).requestId).not.toBe(first.requestId)
})

it('reports same-id conflicts and requires an explicit new preview request id', async () => {
  mockGet()
  let previews = 0
  const post = vi.spyOn(api, 'post').mockImplementation(async <T,>(path: string, body: unknown) => {
    if (!path.endsWith('/preview')) throw new Error('unexpected execute')
    previews++
    if (previews === 2) throw new ServiceError(409, '同一请求编号不能提交不同内容。')
    return previewed(body as SkillRequest) as T
  })
  mount()
  await open('pin')
  fill('名称 / 标识', 'demo')
  fireEvent.click(screen.getByRole('button', { name: '预览变更' }))
  await screen.findByRole('button', { name: '确认执行' })
  fireEvent.click(screen.getByRole('button', { name: /重新读取预览/ }))
  await screen.findByText(/同一请求编号不能提交不同内容/)
  fireEvent.click(screen.getByRole('button', { name: '使用新请求号重新预览' }))
  await screen.findByRole('button', { name: '确认执行' })
  const ids = post.mock.calls.map(([, body]) => (body as SkillRequest).requestId)
  expect(ids).toHaveLength(3)
  expect(ids[2]).not.toBe(ids[0])
})

it('starts a new preview request after a rejected preview is corrected', async () => {
  mockGet()
  let previews = 0
  const post = vi.spyOn(api, 'post').mockImplementation(async <T,>(path: string, body: unknown) => {
    if (!path.endsWith('/preview')) throw new Error('unexpected execute')
    const request = body as SkillRequest
    previews++
    return (previews === 1
      ? { requestId: request.requestId, operation: request.operation, status: 'rejected', error: '技能不存在。' }
      : previewed(request)) as T
  })
  mount()
  await open('pin')
  fill('名称 / 标识', 'missing')
  fireEvent.click(screen.getByRole('button', { name: '预览变更' }))
  await screen.findByText('技能不存在。')
  fill('名称 / 标识', 'demo')
  fireEvent.click(screen.getByRole('button', { name: '预览变更' }))
  await screen.findByRole('button', { name: '确认执行' })
  const ids = post.mock.calls.map(([, body]) => (body as SkillRequest).requestId)
  expect(ids).toHaveLength(2)
  expect(ids[1]).not.toBe(ids[0])
})

it('never replays an unknown execution and only queries its original receipt', async () => {
  mockGet()
  const unknown: SkillReceipt = {
    requestId: 'execute-unknown',
    operation: 'pin',
    status: 'unknown',
    error: 'dispatch interrupted',
  }
  const post = vi.spyOn(api, 'post').mockImplementation(async <T,>(path: string, body: unknown) => {
    const request = body as SkillRequest
    return (path.endsWith('/preview') ? previewed(request) : { ...unknown, requestId: request.requestId }) as T
  })
  const get = vi.spyOn(api, 'get').mockImplementation(async <T,>(path: string) => {
    return (path.includes('/receipts/') ? unknown : catalog()) as T
  })
  mount()
  await open('pin')
  fill('名称 / 标识', 'demo')
  fireEvent.click(screen.getByRole('button', { name: '预览变更' }))
  await screen.findByRole('button', { name: '确认执行' })
  fireEvent.click(screen.getByLabelText(/我已核对目标参数/))
  fireEvent.click(screen.getByRole('button', { name: '确认执行' }))
  await screen.findByText(/操作结果未知，未自动重发/)
  expect(post.mock.calls.filter(([path]) => path.endsWith('/execute'))).toHaveLength(1)
  const executeRequest = post.mock.calls.find(([path]) => path.endsWith('/execute'))?.[1] as SkillRequest
  expect(executeRequest.requestId).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '查询原回执' }))
  await waitFor(() =>
    expect(get.mock.calls.some(([path]) => path === '/workspaces/project/skills/receipts/' + executeRequest.requestId)).toBe(
      true,
    ),
  )
  expect(post.mock.calls.filter(([path]) => path.endsWith('/execute'))).toHaveLength(1)
})

it('opens ledger rollback and archive/restore forms with the selected identifiers', async () => {
  mockGet()
  const post = vi.spyOn(api, 'post').mockImplementation(async <T,>(_path: string, body: unknown) => {
    return completed(body as SkillRequest, {
      success: true,
      entries: [{ id: 'ledger-1', action: 'update', skill: 'demo', at: '2026-12-16', rollbackable: true }],
    }) as T
  })
  mount()
  await open('ledger')
  fireEvent.click(screen.getByRole('button', { name: '执行只读操作' }))
  fireEvent.click(await screen.findByRole('button', { name: '回退此事务' }))
  expect((screen.getByLabelText('名称 / 标识') as HTMLInputElement).value).toBe('ledger-1')
  fireEvent.click(screen.getByRole('button', { name: /返回操作目录/ }))
  fireEvent.click(await screen.findByText('list'))
  post.mockImplementation(async <T,>(_path: string, body: unknown) => {
    return completed(body as SkillRequest, {
      success: true,
      skills: [{ name: 'demo', layer: 'role', source: 'local', path: 'skills/demo' }],
    }) as T
  })
  fireEvent.click(screen.getByRole('button', { name: '执行只读操作' }))
  fireEvent.click(await screen.findByRole('button', { name: '归档' }))
  expect((screen.getByLabelText('名称 / 标识') as HTMLInputElement).value).toBe('demo')
  fireEvent.click(screen.getByRole('button', { name: /返回操作目录/ }))
  fireEvent.click(await screen.findByText('restore'))
  expect(screen.getByRole('button', { name: '预览变更' })).toBeTruthy()
})

it('moves an exported snapshot into the import form and restores a created backup by id', async () => {
  mockGet()
  const snapshot = { hermes_version: '0.1.0', skills: [], taps: [{ repo: 'owner/repo', path: 'skills/' }] }
  const post = vi.spyOn(api, 'post').mockImplementation(async <T,>(path: string, body: unknown) => {
    const request = body as SkillRequest
    return (path.endsWith('/preview')
      ? previewed(request)
      : completed(request, { success: true, snapshot })) as T
  })
  mount()
  await open('hub-snapshot-export')
  fireEvent.click(screen.getByRole('button', { name: '执行只读操作' }))
  fireEvent.click(await screen.findByRole('button', { name: '载入导入表单' }))
  const snapshotInput = screen.getByLabelText('快照 JSON') as HTMLTextAreaElement
  expect(JSON.parse(snapshotInput.value)).toEqual(snapshot)
  fireEvent.click(screen.getByRole('button', { name: '预览变更' }))
  await screen.findByRole('button', { name: '确认执行' })
  expect(post.mock.calls.at(-1)?.[1]).toMatchObject({ operation: 'hub-snapshot-import', arguments: { snapshot } })

  cleanup()
  cache.clear()
  mockGet()
  post.mockImplementation(async <T,>(path: string, body: unknown) => {
    const request = body as SkillRequest
    return (path.endsWith('/preview')
      ? previewed(request)
      : completed(request, { success: true, path: 'C:\\backups\\2026-12-16T00-00-00' })) as T
  })
  mount()
  await open('backup')
  fireEvent.click(screen.getByRole('button', { name: '预览变更' }))
  await screen.findByRole('button', { name: '确认执行' })
  fireEvent.click(screen.getByLabelText(/我已核对目标参数/))
  fireEvent.click(screen.getByRole('button', { name: '确认执行' }))
  fireEvent.click(await screen.findByRole('button', { name: '恢复此备份' }))
  expect((screen.getByLabelText('名称 / 标识') as HTMLInputElement).value).toBe('2026-12-16T00-00-00')
})

it('shows revoked or rejected confirmations as failures rather than success', async () => {
  mockGet()
  const post = vi.spyOn(api, 'post').mockImplementation(async <T,>(path: string, body: unknown) => {
    const request = body as SkillRequest
    return (path.endsWith('/preview')
      ? previewed(request)
      : {
          requestId: request.requestId,
          operation: request.operation,
          status: 'rejected',
          error: '写入策略已撤权，旧确认不能使用。',
        }) as T
  })
  mount()
  await open('pin')
  fill('名称 / 标识', 'demo')
  fireEvent.click(screen.getByRole('button', { name: '预览变更' }))
  await screen.findByRole('button', { name: '确认执行' })
  fireEvent.click(screen.getByLabelText(/我已核对目标参数/))
  fireEvent.click(screen.getByRole('button', { name: '确认执行' }))
  expect(await screen.findByText(/回执 rejected/)).toBeTruthy()
  expect(screen.getByText(/写入策略已撤权/)).toBeTruthy()
  expect(document.querySelector('.skill-operation-detail .positive')).toBeNull()
})

it('keeps search local until explicit online submission and blocks online in local-only mode', async () => {
  mockGet()
  const post = vi.spyOn(api, 'post').mockImplementation(async <T,>(_path: string, body: unknown) => {
    return completed(body as SkillRequest, { success: true, results: [] }) as T
  })
  mount()
  await open('hub-search')
  fill('检索词', '访谈')
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '执行只读操作' }))
  await screen.findByText(/回执 completed/)
  expect(post.mock.calls[0][1]).toMatchObject({ operation: 'hub-search', arguments: { query: '访谈', online: false } })

  cleanup()
  cache.clear()
  mockGet()
  mount({ localOnly: true })
  await open('hub-search')
  fill('检索词', '私密访谈')
  const online = screen.getByLabelText(/主动在线搜索/) as HTMLInputElement
  expect(online.checked).toBe(false)
  expect(online.disabled).toBe(true)
  fireEvent.click(screen.getByRole('button', { name: '执行只读操作' }))
  await screen.findByText(/回执 completed/)
  expect(post.mock.calls.at(-1)?.[1]).toMatchObject({
    operation: 'hub-search',
    arguments: { query: '私密访谈', online: false },
  })
})

it('requires and displays the exact remote origin before an external write', async () => {
  mockGet()
  const origin = 'https://sync.example.test/misaka'
  const post = vi.spyOn(api, 'post').mockImplementation(async <T,>(path: string, body: unknown) => {
    const request = body as SkillRequest
    return (path.endsWith('/preview')
      ? previewed(request, origin)
      : completed(request, { success: true })) as T
  })
  mount()
  await open('sync-push')
  fireEvent.click(screen.getByRole('button', { name: '预览变更' }))
  expect(await screen.findByText('请填写并核对精确远端 origin。')).toBeTruthy()
  expect(post).not.toHaveBeenCalled()
  fill('精确远端 origin', origin)
  fireEvent.click(screen.getByRole('button', { name: '预览变更' }))
  await screen.findByRole('button', { name: '确认执行' })
  expect(screen.getByText(origin)).toBeTruthy()
  fireEvent.click(screen.getByLabelText(/我已核对精确远端来源/))
  fireEvent.click(screen.getByRole('button', { name: '确认执行' }))
  await screen.findByText(/回执 completed/)
  expect(post.mock.calls.at(-1)?.[1]).toMatchObject({
    operation: 'sync-push',
    arguments: { remote_origin: origin },
  })
})

it('shows the exact device target before confirming a device sync change', async () => {
  mockGet()
  const post = vi.spyOn(api, 'post').mockImplementation(async <T,>(path: string, body: unknown) => {
    const request = body as SkillRequest
    return (path.endsWith('/preview')
      ? previewed(request)
      : completed(request, { success: true })) as T
  })
  mount()
  await open('sync-device')
  fill('名称 / 标识', 'desk-a')
  fireEvent.click(screen.getByRole('button', { name: '预览变更' }))
  await screen.findByRole('button', { name: '确认执行' })
  expect(screen.getByText(/desk-a/)).toBeTruthy()
  expect(screen.getAllByText('configured-sync-service').length).toBeGreaterThan(0)
  fireEvent.click(screen.getByLabelText(/我已核对目标参数/))
  fireEvent.click(screen.getByRole('button', { name: '确认执行' }))
  await screen.findByText(/回执 completed/)
  expect(post.mock.calls.at(-1)?.[1]).toMatchObject({
    operation: 'sync-device',
    arguments: { name: 'desk-a' },
  })
})

it('scopes every request to the selected workspace and never accepts a role argument', async () => {
  const get = mockGet({ ...catalog(), scope: { workspaceId: 'a', role: 'last_order', storage: 'core-role-skills' } })
  const post = vi.spyOn(api, 'post').mockImplementation(async <T,>(_path: string, body: unknown) => {
    return previewed(body as SkillRequest) as T
  })
  mount({ w: 'a' })
  expect(await screen.findByText('last_order')).toBeTruthy()
  await open('pin')
  fill('名称 / 标识', 'demo')
  fireEvent.click(screen.getByRole('button', { name: '预览变更' }))
  await screen.findByRole('button', { name: '确认执行' })
  expect(get.mock.calls[0][0]).toBe('/workspaces/a/skills')
  expect(post.mock.calls[0][0]).toBe('/workspaces/a/skills/preview')
  expect((post.mock.calls[0][1] as SkillRequest).arguments).not.toHaveProperty('role')
  expect(screen.queryByLabelText('角色')).toBeNull()
})

it('localizes operation names, support states, execution modes and parameter labels in English and Japanese', async () => {
  mockGet()
  chooseLanguage('en')
  mount()
  expect(await screen.findByText(/57 items · 54 Support · 2 Partial · 1 restricted/)).toBeTruthy()
  expect(screen.getByText('Adopt skill')).toBeTruthy()
  expect(screen.getAllByText('Supported').length).toBeGreaterThan(0)
  expect(screen.getAllByText('Partial support').length).toBeGreaterThan(0)
  expect(screen.getAllByText('Read-only').length).toBeGreaterThan(0)
  expect(screen.getAllByText('Preview → confirm → execute').length).toBeGreaterThan(0)
  await open('pin')
  expect(screen.getByRole('button', { name: 'Back to operation catalog' })).toBeTruthy()
  expect(screen.getByLabelText('Name / identifier')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Preview change' }))
  expect(await screen.findByText('Enter Name / identifier.')).toBeTruthy()

  cleanup()
  cache.clear()
  vi.restoreAllMocks()
  mockGet()
  chooseLanguage('ja')
  mount()
  expect(await screen.findByText(/57 件 · 54 対応 · 2 一部 · 1 制限/)).toBeTruthy()
  expect(screen.getByText('スキルを採用')).toBeTruthy()
  expect(screen.getAllByText('対応済み').length).toBeGreaterThan(0)
  expect(screen.getAllByText('一部対応').length).toBeGreaterThan(0)
  expect(screen.getAllByText('プレビュー → 確認 → 実行').length).toBeGreaterThan(0)
  await open('pin')
  expect(screen.getByRole('button', { name: '操作カタログに戻る' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '変更をプレビュー' }))
  expect(await screen.findByText('名前 / 識別子を入力してください。')).toBeTruthy()
})

it('localizes validation errors for remote origin and local-only online search', async () => {
  mockGet()
  chooseLanguage('en')
  mount()
  await open('sync-push')
  fireEvent.click(screen.getByRole('button', { name: 'Preview change' }))
  expect(await screen.findByText('Enter and verify the exact remote origin.')).toBeTruthy()
  fill('Exact remote origin', 'ftp://example.test')
  fireEvent.click(screen.getByRole('button', { name: 'Preview change' }))
  expect(
    await screen.findByText(
      'Remote origin must be an HTTP(S) URL without credentials, query parameters or fragments.',
    ),
  ).toBeTruthy()
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
  mockGet()
  chooseLanguage('ja')
  mount({ localOnly: true })
  await open('hub-search')
  fill('検索語', 'interview')
  expect(screen.getByLabelText(/オンライン検索を明示的に実行/)).toBeTruthy()
})
