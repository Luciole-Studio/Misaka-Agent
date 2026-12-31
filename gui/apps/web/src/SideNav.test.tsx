// @vitest-environment jsdom
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { cache } from './api'
import { SideNav, type SideNavProps } from './SideNav'

afterEach(() => {
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
})

function makeProps(overrides: Partial<SideNavProps> = {}): SideNavProps {
  const proj = { id: 'w1', name: '近代史料研究', createdAt: '2026-01-01' }
  return {
    workspaceId: 'w1',
    projectName: '近代史料研究',
    emptyWorkspace: { id: '', name: '', createdAt: '' },
    projects: [proj],
    recentChats: [{ id: 's1', workspaceId: 'w1', title: '两份县志水灾口径对照', updatedAt: '2026-01-01' }],
    sessionsCount: 1,
    deskRuns: [],
    studies: [],
    focusedId: 's1',
    current: 'home',
    inExample: false,
    sampleIndex: 0,
    pending: 2,
    canGoals: true,
    canMarket: true,
    supportsDesk: true,
    railMode: 'collapsed',
    onToggleRail: vi.fn(),
    isPinned: () => false,
    setOutline: vi.fn(),
    onNewSession: vi.fn(),
    onOpenSearch: vi.fn(),
    onOpenLibrary: vi.fn(),
    onNewProject: vi.fn(),
    onSwitchProject: vi.fn(),
    onOpenGoals: vi.fn(),
    onOpenDesk: vi.fn(),
    onOpenSession: vi.fn(),
    onOpenInbox: vi.fn(),
    onOpenRun: vi.fn(),
    onOpenExample: vi.fn(),
    onOpenMarket: vi.fn(),
    onOpenSettings: vi.fn(),
    themeMode: 'dark',
    onToggleTheme: vi.fn(),
    ...overrides,
  }
}

describe('SideNav 56px rail and expanded modes', () => {
  it('renders 56px collapsed rail with core icon controls including plugin market and theme toggle', () => {
    const props = makeProps({ railMode: 'collapsed' })
    render(
      <QueryClientProvider client={cache}>
        <SideNav {...props} />
      </QueryClientProvider>,
    )
    const nav = screen.getByRole('navigation', { name: '项目与对话' })
    expect(nav.dataset.rail).toBe('collapsed')
    expect(screen.getByRole('button', { name: /新对话/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /搜索/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /材料库/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /共读与研究/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /持续目标/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /插件市场/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /设置/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /切换为浅色/ })).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: /插件市场/ }))
    expect(props.onOpenMarket).toHaveBeenCalledTimes(1)
  })

  it('renders inline project switcher and recent chats when expanded', () => {
    const props = makeProps({ railMode: 'expanded' })
    render(
      <QueryClientProvider client={cache}>
        <SideNav {...props} />
      </QueryClientProvider>,
    )
    const nav = screen.getByRole('navigation', { name: '项目与对话' })
    expect(nav.dataset.rail).toBe('expanded')
    expect(screen.getByRole('button', { name: /近代史料研究/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /两份县志水灾口径对照/ })).toBeTruthy()
  })
})
