// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api } from './api'
import { chooseLanguage } from './locale'
import { HistoryImport, projectHistory } from './HistoryImport'

const transcript = [
  { type: 'session', id: 's' },
  { type: 'session_info', id: 'a', parentId: null, name: '县志校勘' },
  { type: 'message', id: 'b', parentId: 'a', message: { role: 'user', content: '是否登记？' } },
  { type: 'message', id: 'c', parentId: 'b', message: { role: 'assistant', content: '正文判断' } },
]
  .map((row) => JSON.stringify(row))
  .join('\n')

const transcriptFile = (name: string, text: string) => {
  const file = new File([text], name, { type: 'application/json' })
  Object.defineProperty(file, 'text', { value: async () => text })
  return file
}

beforeEach(() => chooseLanguage('zh-CN'))
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  chooseLanguage('system')
})

it('projects the selected transcript branch without private notes, credentials or system and tool blocks', () => {
  const json = [
    { type: 'session', id: 'fixture', cwd: 'private path' },
    { type: 'session_info', id: 'a', parentId: null, name: '县志校勘' },
    { type: 'message', id: 'b', parentId: 'a', message: { role: 'system', content: '内部说明' } },
    { type: 'message', id: 'old', parentId: 'b', message: { role: 'assistant', content: '岔路' } },
    { type: 'custom', id: 'c', parentId: 'b', customType: 'desktop.question', data: { text: '是否登记？' } },
    { type: 'message', id: 'd', parentId: 'c', message: { role: 'user', content: '隐含上下文' } },
    { type: 'message', id: 'e', parentId: 'd', message: { role: 'toolResult', content: '工具输出' } },
    {
      type: 'message',
      id: 'f',
      parentId: 'e',
      message: {
        role: 'assistant',
        content: [
          { type: 'thinking', thinking: '规划' },
          { type: 'text', text: '正文判断' },
          { type: 'text', text: 'api_key=dummy' },
        ],
      },
    },
  ]
    .map((t) => JSON.stringify(t))
    .join('\n')
  const result = projectHistory('abc.jsonl', json)
  expect(result.title).toBe('县志校勘')
  expect(result.messages.map((m) => m.text.trim())).toEqual(['是否登记？', '正文判断'])
  expect(JSON.stringify(result)).not.toMatch(/内部说明|岔路|隐含上下文|工具输出|规划|dummy|private/)
})
it('keeps only an adopted report, skips revoked sources and refuses incompatible files', () => {
  const r = {
    question: '县志',
    adopted: 1,
    status: 'limited',
    versions: [
      { number: 1, body: '作者稿' },
      { number: 2, body: '未采用' },
    ],
    _owner: 'owner',
    _sealed: ['独立初读'],
    chosen: ['私注'],
  }
  expect(projectHistory('run.json', JSON.stringify(r)).messages).toEqual([{ role: 'report', text: '作者稿' }])
  expect(() => projectHistory('run.json', JSON.stringify({ ...r, status: 'revoked' }))).toThrow()
  expect(() => projectHistory('auth.json', '{"key":"sensitive"}')).toThrow()
  expect(projectHistory('final.md', '# 稿件\n\n有限结论').title).toBe('稿件')
})

