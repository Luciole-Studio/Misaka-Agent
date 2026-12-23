import { useCallback, useEffect, useRef, useState } from 'react'
import { api, err, refresh, paths } from './api'
import { tr } from './locale'
import { Alert } from './Panels'

type Profile = {
  provider: string
  enabled: boolean
  signedIn: boolean
  models: Array<{ id: string; name: string }>
}
type Result = {
  accounts: Profile[]
  state: string
  error: string
  confirmed: boolean
  url?: string
  revoked?: boolean
}
const target = '/setup/chatgpt'
type Props = { workspaceId?: string; onChange?: () => void }

export function ChatGPTLogin({ workspaceId, onChange }: Props) {
  const [result, load] = useState<Result>()
  const [error, fail] = useState('')
  const [busy, wait] = useState(false)
  const opener = window.misakaDesktop?.openAuthorization
  const pending = result?.state === 'waiting' || result?.state === 'exchanging'
  const changed = useRef(onChange)
  changed.current = onChange
  const update = useCallback((next: Result) => {
    const { accounts, state, error, confirmed } = next
    load({ accounts, state, error, confirmed })
    if (state === 'complete' || state === 'failed' || next.revoked != null) {
      void refresh(paths.setup)
      changed.current?.()
    }
  }, [])
  useEffect(() => {
    if (!opener) return
    let done = false
    let timer: number | undefined
    async function poll() {
      try {
        const next = await api.get<Result>(target)
        if (done) return
        if (next.state === 'waiting' || next.state === 'exchanging') {
          load(next)
          timer = window.setTimeout(poll, 1200)
        } else if (pending) update(next)
        else load(next)
      } catch (e) {
        if (!done) fail(err(e))
      }
    }
    void poll()
    return () => {
      done = true
      window.clearTimeout(timer)
    }
  }, [opener, pending, update, workspaceId])
  async function act(action: string, provider?: string) {
    wait(true)
    fail('')
    try {
      const next = await api.post<Result>(target, { action, provider, workspaceId: workspaceId || undefined })
      update(next)
      if (action === 'start' && next.url && opener) {
        try {
          await opener(next.url)
        } catch {
          update(await api.post<Result>(target, { action: 'cancel' }))
          fail(tr('无法打开系统浏览器。'))
        }
      }
      if (action === 'refresh') {
        void refresh(paths.setup)
        changed.current?.()
      }
      if (next.revoked === false)
        fail(tr('已在本机退出。远端撤销未确认，请到 ChatGPT 设置断开连接。'))
    } catch (e) {
      fail(err(e))
    } finally {
      wait(false)
    }
  }
  if (!opener) return null
  const active = result?.accounts.some((p) => p.enabled)
  return (
    <div className="tool-box">
      <h3>{tr('使用 ChatGPT 订阅')}</h3>
      <p className="hint">
        {tr('符合条件的请求会消耗 ChatGPT 套餐或账户额度。无法强制限制输出长度。用量受限时暂停，不自动改用 API 密钥。')}
      </p>
      {result?.accounts.map((profile) => (
        <div key={profile.provider} className="settings-key">
          <strong>ChatGPT · {profile.provider.slice(-6)}</strong>
          <p>
            {!profile.signedIn
              ? tr('已退出')
              : profile.enabled
                ? tr('已授权使用订阅，请在下方选择模型并验证。')
                : tr('身份已验证，尚未授权使用订阅。')}
          </p>
          <p className="hint">{profile.models.map((m) => m.name).join(' · ')}</p>
          <div className="desk-line">
            <button
              type="button"
              className="secondary"
              disabled={busy || pending}
              onClick={() => void act('start', profile.provider)}
            >
              {tr('重新授权')}
            </button>
            {profile.enabled && (
              <button
                type="button"
                className="secondary"
                disabled={busy || pending}
                onClick={() => void act('refresh', profile.provider)}
              >
                {tr('刷新模型目录')}
              </button>
            )}
            {profile.signedIn && (
              <button
                type="button"
                className="text-btn"
                disabled={busy || pending}
                onClick={() => void act('signOut', profile.provider)}
              >
                {tr('退出此账户')}
              </button>
            )}
          </div>
        </div>
      ))}
      {pending ? (
        <div className="desk-line">
          <p role="status">
            {tr('请在系统浏览器内完成授权。')}
          </p>
          <button
            className="secondary"
            type="button"
            disabled={busy || result?.state === 'exchanging'}
            onClick={() => void act('cancel')}
          >
            {tr('取消')}
          </button>
        </div>
      ) : (
        <button type="button" className="secondary" disabled={busy} onClick={() => void act('start')}>
          {tr('继续使用 ChatGPT')}
        </button>
      )}
      {active && !result?.confirmed && (
        <div role="alert">
          <p>
            {tr('已启用 ChatGPT 订阅。可在 ChatGPT 设置中管理用量。')}
          </p>
          <button type="button" className="secondary" disabled={busy} onClick={() => void act('acknowledge')}>
            {tr('知道了')}
          </button>
        </div>
      )}
      <button
        className="text-btn"
        type="button"
        onClick={() => void opener('https://chatgpt.com/settings/usage').catch((e) => fail(err(e)))}
      >
        {tr('管理 ChatGPT 用量')}
      </button>
      {(result?.state === 'expired' || result?.state === 'declined') && (
        <p role="status">{tr('本次授权未完成。')}</p>
      )}
      {(error || result?.error) && <Alert text={error || result?.error || ''} />}
    </div>
  )
}
