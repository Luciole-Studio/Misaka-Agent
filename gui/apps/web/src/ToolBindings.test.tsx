// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache } from './api'
import { chooseLanguage } from './locale'
import { ResearchTool, ToolBindings } from './ToolBindings'
import type { DeskRun } from './desk/service'

const remote = (account: string) => ({
  name: 'Notion',
  account,
  provider: 'notion',
  grant: account,
  loggedIn: true,
  needsLogin: true,
  tools: { 'notion-search': { access: 'read', schema: { type: 'object' } } },
})

const bindingData = {
  multiMcp: true,
  tools: {},
  private: false,
  connections: { a: remote('甲'), b: remote('乙') },
  bindings: {},
  history: [],
}

beforeEach(() => chooseLanguage('zh-CN'))
afterEach(() => {
  cleanup()
  cache.clear()
  localStorage.clear()
  vi.restoreAllMocks()
  chooseLanguage('system')
})

it.each([
  [
    'zh-CN',
    '此版本需要的工具',
    '只允许本项目的指定技能提出操作。外部查询先预览，每次新建条目或笔记都要确认。',
    '选择连接 · mcp.notion-search',
    '确认绑定所选工具',
  ],
  [
    'en',
    'Tools required by this version',
    'Only the designated skills in this project may request operations. External queries are previewed first, and every new item or note requires confirmation.',
    'Choose connection · mcp.notion-search',
    'Confirm selected tool bindings',
  ],
  [
    'ja',
    'この版で必要なツール',
    'このプロジェクトで指定されたスキルだけが操作を要求できます。外部クエリはまずプレビューし、新しいアイテムやノートは毎回確認が必要です。',
    '接続を選択 · mcp.notion-search',
    '選択したツールの連携を確認',
  ],
] as const)('renders and binds tools in %s', async (language, legend, hint, connection, confirm) => {
  chooseLanguage(language)
  vi.spyOn(api, 'get').mockResolvedValue(bindingData)
  const post = vi.spyOn(api, 'post').mockResolvedValue({ revision: 1 })
  render(
    <QueryClientProvider client={cache}>
      <ToolBindings w="w" skillId="skill" digest="sha" requires={['mcp.notion-search']} />
    </QueryClientProvider>,
  )
  expect(await screen.findByText(legend)).toBeTruthy()
  expect(screen.getByText(hint)).toBeTruthy()
  fireEvent.change(screen.getByLabelText(connection), { target: { value: '乙' } })
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(screen.getByRole('button', { name: confirm }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'bind',
    skillId: 'skill',
    digest: 'sha',
    grants: { 'mcp.notion-search': '乙' },
  })
})

it.each([
  [
    'zh-CN',
    '核对目标与重复项',
    '将新建一个对象。Zotero 可能再次请求本机写入许可。',
    '确认写入 Zotero',
  ],
  [
    'en',
    'Review target and duplicates',
    'This will create a new object. Zotero may ask for local write permission again.',
    'Confirm write to Zotero',
  ],
  [
    'ja',
    '対象と重複を確認',
    '新しいオブジェクトを作成します。Zotero が端末内書き込みの許可を再度求める場合があります。',
    'Zotero への書き込みを確認',
  ],
] as const)('renders and confirms a Zotero write in %s', async (language, preview, warning, confirm) => {
  chooseLanguage(language)
  vi.spyOn(api, 'get').mockResolvedValue({
    ...bindingData,
    connections: {
      zotero: { name: 'Zotero', grant: 'zotero', server: 'http://localhost:23119', collections: [] },
    },
  })
  const post = vi.spyOn(api, 'post').mockResolvedValue({
    id: 'op',
    tool: 'zotero.note',
    digest: 'stamp',
    state: 'pending',
    account: 'Zotero',
    destination: 'local',
    args: { text: 'Note body' },
  })
  const run = {
    id: 'run',
    workspaceId: 'w',
    toolRequest: { id: 'request', tool: 'zotero.note', role: 'Reviewer', args: { text: 'Note body' } },
    method: { title: 'Method' },
  } as unknown as DeskRun
  render(
    <QueryClientProvider client={cache}>
      <ResearchTool w="w" run={run} />
    </QueryClientProvider>,
  )
  fireEvent.click(await screen.findByRole('button', { name: preview }))
  expect(await screen.findByText(warning)).toBeTruthy()
  expect(screen.getByDisplayValue('Note body')).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: confirm }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
  expect(post.mock.calls[1][1]).toEqual({ action: 'confirm', id: 'op', digest: 'stamp' })
})
