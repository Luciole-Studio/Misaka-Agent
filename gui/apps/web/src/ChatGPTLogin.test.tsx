// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api } from './api'
import { chooseLanguage } from './locale'
import { ChatGPTLogin } from './ChatGPTLogin'
import { GenerationFields, generationIssue } from './GenerationControls'

const idle = { state: 'idle', accounts: [], confirmed: false, error: '' }
beforeEach(() => {
  chooseLanguage('en')
  window.misakaDesktop = {
    openAuthorization: vi.fn().mockResolvedValue(undefined),
  } as unknown as Window['misakaDesktop']
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  delete window.misakaDesktop
  chooseLanguage('system')
})
it('uses the native browser only after selection, displays account-specific models and signs out', async () => {
  const url = 'https://auth.openai.com/api/accounts/authorize?state=synthetic'
  const authorized = {
    ...idle,
    state: 'complete',
    accounts: [
      { provider: 'test', enabled: true, signedIn: true, models: [{ id: 'id', name: 'Study Model' }] },
    ],
  }
  vi.spyOn(api, 'get').mockResolvedValueOnce(idle).mockResolvedValue(authorized)
  const post = vi
    .spyOn(api, 'post')
    .mockResolvedValueOnce({ ...idle, state: 'waiting', url })
    .mockResolvedValueOnce({ ...idle, revoked: false })
  render(<ChatGPTLogin workspaceId="project" />)
  expect(window.misakaDesktop?.openAuthorization).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('Continue with ChatGPT'))
  await waitFor(() => expect(window.misakaDesktop?.openAuthorization).toHaveBeenCalledWith(url))
  expect(post.mock.calls[0][1]).toMatchObject({ workspaceId: 'project', action: 'start' })
  await screen.findByText('Study Model')
  expect(screen.queryByText(/state=synthetic/)).toBeNull()
  fireEvent.click(screen.getByText('Sign out'))
  await screen.findByText(/Signed out locally/)
})
it('displays reserve only and prevents an unsupported strict output cap', () => {
  const caps = {
    contextWindow: 8192,
    maxOutput: 2048,
    endpoint: '',
    fingerprint: 'dummy',
    levels: ['off'],
    researchDefault: 'auto',
    supportsMaxOutputTokens: false,
  }
  render(<GenerationFields caps={caps} onChange={vi.fn()} />)
  expect((screen.getByLabelText('Output reserve') as HTMLInputElement).disabled).toBe(true)
  expect(generationIssue(caps, { maxOutput: 600 })).toMatch(/strict output limit/)
  expect(generationIssue({ ...caps, supportsMaxOutputTokens: true }, { maxOutput: 600 })).toBe('')
})

it.each([
  [
    'zh-CN',
    '使用 ChatGPT 订阅',
    '已授权使用订阅，请在下方选择模型并验证。',
    '刷新模型目录',
    '退出此账户',
    '继续使用 ChatGPT',
    '管理 ChatGPT 用量',
  ],
  [
    'en',
    'Use your ChatGPT plan',
    'Authorized. Choose and verify a model below.',
    'Refresh models',
    'Sign out',
    'Continue with ChatGPT',
    'Manage usage',
  ],
  [
    'ja',
    'ChatGPT プランを使用',
    '承認済み。下でモデルを選択して確認してください。',
    'モデルを更新',
    'ログアウト',
    'ChatGPT を続ける',
    '使用量の管理',
  ],
] as const)(
  'renders ChatGPT account controls in %s',
  async (language, heading, authorized, refresh, signOut, continueWith, usage) => {
    chooseLanguage(language)
    vi.spyOn(api, 'get').mockResolvedValue({
      ...idle,
      state: 'complete',
      accounts: [
        { provider: 'test', enabled: true, signedIn: true, models: [{ id: 'id', name: 'Study Model' }] },
      ],
    })
    render(<ChatGPTLogin workspaceId="project" />)
    expect(screen.getByRole('heading', { name: heading })).toBeTruthy()
    expect(await screen.findByText(authorized)).toBeTruthy()
    expect(screen.getByRole('button', { name: refresh })).toBeTruthy()
    expect(screen.getByRole('button', { name: signOut })).toBeTruthy()
    expect(screen.getByRole('button', { name: continueWith })).toBeTruthy()
    expect(screen.getByRole('button', { name: usage })).toBeTruthy()
    expect(screen.getByText('Study Model')).toBeTruthy()
  },
)
