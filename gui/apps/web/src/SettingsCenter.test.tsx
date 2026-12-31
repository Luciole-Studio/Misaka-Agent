// @vitest-environment jsdom
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache, type Setup, stepIssue, stepGateway, stepProvider } from './api'
import { SettingsCenter, workspaceSetup, useWorkspacePreferences } from './SettingsCenter'
import { isSend } from './Composer'
import { chooseLanguage } from './locale'

const setup: Setup = {
  configured: false,
  provider: 'deepseek',
  model: 'flash',
  coordinatorModel: 'deepseek/flash',
  sisters: [],
  providers: [
    { id: 'deepseek', name: 'DeepSeek', models: ['flash'], hasCredential: false, credentialStorage: 'none' },
    {
      id: stepProvider,
      name: 'Step-5',
      models: ['step-5'],
      baseUrl: stepGateway,
      credentialEnv: 'STEP_5_API',
      envAvailable: false,
      credentialStorage: 'none',
      hasCredential: false,
    },
  ],
  preferences: {
    mode: 'standard',
    limit: 6,
    localOnly: false,
    model: '',
    terms: '',
    roles: {},
    readingFont: 'serif',
    recommendIndependent: true,
    readingSize: 'regular',
    textWidth: 'regular',
    sendKey: 'enter',
    warnRemaining: 1,
    notify: true,
    openLast: true,
  },
  preferenceScopes: { app: { revision: 1, values: { limit: 6 } }, project: { revision: 2, values: {} } },
}
beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
  vi.spyOn(api, 'get').mockResolvedValue(setup)
})
afterEach(() => {
  cleanup()
  cache.clear()
  localStorage.clear()
  vi.restoreAllMocks()
})
function open(onMarketplace = vi.fn()) {
  render(
    <QueryClientProvider client={cache}>
      <SettingsCenter
        setup={setup}
        capable
        workspaceId="a"
        projectName="测试"
        onMarketplace={onMarketplace}
        onAppearance={vi.fn()}
        onConnected={vi.fn()}
        onTutorial={vi.fn()}
        notice={vi.fn()}
        close={vi.fn()}
      />
    </QueryClientProvider>,
  )
  return onMarketplace
}
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
it('saves the selected project restriction with its own revision, without a provider call', async () => {
  const post = vi.spyOn(api, 'post').mockResolvedValue({
    ...setup,
    preferenceScopes: { ...setup.preferenceScopes, project: { revision: 3, values: { localOnly: true } } },
  })
  open()
  fireEvent.change(screen.getByLabelText('搜索设置'), { target: { value: '本机' } })
  click('项目')
  fireEvent.click(screen.getByLabelText('仅在本机阅读'))
  click('保存项目偏好')
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith('/setup/preferences', {
      workspaceId: 'a',
      scope: 'project',
      revision: 2,
      values: { localOnly: true },
    }),
  )
  expect(post).toHaveBeenCalledTimes(1)
  expect(workspaceSetup('a', true)).toBe('/setup?workspaceId=a')
  expect(workspaceSetup('a', false)).toBe('/setup')
})
it('uses the protected setup contract for Step-5 without a system environment variable', async () => {
  const post = vi.spyOn(api, 'post').mockResolvedValue({ verified: true })
  open()
  fireEvent.change(screen.getByLabelText('模型服务'), { target: { value: stepProvider } })
  fireEvent.change(screen.getByPlaceholderText('粘贴你的 API 密钥'), {
    target: { value: 'dummy-local-test' },
  })
  click('验证连接')
  expect(await screen.findByText(/已验证连接/)).toBeTruthy()
  expect(post.mock.calls[0]).toEqual([
    '/setup/model/verify',
    { provider: stepProvider, model: 'step-5', apiKey: 'dummy-local-test', storage: 'system' },
  ])
  expect(post).toHaveBeenCalledTimes(1)
  expect(
    stepIssue({ ...setup.providers[1], hasCredential: true, credentialStorage: 'system' }, 'step-5'),
  ).toBe('')
  expect(stepIssue({ ...setup.providers[1], baseUrl: 'https://wrong.invalid' }, 'step-5', true)).toContain(
    '网关',
  )
})
it('applies the reading preferences and protects IME composition with modifier-based sending', () => {
  function Harness() {
    useWorkspacePreferences({ ...setup.preferences!, readingSize: 'large', sendKey: 'modified' })
    return null
  }
  render(<Harness />)
  expect(document.documentElement.dataset.readingSize).toBe('large')
  expect(isSend('Enter', false, false, 13)).toBe(false)
  expect(isSend('Enter', false, false, 13, true)).toBe(true)
  expect(isSend('Enter', true, false, 229, true)).toBe(false)
})

