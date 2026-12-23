import { tr } from './locale'
import { applyLanguage, useLocale } from './locale'
import { loadSkin } from './Skin'
import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClientProvider } from '@tanstack/react-query'
import { ArrowRight, LoaderCircle } from 'lucide-react'
import { App } from './App'
import { api, cache, err, type Hello } from './api'
import { MisakaLogo } from './community/MisakaLogo'
import { applyAppearance } from './Appearance'
import '@fontsource-variable/geist'
import '@fontsource-variable/noto-sans-sc'
import '@fontsource-variable/noto-sans-jp'
import './style.css'
import './frame.css'
import { loadState } from './recovery'

applyAppearance()
applyLanguage()
if (!window.misakaDesktop) void loadSkin()
window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => applyAppearance())
const offline =
  location.protocol === 'file:' ||
  (!window.misakaDesktop && new URLSearchParams(location.search).has('preview'))
const demoHello = (): Hello => ({
  serverInstanceId: 'offline',
  agentVersion: '',
  apiMajors: [1],
  capabilities: [],
})
function Gate() {
  useLocale()
  const [hello, set] = useState<Hello | undefined>(offline ? demoHello() : undefined)
  const [code, type] = useState(''),
    [busy, wait] = useState(!offline),
    [error, msg] = useState('')
  const [demo, preview] = useState(offline)
  async function pair(c?: string) {
    wait(true)
    msg('')
    try {
      let h: Hello | undefined
      if (c) h = await api.connect(c.trim())
      else if (window.misakaDesktop) {
        await loadState(window.misakaDesktop)
        applyAppearance()
        applyLanguage()
        void loadSkin()
        h = await api.connect(await window.misakaDesktop.getPairCode())
      } else if (sessionStorage.getItem('pair')) h = await api.resume(sessionStorage.getItem('pair')!)
      if (h) {
        if (!window.misakaDesktop) sessionStorage.setItem('pair', api.getCredential())
        set(h)
      }
    } catch (e) {
      sessionStorage.removeItem('pair')
      msg(err(e))
    } finally {
      wait(false)
    }
  }
  useEffect(() => {
    if (!offline) void pair()
  }, [])
  useEffect(
    () =>
      cache.getQueryCache().subscribe((e) => {
        if (e.type === 'updated' && e.action.type === 'error' && (e.action.error as any)?.status === 401) {
          sessionStorage.removeItem('pair')
          set(undefined)
          cache.clear()
          msg(tr('连接已过期，请重新配对。'))
        }
      }),
    [],
  )
  if (hello)
    return (
      <App
        hello={offline ? { ...hello, agentVersion: tr('预览') } : hello}
        demo={demo}
        exit={() => {
          preview(false)
          set(undefined)
        }}
      />
    )
  return (
    <div className="gate">
      <div className="gate-card">
        <div className="brand">
          <MisakaLogo size={40} />
          Misaka-Agent
        </div>
        {busy ? (
          <p className="row">
            <LoaderCircle className="spin" />
            {tr('正在打开研究工作台…')}
          </p>
        ) : (
          <>
            <h1>{tr(window.misakaDesktop ? '连接本机服务' : '在浏览器中打开')}</h1>
            {!window.misakaDesktop && (
              <p className="explain">
                {tr('在桌面应用中点击右上角的浏览器图标，输入配对码。配对只在这台电脑上生效。')}
              </p>
            )}
            <form
              onSubmit={(e) => {
                e.preventDefault()
                void pair(window.misakaDesktop ? undefined : code)
              }}
            >
              {!window.misakaDesktop && (
                <input
                  autoFocus
                  aria-label={tr('配对码')}
                  value={code}
                  inputMode="numeric"
                  placeholder={tr('输入配对码')}
                  onChange={(e) => type(e.target.value)}
                  required
                />
              )}
              <button className="primary">
                {tr(window.misakaDesktop ? '重新连接' : '连接工作台')}
                <ArrowRight />
              </button>
            </form>
            {error && (
              <p role="alert" className="error">
                {error}
              </p>
            )}
            <button
              className="text-btn"
              onClick={() => {
                preview(true)
                set(demoHello())
              }}
            >
              {tr('先体验离线示例')}
            </button>
          </>
        )}
      </div>
    </div>
  )
}
createRoot(document.getElementById('root')!).render(
  <QueryClientProvider client={cache}>
    <Gate />
  </QueryClientProvider>,
)
