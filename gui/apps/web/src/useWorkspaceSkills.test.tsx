// @vitest-environment jsdom
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { api, cache, type StoreCatalog } from './api'
import { Bundles } from './Bundles'
import { chooseLanguage } from './locale'
import { MethodPicker, type Catalog } from './Marketplace'
import { UnifiedSearchModal } from './UnifiedSearchModal'

const emptyMarket: Catalog = {
  revision: 1,
  catalog: [],
  installed: {},
  history: [],
}

const globalSkillCatalog: StoreCatalog = {
  items: [
    {
      id: 'official/research/arxiv-brief',
      name: 'arxiv-brief',
      title: 'Arxiv Brief',
      description: 'Offline reading summary method',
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
      installed: true,
      enabled: true,
      role: '',
      version: 'bundled',
      latest: 'bundled',
      digest: 'sha256:global1',
    },
  ],
  counts: {
    builtin: 8,
    bundledOffline: 1,
    bundledScripts: 0,
    upstreamStubs: 0,
    optionalTotal: 1,
    installed: 1,
    enabled: 1,
  },
  categories: ['research'],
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

describe('Phase A frontend defect regressions', () => {
  it('MethodPicker renders an enabled Store global skill without crashing when absent from /market.installed', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path.includes('/store/catalog')) return globalSkillCatalog
      if (path.includes('/market')) return emptyMarket
      return {}
    })
    const onChange = vi.fn()

    render(
      <QueryClientProvider client={cache}>
        <MethodPicker w="w1" members={[]} value={null} onChange={onChange} />
      </QueryClientProvider>,
    )

    const select = await screen.findByLabelText('本次研究方法')
    expect(within(select).getByText(/Arxiv Brief · bundled/)).toBeTruthy()
    fireEvent.change(select, { target: { value: 'official/research/arxiv-brief' } })
    expect(onChange).toHaveBeenCalledWith(
      expect.objectContaining({
        id: 'official/research/arxiv-brief',
        version: 'bundled',
        digest: 'sha256:global1',
      }),
    )
  })

  it('Bundles validates an enabled Store global skill via shared workspace skills', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path.includes('/store/catalog')) return globalSkillCatalog
      if (path.includes('/market')) return emptyMarket
      if (path.includes('/copies')) return {}
      return {}
    })
    const onUse = vi.fn()

    render(
      <QueryClientProvider client={cache}>
        <Bundles
          w="w1"
          initial={[
            {
              id: 'official/research/arxiv-brief',
              title: 'Arxiv Brief',
              role: '总管',
              version: 'bundled',
              digest: 'sha256:global1',
            },
          ]}
          use={onUse}
          market={vi.fn()}
          close={vi.fn()}
        />
      </QueryClientProvider>,
    )

    await waitFor(() => {
      const btn = screen.getByRole('button', { name: '本次使用' }) as HTMLButtonElement
      expect(btn.disabled).toBe(false)
    })
    expect(screen.queryByText(/方法已变化/)).toBeNull()
  })

  it('UnifiedSearchModal places scope tablist inside the native <dialog> top-layer and switches scopes', () => {
    const close = vi.fn()
    render(
      <QueryClientProvider client={cache}>
        <UnifiedSearchModal
          initialScope="project"
          canGlobal={true}
          projectProps={{
            w: 'w1',
            close,
            sessions: [],
            archive: new Set(),
            changeArchive: vi.fn(),
            openSession: vi.fn(),
            openMessage: vi.fn(),
            openHome: vi.fn(),
            studies: [],
            deskRuns: [],
            docs: [],
            openDesk: vi.fn(),
            openStudy: vi.fn(),
            openExample: vi.fn(),
            read: vi.fn(),
          }}
          globalProps={{
            projects: [],
            close,
            go: vi.fn(),
          }}
        />
      </QueryClientProvider>,
    )

    const dialog = screen.getByRole('dialog')
    const tablist = within(dialog).getByRole('tablist', { name: '切换搜索范围' })
    const globalTab = within(tablist).getByRole('tab', { name: '跨项目搜索' })
    fireEvent.click(globalTab)

    const globalDialog = screen.getByRole('dialog', { name: '跨项目搜索' })
    expect(within(globalDialog).getByRole('tablist', { name: '切换搜索范围' })).toBeTruthy()
    expect(close).not.toHaveBeenCalled()
  })
})
