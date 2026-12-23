// @vitest-environment jsdom
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { LcmCenter } from './LcmCenter'
import { ServiceError, api, cache, paths, type Setup } from './api'
import { chooseLanguage } from './locale'
import type { LcmOperation, LcmPlan, LcmReceipt, LcmTraceResponse, LcmUsageResponse } from './lcm'

const setup: Setup = {
  configured: true,
  provider: 'local',
  model: 'model',
  coordinatorModel: 'local/model',
  sisters: [],
  providers: [{ id: 'local', name: 'Local', models: ['model'], hasCredential: true }],
}

const operations: LcmOperation[] = [
  {
    id: 'lcm.doctor',
    description: 'Read LCM health.',
    effect: 'read',
    permission: 'paired-session',
    requiresConfirmation: false,
    requiresSession: false,
    executable: true,
    modelCalls: 'none',
    backup: 'none',
    restore: 'none',
    parameters: { type: 'object', properties: {} },
  },
  {
    id: 'lcm.backup',
    description: 'Create a timestamped LCM backup.',
    effect: 'write',
    permission: 'paired-session+confirmation',
    requiresConfirmation: true,
    requiresSession: false,
    executable: true,
    modelCalls: 'none',
    backup: 'the backup is the artifact',
    restore: 'stop LCM and restore the reported .sqlite3 file',
    parameters: { type: 'object', properties: {} },
  },
  {
    id: 'lcm.embed.warmup',
    description: 'Probe the embedding provider.',
    effect: 'write',
    permission: 'paired-session+confirmation',
    requiresConfirmation: true,
    requiresSession: false,
    executable: true,
    modelCalls: 'on-execute',
    backup: 'optional lcm.backup',
    restore: 'restore an optional backup and rerun warmup',
    parameters: { type: 'object', properties: {} },
  },
  {
    id: 'lcm.rotate',
    description: 'Rotate the selected session.',
    effect: 'write',
    permission: 'paired-session+confirmation',
    requiresConfirmation: true,
    requiresSession: true,
    executable: true,
    modelCalls: 'none',
    backup: 'automatic rolling rotate-latest SQLite backup',
    restore: 'restore the rolling backup with LCM stopped',
    parameters: { type: 'object', properties: {} },
  },
]

const plan: LcmPlan = {
  requestId: 'request-1',
  operation: 'lcm.backup',
  workspaceId: 'workspace-1',
  status: 'preview',
  readOnly: false,
  executable: true,
  permission: 'paired-session+confirmation',
  requiresConfirmation: true,
  modelCalls: 'none',
  calls: 0,
  target: 'C:\\private\\lcm.sqlite3',
  impact: 'Creates a backup.',
  backup: 'the backup is the artifact',
  restore: 'stop LCM and restore the reported .sqlite3 file',
  data: { databasePath: 'C:\\private\\lcm.sqlite3', databaseExists: true },
  planDigest: 'digest-1',
  confirmation: 'confirmation-1',
}

const receipt: LcmReceipt = {
  requestId: 'request-1',
  operation: 'lcm.backup',
  workspaceId: 'workspace-1',
  status: 'completed',
  backupPath: 'C:\\private\\backups\\lcm-backup.sqlite3',
  data: { backup_path: 'C:\\private\\backups\\lcm-backup.sqlite3', ok: true },
}

const usage: LcmUsageResponse = {
  sessionId: 'session-1',
  workspaceId: 'workspace-1',
  recording: 'present',
  usage: {
    requests: 1,
    sent_input_tokens: 12,
    cache_miss_tokens: 6,
    reasoning_tokens: 3,
    reasoning_missing: 0,
    retrieval: { hits: 2, misses: 1, errors: 0 },
    citations: { citations: 4, lcm_citations: 1, page_citations: 3 },
    compression: { source_tokens: 20 },
    provider_confirmed: {
      requests: 1,
      priced_requests: 0,
      unpriced_requests: 1,
      estimated_cost_usd: null,
      receipts: [
        {
          request_id: 'request-1',
          purpose: 'main',
          status: 'reported',
          tokens: { input: 4, output: 5, cache_read: 6, cache_write: 2, total: 17 },
          sent_input: 12,
          cache_miss: 6,
          reasoning: 3,
          estimated_cost_usd: null,
        },
      ],
    },
  },
  contextRequests: [],
  contextUsage: [],
  usageTrace: { requests: 1 },
}
const trace: LcmTraceResponse = {
  recording: 'present',
  context_requests: [
    {
      request_id: 'request-1',
      coverage: 'sdk_params',
      http_attempts: 1,
      usage: usage.usage.provider_confirmed?.receipts?.[0],
    },
  ],
}

