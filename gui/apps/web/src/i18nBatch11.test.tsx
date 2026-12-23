// @vitest-environment jsdom
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache } from './api'
import { chooseLanguage } from './locale'
import { Vault } from './Vault'
import { GitHubLogin } from './GitHubLogin'
import { Lesson } from './desk/Lesson'
import { ReadingTools } from './desk/ReadingTools'
import { CodeBlock } from './community/CodeBlock'
import { ConversationCard } from './ConversationCard'
import { Bundles } from './Bundles'
import { Appearance } from './Appearance'
import { RichText } from './RichText'
import { AppBar } from './Chrome'
import { NextMessage } from './Composer'
import { clipboardErrorMessage, copyTextToClipboard } from './community/clipboard'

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
  localStorage.clear()
  sessionStorage.clear()
  chooseLanguage('system')
  vi.restoreAllMocks()
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined })
  delete document.documentElement.dataset.density
})

function withCache(ui: React.ReactNode) {
  return render(<QueryClientProvider client={cache}>{ui}</QueryClientProvider>)
}

const doc = { id: 'source-a', name: 'Source A', kind: 'txt', pages: 6, size: 100 }

function noteFile(path: string, text: string) {
  const file = new File([text], path.split('/').pop()!, { type: 'text/markdown' })
  Object.defineProperty(file, 'webkitRelativePath', { value: path })
  Object.defineProperty(file, 'text', { value: async () => text })
  return file
}

it('switches Vault controls and status across zh-CN, en and ja', async () => {
  render(<Vault w="work" onImport={vi.fn()} />)
  expect(screen.getByText('在本机按文件名和正文查找 Markdown，仅将选中的笔记导入项目。')).toBeTruthy()
  fireEvent.change(document.querySelector('input[type="file"]')!, {
    target: { files: [noteFile('Vault/a.md', '参见 [[b]]'), noteFile('Vault/b.md', '目标笔记')] },
  })
  expect(await screen.findByText('已读取 2')).toBeTruthy()
  expect(screen.getByPlaceholderText('笔记或原句')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: /a\.md/ }))
  expect(screen.getByText('出链')).toBeTruthy()
  expect(screen.getByText('反向链接')).toBeTruthy()

  chooseLanguage('en')
  await waitFor(() => expect(screen.getByPlaceholderText('Note or exact phrase')).toBeTruthy())
  expect(screen.getByRole('button', { name: 'Disconnect' })).toBeTruthy()
  fireEvent.change(document.querySelector('input[type="file"]')!, {
    target: { files: [noteFile('Vault/a.md', '参见 [[b]]'), noteFile('Vault/b.md', '目标笔记')] },
  })
  expect(await screen.findByText('Read 2')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: /a\.md/ }))
  expect(screen.getByRole('button', { name: 'Import this note' })).toBeTruthy()
  expect(screen.getByText('Outgoing links')).toBeTruthy()
  expect(screen.getByText('Backlinks')).toBeTruthy()

  chooseLanguage('ja')
  await waitFor(() => expect(screen.getByPlaceholderText('ノートまたは本文の語句')).toBeTruthy())
  fireEvent.change(document.querySelector('input[type="file"]')!, {
    target: { files: [noteFile('Vault/a.md', '参见 [[b]]'), noteFile('Vault/b.md', '目标笔记')] },
  })
  expect(await screen.findByText('読み込み済み 2')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: /a\.md/ }))
  expect(screen.getByRole('button', { name: 'このノートを取り込む' })).toBeTruthy()
  expect(screen.getByText('リンク先')).toBeTruthy()
  expect(screen.getByText('被リンク')).toBeTruthy()
})

it('switches GitHubLogin account controls across zh-CN, en and ja', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ accounts: ['octo'], registered: false })
  withCache(<GitHubLogin w="work" />)
  expect(await screen.findByText('@octo')).toBeTruthy()
  expect(screen.getByText('连接 GitHub 账户')).toBeTruthy()
  expect(screen.getByText('断开本机连接')).toBeTruthy()
  expect(screen.getByText('独立授权')).toBeTruthy()
  expect(screen.getByRole('button', { name: '验证并保存' })).toBeTruthy()

  chooseLanguage('en')
  await waitFor(() => expect(screen.getByText('Connect GitHub account')).toBeTruthy())
  expect(screen.getByText('Disconnect this device')).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Sign in with GitHub' })).toBeTruthy()
  expect(screen.getByText('Authorize separately')).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Verify and save' })).toBeTruthy()

  chooseLanguage('ja')
  await waitFor(() => expect(screen.getByText('GitHubアカウントを接続')).toBeTruthy())
  expect(screen.getByText('この端末の接続を解除')).toBeTruthy()
  expect(screen.getByRole('button', { name: 'GitHubでログイン' })).toBeTruthy()
  expect(screen.getByText('個別に認可')).toBeTruthy()
  expect(screen.getByRole('button', { name: '確認して保存' })).toBeTruthy()
})

