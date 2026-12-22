// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { ActionCard } from './ActionCard'
import { api, cache, type Action, type ActionCatalog } from './api'
import { chooseLanguage } from './locale'

const session = {
  workspaceId: 'w',
  id: 'session-a',
  title: 'review',
  revision: 1,
  ownerInstanceId: 'instance',
  allowedActions: ['input'],
  state: 'idle',
  messages: [
    { role: 'user', text: 'first question' },
    { role: 'assistant', text: 'first answer' },
  ],
} as const

function contract(id: string, parameters: Action['parameters'], labels: Action['labels']): Action {
  return {
    id,
    alias: id.split('.')[1] || id,
    labels,
    effect: 'session',
    contractVersion: 1,
    parameters,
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
    guiPath: '/' + id,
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
}

const textParameter = (name: string, required: boolean, maxLength: number): Action['parameters'][number] => ({
  name,
  type: 'string',
  required,
  default: '',
  options: null,
  descriptionKey: 'actions.test.parameters.' + name,
  maxLength,
})

const catalog: ActionCatalog = {
  actions: [
    contract('doc.verify', [textParameter('quote', true, 4096)], {
      'zh-CN': '逐字核对引文',
      ja: '引用を逐語確認',
      en: 'Verify quotations',
    }),
    contract('session.compact', [textParameter('summary', true, 12000)], {
      'zh-CN': '确认保留的摘要',
      ja: '要約を確認',
      en: 'Review summary',
    }),
  ],
}

const props = {
  w: 'w',
  session: session as unknown as Parameters<typeof ActionCard>[0]['session'],
  docs: [{ id: 'source-a', name: 'Source A', kind: 'txt', pages: 6, size: 100 }],
  text: 'Original quotation on page 5',
  read: vi.fn(),
  close: vi.fn(),
  markdown: vi.fn(),
  onClient: vi.fn(),
  onFork: vi.fn(),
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
  cache.clear()
  vi.restoreAllMocks()
  localStorage.clear()
  chooseLanguage('system')
})

const cases = [
  {
    action: 'session.export',
    zh: '导出当前可见的对话，可能包含已选文献摘录。请核对内容后分享。',
    en: 'Export the visible conversation, which may include excerpts from selected sources. Review the content before sharing.',
    ja: '表示中の会話を書き出します。選択した資料の抜粋が含まれる場合があります。共有前に内容を確認してください。',
  },
  {
    action: 'doc.verify',
    zh: '仅在当前选中的材料中逐字查找，结果用于定位，证据关系由作者判断。',
    en: 'Searches only the currently selected materials for exact matches. Results are for locating passages; evidence relationships are up to the author.',
    ja: '現在選択中の資料のみを逐語検索します。結果は箇所の特定用で、証拠関係は著者が判断します。',
  },
  {
    action: 'session.compact',
    zh: '仅采用你在这里确认的摘要。保留原会话记录，当前操作不会发送模型请求。',
    en: 'Only the summary you confirm here is used. The original conversation is kept, and this action sends no model request.',
    ja: 'ここで確認した要約のみを使用します。元の会話は保持され、この操作ではモデルへのリクエストを送信しません。',
  },
] as const

it.each(cases)(
  'shows localized privacy copy and preserves drafts across language switches for $action without network writes',
  async ({ action, zh, en, ja }) => {
    const get = vi.spyOn(api, 'get').mockResolvedValue(catalog as never)
    const post = vi.spyOn(api, 'post')
    const file = vi.spyOn(api, 'file')
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    render(
      <QueryClientProvider client={cache}>
        <ActionCard {...props} action={action} />
      </QueryClientProvider>,
    )
    expect(await screen.findByText(zh)).toBeTruthy()
    const draft = action === 'session.export' ? undefined : 'draft text to keep'
    if (draft) {
      const field = screen.getByRole('textbox') as HTMLTextAreaElement
      fireEvent.change(field, { target: { value: draft } })
      expect(field.value).toBe(draft)
    }

    chooseLanguage('en')
    await waitFor(() => expect(screen.getByText(en)).toBeTruthy())
    if (draft) expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(draft)

    chooseLanguage('ja')
    await waitFor(() => expect(screen.getByText(ja)).toBeTruthy())
    if (draft) expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(draft)

    chooseLanguage('zh-CN')
    await waitFor(() => expect(screen.getByText(zh)).toBeTruthy())
    if (draft) expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toBe(draft)

    for (const [path] of get.mock.calls) expect(path).toContain('/actions?')
    expect(post).not.toHaveBeenCalled()
    expect(file).not.toHaveBeenCalled()
    expect(fetchSpy).not.toHaveBeenCalled()
  },
)

it('keeps a neutral title and switches the action state only on explicit clicks', async () => {
  vi.spyOn(api, 'get').mockResolvedValue(catalog as never)
  const onClient = vi.fn()
  const post = vi.spyOn(api, 'post')
  chooseLanguage('en')
  render(
    <QueryClientProvider client={cache}>
      <ActionCard {...props} action="session.compact" onClient={onClient} />
    </QueryClientProvider>,
  )
  expect(await screen.findByRole('dialog', { name: 'Review summary' })).toBeTruthy()
  expect((screen.getByRole('textbox') as HTMLTextAreaElement).value).toContain('first answer')
  chooseLanguage('ja')
  await waitFor(() => expect(screen.getByRole('dialog', { name: '要約を確認' })).toBeTruthy())
  expect(onClient).not.toHaveBeenCalled()
  expect(post).not.toHaveBeenCalled()
})