let receiptResult: LcmReceipt = { requestId: 'request-1', status: 'unknown' }
let catalogError: unknown
let usageError: unknown

beforeEach(() => {
  receiptResult = { requestId: 'request-1', status: 'unknown' }
  catalogError = undefined
  usageError = undefined
  vi.spyOn(api, 'get').mockImplementation(async (path) => {
    if (path.startsWith('/lcm/operations')) {
      if (catalogError) throw catalogError
      return { operations, capabilities: ['lcm'] }
    }
    if (path === paths.sessions('workspace-1'))
      return { sessions: [{ id: 'session-1', workspaceId: 'workspace-1', title: '测试会话' }] }
    if (path.startsWith('/lcm/receipts/')) return receiptResult
    if (path.startsWith('/lcm/usage')) {
      if (usageError) throw usageError
      return usage
    }
    if (path.startsWith('/lcm/trace')) return trace
    throw Error('unexpected ' + path)
  })
})
afterEach(() => {
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
  sessionStorage.clear()
  chooseLanguage('system')
})

function open(props: Partial<Parameters<typeof LcmCenter>[0]> = {}) {
  return render(
    <QueryClientProvider client={cache}>
      <LcmCenter workspaceId="workspace-1" setup={setup} available online {...props} />
    </QueryClientProvider>,
  )
}
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole('button', { name }))
const selectOperation = async (name: RegExp) => {
  fireEvent.click(await screen.findByRole('button', { name }))
  await screen.findByRole('button', { name: /预览变更|Preview change|変更をプレビュー/ })
}

describe('LCM operation catalog and confirmation', () => {
  it('shows the catalog with permission, confirmation, session, model, backup and restore facts', async () => {
    open()
    await selectOperation(/创建 LCM 备份/)
    expect(screen.getByText('当前项目的 LCM 数据库与索引')).toBeTruthy()
    expect(screen.getByText('已配对的桌面会话 · 逐次确认')).toBeTruthy()
    expect(screen.getByText('每次变更都要预览并确认')).toBeTruthy()
    expect(screen.getByText('不依赖会话')).toBeTruthy()
    expect(screen.getByText('不调用模型')).toBeTruthy()
    expect(screen.getByText('the backup is the artifact')).toBeTruthy()
    expect(screen.getByText('stop LCM and restore the reported .sqlite3 file')).toBeTruthy()
    expect(screen.queryByText(/C:\\private/)).toBeNull()
  })

  it('requires a session before a session-bound operation can be previewed', async () => {
    open()
    await selectOperation(/轮转所选会话/)
    expect((screen.getByRole('button', { name: '预览变更' }) as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByText('此操作需要先选择会话。')).toBeTruthy()
    fireEvent.change(screen.getByLabelText('LCM 会话'), { target: { value: 'session-1' } })
    await waitFor(() =>
      expect((screen.getByRole('button', { name: '预览变更' }) as HTMLButtonElement).disabled).toBe(false),
    )
  })

  it('runs read-only operations directly without execute', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValue({
      ...plan,
      operation: 'lcm.doctor',
      status: 'completed',
      readOnly: true,
      requiresConfirmation: false,
      data: { databaseExists: true, overall: 'ready' },
    })
    open()
    await screen.findByRole('button', { name: '运行只读检查' })
    click('运行只读检查')
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
    expect(post.mock.calls[0][0]).toBe('/lcm/preview')
    expect(post.mock.calls[0][1]).toEqual({
      requestId: expect.any(String),
      workspaceId: 'workspace-1',
      operation: 'lcm.doctor',
      parameters: {},
    })
    expect(await screen.findByText('检查结果')).toBeTruthy()
    expect(screen.getByText('ready')).toBeTruthy()
    expect(post.mock.calls.some(([path]) => path === '/lcm/execute')).toBe(false)
  })

  it('previews, requires an explicit acknowledgement, then executes the same request', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValueOnce(plan).mockResolvedValueOnce(receipt)
    open()
    await selectOperation(/创建 LCM 备份/)
    click('预览变更')
    await screen.findByText('确认本次变更')
    const confirm = screen.getByRole('button', { name: '确认执行' }) as HTMLButtonElement
    expect(confirm.disabled).toBe(true)
    expect(post).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByLabelText('我已核对目标、影响、备份与恢复方式'))
    expect(confirm.disabled).toBe(false)
    click('确认执行')
    await screen.findByText('回执 · 已完成')
    expect(post).toHaveBeenCalledTimes(2)
    const previewBody = post.mock.calls[0][1] as { requestId: string }
    expect(post.mock.calls[1]).toEqual([
      '/lcm/execute',
      { ...previewBody, requestId: previewBody.requestId, confirmation: 'confirmation-1' },
    ])
    expect(screen.getByText(/备份文件名：lcm-backup\.sqlite3/)).toBeTruthy()
    expect(screen.queryByText(/C:\\private/)).toBeNull()
  })
})

