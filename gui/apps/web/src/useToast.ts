import { useCallback, useEffect, useRef, useState } from 'react'
import { friendlyError, type ErrorAction } from './api'

export interface ToastState {
  text: string
  bad: boolean
  action?: ErrorAction
}

export function useToast() {
  const [toast, setToast] = useState<ToastState>()
  const timer = useRef<number>(0)

  const clearToast = useCallback(() => {
    clearTimeout(timer.current)
    setToast(undefined)
  }, [])

  const notice = useCallback((text: string, bad = false, action?: ErrorAction) => {
    clearTimeout(timer.current)
    setToast({ text, bad, action })
    timer.current = window.setTimeout(() => setToast(undefined), bad || action ? 6500 : 3200)
  }, [])

  const noticeError = useCallback(
    (e: unknown) => {
      const info = friendlyError(e)
      notice(info.text, true, info.action)
    },
    [notice],
  )

  useEffect(() => () => clearTimeout(timer.current), [])

  return { toast, clearToast, notice, noticeError }
}
