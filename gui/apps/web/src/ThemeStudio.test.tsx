// @vitest-environment jsdom
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { api, cache, type ThemeCatalogResponse, type ThemeRecord } from './api'
import { Appearance } from './Appearance'
import { chooseLanguage } from './locale'

function makeTheme(
  id: string,
  label: string,
  group: 'builtin' | 'community' | 'custom',
  lightBg: string,
  lightFg: string,
  lightAccent: string,
  darkBg: string,
  darkFg: string,
  darkAccent: string,
): ThemeRecord {
  return {
    id,
    label,
    group,
    description: `${label} description`,
    uiFont: 'system',
    codeFont: 'mono',
    sourceFormat: 'misaka-v1',
    anchors: {
      light: { bg: lightBg, fg: lightFg, accent: lightAccent, surface: lightBg, sidebar: lightBg },
      dark: { bg: darkBg, fg: darkFg, accent: darkAccent, surface: darkBg, sidebar: darkBg },
    },
    tokens: {
      light: {
        'surface-0': lightBg,
        'surface-1': lightBg,
        'surface-2': lightBg,
        border: '#d8dbe2',
        'text-main': lightFg,
        accent: lightAccent,
        'on-accent': '#ffffff',
        muted: '#4b5563',
      },
      dark: {
        'surface-0': darkBg,
        'surface-1': darkBg,
        'surface-2': darkBg,
        border: '#323540',
        'text-main': darkFg,
        accent: darkAccent,
        'on-accent': '#111216',
        muted: '#b4bac6',
      },
    },
    contrast: {
      light: { textOnSurface0: 15.2, mutedOnSurface0: 7.4, accentOnSurface0: 5.5, onAccentOnAccent: 5.5, passed: true, warnings: [] },
      dark: { textOnSurface0: 14.8, mutedOnSurface0: 8.2, accentOnSurface0: 6.1, onAccentOnAccent: 7.9, passed: true, warnings: [] },
    },
  }
}

const mockCatalog: ThemeCatalogResponse = {
  presets: [
    makeTheme('classic', '经典默认', 'builtin', '#ffffff', '#18181b', '#b12a55', '#17181c', '#f3f4f6', '#cb3862'),
    makeTheme('sky', '天空', 'builtin', '#ffffff', '#1f2328', '#0969da', '#0f141c', '#e6edf3', '#58a6ff'),
    makeTheme('parchment', '羊皮纸', 'builtin', '#faf8f5', '#292524', '#a44126', '#1c1917', '#f5f2eb', '#e08463'),
    makeTheme('forest', '森林绿', 'builtin', '#f7faf8', '#1b2a20', '#1a703e', '#131b16', '#edf4ef', '#6ec28a'),
    makeTheme('flexoki', 'Flexoki', 'community', '#fffcf0', '#100f0f', '#205ea6', '#100f0f', '#cecdc3', '#66a0c8'),
    makeTheme('catppuccin', 'Catppuccin', 'community', '#eff1f5', '#4c4f69', '#8839ef', '#1e1e2e', '#cdd6f4', '#cba6f7'),
  ],
  custom: [],
  totalPresets: 6,
  maxCustom: 50,
}

beforeEach(() => {
  chooseLanguage('zh-CN')
  localStorage.clear()
  document.documentElement.removeAttribute('style')
  document.documentElement.removeAttribute('data-theme')
  vi.stubGlobal('matchMedia', () => ({ addEventListener() {}, removeEventListener() {}, matches: false }))
})

