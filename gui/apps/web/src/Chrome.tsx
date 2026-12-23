import { tr, useLocale } from './locale'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import {
  PanelLeftClose,
  PanelLeftOpen,
  ArrowLeft,
  ArrowRight,
  PanelsTopLeft,
  SquareDashed,
  type LucideIcon,
} from 'lucide-react'
export function Tool({
  label,
  icon: Icon,
  action,
  disabled = false,
}: {
  label: string
  icon: LucideIcon
  action: () => void
  disabled?: boolean
}) {
  return (
    <button className="icon" aria-label={label} title={label} disabled={disabled} onClick={action}>
      <Icon />
    </button>
  )
}
export function Menu({
  label,
  icon: Icon,
  children,
  align = 'left',
}: {
  label: string
  icon?: LucideIcon
  children: ReactNode
  align?: 'left' | 'right'
}) {
  const [open, toggle] = useState(false)
  const anchor = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    const out = (e: Event) => {
      if (!anchor.current?.contains(e.target as Node)) toggle(false)
    }
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        toggle(false)
        anchor.current?.querySelector('button')?.focus()
      }
    }
    document.addEventListener('pointerdown', out)
    document.addEventListener('focusin', out)
    document.addEventListener('keydown', key)
    return () => {
      document.removeEventListener('pointerdown', out)
      document.removeEventListener('focusin', out)
      document.removeEventListener('keydown', key)
    }
  }, [open])
  return (
    <div className="menu-anchor" ref={anchor}>
      <button
        className={Icon ? 'icon' : 'menutext'}
        aria-expanded={open}
        aria-label={label}
        title={label}
        onClick={() => toggle(!open)}
      >
        {Icon ? <Icon /> : label}
      </button>
      {open && (
        <div className={'pop ' + align} onClick={() => toggle(false)}>
          {children}
        </div>
      )}
    </div>
  )
}
type BarProps = {
  project?: string
  work?: string
  folded: boolean
  toggle: () => void
  back?: () => void
  forward?: () => void
  children: ReactNode
}
export function AppBar({ project, work, folded, toggle, back, forward, children }: BarProps) {
  useLocale()
  const [focused, setFocused] = useState(() => document.hasFocus())
  useEffect(() => {
    const sync = () => setFocused(document.hasFocus())
    window.addEventListener('focus', sync)
    window.addEventListener('blur', sync)
    return () => {
      window.removeEventListener('focus', sync)
      window.removeEventListener('blur', sync)
    }
  }, [])
  return (
    <div className="appbar" data-focus={focused}>
      <Tool
        label={folded ? tr('展开侧栏') : tr('收起侧栏')}
        icon={folded ? PanelLeftOpen : PanelLeftClose}
        action={toggle}
      />
      <Tool label={tr('后退')} icon={ArrowLeft} action={back || (() => {})} disabled={!back} />
      <Tool label={tr('前进')} icon={ArrowRight} action={forward || (() => {})} disabled={!forward} />
      {children}
      <span className="window-name" aria-hidden="true">
        <img width="19" height="19" src="./brand.svg" alt="" />
        <b>Misaka</b>
        {project && (
          <>
            <span className="window-separator">/</span>
            <span>{project}</span>
          </>
        )}
        {work && (
          <>
            <span className="window-separator">/</span>
            <span>{work}</span>
          </>
        )}
      </span>
    </div>
  )
}
export function LayoutSwitch({ multi, set }: { multi: boolean; set: (on: boolean) => void }) {
  return (
    <div className="switch">
      <button aria-pressed={!multi} onClick={() => set(false)}>
        <SquareDashed />
        {tr('专注')}
      </button>
      <button aria-pressed={multi} onClick={() => set(true)}>
        <PanelsTopLeft />
        {tr('多窗')}
      </button>
    </div>
  )
}
