import { LoaderCircle, X } from 'lucide-react'
import { tr } from './locale'
import type { ToastState } from './useToast'

export interface ToastBannerProps {
  toast?: ToastState
  uploading: boolean
  canGoals: boolean
  onClear: () => void
  onOpenSettings: () => void
  onOpenGoals: () => void
  onOpenLibrary: () => void
  onReconnect: () => void
}

export function ToastBanner({
  toast,
  uploading,
  canGoals,
  onClear,
  onOpenSettings,
  onOpenGoals,
  onOpenLibrary,
  onReconnect,
}: ToastBannerProps) {
  if (!toast && !uploading) return null
  return (
    <div role="status" className={'toast' + (toast?.bad ? ' bad' : '')}>
      {uploading ? (
        <>
          <LoaderCircle className="spin" />
          {tr('正在读取材料…')}
        </>
      ) : (
        <>
          <span>{toast?.text}</span>
          {toast?.action === 'settings' && (
            <button
              type="button"
              className="text-btn"
              onClick={() => {
                onClear()
                onOpenSettings()
              }}
            >
              {tr('打开模型设置')}
            </button>
          )}
          {toast?.action === 'goals' && canGoals && (
            <button
              type="button"
              className="text-btn"
              onClick={() => {
                onClear()
                onOpenGoals()
              }}
            >
              {tr('查看持续目标')}
            </button>
          )}
          {toast?.action === 'library' && (
            <button
              type="button"
              className="text-btn"
              onClick={() => {
                onClear()
                onOpenLibrary()
              }}
            >
              {tr('打开材料库')}
            </button>
          )}
          {toast?.action === 'retry' && (
            <button
              type="button"
              className="text-btn"
              onClick={() => {
                onClear()
                onReconnect()
              }}
            >
              {tr('重新连接')}
            </button>
          )}
        </>
      )}
      <button aria-label={tr('关闭提示')} onClick={onClear}>
        <X size={15} />
      </button>
    </div>
  )
}
