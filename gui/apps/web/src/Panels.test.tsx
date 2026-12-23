// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { chooseLanguage } from './locale'
import type { Interaction, Material, Setup } from './api'
import { AskCard, Library, ModelPane, ProjectDialog } from './Panels'

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

afterEach(() => {
  cleanup()
  chooseLanguage('zh-CN')
  localStorage.clear()
  vi.restoreAllMocks()
})

const setup: Setup = {
  configured: false,
  provider: 'deepseek',
  model: 'flash',
  coordinatorModel: '',
  sisters: [],
  providers: [
    {
      id: 'deepseek',
      name: 'DeepSeek',
      models: ['flash'],
      hasCredential: false,
      credentialStorage: 'none',
    },
  ],
  preferences: {
    mode: 'standard',
    limit: 10,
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
}

it.each([
  [
    'zh-CN',
    '新建项目',
    '例如：江南地方志研究',
    '每个项目单独保存对话、材料和研究任务。默认使用 Misaka 的本机项目目录。',
    '创建项目',
  ],
  [
    'en',
    'New project',
    'e.g., Local gazetteers of Jiangnan',
    'Each project stores its chats, materials and research tasks separately. Misaka’s local project directory is used by default.',
    'Create project',
  ],
  [
    'ja',
    '新規プロジェクト',
    '例：江南地方誌の研究',
    'プロジェクトごとに会話、資料、研究タスクを個別に保存します。既定では Misaka の端末内プロジェクトフォルダーを使用します。',
    'プロジェクトを作成',
  ],
] as const)('renders project creation controls in %s', (language, title, placeholder, hint, create) => {
  chooseLanguage(language)
  render(<ProjectDialog close={vi.fn()} created={vi.fn()} />)
  expect(screen.getByRole('heading', { name: title })).toBeTruthy()
  expect(screen.getByPlaceholderText(placeholder)).toBeTruthy()
  expect(screen.getByText(hint)).toBeTruthy()
  expect(screen.getByRole('button', { name: create })).toBeTruthy()
})

const doc: Material = { id: 'source-a', name: 'Source A', kind: 'pdf', pages: 6, size: 1024, needsOcr: true }

it.each([
  [
    'zh-CN',
    '项目材料',
    '选择本机文件',
    '支持 PDF、Markdown 和 TXT，每份不超过 32 MB',
    '选择 Source A',
    '6 页 · 1 KB',
    '· 需要文字识别',
  ],
  [
    'en',
    'Documents',
    'Choose local files',
    'Supports PDF, Markdown and TXT up to 32 MB each',
    'Select Source A',
    '6 pages · 1 KB',
    '· Text recognition required',
  ],
  [
    'ja',
    'プロジェクト資料',
    '端末内のファイルを選択',
    'PDF、Markdown、TXT に対応し、各 32 MB までです',
    'Source Aを選択',
    '6 ページ · 1 KB',
    '· 文字認識が必要',
  ],
] as const)(
  'renders material import and OCR controls in %s',
  (language, title, choose, support, select, metadata, ocr) => {
    chooseLanguage(language)
    const { rerender } = render(
      <Library
        docs={[]}
        selected={[]}
        toggle={vi.fn()}
        open={vi.fn()}
        upload={vi.fn()}
        close={vi.fn()}
        loading={false}
      />,
    )
    expect(screen.getByRole('heading', { name: title })).toBeTruthy()
    expect(screen.getByText(choose)).toBeTruthy()
    expect(screen.getByText(support)).toBeTruthy()
    rerender(
      <Library
        docs={[doc]}
        selected={[]}
        toggle={vi.fn()}
        open={vi.fn()}
        upload={vi.fn()}
        close={vi.fn()}
        loading={false}
      />,
    )
    expect(screen.getByLabelText(select)).toBeTruthy()
    expect(document.body.textContent).toContain(metadata)
    expect(document.body.textContent).toContain(ocr)
  },
)

const interaction = {
  id: 'interaction-a',
  kind: 'projectTrust',
  ownerInstanceId: 'owner-a',
  revision: 1,
  sessionId: 'session-a',
  workspaceId: 'project-a',
  expiresAt: '',
  questions: [
    {
      header: 'Authorization',
      question: 'Allow this project?',
      multiSelect: false,
      options: [{ label: 'Allow', description: 'Allow access' }],
    },
  ],
} as unknown as Interaction

it.each([
  ['zh-CN', '项目授权', '拒绝', '提交回答'],
  ['en', 'Project authorization', 'Decline', 'Submit answer'],
  ['ja', 'プロジェクトの権限', '拒否', '回答を送信'],
] as const)('renders approval prompts in %s', (language, heading, decline, submit) => {
  chooseLanguage(language)
  render(<AskCard item={interaction} done={vi.fn()} notice={vi.fn()} />)
  expect(screen.getByRole('heading', { name: heading })).toBeTruthy()
  expect(screen.getByText('Allow this project?')).toBeTruthy()
  expect(screen.getByRole('button', { name: decline })).toBeTruthy()
  expect(screen.getByRole('button', { name: submit })).toBeTruthy()
})

it.each([
  [
    'zh-CN',
    '未接入模型',
    '可先在本机阅读、检索和批注。',
    '粘贴你的 API 密钥',
    '显示密钥',
    '尚未保存本机密钥。',
    '保存设置',
  ],
  [
    'en',
    'No model connected',
    'You can read, search and annotate locally first.',
    'Paste your API key',
    'Show key',
    'No local key has been saved.',
    'Save settings',
  ],
  [
    'ja',
    'モデル未接続',
    'まずは端末内で閲覧、検索、注釈ができます。',
    'API キーを貼り付けてください',
    'キーを表示',
    '端末内のキーはまだ保存されていません。',
    '設定を保存',
  ],
] as const)(
  'renders model connection and credential guidance in %s',
  (language, disconnected, local, placeholder, show, unsaved, save) => {
    chooseLanguage(language)
    render(<ModelPane setup={setup} close={vi.fn()} notice={vi.fn()} onConnected={vi.fn()} secure />)
    expect(screen.getByText(disconnected)).toBeTruthy()
    expect(screen.getByText(local)).toBeTruthy()
    expect(screen.getByPlaceholderText(placeholder)).toBeTruthy()
    expect(screen.getByRole('button', { name: show })).toBeTruthy()
    expect(document.body.textContent).toContain(unsaved)
    expect(screen.getByRole('button', { name: save })).toBeTruthy()
  },
)