afterEach(() => {
  cleanup()
  cache.clear()
  localStorage.clear()
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('ThemeStudio integration inside Appearance', () => {
  it('isolates theme colors from skin overrides and preserves the theme when selecting density', async () => {
    localStorage.setItem('misaka:skin', JSON.stringify({ accent: '#ff0000', font: 'serif' }))
    vi.spyOn(api, 'get').mockResolvedValue(mockCatalog)
    render(<QueryClientProvider client={cache}><Appearance inline themeExtension close={vi.fn()} /></QueryClientProvider>)
    fireEvent.click(await screen.findByRole('button', { name: /Flexoki/ }))
    fireEvent.click(screen.getByRole('button', { name: '标准' }))
    expect(localStorage.getItem('misaka:custom-theme')).toContain('flexoki')
    expect(document.documentElement.style.getPropertyValue('--accent')).toBe('#66a0c8')
    expect(document.documentElement.dataset.appFont).toBe('')
  })

  it('ignores stale previews and keeps both drafts across mode changes', async () => {
    vi.spyOn(api, 'get').mockResolvedValue(mockCatalog)
    const pending: Array<(value: unknown) => void> = []
    vi.spyOn(api, 'post').mockImplementation(() => new Promise(resolve => pending.push(resolve)))
    render(<QueryClientProvider client={cache}><Appearance inline themeExtension close={vi.fn()} /></QueryClientProvider>)
    await screen.findByRole('button', { name: /Flexoki/ })
    fireEvent.click(screen.getByText('自定义配色与字体'))
    const input = screen.getByLabelText('强调色 HEX') as HTMLInputElement
    for (const value of ['#445566', '#abcdef']) {
      fireEvent.change(input, { target: { value } })
      fireEvent.blur(input)
    }
    await act(async () => pending[1]({ tokens: { accent: '#abcdef' } }))
    await act(async () => pending[0]({ tokens: { accent: '#445566' } }))
    expect(document.documentElement.style.getPropertyValue('--accent')).toBe('#abcdef')
    fireEvent.click(screen.getByRole('button', { name: '浅色' }))
    expect(input.value).toBe('#b12a55')
    fireEvent.click(screen.getByRole('button', { name: '深色' }))
    expect(input.value).toBe('#abcdef')
    fireEvent.blur(input)
    cleanup()
    await act(async () => pending[2]({ tokens: { accent: '#111111' } }))
    expect(document.documentElement.style.getPropertyValue('--accent')).not.toBe('#111111')
  })

  it('switches to community preset Flexoki, applies CSS variables, and persists to misaka:custom-theme', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path === '/themes') return mockCatalog
      return {}
    })
    const onChange = vi.fn()

    render(
      <QueryClientProvider client={cache}>
        <Appearance inline themeExtension={true} close={vi.fn()} onChange={onChange} />
      </QueryClientProvider>,
    )

    const flexokiBtn = await screen.findByRole('button', { name: /Flexoki/ })
    fireEvent.click(flexokiBtn)

    await waitFor(() => {
      expect(document.documentElement.style.getPropertyValue('--surface-0')).toBe('#100f0f')
      expect(document.documentElement.style.getPropertyValue('--accent')).toBe('#66a0c8')
    })
    expect(localStorage.getItem('misaka:custom-theme')).toContain('flexoki')
    expect(onChange).toHaveBeenCalled()
  })

  it('previews 5-role live edits with WCAG contrast readout, saves a custom theme, and deletes it', async () => {
    let state: ThemeCatalogResponse = structuredClone(mockCatalog)
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path === '/themes') return state
      return {}
    })
    const post = vi.spyOn(api, 'post').mockImplementation(async (path: string, body: unknown) => {
      if (path === '/themes/preview') {
        const b = body as { mode: 'dark' | 'light'; anchors: { bg: string; fg: string; accent: string } }
        return {
          mode: b.mode,
          anchors: b.anchors,
          tokens: { 'surface-0': b.anchors.bg, 'text-main': b.anchors.fg, accent: b.anchors.accent, 'on-accent': '#111216', muted: '#b4bac6' },
          contrast: { textOnSurface0: 13.5, mutedOnSurface0: 6.8, accentOnSurface0: 5.2, onAccentOnAccent: 8.4, passed: true, warnings: [] },
        }
      }
      if (path === '/themes') {
        const created = makeTheme('night-desk', '深夜书桌', 'custom', '#ffffff', '#18181b', '#2563eb', '#121318', '#f3f4f6', '#38bdf8')
        state = { ...state, custom: [created] }
        return { theme: created }
      }
      return {}
    })
    const del = vi.spyOn(api, 'del').mockImplementation(async () => {
      state = { ...state, custom: [] }
      return { deleted: true, id: 'night-desk' }
    })

    render(
      <QueryClientProvider client={cache}>
        <Appearance inline themeExtension={true} close={vi.fn()} />
      </QueryClientProvider>,
    )

    await screen.findByRole('button', { name: /Flexoki/ })
    fireEvent.click(screen.getByText('自定义配色与字体'))

    const accentHex = screen.getByLabelText('强调色 HEX') as HTMLInputElement
    fireEvent.change(accentHex, { target: { value: '#38bdf8' } })
    fireEvent.blur(accentHex)

    await waitFor(() =>
      expect(post).toHaveBeenCalledWith(
        '/themes/preview',
        expect.objectContaining({ mode: 'dark', anchors: expect.objectContaining({ accent: '#38bdf8' }) }),
      ),
    )
    expect(await screen.findByText(/13\.5:1/)).toBeTruthy()

    fireEvent.change(screen.getByLabelText('主题名称'), { target: { value: '深夜书桌' } })
    fireEvent.change(screen.getByLabelText('主题标识'), { target: { value: 'night-desk' } })
    fireEvent.click(screen.getByRole('button', { name: '保存为我的主题' }))

    await waitFor(() =>
      expect(post).toHaveBeenCalledWith('/themes', expect.objectContaining({ id: 'night-desk', label: '深夜书桌' })),
    )

    const delBtn = await screen.findByRole('button', { name: /删除 深夜书桌/ })
    fireEvent.click(delBtn)
    fireEvent.click(await screen.findByRole('button', { name: '确认删除' }))
    await waitFor(() => expect(del).toHaveBeenCalledWith('/themes/night-desk'))
  })

  it('previews and imports a Ghostty theme via /themes/import', async () => {
    const imported = makeTheme('tokyo-ghostty', 'Tokyo Ghostty', 'custom', '#e6e7ed', '#2c324a', '#2959aa', '#1a1b26', '#c0caf5', '#7aa2f7')
    let state: ThemeCatalogResponse = structuredClone(mockCatalog)
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path === '/themes') return state
      return {}
    })
    const post = vi.spyOn(api, 'post').mockImplementation(async (path: string, body: unknown) => {
      if (path === '/themes/import') {
        const b = body as { dryRun?: boolean }
        if (!b.dryRun) state = { ...state, custom: [imported] }
        return { detectedFormat: 'ghostty', theme: imported, saved: !b.dryRun }
      }
      return {}
    })

    render(
      <QueryClientProvider client={cache}>
        <Appearance inline themeExtension={true} close={vi.fn()} />
      </QueryClientProvider>,
    )

    await screen.findByRole('button', { name: /Catppuccin/ })
    fireEvent.click(screen.getByText('导入 / 导出主题'))

    const input = screen.getByLabelText('粘贴主题 JSON 或 Ghostty 配置')
    fireEvent.change(input, { target: { value: 'background = #1a1b26\nforeground = #c0caf5\npalette = 4=#7aa2f7\n' } })
    fireEvent.click(screen.getByRole('button', { name: '预览导入' }))

    await waitFor(() =>
      expect(post).toHaveBeenCalledWith('/themes/import', expect.objectContaining({ dryRun: true })),
    )
    expect(await screen.findByText(/识别格式：Ghostty/)).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: '确认保存并启用' }))
    await waitFor(() =>
      expect(post).toHaveBeenCalledWith('/themes/import', expect.objectContaining({ dryRun: false })),
    )
  })

  it('falls back cleanly to 4 native Misaka families without network calls when themeExtension is disabled and clears residual cache', () => {
    const getSpy = vi.spyOn(api, 'get')
    localStorage.setItem(
      'misaka:custom-theme',
      JSON.stringify({
        id: 'flexoki',
        label: 'Flexoki',
        mode: 'light',
        tokens: { light: { 'surface-0': '#fffcf0' }, dark: { 'surface-0': '#100f0f' } },
      }),
    )
    localStorage.setItem('misaka:theme', 'ext:flexoki:light')

    render(
      <QueryClientProvider client={cache}>
        <Appearance inline themeExtension={false} close={vi.fn()} />
      </QueryClientProvider>,
    )

    expect(screen.getByRole('button', { name: /经典默认/ })).toBeTruthy()
    expect(screen.getByRole('button', { name: /森林绿/ })).toBeTruthy()
    expect(screen.queryByText('自定义配色与字体')).toBeNull()
    expect(getSpy).not.toHaveBeenCalled()

    // Clicking 经典默认 clears any residual custom theme cache
    fireEvent.click(screen.getByRole('button', { name: /经典默认/ }))
    expect(localStorage.getItem('misaka:custom-theme')).toBeFalsy()
  })

  it('preserves light mode when changing density under light extension theme and reverts unsaved preview on unmount', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path === '/themes') return mockCatalog
      return {}
    })
    vi.spyOn(api, 'post').mockImplementation(async (path: string) => {
      if (path === '/themes/preview') {
        return {
          mode: 'light',
          anchors: { bg: '#fffcf0', fg: '#100f0f', accent: '#ef4444' },
          tokens: { 'surface-0': '#fffcf0', 'text-main': '#100f0f', accent: '#ef4444', 'on-accent': '#ffffff', muted: '#4b5563' },
          contrast: { textOnSurface0: 18.0, mutedOnSurface0: 7.0, accentOnSurface0: 4.5, onAccentOnAccent: 4.5, passed: true, warnings: [] },
        }
      }
      return {}
    })

    const { unmount } = render(
      <QueryClientProvider client={cache}>
        <Appearance inline themeExtension={true} close={vi.fn()} />
      </QueryClientProvider>,
    )

    await screen.findByRole('button', { name: /Flexoki/ })
    fireEvent.click(screen.getByRole('button', { name: '浅色' }))
    fireEvent.click(screen.getByRole('button', { name: /Flexoki/ }))
    expect(document.documentElement.style.getPropertyValue('--surface-0')).toBe('#fffcf0')

    // Changing density must NOT flip mode back to dark
    fireEvent.click(screen.getByRole('button', { name: '舒适' }))
    expect(screen.getByRole('button', { name: '浅色' }).getAttribute('aria-pressed')).toBe('true')
    expect(document.documentElement.style.getPropertyValue('--surface-0')).toBe('#fffcf0')

    // Unsaved live preview must revert on unmount
    fireEvent.click(screen.getByText('自定义配色与字体'))
    const accentHex = screen.getByLabelText('强调色 HEX') as HTMLInputElement
    fireEvent.change(accentHex, { target: { value: '#ef4444' } })
    fireEvent.blur(accentHex)
    await waitFor(() => expect(document.documentElement.style.getPropertyValue('--accent')).toBe('#ef4444'))

    unmount()
    expect(document.documentElement.style.getPropertyValue('--accent')).toBe('#205ea6')
  })

  it('generates distinct slugs for distinct Chinese theme names', async () => {
    vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
      if (path === '/themes') return mockCatalog
      return {}
    })

    render(
      <QueryClientProvider client={cache}>
        <Appearance inline themeExtension={true} close={vi.fn()} />
      </QueryClientProvider>,
    )

    await screen.findByRole('button', { name: /Flexoki/ })
    fireEvent.click(screen.getByText('自定义配色与字体'))
    const nameInput = screen.getByLabelText('主题名称')
    const idInput = screen.getByLabelText('主题标识') as HTMLInputElement

    fireEvent.change(nameInput, { target: { value: '深夜书桌' } })
    const slugA = idInput.value
    fireEvent.change(nameInput, { target: { value: '午后暖纸' } })
    const slugB = idInput.value

    expect(slugA).toMatch(/^[a-z0-9][a-z0-9_-]{0,63}$/)
    expect(slugB).toMatch(/^[a-z0-9][a-z0-9_-]{0,63}$/)
    expect(slugA).not.toBe(slugB)
  })
})
