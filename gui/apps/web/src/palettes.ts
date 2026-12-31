import { darkTheme, lightTheme } from './community/theme/builtins'
import { codexDarkTheme, codexLightTheme } from './community/theme/themes/codex'
import { claudeDarkTheme, claudeLightTheme } from './community/theme/themes/claude'
import { forestDarkTheme, forestLightTheme } from './community/theme/themes/forest'
import type { DesktopTheme } from './community/theme/types'

// Keep the upstream palettes unchanged. The app and its swatches share these overrides.
function tune(theme: DesktopTheme, values: Partial<DesktopTheme['colors']>): DesktopTheme {
  return { ...theme, colors: { ...theme.colors, ...values } }
}
const graphite = tune(darkTheme, {
  accent: '#cb3862',
  'accent-soft': '#e8698c',
  'on-accent': '#ffffff',
  'surface-0': '#17181c',
  'surface-1': '#1e2026',
  'surface-2': '#252830',
  'surface-3': '#2c303a',
  'surface-hover': '#23252d',
  'border-subtle': '#262830',
  border: '#323540',
  'border-strong': '#444857',
  'text-main': '#f3f4f6',
  muted: '#b4bac6',
  dim: '#7c8392',
  disabled: '#5b6170',
  'border-accent': '#774357',
  'focus-ring': '#e8698c',
  'shadow-ink': '#050609',
  well: '#131417',
  'window-background': '#17181c',
  'window-symbol': '#f3f4f6',
  danger: '#ff9093',
})
const porcelain = tune(lightTheme, {
  accent: '#b12a55',
  'accent-soft': '#b12a55',
  'surface-0': '#ffffff',
  'surface-1': '#f8f9fa',
  'surface-2': '#eef0f3',
  'surface-3': '#e5e7eb',
  'surface-hover': '#f1f3f5',
  'border-subtle': '#e5e7eb',
  border: '#d8dbe2',
  'border-strong': '#bfc4cf',
  'text-main': '#18181b',
  muted: '#4b5563',
  dim: '#71717a',
  disabled: '#a1a1aa',
  'border-accent': '#e3aabd',
  'focus-ring': '#b12a55',
  'shadow-ink': '#20232f',
  well: '#f6f7f8',
  'window-background': '#ffffff',
  'window-symbol': '#18181b',
})
export const families = [
  { id: 'classic', name: '经典默认', dark: graphite, light: porcelain },
  {
    id: 'sky',
    name: '天空',
    dark: tune(codexDarkTheme, { dim: '#91a0b6' }),
    light: tune(codexLightTheme, { 'accent-soft': '#02669e', dim: '#546882' }),
  },
  {
    id: 'parchment',
    name: '羊皮纸',
    dark: tune(claudeDarkTheme, { dim: '#b5a899' }),
    light: tune(claudeLightTheme, { dim: '#736453', 'accent-soft': '#a44126' }),
  },
  {
    id: 'forest',
    name: '森林绿',
    dark: tune(forestDarkTheme, { dim: '#93ab99' }),
    light: tune(forestLightTheme, { dim: '#516d5b', 'accent-soft': '#126634' }),
  },
]
