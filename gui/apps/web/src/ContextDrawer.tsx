import { useEffect, useRef, type ReactNode } from 'react'
import { X } from 'lucide-react'
import { tr, useLocale } from './locale'

export type ContextDrawerKind =
  | 'reader'
  | 'library'
  | 'goals'
  | 'inbox'
  | 'context'
  | 'studies'
  | 'attach'
  | 'links'
  | 'feedback'
  | 'pair'
  | 'thinking'
  | 'projects'
  | 'skill-detail'
  | null

export interface ContextDrawerProps {
  open: boolean
  title: string
  width?: 'regular' | 'wide'
  suspendedByModal?: boolean
  returnFocusTo?: HTMLElement | null
  onClose: () => void
  headerExtra?: ReactNode
  children: ReactNode
}

export function ContextDrawer({
  open,
  title,
  width = 'regular',
  suspendedByModal = false,
  returnFocusTo,
  onClose,
  headerExtra,
  children,
}: ContextDrawerProps) {
  useLocale()
  const closeRef = useRef<HTMLButtonElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const previousTitle = useRef<string | undefined>(undefined)
  const latest = useRef({ onClose, suspendedByModal })
  latest.current = { onClose, suspendedByModal }

  useEffect(() => {
    if (open && previousTitle.current === undefined) {
      closeRef.current?.focus()
    } else if (open && previousTitle.current !== title) {
      heading.current?.focus()
    } else if (!open && previousTitle.current !== undefined) {
      returnFocusTo?.focus()
    }
    previousTitle.current = open ? title : undefined
  }, [open, title, returnFocusTo])

  useEffect(() => {
    if (!open) return
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      if (latest.current.suspendedByModal) return
      event.preventDefault()
      latest.current.onClose()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [open])

  if (!open) return null

  return (
    <aside
      role="complementary"
      aria-label={title}
      className={'context-drawer' + (width === 'wide' ? ' wide' : '')}
    >
      <div className="context-drawer-head">
        <h2 ref={heading} tabIndex={-1}>{title}</h2>
        <div className="grow" />
        {headerExtra}
        <button
          ref={closeRef}
          type="button"
          className="icon"
          aria-label={tr('关闭')}
          title={tr('关闭') + ' (Esc)'}
          onClick={onClose}
        >
          <X />
        </button>
      </div>
      <div className="context-drawer-body">{children}</div>
    </aside>
  )
}
