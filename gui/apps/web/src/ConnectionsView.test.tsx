// @vitest-environment jsdom
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { api, cache, type McpRegistryResponse } from './api'
import { chooseLanguage } from './locale'
import { ConnectionsView } from './ConnectionsView'

const registryResponse: McpRegistryResponse = {
  templates: [
    {
      id: 'filesystem',
      name: 'Filesystem (stdio)',
      description: '通过本地 stdio MCP 只读浏览指定目录下的研究资料。',
      category: '本地工具',
      transport: 'stdio',
      offlineCompatible: true,
      offlineNote: 'npx 首次运行需联网下载包',
      url: '',
      command: 'npx',
      args: ['-y', '@modelcontextprotocol/server-filesystem', '.'],
      envFields: [{ key: 'FS_API_TOKEN', label: '访问令牌（可选）', secret: true }],
    },
  ],
  servers: [
    {
      id: 'io.modelcontextprotocol/sqlite',
      name: 'io.modelcontextprotocol/sqlite',
      description: 'Read local SQLite tables safely',
      category: '',
      version: '1.0.0',
      transport: 'stdio',
      offlineCompatible: false,
      offlineNote: '',
      url: '',
      command: 'npx',
      args: ['-y', '@modelcontextprotocol/server-sqlite'],
      envFields: [],
    },
  ],
  onlineBlocked: false,
  localOnly: false,
  remoteError: '',
}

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
  vi.restoreAllMocks()
})

