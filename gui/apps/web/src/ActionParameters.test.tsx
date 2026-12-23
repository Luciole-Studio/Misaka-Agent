// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, ServiceError, type Action, type Session, type Setup } from './api'
import { ActionParameters } from './ActionParameters'
import { chooseLanguage } from './locale'

const action: Action = {
  id: 'session.compact',
  alias: 'compact',
  labels: { 'zh-CN': '手动压缩上下文', ja: 'コンテキストを要約', en: 'Compact context' },
  effect: 'session',
  contractVersion: 1,
  parameters: [
    {
      name: 'summary',
      type: 'string',
      required: true,
      default: '',
      options: null,
      descriptionKey: 'actions.session.compact.parameters.summary.description',
      maxLength: 12000,
    },
  ],
  modelPolicy: {
    requiresModel: false,
    allowedModels: 'none',
    allowModelOverride: false,
    allowReasoningOverride: false,
    allowContextWindowOverride: false,
    allowMaxOutputOverride: false,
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
  guiPath: '/compact',
  execution: {
    mode: 'native',
    preview: '/api/v1/actions/preview',
    execute: '/api/v1/actions/execute',
    handler: 'session',
    sideEffects: 'session-write',
    writes: true,
    eventKind: 'session',
    delegateRoute: null,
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
const session: Session = {
  id: 'session-1',
  workspaceId: 'workspace-1',
  title: '测试对话',
  ownerInstanceId: 'owner-1',
  revision: 7,
  state: 'idle',
  allowedActions: [],
  messages: [],
}

beforeEach(() => {
  chooseLanguage('zh-CN')
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

function renderAction(overrides: Partial<Parameters<typeof ActionParameters>[0]> = {}) {
  const onNative = vi.fn()
  const onClient = vi.fn()
  render(
    <ActionParameters
      action={action}
      workspaceId="workspace-1"
      session={session}
      onClose={vi.fn()}
      onClient={onClient}
      onNative={onNative}
      {...overrides}
    />,
  )
  return { onNative, onClient }
}

function previewResponse(body: unknown) {
  const packet = body as { requestId: string; parameters: Record<string, unknown> }
  return {
    requestId: packet.requestId,
    action: action.id,
    contractVersion: 1,
    parameters: packet.parameters,
    calls: 0,
    executionPlan: {
      mode: 'native',
      handler: 'session',
      steps: ['validate-session', 'check-owner-and-revision', 'apply-confirmed-change'],
      sideEffects: 'session-write',
      delegateRoute: null,
      guiPath: '/compact',
    },
    cost: action.cost,
    permission: action.permission,
    recipient: action.recipient,
    guiPath: '/compact',
    confirmationDigest: 'a'.repeat(64),
    confirmation: 'b'.repeat(64),
  }
}

describe('ActionParameters', () => {
  it('opens with zero calls, preserves input and sends the exact preview confirmation to execute', async () => {
    const post = vi.spyOn(api, 'post').mockImplementation(async (_path, body) => {
      if (_path === '/actions/preview') return previewResponse(body) as never
      return {
        requestId: (body as { requestId: string }).requestId,
        status: 'completed',
        sessionId: session.id,
      } as never
    })
    const { onNative } = renderAction()
    expect(post).not.toHaveBeenCalled()
    fireEvent.change(screen.getByLabelText('摘要'), { target: { value: '保留水灾与赈济结论。' } })
    fireEvent.click(screen.getByRole('button', { name: '预览动作' }))
    await screen.findByText('b'.repeat(64))
    const preview = post.mock.calls[0][1] as {
      requestId: string
      parameters: { summary: string }
      revision: number
    }
    expect(preview).toMatchObject({
      action: 'session.compact',
      workspaceId: 'workspace-1',
      sessionId: 'session-1',
      ownerInstanceId: 'owner-1',
      revision: 7,
      parameters: { summary: '保留水灾与赈济结论。' },
    })
    fireEvent.click(screen.getByRole('button', { name: '确认执行' }))
    await screen.findByText('本机操作已完成。')
    expect(post.mock.calls[1]).toEqual(['/actions/execute', { ...preview, confirmation: 'b'.repeat(64) }])
    expect(onNative).toHaveBeenCalledOnce()
  })

  it('does not turn an unavailable setup into a slash model', async () => {
    const modelAction: Action = {
      ...action,
      id: 'read',
      parameters: [
        {
          name: 'model',
          type: 'string',
          required: false,
          default: null,
          options: null,
          descriptionKey: 'model',
        },
      ],
    }
    const post = vi
      .spyOn(api, 'post')
      .mockResolvedValue(previewResponse({ requestId: 'read', parameters: { model: null } }) as never)
    renderAction({
      action: modelAction,
      setup: {
        configured: false,
        provider: '',
        model: '',
        providers: [],
        sisters: [],
        coordinatorModel: '',
      } as Setup,
    })
    fireEvent.click(screen.getByRole('button', { name: '预览动作' }))
    await screen.findByText('b'.repeat(64))
    expect(post.mock.calls[0][1]).toMatchObject({ parameters: { model: null } })
  })

  it('locks duplicate submits and inspects the original receipt instead of executing again', async () => {
    const post = vi.spyOn(api, 'post').mockImplementation(async (path, body) => {
      if (path === '/actions/preview') return previewResponse(body) as never
      return {
        requestId: (body as { requestId: string }).requestId,
        status: 'completed',
        sessionId: session.id,
      } as never
    })
    const get = vi
      .spyOn(api, 'get')
      .mockResolvedValue({ requestId: 'original', status: 'completed' } as never)
    renderAction()
    fireEvent.change(screen.getByLabelText('摘要'), { target: { value: '保留结论' } })
    fireEvent.click(screen.getByRole('button', { name: '预览动作' }))
    await screen.findByText('b'.repeat(64))
    const confirm = screen.getByRole('button', { name: '确认执行' })
    fireEvent.click(confirm)
    fireEvent.click(confirm)
    await screen.findByText('本机操作已完成。')
    expect(post).toHaveBeenCalledTimes(2)
    fireEvent.click(screen.getByRole('button', { name: '核对原回执' }))
    await waitFor(() => expect(get).toHaveBeenCalledOnce())
    expect(String(get.mock.calls[0][0])).toMatch(/^\/receipts\//)
    expect(post).toHaveBeenCalledTimes(2)
  })

  it('reports same-id conflicts and stale revisions without retrying', async () => {
    const post = vi.spyOn(api, 'post').mockImplementation(async (path, body) => {
      if (path === '/actions/preview') return previewResponse(body) as never
      throw new ServiceError(409, '请求编号已用于其他操作。')
    })
    renderAction()
    fireEvent.change(screen.getByLabelText('摘要'), { target: { value: '保留结论' } })
    fireEvent.click(screen.getByRole('button', { name: '预览动作' }))
    await screen.findByText('b'.repeat(64))
    fireEvent.click(screen.getByRole('button', { name: '确认执行' }))
    expect(await screen.findByText(/请求编号已用于其他内容/)).toBeTruthy()
    expect(post).toHaveBeenCalledTimes(2)

    cleanup()
    post.mockImplementation(async (path, body) => {
      if (path === '/actions/preview') return previewResponse(body) as never
      throw new ServiceError(409, '会话已变更，请刷新。')
    })
    renderAction()
    fireEvent.change(screen.getByLabelText('摘要'), { target: { value: '保留结论' } })
    fireEvent.click(screen.getByRole('button', { name: '预览动作' }))
    await screen.findByText('b'.repeat(64))
    fireEvent.click(screen.getByRole('button', { name: '确认执行' }))
    expect(await screen.findByText(/会话、 revision 或确认已变化/)).toBeTruthy()
    expect(post).toHaveBeenCalledTimes(4)
  })

  it('keeps an unknown delivery pending and only reads its receipt on request', async () => {
    const post = vi.spyOn(api, 'post').mockImplementation(async (path, body) => {
      if (path === '/actions/preview') return previewResponse(body) as never
      throw new TypeError('Failed to fetch')
    })
    const get = vi.spyOn(api, 'get').mockResolvedValue({ requestId: 'unknown', status: 'unknown' } as never)
    renderAction()
    fireEvent.change(screen.getByLabelText('摘要'), { target: { value: '保留结论' } })
    fireEvent.click(screen.getByRole('button', { name: '预览动作' }))
    await screen.findByText('b'.repeat(64))
    fireEvent.click(screen.getByRole('button', { name: '确认执行' }))
    expect(await screen.findByText(/提交结果待核对/)).toBeTruthy()
    expect(post).toHaveBeenCalledTimes(2)
    expect(get).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '核对原回执' }))
    expect(await screen.findByText(/未找到已确认回执/)).toBeTruthy()
    expect(post).toHaveBeenCalledTimes(2)
  })

  it('uses the catalog labels and localized parameter labels in all three languages', async () => {
    renderAction()
    expect(screen.getByRole('dialog', { name: '手动压缩上下文' })).toBeTruthy()
    expect(screen.getByLabelText('摘要')).toBeTruthy()
    cleanup()
    chooseLanguage('ja')
    renderAction()
    expect(screen.getByRole('dialog', { name: 'コンテキストを要約' })).toBeTruthy()
    expect(screen.getByLabelText('要約')).toBeTruthy()
    cleanup()
    chooseLanguage('en')
    renderAction()
    expect(screen.getByRole('dialog', { name: 'Compact context' })).toBeTruthy()
    expect(screen.getByLabelText('Summary')).toBeTruthy()
  })

  it('sends every declared parameter type without silently dropping defaults or list items', async () => {
    const typedAction: Action = {
      ...action,
      id: 'test.typed',
      parameters: [
        {
          name: 'text',
          type: 'string',
          required: true,
          default: '',
          options: null,
          descriptionKey: 'text',
          maxLength: 100,
        },
        {
          name: 'count',
          type: 'integer',
          required: false,
          default: 1,
          options: null,
          descriptionKey: 'count',
          minimum: 1,
          maximum: 4,
        },
        {
          name: 'enabled',
          type: 'boolean',
          required: false,
          default: false,
          options: null,
          descriptionKey: 'enabled',
        },
        {
          name: 'member',
          type: 'identifier',
          required: false,
          default: null,
          options: null,
          descriptionKey: 'member',
        },
        {
          name: 'tags',
          type: 'string[]',
          required: false,
          default: ['base'],
          options: null,
          descriptionKey: 'tags',
          maxItems: 4,
        },
        {
          name: 'sourceIds',
          type: 'identifier[]',
          required: false,
          default: [],
          options: null,
          descriptionKey: 'sourceIds',
          maxItems: 4,
        },
        {
          name: 'generationSettings',
          type: 'settings',
          required: false,
          default: {},
          options: null,
          descriptionKey: 'generationSettings',
        },
        {
          name: 'mode',
          type: 'string',
          required: false,
          default: 'auto',
          options: ['auto', 'deep'],
          descriptionKey: 'mode',
        },
      ],
    }
    const post = vi
      .spyOn(api, 'post')
      .mockResolvedValue(previewResponse({ requestId: 'typed', parameters: {} }) as never)
    const setup = {
      provider: 'step5-air',
      model: 'step-5',
      modelCapabilities: {
        'step5-air/step-5': {
          contextWindow: 32768,
          maxOutput: 4096,
          levels: ['low', 'high'],
          endpoint: 'https://example.invalid/v1',
          fingerprint: 'f',
          researchDefault: 'low',
        },
      },
      preferences: { generationSettings: {} },
    } as unknown as Setup
    renderAction({ action: typedAction, text: '初始问题', setup })
    fireEvent.change(screen.getByLabelText('文字'), { target: { value: '保留文字  ' } })
    fireEvent.change(screen.getByLabelText('count'), { target: { value: '3' } })
    fireEvent.click(screen.getByRole('checkbox', { name: /enabled/ }))
    fireEvent.change(screen.getByLabelText('成员'), { target: { value: 'member-1' } })
    fireEvent.change(screen.getByLabelText('tags'), { target: { value: '甲\n乙' } })
    fireEvent.change(screen.getByLabelText('材料编号'), { target: { value: 'source-1\nsource-2' } })
    fireEvent.change(screen.getByLabelText('mode'), { target: { value: 'deep' } })
    fireEvent.click(screen.getByRole('button', { name: '预览动作' }))
    await screen.findByText('b'.repeat(64))
    expect(post.mock.calls[0][1]).toMatchObject({
      action: 'test.typed',
      parameters: {
        text: '保留文字  ',
        count: 3,
        enabled: true,
        member: 'member-1',
        tags: ['甲', '乙'],
        sourceIds: ['source-1', 'source-2'],
        generationSettings: {},
        mode: 'deep',
      },
    })
  })

  it('does not treat a client action receipt as completion of the delegated write', async () => {
    const clientAction: Action = {
      ...action,
      id: 'feedback',
      alias: 'feedback',
      labels: { 'zh-CN': '反馈与建议', ja: 'フィードバック', en: 'Send feedback' },
      execution: { ...action.execution, mode: 'client', delegateRoute: '/api/v1/workspaces/{id}/feedback' },
      recipient: { kind: 'external', selection: 'approved-service' },
    }
    const post = vi.spyOn(api, 'post').mockImplementation(async (path, body) => {
      if (path === '/actions/preview') return previewResponse(body) as never
      return {
        requestId: (body as { requestId: string }).requestId,
        action: clientAction.id,
        status: 'completed',
        clientRequired: true,
        calls: 0,
        parameters: (body as { parameters: Record<string, unknown> }).parameters,
      } as never
    })
    const onClient = vi.fn().mockReturnValue('已打开反馈草稿；公开发布仍须原有确认。')
    renderAction({ action: clientAction, onClient })
    fireEvent.change(screen.getByLabelText('摘要'), { target: { value: '保留结论' } })
    fireEvent.click(screen.getByRole('button', { name: '预览动作' }))
    await screen.findByText('b'.repeat(64))
    fireEvent.click(screen.getByRole('button', { name: '确认执行' }))
    expect(await screen.findByText('已打开反馈草稿；公开发布仍须原有确认。')).toBeTruthy()
    expect(screen.getByLabelText('生效参数').textContent).toContain('保留结论')
    expect(onClient).toHaveBeenCalledOnce()
    expect(post).toHaveBeenCalledTimes(2)
  })

  it('shows the per-action hint for doc.verify, session.tree, session.fork and the generic hint otherwise', () => {
    const verify: Action = { ...action, id: 'doc.verify', alias: 'verify' }
    renderAction({ action: verify })
    expect(
      screen.getByText('仅在当前选中的材料中逐字查找，结果用于定位，证据关系由作者判断。'),
    ).toBeTruthy()
    cleanup()
    chooseLanguage('en')
    renderAction({ action: verify })
    expect(
      screen.getByText(
        'Searches only the currently selected materials for exact matches. Results are for locating passages; evidence relationships are up to the author.',
      ),
    ).toBeTruthy()
    cleanup()
    chooseLanguage('ja')
    renderAction({ action: { ...action, id: 'session.tree', alias: 'tree' } })
    expect(screen.getByText('完了した回答を1つ選び、新しい会話で続けます。')).toBeTruthy()
    cleanup()
    renderAction({ action: { ...action, id: 'session.fork', alias: 'fork' } })
    expect(screen.getByText('現在の分岐と履歴を複製します。質問は再送信されません。')).toBeTruthy()
    cleanup()
    renderAction({ action: { ...action, id: 'appearance', alias: 'theme' } })
    expect(
      screen.getByText(
        'このカードを開いてもモデルは呼び出されません。プレビューはパラメーターの正規化と確認証の発行のみです。',
      ),
    ).toBeTruthy()
  })

  it('shows the localized validation and failure messages in English and Japanese', async () => {
    const post = vi
      .spyOn(api, 'post')
      .mockRejectedValue(new ServiceError(409, '请求编号已用于其他操作。'))
    chooseLanguage('en')
    renderAction()
    fireEvent.change(screen.getByLabelText('Summary'), { target: { value: 'Keep this' } })
    fireEvent.click(screen.getByRole('button', { name: 'Preview action' }))
    expect(
      await screen.findByText(
        'The request ID was already used for different content. Edit and preview again; nothing was resent automatically.',
      ),
    ).toBeTruthy()
    expect(post).toHaveBeenCalledOnce()
    cleanup()
    chooseLanguage('ja')
    const missing: Action = {
      ...action,
      parameters: [{ ...action.parameters[0], required: true, default: null }],
    }
    renderAction({ action: missing, session: undefined })
    expect(screen.getByText('必須パラメータがありません：summary')).toBeTruthy()
    cleanup()
    chooseLanguage('zh-CN')
    renderAction({ action: missing, session: undefined })
    expect(screen.getByText('缺少必填参数：summary')).toBeTruthy()
  })
})