it.each([
  {
    language: 'zh-CN',
    heading: '导入与查找历史会话、研究报告',
    choose: '选择历史文件',
    aria: '选择旧记录文件',
    preview: '预览 · 县志校勘 · 2 条',
    detail: '会话 · abc.jsonl · 副本 copy-12345',
    roles: ['我', '助手'],
    confirm: '确认导入此副本',
    imported: '已导入本机只读副本。',
    close: '关闭预览',
    closed: '已关闭预览。',
    find: '查找已导入记录',
    empty: '没有匹配的副本。',
    noProject: '导入旧会话和报告前，请先打开一个项目。',
  },
  {
    language: 'en',
    heading: 'Import and find past chats and reports',
    choose: 'Choose history files',
    aria: 'Choose old record files',
    preview: 'Preview · 县志校勘 · 2 messages',
    detail: 'Chat · abc.jsonl · Copy copy-12345',
    roles: ['Me', 'Assistant'],
    confirm: 'Import this copy',
    imported: 'Imported a read-only copy on this device.',
    close: 'Close preview',
    closed: 'Preview closed.',
    find: 'Find imported records',
    empty: 'No matching copies.',
    noProject: 'Open a project before importing old chats and reports.',
  },
  {
    language: 'ja',
    heading: '過去の会話とレポートの読み込みと検索',
    choose: '履歴ファイルを選択',
    aria: '古い記録ファイルを選択',
    preview: 'プレビュー · 县志校勘 · 2 件',
    detail: '会話 · abc.jsonl · コピー copy-12345',
    roles: ['自分', 'アシスタント'],
    confirm: 'このコピーを読み込む',
    imported: '端末内に読み取り専用コピーを読み込みました。',
    close: 'プレビューを閉じる',
    closed: 'プレビューを閉じました。',
    find: '読み込んだ記録を検索',
    empty: '一致するコピーはありません。',
    noProject: '古い会話やレポートを読み込む前に、プロジェクトを開いてください。',
  },
] as const)(
  'renders history import controls, previews and results in $language without changing record values',
  async ({
    language,
    heading,
    choose,
    aria,
    preview,
    detail,
    roles,
    confirm,
    imported,
    close,
    closed,
    find,
    empty,
    noProject,
  }) => {
    chooseLanguage(language)
    const record = {
      name: 'abc.jsonl',
      kind: 'session',
      title: '县志校勘',
      messages: [
        { role: 'user', text: '是否登记？' },
        { role: 'assistant', text: '正文判断' },
      ],
    }
    const saved = { ...record, id: 'copy-1234567890' }
    const post = vi.spyOn(api, 'post').mockImplementation(async (_path, body) => {
      const action = (body as { action: string }).action
      if (action === 'preview') return saved
      if (action === 'import') return { added: true }
      if (action === 'search') {
        return {
          items: [{ name: 'abc.jsonl', kind: 'session', title: '县志校勘', id: 'copy-1234567890', count: 2 }],
          more: false,
        }
      }
      throw Error(action)
    })
    const view = render(<HistoryImport workspace="" />)
    expect(screen.getByText(noProject)).toBeTruthy()
    view.unmount()

    render(<HistoryImport workspace="workspace-a" />)
    expect(screen.getByText(heading)).toBeTruthy()
    const fileInput = screen.getByLabelText(aria) as HTMLInputElement
    const file = transcriptFile('abc.jsonl', transcript)
    Object.defineProperty(fileInput, 'files', { configurable: true, value: [file] })
    fireEvent.change(fileInput)
    expect(await screen.findByText(preview)).toBeTruthy()
    expect(screen.getByText(detail)).toBeTruthy()
    expect([...document.querySelectorAll('.prefs-info b')].map((node) => node.textContent)).toEqual([...roles])
    expect(screen.getByText('是否登记？')).toBeTruthy()
    expect(screen.getByText('正文判断')).toBeTruthy()
    expect(screen.getByRole('button', { name: close })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: confirm }))
    expect(await screen.findByText(imported)).toBeTruthy()
    expect(post.mock.calls[0][1]).toMatchObject({
      action: 'preview',
      record: { name: 'abc.jsonl', kind: 'session', title: '县志校勘' },
    })
    expect((post.mock.calls[0][1] as { record: { messages: unknown[] } }).record.messages).toHaveLength(2)
    expect(post.mock.calls[1][1]).toMatchObject({ action: 'import', digest: saved.id })
    await waitFor(() =>
      expect(post.mock.calls.some((row) => (row[1] as { action: string }).action === 'search')).toBe(true),
    )
    expect(screen.getByRole('button', { name: /县志校勘 · abc\.jsonl · 2/ })).toBeTruthy()
    expect(post.mock.calls.at(-1)?.[1]).toMatchObject({ action: 'search', query: '' })

    post.mockImplementation(async (_path, body) => {
      const action = (body as { action: string }).action
      if (action === 'search') return { items: [], more: false }
      throw Error(action)
    })
    fireEvent.click(screen.getByRole('button', { name: find }))
    expect(await screen.findByText(empty)).toBeTruthy()
    expect(screen.getByText(choose)).toBeTruthy()
  },
)

it('closes previews and reports localized closing messages', async () => {
  chooseLanguage('ja')
  vi.spyOn(api, 'post').mockImplementation(async (_path, body) => {
    const action = (body as { action: string }).action
    if (action === 'preview') {
      return {
        name: 'abc.jsonl',
        kind: 'session',
        title: '县志校勘',
        id: 'copy-1234567890',
        messages: [{ role: 'user', text: '登録しますか？' }],
      }
    }
    throw Error(action)
  })
  render(<HistoryImport workspace="workspace-a" />)
  const input = screen.getByLabelText('古い記録ファイルを選択') as HTMLInputElement
  const file = transcriptFile('abc.jsonl', transcript)
  Object.defineProperty(input, 'files', { configurable: true, value: [file] })
  fireEvent.change(input)
  expect(await screen.findByText('プレビュー · 县志校勘 · 1 件')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'プレビューを閉じる' }))
  expect(screen.getAllByText('プレビューを閉じました。').length).toBeGreaterThan(0)
})