it('keeps legacy context settings available when the service has no LCM capability', () => {
  render(
    <QueryClientProvider client={cache}>
      <SettingsCenter
        setup={setup}
        capable
        lcm={false}
        firstSection="lcm"
        workspaceId="a"
        projectName="测试"
        onMarketplace={vi.fn()}
        onAppearance={vi.fn()}
        onConnected={vi.fn()}
        onTutorial={vi.fn()}
        notice={vi.fn()}
        close={vi.fn()}
      />
    </QueryClientProvider>,
  )
  expect(screen.getByText(/当前服务未提供 LCM 能力/)).toBeTruthy()
  expect(screen.getByLabelText('术语与约定')).toBeTruthy()
})

it('consolidates settings navigation into 6 clear groups', () => {
  chooseLanguage('zh-CN')
  open()
  const buttons = Array.from(document.querySelectorAll('.prefs-nav button')).map((el) => el.textContent?.trim())
  expect(buttons).toEqual([
    '通用与外观',
    '模型与团队',
    '研究与隐私',
    '上下文与用量',
    '连接与集成',
    '数据与维护',
  ])
})

it('opens the skills operation catalog directly from plugin settings', async () => {
  const market = open()
  fireEvent.change(screen.getByLabelText('搜索设置'), { target: { value: '插件' } })
  click('技能操作目录')
  expect(market).toHaveBeenCalledWith('skills')
})

it('saves separate research stage generation settings without invalid model overrides', async () => {
  const caps = {
    contextWindow: 65536,
    maxOutput: 8192,
    levels: ['medium', 'high'],
    endpoint: 'https://example.test',
    fingerprint: 'a'.repeat(64),
    researchDefault: 'auto',
  }
  const snapshot = { ...setup, defaults: 'deepseek/flash', modelCapabilities: { 'deepseek/flash': caps } }
  const post = vi.spyOn(api, 'post').mockResolvedValue({
    ...snapshot,
    preferenceScopes: { ...snapshot.preferenceScopes, app: { revision: 2, values: {} } },
  })
  render(
    <QueryClientProvider client={cache}>
      <SettingsCenter
        setup={snapshot}
        capable
        workspaceId="a"
        projectName="研究"
        firstSection="team"
        onMarketplace={vi.fn()}
        onAppearance={vi.fn()}
        onConnected={vi.fn()}
        onTutorial={vi.fn()}
        notice={vi.fn()}
        close={vi.fn()}
      />
    </QueryClientProvider>,
  )
  for (const stage of ['独立选材', '分工取证', '反证核查', '起草', '定稿']) {
    fireEvent.change(screen.getByLabelText(stage + ' 推理强度'), { target: { value: 'high' } })
    expect(screen.queryByLabelText(stage + ' · 模型')).toBeNull()
  }
  click('保存应用偏好')
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(
      '/setup/preferences',
      expect.objectContaining({
        values: {
          limit: 6,
          stageGeneration: Object.fromEntries(
            ['select', 'evidence', 'counter', 'draft', 'final'].map((kind) => [kind, { reasoning: 'high' }]),
          ),
        },
      }),
    ),
  )
})

