// @vitest-environment jsdom
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { api, cache, type StoreCatalog, type StoreInspectResult } from './api'
import { chooseLanguage } from './locale'
import { SkillPicker } from './Marketplace'
import { StoreView } from './StoreView'

const baseCatalog: StoreCatalog = {
  items: [
    {
      id: 'argument',
      name: 'argument',
      title: '论证重建',
      description: '主张、前提和证据之间的对应关系',
      category: '文献阅读',
      source: 'builtin',
      origin: 'misaka-desktop',
      repo: '',
      tags: ['文献阅读'],
      trustTier: 'builtin',
      hasScripts: false,
      scriptFiles: [],
      scriptNotice: '',
      requiresTrustConfirm: false,
      isUpstreamStub: false,
      requires: [],
      installed: true,
      enabled: true,
      role: '',
      version: '1.1',
      latest: '1.1',
      digest: 'sha256:builtin1',
    },
    {
      id: 'official/research/arxiv-brief',
      name: 'arxiv-brief',
      title: 'arxiv-brief',
      description: '纯文本离线论文摘要整理指南',
      category: 'research',
      source: 'bundled',
      origin: 'official',
      repo: 'NousResearch/hermes-agent',
      tags: ['research'],
      trustTier: 'bundled_offline',
      hasScripts: false,
      scriptFiles: [],
      scriptNotice: '',
      requiresTrustConfirm: false,
      isUpstreamStub: false,
      requires: [],
      installed: false,
      enabled: false,
      role: '',
      version: 'bundled',
      latest: 'bundled',
      digest: '',
    },
    {
      id: 'official/research/script-helper',
      name: 'script-helper',
      title: 'script-helper',
      description: '附带 Python 辅助脚本的研究技能',
      category: 'research',
      source: 'bundled',
      origin: 'official',
      repo: 'NousResearch/hermes-agent',
      tags: ['research'],
      trustTier: 'community_privileged',
      hasScripts: true,
      scriptFiles: ['scripts/run.py'],
      scriptNotice: '桌面端仅注入文字指导，脚本仅在 CLI 中运行',
      requiresTrustConfirm: true,
      isUpstreamStub: false,
      requires: [],
      installed: false,
      enabled: false,
      role: '',
      version: 'bundled',
      latest: 'bundled',
      digest: '',
    },
  ],
  counts: {
    builtin: 8,
    bundledOffline: 96,
    bundledScripts: 43,
    upstreamStubs: 1,
    optionalTotal: 140,
    installed: 1,
    enabled: 1,
  },
  categories: ['文献阅读', 'research'],
  localOnly: false,
  writeMode: 'forbid',
  scope: { workspaceId: 'w1', role: 'last_order', storage: 'core-role-skills' },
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

describe('StoreView (Scheme B directory rail + StoreDetailDrawer)', () => {
  it('keeps research metadata outside the serialized method choice', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => path.includes('/store/catalog')
      ? { items: [{ ...baseCatalog.items[0], requires: ['mcp.search'] }] } : {})
    const choose = vi.fn()
    render(<QueryClientProvider client={cache}><SkillPicker inline w="w1" initial={[]} onChoose={choose} close={vi.fn()} /></QueryClientProvider>)
    fireEvent.click(await screen.findByRole('button', { name: /论证重建/ }))
    expect(choose).toHaveBeenCalledWith({
      title: '论证重建', role: '总管', digest: 'sha256:builtin1', id: 'argument', version: '1.1',
    }, true)
  })

  it('shows all categories and blocks installation until inspection succeeds', async () => {
    const categories = [...Array.from({ length: 16 }, (_, i) => 'category-' + i), ...baseCatalog.categories]
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => path.includes('/store/catalog')
      ? { ...baseCatalog, categories } : {})
    vi.spyOn(api, 'post').mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({
      id: baseCatalog.items[1].id, digest: 'sha256:ok',
    })
    render(<QueryClientProvider client={cache}><StoreView w="w1" onImport={vi.fn()} notice={vi.fn()} /></QueryClientProvider>)
    const directory = within(screen.getByRole('navigation', { name: '市场目录' }))
    await directory.findByText('research')
    fireEvent.click(directory.getByText('展开全部 18 个分类'))
    expect(directory.getByText('category-15')).toBeTruthy()
    fireEvent.click(screen.getByText('arxiv-brief'))
    const drawer = within(screen.getByRole('complementary', { name: 'arxiv-brief' }))
    const retry = await drawer.findByRole('button', { name: '重试' })
    const install = drawer.getByRole('button', { name: '安装并启用' }) as HTMLButtonElement
    expect(install.disabled).toBe(true)
    fireEvent.click(retry)
    await waitFor(() => expect(install.disabled).toBe(false))
  })

  it('renders Scheme B left directory rail with counts and keeps SkillOperations folded by default', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path.includes('/store/catalog')) return baseCatalog
      if (path.includes('/setup')) return { configured: true, sisters: [], preferences: { localOnly: false } }
      return {}
    })

    render(
      <QueryClientProvider client={cache}>
        <StoreView w="w1" onImport={vi.fn()} notice={vi.fn()} />
      </QueryClientProvider>,
    )

    await screen.findByText('arxiv-brief')
    const dir = screen.getByRole('navigation', { name: '市场目录' })
    expect(within(dir).getByText('发现全部')).toBeTruthy()
    expect(within(dir).getByText('已安装')).toBeTruthy()
    expect(within(dir).getByText('连接与集成')).toBeTruthy()
    expect(within(dir).getByText(/内置精选/)).toBeTruthy()
    expect(within(dir).getByText(/随包离线/)).toBeTruthy()
    expect(within(dir).getByText(/139/)).toBeTruthy()
    expect(within(dir).getByText(/社区多源/)).toBeTruthy()
    // Advanced 50+ SkillOperations panel stays folded by default
    expect(screen.queryByText('高级运维中心')).toBeNull()
  })

  it('preserves search and filter after inspecting a script skill, trusting in 1 step, and closing drawer with Escape', async () => {
    let catalogState: StoreCatalog = structuredClone(baseCatalog)
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path.includes('/store/catalog')) return catalogState
      if (path.includes('/setup')) return { configured: true, sisters: [], preferences: { localOnly: false } }
      return {}
    })
    const inspectResult: StoreInspectResult = {
      id: 'official/research/script-helper',
      name: 'script-helper',
      title: 'script-helper',
      description: '附带 Python 辅助脚本的研究技能',
      source: 'bundled',
      trustTier: 'community_privileged',
      digest: 'sha256:scriptdigest123',
      scanVerdict: 'safe',
      scanSummary: 'No issues',
      findings: [],
      files: ['SKILL.md', 'scripts/run.py'],
      hasScripts: true,
      scriptFiles: ['scripts/run.py'],
      scriptNotice: '桌面端仅注入文字指导，脚本仅在 CLI 中运行',
      requiresTrustConfirm: true,
      isUpstreamStub: false,
      preview: '# script-helper\nGuidance text only.',
      requires: [],
    }
    const post = vi.spyOn(api, 'post').mockImplementation(async (path: string, body: unknown) => {
      if (path.includes('/store/inspect')) return inspectResult
      if (path.includes('/store/install')) {
        catalogState = {
          ...catalogState,
          counts: { ...catalogState.counts, installed: 2, enabled: 2 },
          items: catalogState.items.map((item) =>
            item.id === 'official/research/script-helper'
              ? { ...item, installed: true, enabled: true, digest: inspectResult.digest }
              : item,
          ),
        }
        return { id: 'official/research/script-helper', installed: true, enabled: true, ledgerId: 'l1' }
      }
      return { items: [], onlineBlocked: false }
    })

    render(
      <QueryClientProvider client={cache}>
        <StoreView w="w1" onImport={vi.fn()} notice={vi.fn()} />
      </QueryClientProvider>,
    )

    await screen.findByText('script-helper')
    const searchInput = screen.getByLabelText('搜索插件与技能') as HTMLInputElement
    fireEvent.change(searchInput, { target: { value: 'script' } })
    expect(searchInput.value).toBe('script')

    fireEvent.click(screen.getByRole('button', { name: /script-helper/ }))
    const drawer = await screen.findByRole('complementary', { name: 'script-helper' })
    expect(within(drawer).getByText(/桌面端仅注入文字指导，脚本仅在 CLI 中运行/)).toBeTruthy()
    expect(within(drawer).getByText('scripts/run.py')).toBeTruthy()

    fireEvent.click(within(drawer).getByRole('button', { name: /信任并启用/ }))
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/workspaces/w1/store/install',
        expect.objectContaining({
          id: 'official/research/script-helper',
          trustConfirmed: true,
          digest: 'sha256:scriptdigest123',
        }),
      ),
    )

    // Press Escape to close detail drawer -> search filter remains intact
    fireEvent.keyDown(window, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('complementary', { name: 'script-helper' })).toBeNull())
    expect((screen.getByLabelText('搜索插件与技能') as HTMLInputElement).value).toBe('script')
  })

  it('installs pure-text optional skill in 1 click and hides community source in localOnly mode', async () => {
    const offlineCatalog: StoreCatalog = { ...baseCatalog, localOnly: true }
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path.includes('/store/catalog')) return offlineCatalog
      if (path.includes('/setup')) return { configured: true, sisters: [], preferences: { localOnly: true } }
      return {}
    })
    const post = vi.spyOn(api, 'post').mockImplementation(async (path: string) => {
      if (path.includes('/store/inspect')) {
        return {
          id: 'official/research/arxiv-brief',
          name: 'arxiv-brief',
          title: 'arxiv-brief',
          description: '纯文本离线论文摘要整理指南',
          source: 'bundled',
          trustTier: 'bundled_offline',
          digest: 'sha256:pure1',
          scanVerdict: 'safe',
          findings: [],
          files: ['SKILL.md'],
          hasScripts: false,
          scriptFiles: [],
          scriptNotice: '',
          requiresTrustConfirm: false,
          isUpstreamStub: false,
          preview: '# arxiv-brief',
          requires: [],
        }
      }
      return { id: 'official/research/arxiv-brief', installed: true, enabled: true, ledgerId: 'l2' }
    })

    render(
      <QueryClientProvider client={cache}>
        <StoreView w="w1" onImport={vi.fn()} notice={vi.fn()} />
      </QueryClientProvider>,
    )

    await screen.findByText('arxiv-brief')
    const dir = screen.getByRole('navigation', { name: '市场目录' })
    expect(within(dir).queryByText(/社区多源/)).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: /arxiv-brief/ }))
    const drawer = await screen.findByRole('complementary', { name: 'arxiv-brief' })
    fireEvent.click(within(drawer).getByRole('button', { name: /安装并启用/ }))
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/workspaces/w1/store/install',
        expect.objectContaining({ id: 'official/research/arxiv-brief' }),
      ),
    )
  })

  it('supports builtin method search by inputs/example plus 1.0 install, update, and rollback', async () => {
    let methodItem = {
      id: 'sources',
      name: 'sources',
      title: '史料互证',
      description: '记载差异、时间线索和可核验的矛盾',
      category: '史料核对',
      inputs: '多份地方志或原始记载',
      example: '两部县志对同一赈灾年份的记载为何不同？',
      source: 'builtin' as const,
      origin: 'misaka-desktop',
      repo: '',
      tags: ['史料核对'],
      trustTier: 'builtin' as const,
      hasScripts: false,
      scriptFiles: [],
      scriptNotice: '',
      requiresTrustConfirm: false,
      isUpstreamStub: false,
      requires: [],
      installed: false,
      enabled: false,
      role: '',
      version: '1.1',
      latest: '1.1',
      digest: 'sha256:sources11',
      previous: null as string | null,
    }
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path.includes('/store/catalog')) {
        return {
          ...baseCatalog,
          items: [methodItem],
        }
      }
      if (path.includes('/setup')) return { configured: true, sisters: [], preferences: { localOnly: false } }
      return {}
    })
    const post = vi.spyOn(api, 'post').mockImplementation(async (path: string, rawBody: unknown) => {
      if (path.includes('/store/inspect')) {
        return {
          id: 'sources',
          name: 'sources',
          title: '史料互证',
          description: methodItem.description,
          source: 'builtin',
          trustTier: 'builtin',
          digest: methodItem.digest,
          scanVerdict: 'safe',
          findings: [],
          files: ['SKILL.md'],
          hasScripts: false,
          scriptFiles: [],
          scriptNotice: '',
          requiresTrustConfirm: false,
          isUpstreamStub: false,
          preview: '# 史料互证',
          requires: [],
        }
      }
      if (path.includes('/store/install')) {
        const body = rawBody as { action: string; version?: string }
        if (body.action === 'install') {
          methodItem = { ...methodItem, installed: true, enabled: true, version: body.version || '1.1', previous: null }
        } else if (body.action === 'update') {
          methodItem = { ...methodItem, version: body.version || '1.1', previous: '1.0' }
        } else if (body.action === 'rollback') {
          methodItem = { ...methodItem, version: '1.0', previous: null }
        }
        return {
          id: 'sources',
          installed: methodItem.installed,
          enabled: methodItem.enabled,
          version: methodItem.version,
          digest: methodItem.digest,
          ledgerId: 'builtin:1',
        }
      }
      return {}
    })

    render(
      <QueryClientProvider client={cache}>
        <StoreView w="w1" onImport={vi.fn()} notice={vi.fn()} />
      </QueryClientProvider>,
    )

    await screen.findByText('史料互证')
    const searchInput = screen.getByLabelText('搜索插件与技能')
    fireEvent.change(searchInput, { target: { value: '方志' } })
    expect(screen.getByText('史料互证')).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: /史料互证/ }))
    const drawer = await screen.findByRole('complementary', { name: '史料互证' })

    fireEvent.click(within(drawer).getByRole('button', { name: '安装基础版 1.0' }))
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/workspaces/w1/store/install',
        expect.objectContaining({ id: 'sources', action: 'install', version: '1.0' }),
      ),
    )

    const updateBtn = await within(drawer).findByRole('button', { name: '更新到 1.1' })
    fireEvent.click(updateBtn)
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/workspaces/w1/store/install',
        expect.objectContaining({ id: 'sources', action: 'update', version: '1.1' }),
      ),
    )

    const rollbackBtn = await within(drawer).findByRole('button', { name: '回退到 1.0' })
    fireEvent.click(rollbackBtn)
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/workspaces/w1/store/install',
        expect.objectContaining({ id: 'sources', action: 'rollback' }),
      ),
    )
  })

  it('clears stale inspect state immediately when switching items and suspends Escape under modal', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path.includes('/store/catalog')) return baseCatalog
      if (path.includes('/setup')) return { configured: true, sisters: [], preferences: { localOnly: false } }
      return {}
    })
    const pendingSecond: { resolve?: (value: StoreInspectResult) => void } = {}
    vi.spyOn(api, 'post').mockImplementation(async (path: string, body: unknown) => {
      if (path.includes('/store/inspect')) {
        const { id } = body as { id: string }
        if (id === 'official/research/script-helper') {
          return {
            id,
            name: 'script-helper',
            title: 'script-helper',
            description: '附带 Python 辅助脚本的研究技能',
            source: 'bundled',
            trustTier: 'community_privileged',
            digest: 'sha256:scriptA',
            scanVerdict: 'safe',
            findings: [],
            files: ['SKILL.md', 'scripts/run.py'],
            hasScripts: true,
            scriptFiles: ['scripts/run.py'],
            scriptNotice: '桌面端仅注入文字指导，脚本仅在 CLI 中运行',
            requiresTrustConfirm: true,
            isUpstreamStub: false,
            preview: 'SCRIPT_A_PREVIEW',
            requires: [],
          }
        }
        return new Promise<StoreInspectResult>((resolve) => {
          pendingSecond.resolve = resolve
        })
      }
      return {}
    })

    const { rerender } = render(
      <QueryClientProvider client={cache}>
        <StoreView w="w1" suspendedByModal={false} onImport={vi.fn()} notice={vi.fn()} />
      </QueryClientProvider>,
    )

    await screen.findByText('script-helper')
    fireEvent.click(screen.getByRole('button', { name: /script-helper/ }))
    const drawerA = await screen.findByRole('complementary', { name: 'script-helper' })
    expect(await within(drawerA).findByText('SCRIPT_A_PREVIEW')).toBeTruthy()

    // Switch directly to arxiv-brief while its inspect is still pending -> Skill A preview must NOT linger
    fireEvent.click(screen.getByRole('button', { name: /arxiv-brief/ }))
    const drawerB = await screen.findByRole('complementary', { name: 'arxiv-brief' })
    expect(within(drawerB).queryByText('SCRIPT_A_PREVIEW')).toBeNull()

    // Suspended by modal -> Escape must NOT close the skill detail drawer
    rerender(
      <QueryClientProvider client={cache}>
        <StoreView w="w1" suspendedByModal={true} onImport={vi.fn()} notice={vi.fn()} />
      </QueryClientProvider>,
    )
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.getByRole('complementary', { name: 'arxiv-brief' })).toBeTruthy()

    pendingSecond.resolve?.({
      id: 'official/research/arxiv-brief',
      name: 'arxiv-brief',
      title: 'arxiv-brief',
      description: '纯文本离线论文摘要整理指南',
      source: 'bundled',
      trustTier: 'bundled_offline',
      digest: 'sha256:pureB',
      scanVerdict: 'safe',
      findings: [],
      files: ['SKILL.md'],
      hasScripts: false,
      scriptFiles: [],
      scriptNotice: '',
      requiresTrustConfirm: false,
      isUpstreamStub: false,
      preview: 'PURE_B_PREVIEW',
      requires: [],
    })
    expect(await within(drawerB).findByText('PURE_B_PREVIEW')).toBeTruthy()
  })

  it('calls onOpenDetail, omits 1.0 button on personal my-* skills, links required tools to connections, and supports personal method creation', async () => {
    const personalItem = {
      id: 'my-abc123',
      name: 'my-abc123',
      title: '访谈时间线核对',
      description: '私人方法：核对口述时间线',
      category: '私人方法',
      source: 'builtin' as const,
      origin: 'personal',
      repo: '',
      tags: ['私人方法'],
      trustTier: 'builtin' as const,
      hasScripts: false,
      scriptFiles: [],
      scriptNotice: '',
      requiresTrustConfirm: false,
      isUpstreamStub: false,
      requires: ['mcp.search_code'],
      installed: false,
      enabled: false,
      role: '',
      version: 'v1',
      latest: 'v1',
      digest: 'sha256:personal1',
    }
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path.includes('/store/catalog')) {
        return { ...baseCatalog, items: [personalItem] }
      }
      if (path.includes('/store/mcp-registry')) {
        return { templates: [], servers: [], onlineBlocked: false, localOnly: false, remoteError: '' }
      }
      if (path.includes('/market/tools')) {
        return { revision: 1, connections: {}, accounts: [], bindings: {}, selections: {}, offline: false, private: false, history: [], tools: {} }
      }
      if (path.includes('/setup')) return { configured: true, sisters: [], preferences: { localOnly: false } }
      return {}
    })
    const post = vi.spyOn(api, 'post').mockImplementation(async (path: string) => {
      if (path.includes('/store/inspect')) {
        return {
          id: 'my-abc123',
          name: 'my-abc123',
          title: '访谈时间线核对',
          description: '私人方法：核对口述时间线',
          source: 'builtin',
          trustTier: 'builtin',
          digest: 'sha256:personal1',
          scanVerdict: 'safe',
          findings: [],
          files: ['SKILL.md'],
          hasScripts: false,
          scriptFiles: [],
          scriptNotice: '',
          requiresTrustConfirm: false,
          isUpstreamStub: false,
          preview: '# 访谈时间线核对',
          requires: ['mcp.search_code'],
        }
      }
      if (path.includes('/market/preview')) {
        return { id: 'my-new1', version: 'v1', digest: 'sha256:newpersonal' }
      }
      if (path.includes('/store/install')) {
        return { id: 'my-new1', installed: true, enabled: true, version: 'v1', digest: 'sha256:newpersonal' }
      }
      return {}
    })
    const onOpenDetail = vi.fn()

    render(
      <QueryClientProvider client={cache}>
        <StoreView w="w1" onOpenDetail={onOpenDetail} onImport={vi.fn()} notice={vi.fn()} />
      </QueryClientProvider>,
    )

    await screen.findByText('访谈时间线核对')
    fireEvent.click(screen.getByRole('button', { name: /访谈时间线核对/ }))
    expect(onOpenDetail).toHaveBeenCalledTimes(1)

    const drawer = await screen.findByRole('complementary', { name: '访谈时间线核对' })
    await within(drawer).findByText('# 访谈时间线核对')
    expect(within(drawer).queryByRole('button', { name: '安装基础版 1.0' })).toBeNull()
    expect(within(drawer).getByText(/mcp\.search_code/)).toBeTruthy()
    fireEvent.click(within(drawer).getByRole('button', { name: '前往连接与集成' }))
    await screen.findByText('本地 stdio MCP 服务')

    // Switch to personal tab and create a new personal method
    const dir = screen.getByRole('navigation', { name: '市场目录' })
    fireEvent.click(within(dir).getByRole('button', { name: /我的方法/ }))
    fireEvent.click(await screen.findByRole('button', { name: /新建我的方法/ }))
    fireEvent.change(screen.getByLabelText('方法名称'), { target: { value: '自定义校验法' } })
    fireEvent.change(screen.getByLabelText('方法指导'), { target: { value: '逐段核对日期与出处。' } })
    fireEvent.click(screen.getByRole('button', { name: '保存并启用方法' }))
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/workspaces/w1/market/preview',
        expect.objectContaining({ source: 'personal', title: '自定义校验法' }),
      ),
    )
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/workspaces/w1/store/install',
        expect.objectContaining({ id: 'my-new1', action: 'install', digest: 'sha256:newpersonal' }),
      ),
    )
  })
})
