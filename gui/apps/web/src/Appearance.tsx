import { tr, useLocale } from './locale'
import { SkinControls, skinOptions, applySkin } from './Skin'
import { useState } from 'react'
import { Moon, Sun, Check } from 'lucide-react'
import { Dialog } from './Panels'
import { getState, writeState } from './recovery'
import { families } from './palettes'
const darkTheme = families[0].dark
const themes = families.flatMap((f) => [f.dark, f.light])
const scales = ['compact', 'standard', 'comfortable']
function appearance() {
  const theme = themes.find((t) => t.id === getState('misaka:theme')) || darkTheme
  const density = scales.find((key) => key === getState('misaka:density')) || 'standard'
  return { theme, density }
}
export function currentThemeMode(): 'dark' | 'light' {
  const { theme } = appearance()
  if (skinOptions().auto && typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
  }
  return theme.mode === 'light' ? 'light' : 'dark'
}
export function toggleThemeMode(): 'dark' | 'light' {
  const { theme, density } = appearance()
  const family = families.find((f) => f.dark === theme || f.light === theme) || families[0]
  const nextMode: 'dark' | 'light' = currentThemeMode() === 'dark' ? 'light' : 'dark'
  const nextTheme = nextMode === 'light' ? family.light : family.dark
  const skin = skinOptions()
  if (skin.auto) {
    writeState('misaka:skin', JSON.stringify({ ...skin, auto: false }))
  }
  writeState('misaka:theme', nextTheme.id)
  applyAppearance({ theme: nextTheme, density })
  return nextMode
}
export function applyAppearance({ theme, density } = appearance()) {
  const root = document.documentElement
  if (skinOptions().auto && typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    const family = families.find((f) => f.light === theme || f.dark === theme)!
    theme = window.matchMedia('(prefers-color-scheme: light)').matches ? family.light : family.dark
  }
  root.style.colorScheme = theme.mode
  root.dataset.theme = theme.id
  root.dataset.density = density
  for (const [key, value] of Object.entries(theme.colors)) root.style.setProperty('--' + key, value)
  applySkin()
}
export function Appearance({ close }: { close: () => void }) {
  useLocale()
  const [{ theme, density }, set] = useState(appearance)
  const family = families.find((f) => f.dark === theme || f.light === theme)!
  function change(next = theme, size = density) {
    applyAppearance({ theme: next, density: size })
    set({ theme: next, density: size })
    if (next !== theme) writeState('misaka:theme', next.id)
    if (size !== density) writeState('misaka:density', size)
  }
  return (
    <Dialog title={tr('外观与主题')} close={close}>
      <div className="preference">
        <span>{tr('明暗')}</span>
        <div className="switch">
          <button aria-pressed={theme.mode === 'light'} onClick={() => change(family.light)}>
            <Sun />
            {tr('浅色')}
          </button>
          <button aria-pressed={theme.mode === 'dark'} onClick={() => change(family.dark)}>
            <Moon />
            {tr('深色')}
          </button>
        </div>
      </div>
      <div className="palettes">
        {families.map((f) => {
          const chosen = f === family
          const variant = theme.mode === 'light' ? f.light : f.dark
          const c = variant.colors
          return (
            <button key={f.name} onClick={() => change(variant)} aria-pressed={chosen}>
              <span
                className="swatch"
                style={{ background: c['surface-0'], borderColor: c['border'] }}
                aria-hidden
              >
                <span style={{ background: c['surface-2'] }} />
                <span style={{ background: c.accent }} />
                <span style={{ background: c['text-main'] }} />
              </span>
              {f.name}
              {chosen && <Check />}
            </button>
          )
        })}
      </div>
      <div className="preference">
        {tr('文字大小')}
        <div className="switch">
          {scales.map((key) => (
            <button key={key} aria-pressed={density === key} onClick={() => change(theme, key)}>
              {tr(key === 'compact' ? '紧凑' : key === 'standard' ? '标准' : '舒适')}
            </button>
          ))}
        </div>
      </div>
      <SkinControls theme={() => applyAppearance()} />
      <div className="foot">
        <button className="primary" onClick={close}>
          {tr('完成')}
        </button>
      </div>
    </Dialog>
  )
}