it('switches Lesson step copy and controls across zh-CN, en and ja', async () => {
  const guide = { state: { step: 0 }, set: vi.fn(), advance: vi.fn() }
  render(
    <Lesson
      guide={guide as unknown as Parameters<typeof Lesson>[0]['guide']}
      page={4}
      notes={[]}
      tab="read"
      read={vi.fn()}
      restart={vi.fn()}
    />,
  )
  expect(screen.getByText(/阅读第 4 页/)).toBeTruthy()
  expect(screen.getByRole('button', { name: /打开第 4 页/ })).toBeTruthy()
  expect(screen.getByRole('button', { name: '稍后继续' })).toBeTruthy()

  chooseLanguage('en')
  await waitFor(() => expect(screen.getByText(/Read page 4/)).toBeTruthy())
  expect(screen.getByRole('button', { name: 'Resume later' })).toBeTruthy()

  chooseLanguage('ja')
  await waitFor(() => expect(screen.getByText(/4ページを読み/)).toBeTruthy())
  expect(screen.getByRole('button', { name: '後で続ける' })).toBeTruthy()
})

it('switches ReadingTools bookmarks, search hits and comparison controls', async () => {
  vi.spyOn(api, 'get').mockResolvedValue({ name: 'Other', text: '', page: 1, pages: 2 })
  vi.spyOn(api, 'post').mockResolvedValue({ hits: [{ page: 2, excerpt: 'matched line' }], next: null })
  withCache(
    <ReadingTools
      w="work"
      doc={doc}
      page={1}
      go={vi.fn()}
      others={[doc, { id: 'peer', name: 'Other', kind: 'txt', pages: 2, size: 100 }]}
      text={'Page text'}
    />,
  )
  fireEvent.click(screen.getByRole('button', { name: '加书签' }))
  expect(screen.getByRole('button', { name: '已加书签' })).toBeTruthy()
  fireEvent.change(screen.getByLabelText('全文关键词'), { target: { value: 'matched' } })
  fireEvent.submit(screen.getByRole('button', { name: '本机查找' }).closest('form')!)
  expect(await screen.findByText(/已找到 1 页/)).toBeTruthy()
  expect(screen.getByText(/。本机检索不会将文字交给模型。/)).toBeTruthy()
  fireEvent.change(screen.getByLabelText('并排对读'), { target: { value: 'peer' } })
  expect(await screen.findByText('暂无文字层')).toBeTruthy()
  expect(screen.getByRole('button', { name: '前页' })).toBeTruthy()
  expect(screen.getByRole('button', { name: '后页' })).toBeTruthy()

  chooseLanguage('en')
  await waitFor(() => expect(screen.getByRole('button', { name: 'Bookmarked' })).toBeTruthy())
  expect(screen.getByText(/Found 1 pages/)).toBeTruthy()
  expect(screen.getByText(/Local search does not send text to a model\./)).toBeTruthy()
  expect(screen.getByText('No text layer yet')).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Previous page' })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Next page' })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Close comparison' })).toBeTruthy()

  chooseLanguage('ja')
  await waitFor(() => expect(screen.getByRole('button', { name: 'ブックマーク済み' })).toBeTruthy())
  expect(screen.getByText(/1ページ見つかりました/)).toBeTruthy()
  expect(screen.getByText(/端末内検索ではテキストをモデルに送信しません。/)).toBeTruthy()
  expect(screen.getByText('テキストレイヤーがありません')).toBeTruthy()
  expect(screen.getByRole('button', { name: '前のページ' })).toBeTruthy()
  expect(screen.getByRole('button', { name: '次のページ' })).toBeTruthy()
  expect(screen.getByRole('button', { name: '比較を終了' })).toBeTruthy()
})

it('switches CodeBlock labels and localizes clipboard failures', async () => {
  const writeText = vi.fn().mockRejectedValue(new Error('permission denied'))
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })
  render(<CodeBlock language="ts" code="const x = 1" />)
  const button = screen.getByRole('button')
  expect(button.getAttribute('title')).toBe('复制全部代码')
  expect(screen.getByText('复制')).toBeTruthy()

  chooseLanguage('en')
  await waitFor(() => expect(button.getAttribute('title')).toBe('Copy all code'))
  fireEvent.click(button)
  expect(await screen.findByRole('alert')).toHaveProperty(
    'textContent',
    'Copy failed: permission denied',
  )
  expect(screen.getByRole('button').getAttribute('title')).toBe('Copy all code')

  chooseLanguage('ja')
  await waitFor(() => expect(screen.getByRole('button').getAttribute('title')).toBe('コードをすべてコピー'))
  expect(screen.getByRole('button').textContent).toContain('コピー')
})

