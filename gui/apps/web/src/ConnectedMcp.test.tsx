// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache } from './api'
import { ToolConnections, ToolBindings } from './ToolBindings'
import { McpAccounts, McpForm } from './ConnectedMcp'
import { chooseLanguage } from './locale'

beforeEach(() => chooseLanguage('zh-CN'))
afterEach(() => {
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
  delete window.misakaDesktop
  chooseLanguage('system')
})

function connection(account: string, overrides: Record<string, unknown> = {}) {
  return {
    name: 'Notion',
    account,
    url: 'https://mcp.notion.com/mcp',
    provider: 'notion',
    grant: account,
    loggedIn: true,
    needsLogin: true,
    tools: {
      'notion-search': { access: 'read', schema: { required: ['query'] } },
      'notion-create-pages': { access: 'create', schema: { required: ['pages', 'parent'] } },
    },
    ...overrides,
  }
}
function data(overrides: Record<string, unknown> = {}) {
  return {
    multiMcp: true,
    tools: {},
    connections: { a: connection('甲'), b: connection('乙') },
    accounts: [
      { id: 'a', connection: '甲', provider: 'notion', account: '甲', loggedIn: true, roles: {} },
      { id: 'b', connection: '乙', provider: 'notion', account: '乙', loggedIn: true, roles: {} },
    ],
    bindings: {},
    history: [],
    private: false,
    ...overrides,
  }
}
function mock(value = data(), implement?: (body: { action: string; [key: string]: unknown }) => unknown) {
  vi.spyOn(api, 'get').mockImplementation(async (path) =>
    path.includes('/github')
      ? ({ accounts: [], registered: true } as never)
      : path === '/service-catalog'
        ? ({ providers: [] } as never)
        : (value as never),
  )
  return vi.spyOn(api, 'post').mockImplementation(async (_path: string, body?: unknown) => {
    const command = body as { action: string; [key: string]: unknown }
    if (implement) return implement(command) as never
    if (command.action === 'preview')
      return {
        id: 'r1',
        tool: command.tool,
        digest: 'stamp',
        state: 'pending',
        account: '乙',
        role: 'author',
        access: 'create',
        destination: 'https://mcp.notion.com/mcp',
        args: command.args,
      } as never
    return { revision: 1, receiptId: 'receipt-' + command.action, requestId: command.requestId } as never
  })
}
const wrap = (children: React.ReactNode) => (
  <QueryClientProvider client={cache}>{children}</QueryClientProvider>
)

it('requires an explicit account for identical names, then previews a single Notion page', async () => {
  const post = mock()
  render(wrap(<ToolConnections w="w" />))
  fireEvent.click(await screen.findByText(/工具绑定与写入/))
  fireEvent.change(screen.getByLabelText('单独使用工具'), { target: { value: 'mcp.notion-create-pages' } })
  expect(screen.queryByText('预览操作')).toBeNull()
  fireEvent.change(screen.getByLabelText('本次使用的连接'), { target: { value: '乙' } })
  fireEvent.change(screen.getByLabelText('父页面 ID'), { target: { value: 'abc' } })
  fireEvent.change(screen.getByLabelText('新页面标题'), { target: { value: '新笔记' } })
  fireEvent.change(screen.getByLabelText('笔记正文'), { target: { value: '首段' } })
  fireEvent.click(screen.getByText('预览操作'))
  await screen.findByText('确认调用此工具')
  expect(post).toHaveBeenCalledTimes(1)
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'preview',
    connection: '乙',
    role: 'author',
    tool: 'mcp.notion-create-pages',
    args: { parent: { page_id: 'abc' }, pages: [{ properties: { title: '新笔记' }, content: '首段' }] },
  })
  expect(screen.getByText(/角色.*author/)).toBeTruthy()
  expect(screen.getByText(/费用/)).toBeTruthy()
  fireEvent.change(screen.getByLabelText('本次使用的连接'), { target: { value: '甲' } })
  expect(screen.queryByText('确认调用此工具')).toBeNull()
})

