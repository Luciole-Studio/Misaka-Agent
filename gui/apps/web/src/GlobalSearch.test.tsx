// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { api } from './api'
import { chooseLanguage } from './locale'
import { GlobalSearch } from './GlobalSearch'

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
  chooseLanguage('system')
})

const projects = [{ id: 'workspace-a', name: 'Project A', createdAt: '' }]

it.each([
  [
    'zh-CN',
    '跨项目搜索',
    '关键词',
    '本机查找',
    ['材料全文', '包含我的私注', '已归档项目'],
    '1 条结果 · 3 页 · 2 个项目不完整 · 达到检索上限，请缩小范围',
  ],
  [
    'en',
    'Search projects',
    'Keywords',
    'Find on device',
    ['Source text', 'My private notes', 'Archived projects'],
    '1 results · 3 pages · 2 incomplete projects · Search limit reached',
  ],
  [
    'ja',
    'プロジェクト横断検索',
    'キーワード',
    'この端末で検索',
    ['資料全文', '個人メモを含む', 'アーカイブ済み'],
    '1件 · 3ページ · 2件未完了 · 検索上限に達しました',
  ],
] as const)(
  'renders project-wide search controls and results in %s without changing request values',
  async (language, title, keywords, search, options, summary) => {
    chooseLanguage(language)
    const post = vi.spyOn(api, 'post').mockResolvedValue({
      items: [{ workspace: 'workspace-a', kind: 'note', excerpt: 'Matched excerpt', page: 2 }],
      limited: true,
      skipped: 2,
      pages: 3,
    })
    render(<GlobalSearch projects={projects} close={vi.fn()} go={vi.fn()} />)
    expect(screen.getByRole('heading', { name: title })).toBeTruthy()
    const input = screen.getByLabelText(keywords) as HTMLInputElement
    for (const option of options) expect(screen.getByText(option)).toBeTruthy()
    fireEvent.change(input, { target: { value: '登记名册' } })
    fireEvent.click(screen.getByRole('button', { name: search }))
    expect(await screen.findByText(summary)).toBeTruthy()
    expect(post).toHaveBeenCalledWith('/search', {
      term: '登记名册',
      privateNotes: false,
      fullText: true,
      archives: false,
    })
    expect(screen.getByText('Matched excerpt')).toBeTruthy()
    expect(screen.getByText(/Project A · note · p\.2/)).toBeTruthy()
  },
)