it('switches ConversationCard labels across zh-CN, en and ja', async () => {
  const cards = {
    get: vi.fn(() => ({})),
    sessions: [],
    save: vi.fn().mockResolvedValue(undefined),
  }
  render(
    <ConversationCard
      session={
        {
          id: 'session-a',
          workspaceId: 'work',
          title: '会话',
          messages: [{ role: 'user', text: '问题' }],
        } as unknown as Parameters<typeof ConversationCard>[0]['session']
      }
      cards={cards as unknown as Parameters<typeof ConversationCard>[0]['cards']}
      open={vi.fn()}
      close={vi.fn()}
      outline={vi.fn()}
    />,
  )
  expect(screen.getByText('置顶到最近对话')).toBeTruthy()
  expect(screen.getByText('名称与分支关系保存在本机项目中，原会话记录继续保留。')).toBeTruthy()
  expect(screen.getByRole('button', { name: '核对摘要后另开对话' })).toBeTruthy()

  chooseLanguage('en')
  await waitFor(() => expect(screen.getByText('Pin to recent conversations')).toBeTruthy())
  expect(
    screen.getByText(
      'The name and branch relationship are saved in the local project; the original conversation record is kept.',
    ),
  ).toBeTruthy()
  expect(screen.getByRole('dialog').getAttribute('aria-label')).toBe('Organize chat')
  expect(screen.getByRole('button', { name: 'Verify the summary and start a new conversation' })).toBeTruthy()

  chooseLanguage('ja')
  await waitFor(() => expect(screen.getByText('最近の会話に固定')).toBeTruthy())
  expect(screen.getByRole('dialog').getAttribute('aria-label')).toBe('会話を整理')
  expect(screen.getByRole('button', { name: '要約を確認して新しい会話を始める' })).toBeTruthy()
})

it('switches Bundles labels and reports saved state without changing bundle data', async () => {
  const choice = { id: 'm1', version: '1.0', role: '总管', title: '精读', digest: 'digest-1' }
  const catalog = {
    revision: 1,
    catalog: [
      {
        id: 'm1',
        title: '精读',
        category: 'reading',
        inputs: '',
        result: '',
        example: '',
        instruction: '',
        revision: '1',
        latest: '1',
        hashes: {},
      },
    ],
    installed: { m1: { version: '1.0', digest: 'digest-1', enabled: true, role: '总管' } },
    history: [],
  }
  const post = vi.spyOn(api, 'post').mockResolvedValue({ conflict: false })
  vi.spyOn(api, 'get').mockImplementation(async (path) => {
    if (String(path) === '/workspaces/work/market') return catalog
    if (String(path) === '/workspaces/work/drafts')
      return { bundles: { revision: 0, value: JSON.stringify([{ name: '组合一', methods: [choice] }]) } }
    throw Error(String(path))
  })
  const use = vi.fn()
  withCache(<Bundles w="work" initial={[choice]} use={use} market={vi.fn()} close={vi.fn()} />)
  expect(await screen.findByText(/按顺序应用 1–4 种已启用的文字方法/)).toBeTruthy()
  fireEvent.change(screen.getByLabelText('组合名称'), { target: { value: '组合一' } })
  expect(screen.getByRole('button', { name: '更新组合' })).toBeTruthy()

  chooseLanguage('en')
  await waitFor(() => expect(screen.getByRole('button', { name: 'Update bundle' })).toBeTruthy())
  expect(screen.getByRole('dialog').getAttribute('aria-label')).toBe('Method bundles')
  fireEvent.click(screen.getByRole('button', { name: 'Update bundle' }))
  expect(await screen.findByText('Method bundle saved for this project.')).toBeTruthy()
  expect(post).toHaveBeenCalled()

  chooseLanguage('ja')
  await waitFor(() => expect(screen.getByRole('button', { name: '組み合わせを更新' })).toBeTruthy())
  expect(screen.getByRole('dialog').getAttribute('aria-label')).toBe('手法の組み合わせ')
  fireEvent.click(screen.getByRole('button', { name: '今回使う' }))
  expect(use).toHaveBeenCalledWith([choice])
})