it('projects capability-specific choices and sends explicit settings without copying credentials', async () => {
  const caps = {
    contextWindow: 65536,
    maxOutput: 8192,
    levels: ['low', 'medium', 'high'],
    endpoint: 'https://example.test',
    fingerprint: 'a'.repeat(64),
    researchDefault: 'auto',
  }
  const snapshot = { ...setup, defaults: 'deepseek/flash', modelCapabilities: { 'deepseek/flash': caps } }
  const post = vi.spyOn(api, 'post').mockResolvedValue({
    ...snapshot,
    preferenceScopes: {
      ...snapshot.preferenceScopes,
      app: { revision: 2, values: { limit: 6 } },
    },
  })
  render(
    <QueryClientProvider client={cache}>
      <SettingsCenter
        setup={snapshot}
        capable
        workspaceId="a"
        projectName="本机测试"
        onMarketplace={vi.fn()}
        onAppearance={vi.fn()}
        onConnected={vi.fn()}
        onTutorial={vi.fn()}
        notice={vi.fn()}
        close={vi.fn()}
      />
    </QueryClientProvider>,
  )
  const level = screen.getByLabelText('推理强度') as HTMLSelectElement
  expect([...level.options].map((o) => o.value)).toEqual(['auto', 'low', 'medium', 'high'])
  fireEvent.change(level, { target: { value: 'high' } })
  fireEvent.change(screen.getByLabelText('上下文窗口'), { target: { value: '32768' } })
  fireEvent.change(screen.getByLabelText('最大输出'), { target: { value: '4000' } })
  fireEvent.click(screen.getByText('保存应用偏好'))
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(
      '/setup/preferences',
      expect.objectContaining({
        values: {
          limit: 6,
          generationSettings: { contextWindow: 32768, reasoning: 'high', maxOutput: 4000 },
        },
      }),
    ),
  )
})

it.each([
  ['en', 'Models & team', 'Data & maintenance', 'Desktop backups include built-in projects'],
  ['ja', 'モデルとチーム', 'データと保守', 'デスクトップのバックアップには内蔵プロジェクト'],
] as const)('renders settings navigation and maintenance guidance in %s', (language, model, data, hint) => {
  chooseLanguage(language)
  open()
  expect(screen.getByRole('heading', { name: model })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: data }))
  expect(screen.getByText(new RegExp(hint))).toBeTruthy()
})

it.each([
  [
    'zh-CN',
    '通用与外观',
    '主题与界面字号',
    '对话发送键',
    'Enter 发送',
    'Shift + Enter 换行 · Ctrl / ⌘ + K 搜索 · Esc 关闭窗口',
  ],
  [
    'en',
    'General & appearance',
    'Theme and interface text size',
    'Chat send key',
    'Send with Enter',
    'Shift + Enter for a new line · Ctrl / ⌘ + K to search · Esc to close the window',
  ],
  [
    'ja',
    '一般と外観',
    'テーマと画面の文字サイズ',
    '会話の送信キー',
    'Enter で送信',
    'Shift + Enter で改行 · Ctrl / ⌘ + K で検索 · Esc でウィンドウを閉じる',
  ],
] as const)(
  'renders appearance and shortcut settings in %s',
  (language, appearance, theme, sendKey, enter, shortcutHint) => {
    chooseLanguage(language)
    open()
    fireEvent.click(screen.getByRole('button', { name: appearance }))
    expect(screen.getByRole('button', { name: theme })).toBeTruthy()
    expect(screen.getByLabelText(sendKey)).toBeTruthy()
    expect(screen.getByRole('option', { name: enter })).toBeTruthy()
    expect(screen.getByText(shortcutHint)).toBeTruthy()
  },
)

it.each([
  ['zh-CN', '研究与隐私', '新研究默认方式', '仅在本机阅读', '模型调用前仍需按材料授权'],
  [
    'en',
    'Research & privacy',
    'Default mode for new studies',
    'Read on this device only',
    'Authorize materials before model calls',
  ],
  [
    'ja',
    '調査とプライバシー',
    '新しい調査の既定モード',
    'この端末でのみ閲覧',
    'モデル呼び出し前に資料を許可してください',
  ],
] as const)(
  'renders research and privacy preferences in %s',
  (language, researchPrivacy, mode, localOnly, status) => {
    chooseLanguage(language)
    open()
    fireEvent.click(screen.getByRole('button', { name: researchPrivacy }))
    expect(screen.getByLabelText(mode)).toBeTruthy()
    expect(screen.getByLabelText(localOnly)).toBeTruthy()
    expect(screen.getByText(new RegExp(status))).toBeTruthy()
  },
)

it('exposes inline Appearance theme/density controls and LanguagePicker inside 通用与外观', () => {
  chooseLanguage('zh-CN')
  open()
  fireEvent.click(screen.getByRole('button', { name: '通用与外观' }))
  expect(screen.getByLabelText('语言 / Language / 言語')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '主题与界面字号' }))
  expect(screen.getByText('明暗')).toBeTruthy()
  expect(screen.getByText('文字大小')).toBeTruthy()
})
