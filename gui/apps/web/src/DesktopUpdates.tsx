import { useEffect, useState } from 'react'
import { flushState } from './recovery'
import { dictionary } from './translations'

type State = {
  current: string
  available: string
  channel: 'stable' | 'pilot'
  mode: 'daily' | 'manual' | 'exit'
  phase: 'idle' | 'checking' | 'available' | 'downloading' | 'current' | 'ready' | 'failed' | 'unverified'
  checked: number
  network: boolean
  verified: boolean
  bytes: number
  received: number
}
type Bridge = { updates?: (action: string, value?: string) => Promise<unknown> }

export function DesktopUpdates({ locale }: { locale?: string }) {
  const [status, setStatus] = useState<State>()
  const [error, setError] = useState(false)
  const bridge = (window.misakaDesktop as Bridge | undefined)?.updates
  const language = !locale || locale === 'system' ? navigator.language : locale
  const tr = (key: string) =>
    language.startsWith('ja')
      ? (dictionary[key]?.[1] ?? key)
      : language.startsWith('en')
        ? (dictionary[key]?.[0] ?? key)
        : key
  useEffect(() => {
    if (!bridge) return
    let mounted = true
    const refresh = () =>
      void bridge('status')
        .then((result) => {
          if (mounted) setStatus(result as State)
        })
        .catch(() => {
          if (mounted) setError(true)
        })
    refresh()
    const id = setInterval(refresh, 1500)
    return () => {
      mounted = false
      clearInterval(id)
    }
  }, [bridge])
  if (!bridge) return null
  async function invoke(action: string, value?: string) {
    setError(false)
    try {
      if (action === 'install') await flushState()
      const answer = await bridge!(action, value)
      setStatus(answer as State)
    } catch {
      setError(true)
    }
  }
  const busy = status?.phase === 'checking' || status?.phase === 'downloading'
  return (
    <section className="desktop-updates">
      <h4>{tr('桌面应用更新')}</h4>
      {status && (
        <>
          <p>
            Misaka {status.current} · {status.channel === 'pilot' ? tr('内测版') : tr('正式版')}
          </p>
          <label>
            {tr('更新方式')}
            <select value={status.mode} onChange={(e) => void invoke('mode', e.target.value)}>
              <option value="daily">{tr('每天自动检查，提醒我下载')}</option>
              <option value="manual">{tr('仅手动检查')}</option>
              <option disabled={!status.verified} value="exit">
                {tr('自动下载，空闲退出时打开安装程序')}
              </option>
            </select>
          </label>
          <p role="status">
            {!status.network
              ? tr('当前不允许联网检查。')
              : {
                  idle: tr('更新源为 Misaka Desktop 的 GitHub 发行页。'),
                  checking: tr('正在检查更新…'),
                  current: tr('当前通道未发现更高版本。'),
                  available: tr('可下载新版本'),
                  downloading: tr('正在下载并校验'),
                  ready: tr('下载已核对。请保存所有窗口的修改，完成研究后再安装。'),
                  failed: tr('检查、下载或校验未通过。现有版本不变。'),
                  unverified: tr('当前构建没有更新验签公钥，仅提供发行信息。'),
                }[status.phase]}{' '}
            {status.available}
          </p>
          {status.phase === 'downloading' && <progress value={status.received} max={status.bytes} />}
          <div className="desk-line">
            {status.phase !== 'ready' && (
              <button
                type="button"
                className="secondary"
                disabled={busy || !status.network}
                onClick={() => void invoke('check')}
              >
                {tr('检查桌面更新')}
              </button>
            )}
            {status.phase === 'available' && (
              <button
                type="button"
                className="primary"
                disabled={!status.network}
                onClick={() => void invoke('download')}
              >
                {tr('下载并校验')}
              </button>
            )}
            {status.phase === 'ready' && (
              <button
                type="button"
                className="primary"
                disabled={!status.network}
                onClick={() => void invoke('install')}
              >
                {tr('退出并安装')}
              </button>
            )}
            <button
              type="button"
              className="text-btn"
              disabled={!status.network}
              onClick={() => void invoke('page')}
            >
              {tr('查看发行说明')}
            </button>
          </div>
        </>
      )}
      {error && <p role="alert">{tr('更新操作未完成，请先核对草稿保存状态与运行中的研究。')}</p>}
    </section>
  )
}
