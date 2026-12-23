// @vitest-environment jsdom
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api, cache } from './api'
import { chooseLanguage } from './locale'
import { Feedback } from './Feedback'
vi.mock('./GitHubLogin', () => ({
  GitHubLogin: () => null,
  useGitHub: () => ({ data: { accounts: ['reviewer'] } }),
}))
beforeEach(() => {
  chooseLanguage('zh-CN')
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
  vi.spyOn(api, 'get').mockResolvedValue({ repo: 'synthetic/local', items: [] })
})
afterEach(() => {
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
  chooseLanguage('system')
})
it('locally drafts only the supplied feedback without posting or searching', async () => {
  const post = vi.spyOn(api, 'post')
  const initial = '建议让模型设置支持收藏。\n我的账户需要经常切换。'
  render(
    <QueryClientProvider client={cache}>
      <Feedback initial={initial} w="work" close={() => {}} />
    </QueryClientProvider>,
  )
  expect((screen.getByLabelText('标题') as HTMLTextAreaElement).value).toBe('建议让模型设置支持收藏')
  expect((screen.getByLabelText('反馈分类') as HTMLSelectElement).value).toBe('models')
  expect((screen.getByLabelText('反馈类型') as HTMLSelectElement).value).toBe('idea')
  expect((screen.getByLabelText('实际表现') as HTMLTextAreaElement).value).toBe(initial)
  expect(post).not.toHaveBeenCalled()
})
async function open() {
  render(
    <QueryClientProvider client={cache}>
      <Feedback w="work" close={() => {}} />
    </QueryClientProvider>,
  )
  fireEvent.change(screen.getByLabelText('标题'), { target: { value: '测试标题' } })
  fireEvent.change(screen.getByLabelText('实际表现'), { target: { value: '要保留的原文' } })
  fireEvent.click(screen.getByText('查重并预览公开内容'))
  const confirm = await screen.findByText('确认公开发布 Issue')
  await waitFor(() => expect((confirm as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(confirm)
}
const draft = {
  repo: 'synthetic/local',
  public: { title: '测试标题', body: '要保留的原文' },
  confirmation: 'check',
  matches: [],
}
it('preserves the editable feedback if GitHub refuses it', async () => {
  const post = vi.spyOn(api, 'post').mockResolvedValueOnce(draft).mockResolvedValueOnce({ state: 'rejected' })
  await open()
  expect(((await screen.findByLabelText('实际表现')) as HTMLTextAreaElement).value).toBe('要保留的原文')
  expect(screen.getByText(/GitHub 已拒绝/)).toBeTruthy()
  expect(post).toHaveBeenCalledTimes(2)
})
it('reports a published issue with the localized number and shows the unconfirmed label', async () => {
  chooseLanguage('en')
  const post = vi
    .spyOn(api, 'post')
    .mockResolvedValueOnce(draft)
    .mockResolvedValueOnce({ number: 42, state: 'open' })
  await (async () => {
    render(
      <QueryClientProvider client={cache}>
        <Feedback w="work" close={() => {}} />
      </QueryClientProvider>,
    )
    fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Synthetic title' } })
    fireEvent.change(screen.getByLabelText('Actual result'), { target: { value: 'Synthetic body' } })
    fireEvent.click(screen.getByRole('button', { name: 'Check duplicates and preview' }))
    const confirm = (await screen.findByRole('button', { name: 'Publish public issue' })) as HTMLButtonElement
    await waitFor(() => expect(confirm.disabled).toBe(false))
    fireEvent.click(confirm)
  })()
  expect(await screen.findByText('Published #42')).toBeTruthy()
  expect(post.mock.calls.map((row) => (row[1] as { action: string }).action)).toEqual(['draft', 'publish'])
})
it('after a lost response checks only the receipt, never republishes, and preserves input', async () => {
  const post = vi
    .spyOn(api, 'post')
    .mockResolvedValueOnce(draft)
    .mockRejectedValueOnce(new TypeError('offline'))
    .mockResolvedValue({ state: 'unknown' })
  await open()
  const check = await screen.findByText('只查提交回执')
  await waitFor(() => expect((check as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(check)
  await waitFor(() => expect(post).toHaveBeenCalledTimes(4))
  expect(post.mock.calls.map((row) => (row[1] as { action: string }).action)).toEqual([
    'draft',
    'publish',
    'receipt',
    'receipt',
  ])
  expect(new Set(post.mock.calls.map((row) => (row[1] as { requestId: string }).requestId)).size).toEqual(1)
  await waitFor(() => expect((screen.getByText('返回修改') as HTMLButtonElement).disabled).toBe(false))
  fireEvent.click(screen.getByText('返回修改'))
  expect((screen.getByLabelText('标题') as HTMLTextAreaElement).value).toBe('测试标题')
  expect((screen.getByLabelText('实际表现') as HTMLTextAreaElement).value).toBe('要保留的原文')
})

it.each([
  {
    language: 'zh-CN',
    summary: '反馈与建议',
    title: '标题',
    category: '反馈分类',
    actual: '实际表现',
    options: ['阅读', '模型', '稿件', '研究', '安装', '工作台'],
    hint: '已从输入框在本机起草，请核对并删去私人内容。预览并确认前不会上传正文。',
    preview: '查重并预览公开内容',
    publish: '确认公开发布 Issue',
    edit: '返回修改',
    repo: '公开仓库',
    rejected: 'GitHub 已拒绝这次提交。请检查权限、内容或用量限制，修改后重新预览。',
    rejectedLabel: '提交已拒绝',
    receipt: '只查提交回执',
  },
  {
    language: 'en',
    summary: 'Send feedback',
    title: 'Title',
    category: 'Category',
    actual: 'Actual result',
    options: ['Reading', 'Model', 'Manuscript', 'Research', 'Install', 'Workspace'],
    hint: 'Drafted locally from your input. Remove private information. Text is shared only after preview and confirmation.',
    preview: 'Check duplicates and preview',
    publish: 'Publish public issue',
    edit: 'Edit draft',
    repo: 'Public repository',
    rejected: 'GitHub rejected the submission. Check permissions, content or rate limits, then preview again.',
    rejectedLabel: 'Rejected',
    receipt: 'Check receipt only',
  },
  {
    language: 'ja',
    summary: 'フィードバック',
    title: 'タイトル',
    category: '分類',
    actual: '実際の結果',
    options: ['読解', 'モデル', '原稿', '調査', 'インストール', 'ワークスペース'],
    hint: '入力から端末内で下書きを作成しました。個人情報を削除してください。確認前には本文を送信しません。',
    preview: '重複を調べて公開内容を確認',
    publish: 'Issue を公開',
    edit: '修正する',
    repo: '公開リポジトリ',
    rejected: 'GitHub に拒否されました。権限、内容、制限を確認後にもう一度プレビューしてください。',
    rejectedLabel: '拒否',
    receipt: '送信記録のみ確認',
  },
] as const)(
  'renders feedback form, preview and rejection states in $language without changing draft values',
  async ({ language, summary, title, category, actual, options, hint, preview, publish, edit, repo, rejected, rejectedLabel, receipt }) => {
    chooseLanguage(language)
    const post = vi.spyOn(api, 'post').mockResolvedValueOnce(draft).mockResolvedValueOnce({ state: 'rejected' })
    render(
      <QueryClientProvider client={cache}>
        <Feedback initial={'建议让模型设置支持收藏。\n账户需要经常切换。'} w="work" close={() => {}} />
      </QueryClientProvider>,
    )
    expect(screen.getByRole('heading', { name: summary })).toBeTruthy()
    expect(screen.getByText(hint)).toBeTruthy()
    expect(screen.getByText(new RegExp(repo))).toBeTruthy()
    expect((screen.getByLabelText(title) as HTMLTextAreaElement).value).toBe('建议让模型设置支持收藏')
    expect((screen.getByLabelText(actual) as HTMLTextAreaElement).value).toBe('建议让模型设置支持收藏。\n账户需要经常切换。')
    const select = screen.getByLabelText(category) as HTMLSelectElement
    expect([...select.options].map((option) => option.textContent)).toEqual([...options])
    expect(select.value).toBe('models')
    fireEvent.click(screen.getByRole('button', { name: preview }))
    const confirm = (await screen.findByRole('button', { name: publish })) as HTMLButtonElement
    await waitFor(() => expect(confirm.disabled).toBe(false))
    expect(screen.getByRole('button', { name: edit })).toBeTruthy()
    fireEvent.click(confirm)
    expect(await screen.findByText(rejected)).toBeTruthy()
    expect(post).toHaveBeenCalledTimes(2)
    expect((screen.getByLabelText(title) as HTMLTextAreaElement).value).toBe('建议让模型设置支持收藏')
  },
)

it('shows localized rejected and unconfirmed issue labels and receipt-only control', async () => {
  chooseLanguage('en')
  vi.spyOn(api, 'get').mockResolvedValue({
    repo: 'synthetic/local',
    items: [
      { title: 'Rejected one', number: 0, url: 'https://example.invalid/1', state: 'rejected', updated: 1, unread: false, comments: [] },
      { title: 'Unconfirmed one', number: 0, url: 'https://example.invalid/2', state: 'unknown', updated: 1, unread: false, comments: [] },
    ],
  })
  const post = vi
    .spyOn(api, 'post')
    .mockResolvedValueOnce(draft)
    .mockRejectedValueOnce(new TypeError('offline'))
    .mockResolvedValue({ state: 'unknown' })
  render(
    <QueryClientProvider client={cache}>
      <Feedback w="work" close={() => {}} />
    </QueryClientProvider>,
  )
  expect(await screen.findByText(/Rejected/)).toBeTruthy()
  expect(screen.getByText(/Unconfirmed/)).toBeTruthy()
  fireEvent.change(screen.getByLabelText('Title'), { target: { value: 'Synthetic title' } })
  fireEvent.change(screen.getByLabelText('Actual result'), { target: { value: 'Synthetic body' } })
  fireEvent.click(screen.getByRole('button', { name: 'Check duplicates and preview' }))
  const confirm = (await screen.findByRole('button', { name: 'Publish public issue' })) as HTMLButtonElement
  await waitFor(() => expect(confirm.disabled).toBe(false))
  fireEvent.click(confirm)
  const receipt = (await screen.findByRole('button', { name: 'Check receipt only' })) as HTMLButtonElement
  await waitFor(() => expect(receipt.disabled).toBe(false))
  expect(post.mock.calls.map((row) => (row[1] as { action: string }).action)).toEqual(['draft', 'publish', 'receipt'])
})