describe('ConnectionsView and StdioMcpModal', () => {
  it('shows revoked stdio connections without offering duplicate revoke or restart', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => path.includes('/market/tools')
      ? { connections: { old: { name: 'Old MCP', transport: 'stdio', revoked: true } } } : registryResponse)
    render(<QueryClientProvider client={cache}><ConnectionsView w="w1" onImport={vi.fn()} notice={vi.fn()} /></QueryClientProvider>)
    expect(await screen.findByText('已撤权')).toBeTruthy()
    for (const name of ['撤权', '重启']) expect((screen.getByRole('button', { name }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('prefills stdio template and requires explicit preview confirmation before connectStdioMcp', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path.includes('/store/mcp-registry')) return registryResponse
      if (path.includes('/market/tools')) {
        return { revision: 1, connections: {}, accounts: [], bindings: {}, selections: {}, offline: false, private: false, history: [], tools: {} }
      }
      if (path.includes('/setup')) return { configured: true, sisters: [], preferences: { localOnly: false } }
      return {}
    })
    const post = vi.spyOn(api, 'post').mockImplementation(async (_path: string, body: unknown) => {
      const data = body as Record<string, unknown>
      if (data.action === 'previewStdioMcp') {
        return {
          name: 'Filesystem (stdio)',
          account: 'default',
          command: 'npx',
          args: ['-y', '@modelcontextprotocol/server-filesystem', '.'],
          cwd: null,
          publicEnv: { DATA_ROOT: '/tmp/notes' },
          secretEnvKeys: [],
          confirmDigest: 'digest-stdio-123',
          offlineNote: 'npx 首次运行需联网下载包',
        }
      }
      if (data.action === 'connectStdioMcp') {
        return { revision: 2, waiting: false, connection: 'grant-1' }
      }
      return {}
    })

    render(
      <QueryClientProvider client={cache}>
        <ConnectionsView w="w1" onImport={vi.fn()} notice={vi.fn()} />
      </QueryClientProvider>,
    )

    await screen.findByText('Filesystem (stdio)')
    fireEvent.click(screen.getAllByRole('button', { name: /配置连接/ })[0])

    const dialog = await screen.findByRole('dialog', { name: '连接本地 stdio MCP' })
    expect((within(dialog).getByLabelText('可执行命令') as HTMLInputElement).value).toBe('npx')
    // Must not call connectStdioMcp before explicit preview confirmation
    expect(post).not.toHaveBeenCalled()

    fireEvent.click(within(dialog).getByRole('button', { name: '预览命令与权限' }))
    // Optional envField label should be shown as placeholder, and empty optional value omitted from env
    expect(within(dialog).getByPlaceholderText('访问令牌（可选）')).toBeTruthy()
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/workspaces/w1/market/tools',
        expect.objectContaining({ action: 'previewStdioMcp', command: 'npx', env: {} }),
      ),
    )

    const confirmBtn = await within(dialog).findByRole('button', { name: '确认并启动服务' })
    expect(within(dialog).getByText(/DATA_ROOT=\/tmp\/notes/)).toBeTruthy()
    fireEvent.click(confirmBtn)
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/workspaces/w1/market/tools',
        expect.objectContaining({ action: 'connectStdioMcp', confirmDigest: 'digest-stdio-123' }),
      ),
    )
  })

  it('shows running stdio MCP status with stop, restart, and revoke controls', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path.includes('/store/mcp-registry')) return registryResponse
      if (path.includes('/market/tools')) {
        return {
          revision: 2,
          connections: {
            stdio1: {
              name: 'LocalSQLite',
              provider: 'stdio',
              transport: 'stdio',
              account: 'default',
              url: 'stdio://LocalSQLite/default',
              command: 'python',
              args: ['server.py'],
              local: true,
              revoked: false,
              grant: 'grant-stdio-1',
              tools: { echo_note: { access: 'read', digest: 'd1', schema: {} } },
              stdioStatus: { state: 'running', pid: 4321, stderr: 'warn: cache miss', lastError: '' },
            },
          },
          accounts: [
            {
              id: 'stdio1',
              connection: 'grant-stdio-1',
              provider: 'stdio',
              transport: 'stdio',
              account: 'default',
              local: true,
              loggedIn: true,
              revoked: false,
              roles: { author: ['read'] },
              stdioStatus: { state: 'running', pid: 4321, stderr: 'warn: cache miss', lastError: '' },
              selected: [],
            },
          ],
          bindings: {},
          selections: {},
          offline: false,
          private: false,
          history: [],
          tools: {},
        }
      }
      if (path.includes('/setup')) return { configured: true, sisters: [], preferences: { localOnly: false } }
      return {}
    })
    const post = vi.spyOn(api, 'post').mockResolvedValue({ state: 'stopped', pid: null })

    render(
      <QueryClientProvider client={cache}>
        <ConnectionsView w="w1" onImport={vi.fn()} notice={vi.fn()} />
      </QueryClientProvider>,
    )

    await screen.findByText('LocalSQLite')
    expect(screen.getByText(/运行中/)).toBeTruthy()
    expect(screen.getByText(/PID 4321/)).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: '停止' }))
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/workspaces/w1/market/tools',
        expect.objectContaining({ action: 'stdioStop', id: 'stdio1' }),
      ),
    )

    fireEvent.click(screen.getByRole('button', { name: '重启' }))
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/workspaces/w1/market/tools',
        expect.objectContaining({ action: 'stdioRestart', id: 'stdio1' }),
      ),
    )

    fireEvent.click(screen.getByRole('button', { name: '撤权' }))
    // First click requires inline confirmation
    expect(post).not.toHaveBeenCalledWith(
      '/workspaces/w1/market/tools',
      expect.objectContaining({ action: 'revoke', id: 'stdio1' }),
    )
    fireEvent.click(screen.getByRole('button', { name: '确认撤权' }))
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/workspaces/w1/market/tools',
        expect.objectContaining({ action: 'revoke', id: 'stdio1' }),
      ),
    )

    expect(screen.getByText('运行日志与错误')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '移除' }))
    expect(post).not.toHaveBeenCalledWith(
      '/workspaces/w1/market/tools',
      expect.objectContaining({ action: 'disconnect', id: 'stdio1' }),
    )
    fireEvent.click(screen.getByRole('button', { name: '确认移除' }))
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/workspaces/w1/market/tools',
        expect.objectContaining({ action: 'disconnect', id: 'stdio1' }),
      ),
    )
  })

  it('displays streamable-http server URL and prefills remote address when clicked', async () => {
    const httpRegistry: McpRegistryResponse = {
      ...registryResponse,
      servers: [
        {
          id: 'io.example/remote',
          name: 'RemoteDocs',
          description: 'Remote streamable HTTP MCP',
          category: '',
          version: '1.0.0',
          transport: 'streamable-http',
          offlineCompatible: false,
          offlineNote: '',
          url: 'https://mcp.example.com/v1',
          command: '',
          args: [],
          envFields: [],
        },
      ],
    }
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path.includes('/store/mcp-registry')) return httpRegistry
      if (path.includes('/market/tools')) {
        return {
          revision: 1,
          multiMcp: true,
          connections: {},
          accounts: [],
          bindings: {},
          selections: {},
          offline: false,
          private: false,
          history: [],
          tools: {},
        }
      }
      if (path.includes('/setup')) return { configured: true, sisters: [], preferences: { localOnly: false } }
      return {}
    })

    render(
      <QueryClientProvider client={cache}>
        <ConnectionsView w="w1" onImport={vi.fn()} notice={vi.fn()} />
      </QueryClientProvider>,
    )

    await screen.findByText('https://mcp.example.com/v1')
    fireEvent.click(screen.getByRole('button', { name: '配置远端地址' }))
    await waitFor(() => {
      const inputs = Array.from(document.querySelectorAll('input')) as HTMLInputElement[]
      expect(inputs.some((el) => el.value === 'https://mcp.example.com/v1')).toBe(true)
    })
  })
})
