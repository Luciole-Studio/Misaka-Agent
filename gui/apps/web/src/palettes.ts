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
  accent: '#c93560',
  'accent-soft': '#ff8dae',
  'on-accent': '#ffffff',
  'surface-0': '#191a1e',
  'surface-1': '#232429',
  'surface-2': '#2d2e34',
  'surface-3': '#373940',
  'surface-hover': '#27282e',
  'border-subtle': '#303137',
  border: '#3b3d45',
  'border-strong': '#5a5c66',
  'text-main': '#f1f1f4',
  muted: '#c3c4cd',
  dim: '#a0a2ae',
  disabled: '#82848f',
  'border-accent': '#774357',
  'focus-ring': '#f68baa',
  'shadow-ink': '#050609',
  well: '#16171b',
  'window-background': '#191a1e',
  'window-symbol': '#eeeff1',
  danger: '#ff9093',
})
const porcelain = tune(lightTheme, {
  accent: '#bb2854',
  'accent-soft': '#ab214b',
  'surface-0': '#ffffff',
  'surface-1': '#ffffff',
  'surface-2': '#f0f1f4',
  'surface-3': '#e8e9ef',
  'surface-hover': '#f5f6f8',
  'border-subtle': '#e7e8ed',
  border: '#dadce2',
  'border-strong': '#aaacb6',
  'text-main': '#202126',
  muted: '#484b57',
  dim: '#686b78',
  disabled: '#9396a0',
  'border-accent': '#e3aabd',
  'focus-ring': '#bb2854',
  'shadow-ink': '#20232f',
  well: '#f1f2f5',
  'window-background': '#ffffff',
  'window-symbol': '#202126',
})
export const families = [
  { name: '经典默认', dark: graphite, light: porcelain },
  {
    name: '天空',
    dark: tune(codexDarkTheme, { dim: '#91a0b6' }),
    light: tune(codexLightTheme, { 'accent-soft': '#02669e', dim: '#546882' }),
  },
  {
    name: '羊皮纸',
    dark: tune(claudeDarkTheme, { dim: '#b5a899' }),
    light: tune(claudeLightTheme, { dim: '#736453', 'accent-soft': '#a44126' }),
  },
  {
    name: '森林绿',
    dark: tune(forestDarkTheme, { dim: '#93ab99' }),
    light: tune(forestLightTheme, { dim: '#516d5b', 'accent-soft': '#126634' }),
  },
]
