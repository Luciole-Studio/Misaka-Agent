// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import type { Material, Message, Session, Setup } from './api'
import { chooseLanguage } from './locale'
import type { DeskRun } from './desk/service'
import { BranchDialog, ConversationInfo, Methods, ProjectSearch } from './Workbench'

const source: Material = { id: 'source-a', name: 'Source A', kind: 'txt', pages: 6, size: 100 }
const row = { id: 'session-1', workspaceId: 'project', title: 'Chat one' }
const session = {
  ...row,
  messages: [{ role: 'user', text: 'Needle in the chat' } as Message],
  state: 'idle',
} as Session
const deskRun = { id: 'desk-1', question: 'Desk study', status: 'done', versions: [] } as unknown as DeskRun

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
  localStorage.clear()
  sessionStorage.clear()
  chooseLanguage('zh-CN')
  vi.restoreAllMocks()
})

it('updates workbench method labels when the language changes', () => {
  const view = () => <Methods close={vi.fn()} append={vi.fn()} recent={[]} mode="input" canPlan={false} />
  chooseLanguage('zh-CN')
  const { rerender } = render(view())
  expect(screen.getByLabelText('快速了解')).toBeTruthy()
  chooseLanguage('en')
  rerender(view())
  expect(screen.getByLabelText('Overview')).toBeTruthy()
  chooseLanguage('ja')
  rerender(view())
  expect(screen.getByLabelText('概要をつかむ')).toBeTruthy()
})

it.each([
  [
    'zh-CN',
    '当前对话正文、标题、草稿、材料与研究',
    '项目',
    '草稿',
    '已归档',
    '草稿 · Draft text',
    '已交稿',
    '归档对话 Chat one',
    '还没有归档的对话。',
  ],
  [
    'en',
    'Current chat text, titles, drafts, materials and studies',
    'Projects',
    'Draft',
    'Archived',
    'Draft · Draft text',
    'Draft delivered',
    'Archive chat Chat one',
    'No archived chats yet.',
  ],
  [
    'ja',
    '現在の会話の本文・タイトル・下書き・資料・調査',
    'プロジェクト',
    '下書き',
    'アーカイブ済み',
    '下書き · Draft text',
    '稿を提出済み',
    '会話Chat oneをアーカイブ',
    'アーカイブされた会話はまだありません。',
  ],
] as const)(
  'renders search scopes, draft metadata and archive actions in %s',
  (language, placeholder, project, draft, archived, draftText, status, archiveLabel, empty) => {
    chooseLanguage(language)
    sessionStorage.setItem('draft:project:session:session-1', 'Draft text')
    const changeArchive = vi.fn()
    render(
      <ProjectSearch
        w="project"
        close={vi.fn()}
        sessions={[row]}
        active={session}
        archive={new Set()}
        changeArchive={changeArchive}
        openSession={vi.fn()}
        openMessage={vi.fn()}
        openHome={vi.fn()}
        studies={[]}
        deskRuns={[deskRun]}
        notes={[]}
        openNote={vi.fn()}
        docs={[source]}
        openDesk={vi.fn()}
        openStudy={vi.fn()}
        openExample={vi.fn()}
        read={vi.fn()}
      />,
    )
    expect(screen.getByPlaceholderText(placeholder)).toBeTruthy()
    expect(screen.getByRole('button', { name: project })).toBeTruthy()
    expect(screen.getByRole('button', { name: draft })).toBeTruthy()
    expect(screen.getByText(draftText)).toBeTruthy()
    expect(screen.getByText(status)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: archiveLabel }))
    expect(changeArchive).toHaveBeenCalledWith('session-1')
    fireEvent.click(screen.getByRole('button', { name: archived }))
    expect(screen.getByText(empty)).toBeTruthy()
  },
)

it.each([
  ['zh-CN', '快速了解', '请用几句话概括材料回答的问题、主要结论和适用范围。标出关键页码。'],
  [
    'en',
    'Overview',
    'In a few sentences, summarize the questions the material answers, its main conclusions and scope. Mark the key page numbers.',
  ],
  [
    'ja',
    '概要をつかむ',
    '資料が答える質問、主な結論、適用範囲を数文で要約し、重要なページ番号を明記してください。',
  ],
] as const)('appends the same localized method prompt in %s', (language, name, prompt) => {
  chooseLanguage(language)
  const append = vi.fn()
  render(<Methods close={vi.fn()} append={append} recent={[]} mode="input" canPlan={false} />)
  fireEvent.click(screen.getByLabelText(name))
  expect(append).toHaveBeenCalledWith(prompt)
})

it.each([
  ['zh-CN', '从消息另开对话', '草稿里可能有密钥。请移除后再继续。', '创建分支'],
  [
    'en',
    'Start a new chat from a message',
    'The draft may contain a secret. Remove it before continuing.',
    'Create branch',
  ],
  [
    'ja',
    'メッセージから新しい会話を開始',
    '下書きに秘密鍵が含まれている可能性があります。削除してから続行してください。',
    '分岐を作成',
  ],
] as const)(
  'keeps branch creation and source selection unchanged in %s',
  async (language, title, secret, createLabel) => {
    chooseLanguage(language)
    const create = vi.fn().mockResolvedValue(undefined)
    const message = { role: 'assistant', text: 'sk-abcdefghijklmnop', sourceIds: ['source-a'] } as Message
    render(<BranchDialog message={message} docs={[source]} close={vi.fn()} create={create} busy={false} />)
    expect(screen.getByRole('dialog', { name: title })).toBeTruthy()
    expect(screen.getByRole('alert').textContent).toBe(secret)
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Branch text' } })
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(screen.getByRole('button', { name: createLabel }))
    await waitFor(() => expect(create).toHaveBeenCalledWith('Branch text', ['source-a']))
  },
)

const setup: Setup = {
  configured: false,
  provider: '',
  model: '',
  coordinatorModel: '',
  sisters: [],
  providers: [],
}

it.each([
  ['zh-CN', '未配置', '1 条 · 本地检索 1 次', '正在回答', '本地检索不调用模型。'],
  [
    'en',
    'Not configured',
    '1 messages · 1 local searches',
    'Answering',
    'Local search does not call a model.',
  ],
  ['ja', '未設定', 'メッセージ1件 · ローカル検索1回', '回答中', 'ローカル検索ではモデルを呼び出しません。'],
] as const)(
  'renders conversation status and usage notes in %s',
  (language, unconfigured, counts, status, localNote) => {
    chooseLanguage(language)
    const active = {
      ...session,
      state: 'working',
      messages: [{ role: 'assistant', text: 'Answer', mode: 'extract' } as Message],
    } as Session
    render(
      <ConversationInfo
        setup={setup}
        session={active}
        selection={[]}
        project="Project"
        mode="extract"
        close={vi.fn()}
      />,
    )
    expect(screen.getByText(unconfigured)).toBeTruthy()
    expect(screen.getByText(counts)).toBeTruthy()
    expect(screen.getByText(status)).toBeTruthy()
    expect(document.body.textContent).toContain(localNote)
  },
)
