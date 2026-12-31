import { useEffect, useRef } from 'react'

export interface AppShortcutsOptions {
  modal: unknown
  activeDrawer?: unknown
  demo: boolean
  canGoals: boolean
  onCloseNav: () => void
  onOpenSearch: () => void
  onOpenLibrary: () => void
  onNewSession: () => void
  onOpenGoals: () => void
  onOpenSettings: () => void
  onToggleSidebar: () => void
  onOpenShortcuts?: () => void
}

export function useAppShortcuts(options: AppShortcutsOptions) {
  const latest = useRef(options)
  latest.current = options

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const o = latest.current
      if (e.key === 'Escape' && !o.modal && !o.activeDrawer) o.onCloseNav()
      if (o.modal || !(e.metaKey || e.ctrlKey) || e.altKey) return
      const k = e.key.toLowerCase()
      if (k === 'k') {
        e.preventDefault()
        o.onOpenSearch()
      }
      if (k === 'o') {
        e.preventDefault()
        o.onOpenLibrary()
      }
      if (e.shiftKey && k === 'n') {
        e.preventDefault()
        o.onNewSession()
      }
      if (!e.shiftKey && k === 'g' && o.canGoals) {
        e.preventDefault()
        o.onOpenGoals()
      }
      if (!e.shiftKey && e.key === ',' && !o.demo) {
        e.preventDefault()
        o.onOpenSettings()
      }
      if (!e.shiftKey && k === 'b') {
        e.preventDefault()
        o.onToggleSidebar()
      }
      if (!e.shiftKey && e.key === '/') {
        const composer = document.querySelector<HTMLTextAreaElement>('.composer textarea')
        if (composer) {
          e.preventDefault()
          composer.focus()
        }
      }
      if ((e.key === '?' || (e.shiftKey && e.key === '/')) && o.onOpenShortcuts) {
        e.preventDefault()
        o.onOpenShortcuts()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [])
}