it('executes a preview only after an explicit confirmation click', async () => {
  const post = mock(data({ connections: { only: connection('only') }, accounts: [] }), (body) =>
    body.action === 'preview'
      ? {
          id: 'op-1',
          tool: body.tool,
          digest: 'stamp',
          state: 'pending',
          account: 'only',
          role: 'author',
          access: 'read',
          destination: 'https://mcp.notion.com/mcp',
          args: body.args,
        }
      : { id: 'op-1', tool: 'mcp.notion-search', digest: 'stamp', state: 'done', result: { result: 'ok' } },
  )
  render(wrap(<ToolConnections w="w" />))
  fireEvent.click(await screen.findByText(/工具绑定与写入/))
  fireEvent.change(screen.getByLabelText('单独使用工具'), { target: { value: 'mcp.notion-search' } })
  fireEvent.change(screen.getByLabelText('检索词'), { target: { value: '年表' } })
  fireEvent.click(screen.getByText('预览操作'))
  await screen.findByText('确认调用此工具')
  expect(post).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByText('确认调用此工具'))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
  expect(post.mock.calls[1][1]).toEqual({ action: 'confirm', id: 'op-1', digest: 'stamp' })
  expect(await screen.findByText(/回执 op-1/)).toBeTruthy()
})

it('binds a specific remote account to a single reviewed skill version', async () => {
  const post = mock()
  render(wrap(<ToolBindings w="w" skillId="m" digest="sha" requires={['mcp.notion-search']} />))
  fireEvent.change(await screen.findByLabelText('选择连接 · mcp.notion-search'), { target: { value: '乙' } })
  fireEvent.click(screen.getByRole('checkbox'))
  fireEvent.click(screen.getByText('确认绑定所选工具'))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'bind',
    skillId: 'm',
    digest: 'sha',
    grants: { 'mcp.notion-search': '乙' },
  })
})

it('opens the selected account from an @ mention without calling its tools', async () => {
  const post = mock()
  render(wrap(<ToolConnections w="w" initialConnection="b" />))
  const chooser = (await screen.findByLabelText('本次使用的连接')) as HTMLSelectElement
  expect(chooser.value).toBe('乙')
  expect((screen.getByLabelText('单独使用工具') as HTMLSelectElement).value).toBe('mcp.notion-search')
  expect(chooser.closest('details')?.open).toBe(true)
  expect(post).not.toHaveBeenCalled()
})

it('offers a typed form for scalar MCP operations, preserving zero and false in the preview', async () => {
  const value = data({
    connections: {
      library: {
        name: 'MCP',
        url: 'https://example.test',
        grant: 'only',
        tools: {
          find: {
            access: 'read',
            schema: {
              type: 'object',
              properties: {
                query: { type: 'string' },
                offset: { type: 'integer' },
                titles: { type: 'boolean' },
              },
              required: ['query'],
            },
          },
          complex: { access: 'read', schema: { type: 'object', properties: { args: { type: 'array' } } } },
        },
      },
    },
    accounts: [],
  })
  const post = mock(value, () => ({ id: 'op', state: 'pending', tool: 'mcp.find', args: {} }))
  render(wrap(<ToolConnections w="p" initialConnection="library" />))
  fireEvent.change(await screen.findByLabelText('检索词'), { target: { value: '年表' } })
  fireEvent.change(screen.getByLabelText('offset'), { target: { value: '0' } })
  fireEvent.change(screen.getByLabelText('titles'), { target: { value: 'false' } })
  fireEvent.click(screen.getByText('预览操作'))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({
    connection: 'only',
    tool: 'mcp.find',
    args: { query: '年表', offset: 0, titles: false },
  })
  fireEvent.change(screen.getByLabelText('单独使用工具'), { target: { value: 'mcp.complex' } })
  expect(screen.getByLabelText('参数 JSON')).toBeTruthy()
})

