// @vitest-environment jsdom
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { App } from './App'
import { api, cache, type Hello } from './api'

vi.mock('./ConnectionsView', () => ({
  ConnectionsView: ({ onImport }: { onImport: (ids: string[]) => void }) => (
    <button onClick={() => onImport(['source-1'])}>Import selected source</button>
  ),
}))

vi.mock('./desk/ResearchDesk', () => ({
  ResearchDesk: () => <div>DeskStub</div>,
}))

const hello: Hello = {
  apiMajors: [1],
  serverInstanceId: 'srv-test',
  agentVersion: '0.19.38',
  capabilities: ['workspaces', 'setup', 'sessions', 'reading', 'desk', 'goals', 'market', 'store', 'drafts', 'preferences'],
}

beforeEach(() => {
  vi.stubGlobal('matchMedia', () => ({ addEventListener() {}, removeEventListener() {}, matches: false }))
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
  HTMLElement.prototype.scrollTo = vi.fn()
  vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
    if (path === '/workspaces') return { workspaces: [{ id: 'w1', name: '近代史料', createdAt: '2026-01-01' }] }
    if (path.startsWith('/setup')) {
      return {
        configured: true,
        provider: 'deepseek',
        model: 'flash',
        providers: [{ id: 'deepseek', name: 'DeepSeek', models: ['flash'], hasCredential: true }],
        sisters: [],
        coordinatorModel: 'deepseek/flash',
        preferences: {},
        preferenceScopes: {
          app: { revision: 1, values: {} },
          project: { revision: 1, values: {} },
        },
      }
    }
    if (path.includes('/materials')) return { materials: [] }
    if (path.includes('/sessions')) return { sessions: [] }
    if (path.includes('/research')) return { runs: [] }
    if (path.includes('/goals')) return { goals: [] }
    if (path.includes('/desk')) return { revision: 1, runs: [], notes: [], localOnly: [] }
    if (path.includes('/store/catalog')) {
      return {
        items: [],
        counts: { builtin: 8, bundledOffline: 96, bundledScripts: 43, upstreamStubs: 1, optionalTotal: 140, installed: 0, enabled: 0 },
        categories: [],
        localOnly: false,
        writeMode: 'forbid',
        scope: { workspaceId: 'w1', role: 'last_order', storage: 'core-role-skills' },
      }
    }
    if (path.includes('/market')) return { revision: 0, catalog: [], installed: {}, history: [] }
    if (path.includes('/interactions')) return { interactions: [] }
    if (path.includes('/workspace-labels')) return {}
    if (path.includes('/copies')) return {}
    return {}
  })
})

afterEach(() => {
  cleanup()
  cache.clear()
  localStorage.clear()
  sessionStorage.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('Phase 1 single-bar App shell and minimal Home', () => {
  it('removes legacy dual topbar text menus and keeps home screen minimal', async () => {
    render(
      <QueryClientProvider client={cache}>
        <App hello={hello} demo={false} exit={vi.fn()} />
      </QueryClientProvider>,
    )

    await waitFor(() => expect(screen.getByRole('navigation', { name: '项目与对话' })).toBeTruthy())
    expect(document.querySelector('.appbar')).toBeNull()
    expect(document.querySelector('.start-links')).toBeNull()
    expect(document.querySelector('.desk-entry')).toBeNull()

    const nav = screen.getByRole('navigation', { name: '项目与对话' })
    expect(nav.dataset.rail).toBe('collapsed')

    const quickRow = document.querySelector('.home-quick-row')
    expect(quickRow).toBeTruthy()
    expect(quickRow!.querySelectorAll('button').length).toBeLessThanOrEqual(4)
  })

  it('opens Library in right ContextDrawer and switches Marketplace into main canvas view', async () => {
    render(
      <QueryClientProvider client={cache}>
        <App hello={hello} demo={false} exit={vi.fn()} />
      </QueryClientProvider>,
    )

    await waitFor(() => expect(screen.getByRole('button', { name: '材料库' })).toBeTruthy())
    const nav = screen.getByRole('navigation', { name: '项目与对话' })
    fireEvent.click(within(nav).getByRole('button', { name: '材料库' }))
    expect(screen.getByRole('complementary', { name: '项目材料' })).toBeTruthy()

    fireEvent.click(within(nav).getByRole('button', { name: '插件市场' }))
    await waitFor(() => expect(document.querySelector('.market-canvas')).toBeTruthy())
  })

  it('returns imported sources to the home choice without storing a market choice', async () => {
    sessionStorage.setItem('choice:w1:home:', JSON.stringify({ mode: 'extract', sourceIds: [] }))
    render(
      <QueryClientProvider client={cache}>
        <App hello={hello} demo={false} exit={vi.fn()} />
      </QueryClientProvider>,
    )
    await screen.findByText('近代史料')
    const nav = await screen.findByRole('navigation', { name: '项目与对话' })
    fireEvent.click(within(nav).getByRole('button', { name: '插件市场' }))
    fireEvent.click(await screen.findByText('连接与集成'))
    fireEvent.click(await screen.findByText('Import selected source'))
    fireEvent.click(screen.getByRole('button', { name: '返回对话' }))
    await waitFor(() => expect(document.querySelector('.home')).toBeTruthy())
    expect(sessionStorage.getItem('choice:w1:market:w1')).toBeNull()
    expect(JSON.parse(sessionStorage.getItem('choice:w1:home:')!)).toEqual({
      mode: 'extract', sourceIds: ['source-1'],
    })
  })

  it('preserves marketTab when opening Skill Operations from SettingsCenter', async () => {
    render(
      <QueryClientProvider client={cache}>
        <App hello={hello} demo={false} exit={vi.fn()} />
      </QueryClientProvider>,
    )

    await waitFor(() => expect(screen.getByRole('navigation', { name: '项目与对话' })).toBeTruthy())
    const nav = screen.getByRole('navigation', { name: '项目与对话' })
    fireEvent.click(within(nav).getByRole('button', { name: '设置' }))

    const settingsDialog = await screen.findByRole('dialog', { name: '设置' })
    fireEvent.click(within(settingsDialog).getByRole('button', { name: '连接与集成' }))
    fireEvent.click(await within(settingsDialog).findByRole('button', { name: '技能操作目录' }))

    await waitFor(() => expect(screen.getByText('高级运维中心')).toBeTruthy())
  })
})
