import { useSyncExternalStore } from 'react'
import { getState, writeState } from './recovery'
import { dictionary } from './translations'
export type Language = 'zh-CN' | 'en' | 'ja'
const key = 'misaka:locale'
export function preference(): Language | 'system' {
  const saved = getState(key)
  return saved === 'zh-CN' || saved === 'en' || saved === 'ja' ? saved : 'system'
}
export function locale(): Language {
  const selected = preference()
  if (selected !== 'system') return selected
  const system = typeof navigator === 'undefined' ? '' : navigator.language
  return /^ja\b/i.test(system) ? 'ja' : /^en\b/i.test(system) ? 'en' : 'zh-CN'
}
export function applyLanguage() {
  if (typeof document === 'undefined' || typeof window === 'undefined') return
  document.documentElement.lang = locale()
  window.dispatchEvent(new Event('misaka:locale'))
}
function subscribe(fn: () => void) {
  window.addEventListener('misaka:locale', fn)
  window.addEventListener('languagechange', fn)
  return () => {
    window.removeEventListener('misaka:locale', fn)
    window.removeEventListener('languagechange', fn)
  }
}
export const useLocale = () => useSyncExternalStore(subscribe, locale, locale)
export function tr(key: string) {
  const l = locale()
  return l === 'zh-CN' ? key : (dictionary[key]?.[l === 'ja' ? 1 : 0] ?? key)
}
export function chooseLanguage(value: string) {
  writeState(key, value)
  applyLanguage()
}