describe('LCM receipt safety', () => {
  it('does not replay a same-id conflict', async () => {
    const post = vi
      .spyOn(api, 'post')
      .mockResolvedValueOnce(plan)
      .mockRejectedValueOnce(new ServiceError(409, '请求编号已用于其他操作。'))
    open()
    await selectOperation(/创建 LCM 备份/)
    click('预览变更')
    await screen.findByText('确认本次变更')
    fireEvent.click(screen.getByLabelText('我已核对目标、影响、备份与恢复方式'))
    click('确认执行')
    await screen.findByText(/请求编号冲突，未重发/)
    expect(post).toHaveBeenCalledTimes(2)
    expect(post.mock.calls.filter(([path]) => path === '/lcm/execute')).toHaveLength(1)
  })

  it('keeps unknown results pending and only looks up the original receipt', async () => {
    const post = vi
      .spyOn(api, 'post')
      .mockResolvedValueOnce(plan)
      .mockResolvedValueOnce({ ...receipt, status: 'unknown' })
    open()
    await selectOperation(/创建 LCM 备份/)
    click('预览变更')
    await screen.findByText('确认本次变更')
    fireEvent.click(screen.getByLabelText('我已核对目标、影响、备份与恢复方式'))
    click('确认执行')
    await screen.findByText(/结果未知，未自动重发/)
    expect(post).toHaveBeenCalledTimes(2)
    click('回查回执')
    await screen.findByText(/回执仍为未知/)
    receiptResult = receipt
    click('回查回执')
    await screen.findByText('回执 · 已完成')
    expect(post).toHaveBeenCalledTimes(2)
    expect(screen.getByText(/已回查到原回执/)).toBeTruthy()
  })
})