it('shows six provider types and disables external accounts in offline or private mode', async () => {
  const local = connection('local', {
    name: '本地文件夹',
    provider: 'folder',
    grant: 'local',
    local: true,
    needsLogin: false,
    roles: { author: ['read'] },
    tools: { search_files: { access: 'read', schema: { type: 'object' } } },
  })
  mock(
    data({
      offline: true,
      private: true,
      connections: { local, remote: connection('remote') },
      accounts: [],
    }),
  )
  render(wrap(<ToolConnections w="w" />))
  fireEvent.click(await screen.findByText(/工具绑定与写入/))
  expect(screen.getAllByText('GitHub').length).toBeGreaterThan(0)
  expect(screen.getAllByText('Notion').length).toBeGreaterThan(0)
  expect(screen.getAllByText('Obsidian').length).toBeGreaterThan(0)
  expect(screen.getAllByText('Zotero').length).toBeGreaterThan(0)
  expect(screen.getAllByText('本地文件夹').length).toBeGreaterThan(0)
  expect(screen.getAllByText('通用 MCP').length).toBeGreaterThan(0)
  const provider = screen.getByLabelText('MCP 提供者') as HTMLSelectElement
  expect([...provider.options].find((option) => option.value === 'github')?.disabled).toBe(true)
  expect([...provider.options].find((option) => option.value === 'folder')?.disabled).toBe(false)
  const reconnect = screen.getAllByRole('button', { name: '重连' }) as HTMLButtonElement[]
  expect(
    reconnect.find((button) => button.closest('.mcp-account-row')?.textContent?.includes('local'))?.disabled,
  ).toBe(false)
  expect(
    reconnect.find((button) => button.closest('.mcp-account-row')?.textContent?.includes('remote'))?.disabled,
  ).toBe(true)
  expect(screen.getAllByText(/只显示本机能力/).length).toBeGreaterThan(0)
})

it('revokes an account only after confirmation and reports the receipt', async () => {
  const post = mock()
  render(wrap(<ToolConnections w="w" />))
  fireEvent.click(await screen.findByText(/工具绑定与写入/))
  fireEvent.click(screen.getAllByRole('button', { name: '撤销账户授权' })[0])
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '确认撤权' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({ action: 'revoke', id: '甲' })
  expect(await screen.findByText(/回执 receipt-revoke/)).toBeTruthy()
})

it('reconnects an account only after confirmation', async () => {
  const post = mock()
  render(wrap(<ToolConnections w="w" />))
  fireEvent.click(await screen.findByText(/工具绑定与写入/))
  fireEvent.click(screen.getAllByRole('button', { name: '重连' })[0])
  expect(post).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '确认重连' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({ action: 'reconnect', id: '甲' })
})

