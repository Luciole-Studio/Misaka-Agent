import { tr, useLocale } from './locale'
import { SkinControls, skinOptions, applySkin } from './Skin'
import { useState } from 'react'
import { Moon, Sun, Check } from 'lucide-react'
import { Dialog } from './Panels'
import { getState, writeState } from './recovery'
import { families } from './palettes'
import { ThemeStudio } from './ThemeStudio'
import type { ThemeRecord } from './api'

const darkTheme = families[0].dark
const themes = families.flatMap((f) => [f.dark, f.light])
const scales = ['compact', 'standard', 'comfortable']
const CUSTOM_THEME_KEY = 'misaka:custom-theme'

export interface CachedExtensionTheme {
  id: string
  label: string
  mode: 'dark' | 'light'
  uiFont?: string
  codeFont?: string
  tokens: {
    light: Record<string, string>
    dark: Record<string, string>
  }
}

export function readCachedExtensionTheme(): CachedExtensionTheme | null {
  try {
    const raw = getState(CUSTOM_THEME_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<CachedExtensionTheme>
    if (
      typeof parsed?.id === 'string' &&
      parsed.id &&
      (parsed.mode === 'dark' || parsed.mode === 'light') &&
      parsed.tokens &&
      typeof parsed.tokens.light === 'object' &&
      typeof parsed.tokens.dark === 'object'
    ) {
      return {
        id: parsed.id,
        label: typeof parsed.label === 'string' ? parsed.label : parsed.id,
        mode: parsed.mode,
        uiFont: typeof parsed.uiFont === 'string' ? parsed.uiFont : 'system',
        codeFont: typeof parsed.codeFont === 'string' ? parsed.codeFont : 'mono',
        tokens: {
          light: parsed.tokens.light,
          dark: parsed.tokens.dark,
        },
      }
    }
  } catch {}
  return null
}

function resolveAutoMode(fallback: 'dark' | 'light'): 'dark' | 'light' {
  if (skinOptions().auto && typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    return window.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'
  }
  return fallback
}

function applyFontAttrs(uiFont?: string, codeFont?: string) {
  const root = document.documentElement
  if (uiFont && uiFont !== 'system') root.dataset.themeUiFont = uiFont
  else delete root.dataset.themeUiFont
  if (codeFont && codeFont !== 'mono') root.dataset.themeCodeFont = codeFont
  else delete root.dataset.themeCodeFont
}

function appearance() {
  const theme = themes.find((t) => t.id === getState('misaka:theme')) || darkTheme
  const density = scales.find((key) => key === getState('misaka:density')) || 'standard'
  return { theme, density }
}

export function currentThemeId() {
  const { theme } = appearance()
  return readCachedExtensionTheme()?.id ?? families.find((f) => f.dark === theme || f.light === theme)?.id ?? 'classic'
}

export function currentThemeMode(): 'dark' | 'light' {
  const cached = readCachedExtensionTheme()
  if (cached) return resolveAutoMode(cached.mode)
  const { theme } = appearance()
  return resolveAutoMode(theme.mode === 'light' ? 'light' : 'dark')
}

function withoutThemeTransition(apply: () => void) {
  const root = document.documentElement
  root.classList.add('theme-switching')
  apply()
  if (typeof window !== 'undefined') {
    void root.offsetHeight
    window.requestAnimationFrame?.(() => root.classList.remove('theme-switching'))
  } else {
    root.classList.remove('theme-switching')
  }
}

export function applyLivePreviewTokens(
  tokens: Record<string, string>,
  mode: 'dark' | 'light',
  uiFont?: string,
  codeFont?: string,
) {
  withoutThemeTransition(() => {
    const root = document.documentElement
    root.style.colorScheme = mode
    root.dataset.theme = 'ext-preview:' + mode
    for (const [key, value] of Object.entries(tokens)) {
      if (typeof value === 'string') root.style.setProperty('--' + key, value)
    }
    applyFontAttrs(uiFont, codeFont)
    applySkin()
  })
}

export function applyExtensionThemeRecord(record: ThemeRecord, mode?: 'dark' | 'light') {
  const nextMode: 'dark' | 'light' = mode ?? currentThemeMode()
  const cached: CachedExtensionTheme = {
    id: record.id,
    label: record.label,
    mode: nextMode,
    uiFont: record.uiFont || 'system',
    codeFont: record.codeFont || 'mono',
    tokens: {
      light: record.tokens.light || {},
      dark: record.tokens.dark || {},
    },
  }
  const skin = skinOptions()
  if (skin.accent || skin.font) writeState('misaka:skin', JSON.stringify({ ...skin, accent: '', font: '' }))
  writeState(CUSTOM_THEME_KEY, JSON.stringify(cached))
  writeState('misaka:theme', 'ext:' + record.id + ':' + nextMode)
  applyAppearance()
}

export function clearExtensionTheme(mode?: 'dark' | 'light') {
  const targetMode = mode ?? currentThemeMode()
  writeState(CUSTOM_THEME_KEY, '')
  const fallback = targetMode === 'light' ? families[0].light : families[0].dark
  writeState('misaka:theme', fallback.id)
  applyFontAttrs('system', 'mono')
  applyAppearance({ theme: fallback, density: appearance().density })
}

export function toggleThemeMode(): 'dark' | 'light' {
  const nextMode: 'dark' | 'light' = currentThemeMode() === 'dark' ? 'light' : 'dark'
  const skin = skinOptions()
  if (skin.auto) {
    writeState('misaka:skin', JSON.stringify({ ...skin, auto: false }))
  }
  const cached = readCachedExtensionTheme()
  if (cached) {
    const updated: CachedExtensionTheme = { ...cached, mode: nextMode }
    writeState(CUSTOM_THEME_KEY, JSON.stringify(updated))
    writeState('misaka:theme', 'ext:' + updated.id + ':' + nextMode)
    applyAppearance()
    return nextMode
  }
  const { theme, density } = appearance()
  const family = families.find((f) => f.dark === theme || f.light === theme) || families[0]
  const nextTheme = nextMode === 'light' ? family.light : family.dark
  writeState('misaka:theme', nextTheme.id)
  applyAppearance({ theme: nextTheme, density })
  return nextMode
}

export function applyAppearance({ theme, density } = appearance()) {
  withoutThemeTransition(() => {
    const root = document.documentElement
    const cached = readCachedExtensionTheme()
    if (cached) {
      const effectiveMode = resolveAutoMode(cached.mode)
      const palette = cached.tokens[effectiveMode] || cached.tokens.dark
      root.style.colorScheme = effectiveMode
      root.dataset.theme = 'ext:' + cached.id + ':' + effectiveMode
      root.dataset.density = density
      for (const [key, value] of Object.entries(palette)) {
        if (typeof value === 'string') root.style.setProperty('--' + key, value)
      }
      applyFontAttrs(cached.uiFont, cached.codeFont)
      applySkin()
      return
    }
    if (skinOptions().auto && typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
      const family = families.find((f) => f.light === theme || f.dark === theme) || families[0]
      theme = window.matchMedia('(prefers-color-scheme: light)').matches ? family.light : family.dark
    }
    root.style.colorScheme = theme.mode
    root.dataset.theme = theme.id
    root.dataset.density = density
    applyFontAttrs('system', 'mono')
    for (const [key, value] of Object.entries(theme.colors)) root.style.setProperty('--' + key, value)
    applySkin()
  })
}

export function Appearance({
  close,
  inline = false,
  themeExtension = false,
  onChange,
}: {
  close: () => void
  inline?: boolean
  themeExtension?: boolean
  onChange?: () => void
}) {
  useLocale()
  const [{ theme, density }, set] = useState(appearance)
  const [mode, setMode] = useState<'dark' | 'light'>(() => currentThemeMode())
  const family = families.find((f) => f.dark === theme || f.light === theme) || families[0]

  function selectFamily(next: typeof theme) {
    writeState(CUSTOM_THEME_KEY, '')
    writeState('misaka:theme', next.id)
    applyAppearance({ theme: next, density })
    set({ theme: next, density })
    setMode(currentThemeMode())
    onChange?.()
  }

  function selectDensity(size: string) {
    if (size === density) return
    writeState('misaka:density', size)
    document.documentElement.dataset.density = size
    set({ theme, density: size })
    onChange?.()
  }

  function switchMode(nextMode: 'dark' | 'light') {
    const skin = skinOptions()
    if (skin.auto) {
      writeState('misaka:skin', JSON.stringify({ ...skin, auto: false }))
    }
    const cached = readCachedExtensionTheme()
    if (cached) {
      const updated: CachedExtensionTheme = { ...cached, mode: nextMode }
      writeState(CUSTOM_THEME_KEY, JSON.stringify(updated))
      writeState('misaka:theme', 'ext:' + updated.id + ':' + nextMode)
      applyAppearance()
      setMode(nextMode)
      onChange?.()
      return
    }
    selectFamily(nextMode === 'light' ? family.light : family.dark)
  }

  const body = (
    <>
      <div className="preference">
        <span>{tr('明暗')}</span>
        <div className="switch">
          <button type="button" aria-pressed={mode === 'light'} onClick={() => switchMode('light')}>
            <Sun />
            {tr('浅色')}
          </button>
          <button type="button" aria-pressed={mode === 'dark'} onClick={() => switchMode('dark')}>
            <Moon />
            {tr('深色')}
          </button>
        </div>
      </div>

      {themeExtension ? (
        <ThemeStudio
          mode={mode}
          onApplied={() => {
            set(appearance())
            setMode(currentThemeMode())
            onChange?.()
          }}
        />
      ) : (
        <div className="palettes">
          {families.map((f) => {
            const chosen = f === family
            const variant = mode === 'light' ? f.light : f.dark
            const c = variant.colors
            return (
              <button type="button" key={f.name} onClick={() => selectFamily(variant)} aria-pressed={chosen}>
                <span
                  className="swatch"
                  style={{ background: c['surface-0'], borderColor: c['border'] }}
                  aria-hidden
                >
                  <span style={{ background: c['surface-2'] }} />
                  <span style={{ background: c.accent }} />
                  <span style={{ background: c['text-main'] }} />
                </span>
                {tr(f.name)}
                {chosen && <Check />}
              </button>
            )
          })}
        </div>
      )}

      <div className="preference">
        {tr('文字大小')}
        <div className="switch">
          {scales.map((key) => (
            <button type="button" key={key} aria-pressed={density === key} onClick={() => selectDensity(key)}>
              {tr(key === 'compact' ? '紧凑' : key === 'standard' ? '标准' : '舒适')}
            </button>
          ))}
        </div>
      </div>
      <SkinControls
        key={currentThemeId() + mode}
        extensionActive={!!readCachedExtensionTheme()}
        theme={() => {
          applyAppearance()
          setMode(currentThemeMode())
          onChange?.()
        }}
      />
      {!inline && (
        <div className="foot">
          <button className="primary" onClick={close}>
            {tr('完成')}
          </button>
        </div>
      )}
    </>
  )
  if (inline) return <div className="drawer-stack">{body}</div>
  return (
    <Dialog title={tr('外观与主题')} close={close}>
      {body}
    </Dialog>
  )
}