describe('LCM usage and availability', () => {
  it('shows usage subsets and unknown cost without inventing zero', async () => {
    open()
    fireEvent.click(screen.getByRole('tab', { name: '用量与 trace' }))
    await screen.findByRole('option', { name: '测试会话' })
    fireEvent.change(screen.getByLabelText('LCM 会话'), { target: { value: 'session-1' } })
    await waitFor(() =>
      expect((screen.getByRole('button', { name: '读取用量与 trace' }) as HTMLButtonElement).disabled).toBe(
        false,
      ),
    )
    click('读取用量与 trace')
    await screen.findByLabelText('LCM 用量指标')
    const metrics = screen.getByLabelText('LCM 用量指标')
    expect(metrics.textContent).toContain('发送输入12')
    expect(metrics.textContent).toContain('缓存读取6')
    expect(metrics.textContent).toContain('缓存写入2')
    expect(metrics.textContent).toContain('输出5')
    expect(metrics.textContent).toContain('推理3')
    expect(metrics.textContent).toContain('费用未知')
    expect(metrics.textContent).not.toContain('$0.0000')
    expect(screen.getByText('request-1')).toBeTruthy()
  })

  it('disables operations offline and explains why', async () => {
    open({ online: false })
    expect(screen.getByText(/当前离线或正在重连/)).toBeTruthy()
    await waitFor(() => expect(screen.queryByRole('button', { name: '预览变更' })).toBeNull())
    expect(screen.queryByRole('button', { name: '运行只读检查' })).toBeNull()
  })

  it('disables model-calling operations under local-only privacy', async () => {
    open({ localOnly: true })
    await selectOperation(/预热嵌入模型/)
    expect((screen.getByRole('button', { name: '预览变更' }) as HTMLButtonElement).disabled).toBe(true)
    expect(screen.getByText(/仅本机阅读已开启/)).toBeTruthy()
  })

  it('disables the console when the paired role is rejected', async () => {
    catalogError = new ServiceError(403, '此操作仅限已配对的桌面会话。')
    open()
    await screen.findByText(/当前凭据的角色权限不足/)
    expect(screen.queryByRole('button', { name: '预览变更' })).toBeNull()
  })

  it('surfaces usage permission failures without falling back to zero', async () => {
    usageError = new ServiceError(403, '此操作仅限已配对的桌面会话。')
    open()
    fireEvent.click(screen.getByRole('tab', { name: '用量与 trace' }))
    await screen.findByRole('option', { name: '测试会话' })
    fireEvent.change(screen.getByLabelText('LCM 会话'), { target: { value: 'session-1' } })
    await waitFor(() =>
      expect((screen.getByRole('button', { name: '读取用量与 trace' }) as HTMLButtonElement).disabled).toBe(
        false,
      ),
    )
    click('读取用量与 trace')
    await screen.findByText(/当前凭据的角色权限不足/)
    expect(screen.queryByLabelText('LCM 用量指标')).toBeNull()
  })
})

describe('LCM tri-language labels', () => {
  it('localizes operation names, facts, disabled reasons and usage metrics in English', async () => {
    chooseLanguage('en')
    open()
    await selectOperation(/Create LCM backup/)
    expect(screen.getByText("Current project's LCM database and index")).toBeTruthy()
    expect(screen.getByText('Paired desktop session · Per-change confirmation')).toBeTruthy()
    expect(screen.getByText('No model calls')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Preview change' })).toBeTruthy()
    await selectOperation(/Rotate selected session/)
    expect(screen.getByText('Select a session before using this operation.')).toBeTruthy()
    expect((screen.getByRole('button', { name: 'Preview change' }) as HTMLButtonElement).disabled).toBe(true)
    fireEvent.click(screen.getByRole('tab', { name: 'Usage and trace' }))
    await screen.findByRole('option', { name: '测试会话' })
    fireEvent.change(screen.getByLabelText('LCM session'), { target: { value: 'session-1' } })
    await waitFor(() =>
      expect((screen.getByRole('button', { name: 'Load usage and trace' }) as HTMLButtonElement).disabled).toBe(
        false,
      ),
    )
    click('Load usage and trace')
    await screen.findByLabelText('LCM usage metrics')
    const metrics = screen.getByLabelText('LCM usage metrics')
    expect(metrics.textContent).toContain('Cache read')
    expect(metrics.textContent).toContain('Cache write')
    expect(metrics.textContent).toContain('Reasoning')
    expect(metrics.textContent).toContain('Unknown')
  })

  it('localizes disabled reasons and commands in Japanese', async () => {
    chooseLanguage('ja')
    open({ localOnly: true })
    await selectOperation(/埋め込みモデルをウォームアップ/)
    expect(
      screen.getByText('ローカル専用閲覧が有効なため、モデルを呼び出す可能性がある LCM 操作は無効のままです。'),
    ).toBeTruthy()
    expect((screen.getByRole('button', { name: '変更をプレビュー' }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('localizes offline and session disabled reasons in English and Japanese', async () => {
    chooseLanguage('en')
    open({ online: false })
    expect(
      screen.getByText('Currently offline or reconnecting; operations and usage reads are disabled.'),
    ).toBeTruthy()
    cleanup()
    cache.clear()
    chooseLanguage('ja')
    open()
    await selectOperation(/選択したセッションをローテート/)
    expect(screen.getByText('この操作を使う前にセッションを選択してください。')).toBeTruthy()
  })
})