it('shows role authorization, grants write access, and revokes the role', async () => {
  const post = mock(
    data({
      connections: { only: connection('only', { roles: { author: ['read'] } }) },
      accounts: [],
    }),
  )
  render(wrap(<ToolConnections w="w" />))
  fireEvent.click(await screen.findByText(/工具绑定与写入/))
  expect(screen.getByText(/角色授权.*author:read/)).toBeTruthy()
  const write = screen.getByRole('option', { name: 'mcp.notion-create-pages' }) as HTMLOptionElement
  expect(write.disabled).toBe(true)
  fireEvent.change(screen.getByLabelText('MCP 角色权限'), { target: { value: 'write' } })
  fireEvent.click(screen.getByRole('button', { name: '授权角色' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'grantRole',
    id: 'only',
    role: 'author',
    access: ['write'],
  })
  fireEvent.click(screen.getByRole('button', { name: '撤销角色 author' }))
  fireEvent.click(screen.getByRole('button', { name: '确认撤销角色 author' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
  expect(post.mock.calls[1][1]).toMatchObject({ action: 'revokeRole', id: 'only', role: 'author' })
})

it('returns receipts for local tool search and default-account selection', async () => {
  const post = mock(data(), (body) =>
    body.action === 'search'
      ? {
          action: 'search',
          matches: [
            {
              id: 'a',
              connection: '甲',
              provider: 'notion',
              account: '甲',
              tool: 'mcp.notion-search',
              access: 'read',
            },
          ],
          calls: 0,
          network: false,
          receiptId: 'search-1',
        }
      : { receiptId: 'select-1', revision: 2 },
  )
  render(wrap(<ToolConnections w="w" />))
  fireEvent.click(await screen.findByText(/工具绑定与写入/))
  fireEvent.click(screen.getByText('检索工具与查询回执'))
  fireEvent.click(screen.getByText('检索本机目录'))
  expect(await screen.findByText(/检索回执 search-1/)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: '选为默认账户' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(2))
  expect(post.mock.calls[1][1]).toMatchObject({
    action: 'select',
    tool: 'mcp.notion-search',
    connection: '甲',
  })
  expect(await screen.findByText(/回执 select-1/)).toBeTruthy()
})

it('offers reconciliation for an unknown MCP result without replaying the write', async () => {
  const post = mock(
    data({
      history: [
        {
          id: 'unknown-1',
          tool: 'mcp.notion-create-pages',
          digest: 'stamp',
          state: 'unknown',
          destination: 'https://mcp.notion.com/mcp',
          key: 'key',
          args: { pages: [] },
          account: '甲',
          access: 'create',
        },
      ],
    }),
  )
  render(wrap(<ToolConnections w="w" />))
  fireEvent.click(await screen.findByText(/工具绑定与写入/))
  fireEvent.click(screen.getByText(/最近的工具操作/))
  expect(screen.getByText('mcp.notion-create-pages · 结果未知')).toBeTruthy()
  expect(screen.queryByText('确认调用此工具')).toBeNull()
  fireEvent.click(screen.getByRole('button', { name: '回查目标，不重复写入' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toEqual({ action: 'reconcile', id: 'unknown-1', digest: 'stamp' })
})

it('keeps the legacy single-connection MCP form when multi-account metadata is absent', async () => {
  const post = mock(data({ multiMcp: false, accounts: undefined }))
  render(wrap(<ToolConnections w="w" />))
  fireEvent.click(await screen.findByText(/工具绑定与写入/))
  expect(screen.queryByText('MCP 多账户')).toBeNull()
  expect(screen.getAllByRole('button', { name: /断开并移除/ })).toHaveLength(2)
  fireEvent.click(screen.getByText('添加或重新登录 MCP 服务'))
  fireEvent.change(screen.getByLabelText('服务地址'), { target: { value: 'https://example.test/mcp' } })
  fireEvent.change(screen.getByLabelText('访问令牌（可选）'), { target: { value: 'temporary-token' } })
  fireEvent.click(screen.getByRole('button', { name: '测试并绑定' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'connectMcp',
    url: 'https://example.test/mcp',
    token: 'temporary-token',
  })
  expect(screen.queryByDisplayValue('temporary-token')).toBeNull()
})

it('shows a material receipt after importing an MCP read result', async () => {
  mock(
    data({
      history: [
        {
          id: 'read-1',
          tool: 'mcp.notion-search',
          digest: 'stamp',
          state: 'done',
          destination: 'https://mcp.notion.com/mcp',
          key: 'key',
          args: { query: '年表' },
          account: '甲',
          access: 'read',
          result: { result: '检索结果正文' },
        },
      ],
    }),
  )
  vi.spyOn(api, 'file').mockResolvedValue({
    id: 'material-1',
    name: 'note.txt',
    kind: 'txt',
    size: 6,
    pages: 1,
  })
  render(wrap(<ToolConnections w="w" />))
  fireEvent.click(await screen.findByText(/工具绑定与写入/))
  fireEvent.click(screen.getByText(/最近的工具操作/))
  fireEvent.click(screen.getByRole('button', { name: '将本次结果作为本机材料导入' }))
  expect(await screen.findByText(/已导入.*note.txt.*回执 material-1/)).toBeTruthy()
  expect(api.file).toHaveBeenCalledWith('/workspaces/w/materials', expect.any(File))
})

it('localizes MCP account and provider labels', async () => {
  mock()
  chooseLanguage('en')
  render(wrap(<ToolConnections w="w" />))
  fireEvent.click(await screen.findByText(/Tool bindings and writes/))
  expect(screen.getByText('MCP accounts')).toBeTruthy()
  expect(screen.getByText('Add an MCP account')).toBeTruthy()
  expect(screen.getAllByText('Local folder').length).toBeGreaterThan(0)
  expect(screen.getAllByText('Generic MCP').length).toBeGreaterThan(0)
  cleanup()
  chooseLanguage('ja')
  render(wrap(<ToolConnections w="w" />))
  fireEvent.click(await screen.findByText(/ツール許可と書き込み/))
  expect(screen.getAllByText('ローカルフォルダー').length).toBeGreaterThan(0)
  expect(screen.getAllByText('汎用 MCP').length).toBeGreaterThan(0)
})
it.each([
  [
    'zh-CN',
    'MCP 多账户',
    'MCP 提供者',
    'MCP 账户名称',
    '本地文件夹',
    '在浏览器授权 Notion',
    '等待浏览器授权…',
    '重新打开',
    '取消',
    '父页面 ID',
    '新页面标题',
    '笔记正文',
  ],
  [
    'en',
    'MCP accounts',
    'MCP provider',
    'MCP account label',
    'Local folder',
    'Authorize Notion in browser',
    'Waiting for approval…',
    'Reopen',
    'Cancel',
    'Parent page ID',
    'New page title',
    'Note',
  ],
  [
    'ja',
    'MCP アカウント',
    'MCP プロバイダー',
    'MCP アカウント名',
    'ローカルフォルダー',
    'ブラウザーで Notion を認証',
    '承認を待っています…',
    '開き直す',
    'キャンセル',
    '親ページ ID',
    '新しいページ名',
    '本文',
  ],
] as const)(
  'renders MCP account connection and write form controls in %s',
  async (
    language,
    accounts,
    provider,
    label,
    folder,
    authorize,
    waiting,
    reopen,
    cancel,
    parent,
    title,
    content,
  ) => {
    chooseLanguage(language)
    const openAuthorization = vi.fn().mockResolvedValue(undefined)
    window.misakaDesktop = { openAuthorization } as unknown as Window['misakaDesktop']
    vi.spyOn(api, 'get').mockImplementation(async (path) =>
      path.includes('/github')
        ? ({ accounts: ['octo'], registered: true } as never)
        : path === '/service-catalog'
          ? ({ providers: [] } as never)
          : (data() as never),
    )
    const post = vi.spyOn(api, 'post').mockImplementation(async (_path: string, body: unknown) => {
      const action = (body as { action?: string }).action
      return action === 'notionLogin'
        ? { url: 'https://example.test/authorize', ticket: 'ticket' }
        : ({} as never)
    })
    render(
      <QueryClientProvider client={cache}>
        <McpAccounts w="w" data={data() as never} post={vi.fn()} busy={false} />
      </QueryClientProvider>,
    )
    expect(await screen.findByText(accounts)).toBeTruthy()
    const select = screen.getByLabelText(provider) as HTMLSelectElement
    expect([...select.options].map((option) => option.value)).toEqual([
      'github',
      'notion',
      'obsidian',
      'zotero',
      'folder',
      'generic',
    ])
    expect(screen.getAllByText(folder).length).toBeGreaterThan(0)
    fireEvent.change(select, { target: { value: 'notion' } })
    fireEvent.change(screen.getByLabelText(label), { target: { value: 'Notes' } })
    fireEvent.click(screen.getByRole('button', { name: authorize }))
    expect(await screen.findByText(waiting)).toBeTruthy()
    expect(openAuthorization).toHaveBeenCalledWith('https://example.test/authorize')
    fireEvent.click(screen.getByRole('button', { name: reopen }))
    expect(openAuthorization).toHaveBeenCalledTimes(2)
    fireEvent.click(screen.getByRole('button', { name: cancel }))
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(expect.any(String), { action: 'notionCancel', ticket: 'ticket' }),
    )

    cleanup()
    const change = vi.fn()
    render(<McpForm tool="mcp.notion-create-pages" change={change} />)
    expect(screen.getByLabelText(parent)).toBeTruthy()
    expect(screen.getByLabelText(title)).toBeTruthy()
    expect(screen.getByLabelText(content)).toBeTruthy()
    fireEvent.change(screen.getByLabelText(title), { target: { value: 'New note' } })
    expect(change).toHaveBeenCalledWith({
      parent: { page_id: '' },
      pages: [{ properties: { title: 'New note' }, content: '' }],
    })
  },
)