it('switches Appearance density labels and keeps the stored preference', async () => {
  render(<Appearance close={vi.fn()} />)
  expect(screen.getByRole('button', { name: '紧凑' })).toBeTruthy()
  expect(screen.getByRole('button', { name: '标准' })).toBeTruthy()
  expect(screen.getByRole('button', { name: '舒适' })).toBeTruthy()

  chooseLanguage('en')
  await waitFor(() => expect(screen.getByRole('button', { name: 'Compact' })).toBeTruthy())
  expect(screen.getByRole('button', { name: 'Standard' })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Comfortable' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: 'Compact' }))
  expect(document.documentElement.dataset.density).toBe('compact')

  chooseLanguage('ja')
  await waitFor(() => expect(screen.getByRole('button', { name: 'コンパクト' })).toBeTruthy())
  expect(screen.getByRole('button', { name: '標準' })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'ゆったり' })).toBeTruthy()
})

it('switches RichText citation and table labels across zh-CN, en and ja', async () => {
  const read = vi.fn()
  render(
    <RichText
      text={'据原文 **[1:12]**\n\n| A | B |\n| --- | --- |\n| 1 | 2 |'}
      sources={['AA']}
      onRead={read}
    />,
  )
  fireEvent.click(screen.getByRole('button', { name: '材料 1 · 第 12 页' }))
  expect(read).toHaveBeenCalledWith('AA', 12)
  expect(document.querySelector('.tableflow')?.getAttribute('aria-label')).toBe('可横向滚动的表格')

  chooseLanguage('en')
  await waitFor(() => expect(screen.getByRole('button', { name: 'Material 1 · Page 12' })).toBeTruthy())
  expect(document.querySelector('.tableflow')?.getAttribute('aria-label')).toBe(
    'Horizontally scrollable table',
  )

  chooseLanguage('ja')
  await waitFor(() => expect(screen.getByRole('button', { name: '資料1 · 12ページ' })).toBeTruthy())
  expect(document.querySelector('.tableflow')?.getAttribute('aria-label')).toBe(
    '横スクロール可能な表',
  )
})

it('switches AppBar sidebar labels across zh-CN, en and ja', async () => {
  const toggle = vi.fn()
  const { rerender } = render(
    <AppBar folded toggle={toggle}>
      {null}
    </AppBar>,
  )
  expect(screen.getByRole('button', { name: '展开侧栏' })).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '展开侧栏' }))
  expect(toggle).toHaveBeenCalledTimes(1)
  rerender(
    <AppBar folded={false} toggle={toggle}>
      {null}
    </AppBar>,
  )
  expect(screen.getByRole('button', { name: '收起侧栏' })).toBeTruthy()

  chooseLanguage('en')
  await waitFor(() => expect(screen.getByRole('button', { name: 'Collapse sidebar' })).toBeTruthy())
  chooseLanguage('ja')
  await waitFor(() => expect(screen.getByRole('button', { name: 'サイドバーを折りたたむ' })).toBeTruthy())
})

it.each([
  [
    'zh-CN',
    '剪贴板接口不可用',
    '请检查剪贴板权限后重试',
    '原位错误',
  ],
  [
    'en',
    'Clipboard interface unavailable',
    'Check clipboard permissions and try again',
    'Original error',
  ],
  [
    'ja',
    'クリップボード機能を利用できません',
    'クリップボードの権限を確認して再試行してください',
    '元のエラー',
  ],
] as const)(
  'localizes clipboard messages without changing the thrown error in %s',
  async (language, unavailable, permission, original) => {
    chooseLanguage(language)
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: undefined })
    await expect(copyTextToClipboard('text')).rejects.toThrow(unavailable)
    expect(clipboardErrorMessage(new Error(original))).toBe(original)
    expect(clipboardErrorMessage(undefined)).toBe(permission)
  },
)

it('switches NextMessage stop copy and keeps the local draft during language changes', async () => {
  const stop = vi.fn()
  render(<NextMessage slot="misaka:next-test" working stop={stop} canMove move={vi.fn()} />)
  const area = screen.getByLabelText('下一条消息') as HTMLTextAreaElement
  fireEvent.change(area, { target: { value: '保留的草稿' } })
  expect(screen.getByTitle('仅停止当前回答')).toBeTruthy()

  chooseLanguage('en')
  await waitFor(() => expect(screen.getByTitle('Stop only the current reply')).toBeTruthy())
  expect((screen.getByLabelText('Next message') as HTMLTextAreaElement).value).toBe('保留的草稿')

  chooseLanguage('ja')
  await waitFor(() => expect(screen.getByTitle('現在の回答のみ停止')).toBeTruthy())
  expect((screen.getByLabelText('次のメッセージ') as HTMLTextAreaElement).value).toBe('保留的草稿')
  fireEvent.click(screen.getByRole('button', { name: '回答を停止' }))
  expect(stop).toHaveBeenCalledTimes(1)
})
