import { useState } from 'react'
import { getState, writeState } from './recovery'
import { tr, useLocale } from './locale'
type Skin = {
  scope: 'home' | 'side' | 'all'
  opacity: number
  blur: number
  brightness: number
  position: string
  fit: string
  accent: string
  font: string
  auto: boolean
}
const defaults: Skin = {
  scope: 'home',
  opacity: 22,
  blur: 2,
  brightness: 90,
  position: 'center',
  fit: 'cover',
  accent: '',
  font: '',
  auto: false,
}
const types = ['image/jpeg', 'image/png', 'image/webp']
const valid = (url: string) =>
  /^data:image\/(jpeg|png|webp);base64,[a-zA-Z\d+/]+=*$/.test(url) && url.length <= 4194304
let image = ''
let epoch = 0
export function skinOptions() {
  let prefs: Partial<Skin> = {}
  try {
    prefs = JSON.parse(getState('misaka:skin') || '{}') || {}
  } catch {}
  const limit = (value: unknown, n: number, d: number) =>
    typeof value === 'number' ? Math.min(n, Math.max(0, value)) : d
  return {
    ...defaults,
    scope: prefs.scope === 'side' || prefs.scope === 'all' ? prefs.scope : 'home',
    opacity: limit(prefs.opacity, 60, 22),
    blur: limit(prefs.blur, 25, 2),
    brightness: limit(prefs.brightness, 160, 90),
    auto: prefs.auto === true,
    accent: /^#[0-9a-f]{6}$/i.test(prefs.accent || '') ? prefs.accent! : '',
    position: ['top', 'bottom', 'left', 'right'].includes(prefs.position || '') ? prefs.position! : 'center',
    fit: prefs.fit === 'contain' ? 'contain' : 'cover',
    font: prefs.font === 'serif' ? 'serif' : prefs.font === 'system' ? 'system' : '',
  } as Skin
}
function storeImage(next?: string): Promise<string> {
  if (window.misakaDesktop?.skin) return window.misakaDesktop.skin(next)
  return new Promise((resolve, reject) => {
    const request = indexedDB.open('misaka-appearance', 1)
    request.onupgradeneeded = () => request.result.createObjectStore('images')
    request.onerror = () => reject(new Error())
    request.onsuccess = () => {
      const db = request.result
      const tx = db.transaction('images', next === undefined ? 'readonly' : 'readwrite')
      const assets = tx.objectStore('images')
      const op =
        next === undefined
          ? assets.get('background')
          : next
            ? assets.put(next, 'background')
            : assets.delete('background')
      tx.oncomplete = () => {
        db.close()
        resolve(next ?? op.result ?? '')
      }
      tx.onabort = () => {
        db.close()
        reject(new Error())
      }
    }
  })
}
export function applySkin(p = skinOptions()) {
  const root = document.documentElement
  root.dataset.picture = image ? p.scope : ''
  const isTheme = root.dataset.theme?.startsWith('ext:') || root.dataset.theme?.startsWith('ext-preview:')
  root.dataset.appFont = isTheme ? '' : p.font
  root.style.setProperty('--backdrop', image ? 'url("' + image + '")' : 'none')
  root.style.setProperty('--paper-opacity', String(p.opacity / 100))
  root.style.setProperty('--paper-blur', p.blur + 'px')
  root.style.setProperty('--paper-light', p.brightness + '%')
  root.style.setProperty('--paper-position', p.position)
  root.style.setProperty('--paper-fit', p.fit)
  if (!isTheme && p.accent) {
    root.style.setProperty('--accent', p.accent)
    root.style.setProperty('--accent-soft', 'color-mix(in srgb,' + p.accent + ' 60%,var(--text-main))')
    const rgb = [1, 3, 5]
      .map((i) => parseInt(p.accent.slice(i, i + 2), 16) / 255)
      .map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
    root.style.setProperty(
      '--accent-ink',
      0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2] > 0.179 ? '#101014' : '#fff',
    )
  } else root.style.removeProperty('--accent-ink')
}
export async function loadSkin() {
  const key = ++epoch
  try {
    const stored = await storeImage()
    if (key === epoch) {
      image = valid(stored) ? stored : ''
      applySkin()
    }
  } catch {
    if (key === epoch) applySkin()
  }
}
export function SkinControls({ theme, extensionActive = false }: { theme: () => void; extensionActive?: boolean }) {
  const [prefs, set] = useState(skinOptions)
  const [picture, select] = useState(image)
  const [busy, wait] = useState(false),
    [problem, warn] = useState('')
  useLocale()
  function change(delta: Partial<Skin>) {
    const next = { ...prefs, ...delta }
    set(next)
    writeState('misaka:skin', JSON.stringify(next))
    theme()
    applySkin(next)
  }
  async function load(file?: File, reset = false) {
    if (busy) return
    wait(true)
    warn('')
    try {
      let value = ''
      if (file) {
        if (!types.includes(file.type) || file.size > 3145600) throw Error()
        value = await new Promise<string>((resolve, reject) => {
          const reader = new FileReader()
          reader.onload = () => resolve(String(reader.result))
          reader.onerror = reject
          reader.readAsDataURL(file)
        })
        if (!valid(value)) throw Error()
        const decoded = await createImageBitmap(file)
        const pixels = decoded.width * decoded.height
        decoded.close()
        if (pixels > 24000000) throw Error()
      }
      ++epoch
      await storeImage(value)
      image = value
      select(image)
      if (reset) change(defaults)
      else applySkin()
    } catch {
      warn(tr('无法保存背景。请选择不超过 3 MiB 的 PNG、JPEG 或 WebP。'))
    } finally {
      wait(false)
    }
  }
  return (
    <details className="skin">
      <summary>{tr('背景图、字体与强调色')}</summary>
      <label>
        {tr('跟随系统明暗')}
        <input type="checkbox" checked={prefs.auto} onChange={(e) => change({ auto: e.target.checked })} />
      </label>
      <label>
        {tr('强调色')}
        <input
          type="color"
          disabled={extensionActive}
          value={prefs.accent || '#cc365e'}
          onChange={(e) => change({ accent: e.target.value })}
        />
      </label>
      <label>
        {tr('工作台字体')}
        <select disabled={extensionActive} value={prefs.font} onChange={(e) => change({ font: e.target.value })}>
          <option value="">{tr('默认')}</option>
          <option value="system">System UI</option>
          <option value="serif">Serif</option>
        </select>
      </label>
      <label>
        {tr('导入背景图')}
        <input
          type="file"
          accept={types.join(',')}
          disabled={busy}
          onChange={(e) => {
            const f = e.target.files?.[0]
            if (f) void load(f)
            e.target.value = ''
          }}
        />
      </label>
      {picture && (
        <>
          <div className="skin-preview" />
          <label>
            {tr('应用范围')}
            <select value={prefs.scope} onChange={(e) => change({ scope: e.target.value as Skin['scope'] })}>
              <option value="home">{tr('首页')}</option>
              <option value="side">{tr('侧栏')}</option>
              <option value="all">{tr('整个工作台')}</option>
            </select>
          </label>
          <label>
            {tr('图片位置')}
            <select value={prefs.position} onChange={(e) => change({ position: e.target.value })}>
              {['center', 'top', 'bottom', 'left', 'right'].map((v) => (
                <option key={v} value={v}>
                  {tr(
                    v === 'center'
                      ? '居中'
                      : v === 'top'
                        ? '顶部'
                        : v === 'bottom'
                          ? '底部'
                          : v === 'left'
                            ? '靠左'
                            : '靠右',
                  )}
                </option>
              ))}
            </select>
          </label>
          <label>
            {tr('填充方式')}
            <select value={prefs.fit} onChange={(e) => change({ fit: e.target.value })}>
              <option value="cover">{tr('铺满')}</option>
              <option value="contain">{tr('完整展示')}</option>
            </select>
          </label>
          {(['opacity', 'brightness', 'blur'] as const).map((k, i) => (
            <label key={k}>
              {tr(k === 'opacity' ? '不透明度' : k === 'brightness' ? '亮度' : '模糊')} · {prefs[k]}
              {i === 2 ? ' px' : '%'}
              <input
                type="range"
                min={0}
                max={[60, 160, 25][i]}
                value={prefs[k]}
                onChange={(e) => change({ [k]: +e.target.value })}
              />
            </label>
          ))}
          <button className="text-btn" disabled={busy} onClick={() => load()}>
            {tr('移除背景')}
          </button>
        </>
      )}
      {problem && <p role="alert">{problem}</p>}
      <button className="text-btn" disabled={busy} onClick={() => load(undefined, true)}>
        {tr('重置个性化设置')}
      </button>
    </details>
  )
}
