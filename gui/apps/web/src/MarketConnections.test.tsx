// @vitest-environment jsdom
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache, ServiceError } from './api'
import { Connections } from './MarketConnections'
import { chooseLanguage } from './locale'

vi.mock('./Vault', () => ({ Vault: () => null }))
vi.mock('./ToolBindings', () => ({ ToolConnections: () => null }))

afterEach(() => {
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
  chooseLanguage('system')
})

it.each([
  [
    'zh-CN',
    'Zotero · 本机只读',
    '连接 Zotero',
    '查找题名或作者',
    'PDF · 附件版本 1',
    '查看可选批注',
    '第 2 页 · Source quote',
    '导入所选 1 份 PDF 与题录',
    '已导入 1 份，沿用原版本 0 份。',
    '另存 1 条私人批注。',
    '已断开连接。已导入的副本仍在项目里，材料授权可在「原文与共读」中单独撤回。',
    '本地文件夹',
    '选择文件夹',
  ],
  [
    'en',
    'Zotero · Local read-only',
    'Connect Zotero',
    'Search title or author',
    'PDF · Attachment version 1',
    'Review annotations',
    'Page 2 · Source quote',
    'Import 1 selected PDFs and metadata',
    'Imported 1; reused 0 existing versions.',
    'Saved 1 private annotations separately.',
    'Disconnected. Imported copies remain in the project; source permissions can be revoked separately in Reading.',
    'Local folder',
    'Choose folder',
  ],
  [
    'ja',
    'Zotero · 端末内で読み取り専用',
    'Zotero に接続',
    '題名または著者を検索',
    'PDF · 添付ファイルの版 1',
    '注釈を確認',
    '2 ページ · Source quote',
    '選択した PDF と書誌情報 1 件を取り込む',
    '1 件を取り込み、既存の版を 0 件使用しました。',
    '個人メモを 1 件別に保存しました。',
    '切断しました。取り込んだコピーはプロジェクトに残ります。資料の権限は「原文と共読」で個別に撤回できます。',
    'ローカルフォルダー',
    'フォルダーを選択',
  ],
] as const)(
  'renders Zotero connection, annotation import and revocation in %s',
  async (
    language,
    heading,
    connect,
    search,
    attachment,
    annotations,
    page,
    importSelected,
    imported,
    savedNotes,
    disconnected,
    folderHeading,
    chooseFolder,
  ) => {
    chooseLanguage(language)
    const item = {
      key: 'item',
      version: 1,
      title: 'Paper',
      author: 'Author',
      date: '2026',
      type: 'journalArticle',
      publication: 'Journal',
      doi: '',
    }
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path === '/web') throw new ServiceError(404, 'missing')
      return { records: [] } as never
    })
    vi.spyOn(api, 'post').mockImplementation(async (_path: string, body: unknown) => {
      const action = (body as { action: string }).action
      if (action === 'connect') return { session: 'session', collections: [] }
      if (action === 'list') return { entries: [item] }
      if (action === 'files')
        return { item, attachments: [{ key: 'pdf', version: 1, name: 'paper.pdf', managed: true }] }
      if (action === 'notes')
        return {
          notes: [{ key: 'note', version: 1, page: 2, quote: 'Source quote', comment: 'Private note' }],
        }
      if (action === 'import')
        return {
          id: 'source',
          name: 'paper.pdf',
          reused: false,
          annotations: 1,
          skipped: 0,
          pages: 1,
          size: 1,
        }
      return {}
    })
    const onImport = vi.fn()
    render(
      <QueryClientProvider client={cache}>
        <Connections w="w" onImport={onImport} />
      </QueryClientProvider>,
    )
    expect(screen.getByRole('heading', { name: heading })).toBeTruthy()
    expect(screen.getByRole('heading', { name: folderHeading })).toBeTruthy()
    expect(screen.getByRole('button', { name: chooseFolder })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: connect }))
    expect(await screen.findByPlaceholderText(search)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /Paper/ }))
    expect(await screen.findByText(attachment)).toBeTruthy()
    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(screen.getByRole('button', { name: annotations }))
    expect(await screen.findByText(page)).toBeTruthy()
    expect(screen.getByText('Private note')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: importSelected }))
    await waitFor(() => expect(onImport).toHaveBeenCalledWith(['source']))
    const note = screen.getByText((_, element) => element?.className === 'market-note' && !!element.textContent?.includes(imported))
    expect(note.textContent).toContain(imported)
    expect(note.textContent).toContain(savedNotes)
    fireEvent.click(
      screen.getByRole('button', {
        name: language === 'zh-CN' ? '断开连接' : language === 'en' ? 'Disconnect' : '接続解除',
      }),
    )
    expect(await screen.findByText(disconnected)).toBeTruthy()
  },
)
