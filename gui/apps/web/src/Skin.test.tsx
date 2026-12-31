// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { chooseLanguage } from './locale'
import { loadSkin, SkinControls } from './Skin'
import { darkTheme, lightTheme } from './community/theme/builtins'
import { COLOR_ROLES } from './community/theme/tokens'
import { families } from './palettes'

beforeEach(async () => {
  chooseLanguage('zh-CN')
  vi.stubGlobal('misakaDesktop', {
    skin: vi.fn().mockResolvedValue('data:image/png;base64,YQ=='),
  })
  await loadSkin()
})

afterEach(() => {
  cleanup()
  localStorage.clear()
  sessionStorage.clear()
  chooseLanguage('zh-CN')
  document.documentElement.dataset.picture = ''
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

it('updates appearance labels when the language changes', async () => {
  render(<SkinControls theme={vi.fn()} />)
  expect(screen.getByText('背景图、字体与强调色')).toBeTruthy()
  chooseLanguage('en')
  expect(await screen.findByText('Wallpaper, type & accent')).toBeTruthy()
  chooseLanguage('ja')
  expect(await screen.findByText('壁紙・フォント・アクセント')).toBeTruthy()
})

it.each([
  [
    'zh-CN',
    '背景图、字体与强调色',
    '跟随系统明暗',
    '强调色',
    '工作台字体',
    '导入背景图',
    '应用范围',
    '图片位置',
    '填充方式',
    '移除背景',
    '重置个性化设置',
    '首页',
    '居中',
    '铺满',
  ],
  [
    'en',
    'Wallpaper, type & accent',
    'Follow system appearance',
    'Accent',
    'Typeface',
    'Choose wallpaper',
    'Show on',
    'Position',
    'Sizing',
    'Remove wallpaper',
    'Reset customization',
    'Home',
    'Center',
    'Cover',
  ],
  [
    'ja',
    '壁紙・フォント・アクセント',
    'システムの外観に合わせる',
    'アクセント',
    'フォント',
    '壁紙を選ぶ',
    '適用範囲',
    '配置',
    '表示方法',
    '壁紙を解除',
    '個人設定をリセット',
    'ホーム',
    '中央',
    '全面',
  ],
] as const)(
  'renders appearance controls and keeps preference keys stable in %s',
  (
    language,
    summary,
    auto,
    accent,
    font,
    chooseWallpaper,
    scope,
    position,
    sizing,
    remove,
    reset,
    home,
    center,
    cover,
  ) => {
    chooseLanguage(language)
    render(<SkinControls theme={vi.fn()} />)
    expect(screen.getByText(summary)).toBeTruthy()
    expect(screen.getByText(auto)).toBeTruthy()
    expect(screen.getByText(accent)).toBeTruthy()
    expect(screen.getByLabelText(font)).toBeTruthy()
    expect(screen.getByText(chooseWallpaper)).toBeTruthy()
    expect(screen.getByLabelText(scope)).toBeTruthy()
    expect(screen.getByLabelText(position)).toBeTruthy()
    expect(screen.getByLabelText(sizing)).toBeTruthy()
    expect(screen.getByRole('button', { name: remove })).toBeTruthy()
    expect(screen.getByRole('button', { name: reset })).toBeTruthy()
    expect(screen.getByRole('option', { name: home })).toBeTruthy()
    expect(screen.getByRole('option', { name: center })).toBeTruthy()
    expect(screen.getByRole('option', { name: cover })).toBeTruthy()
    fireEvent.change(screen.getByLabelText(scope), { target: { value: 'side' } })
    expect(document.documentElement.dataset.picture).toBe('side')
    expect((screen.getByLabelText(position) as HTMLSelectElement).value).toBe('center')
    expect((screen.getByLabelText(sizing) as HTMLSelectElement).value).toBe('cover')
  },
)

it('preserves Misaka rose accent and tightened neutral surface tokens across all built-in palettes', () => {
  expect(darkTheme.colors.accent).toBe('#cb3862')
  expect(lightTheme.colors.accent).toBe('#b12a55')
  expect(darkTheme.colors['surface-0']).toBe('#17181c')
  expect(darkTheme.colors.well).toBe('#131417')
  expect(lightTheme.colors['surface-0']).toBe('#ffffff')
  expect(lightTheme.colors.well).toBe('#f6f7f8')
  expect(families[0].dark.colors['surface-0']).toBe('#17181c')
  expect(families[0].dark.colors.accent).toBe('#cb3862')
  expect(families[0].light.colors['surface-0']).toBe('#ffffff')
  expect(families[0].light.colors.accent).toBe('#b12a55')
  for (const family of families) {
    for (const role of COLOR_ROLES) {
      expect(family.dark.colors[role]).toBeTruthy()
      expect(family.light.colors[role]).toBeTruthy()
    }
  }
})
