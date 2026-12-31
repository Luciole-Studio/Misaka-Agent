import { ToolBindings } from './ToolBindings'
import { useEffect, useState } from 'react'
import { AlertTriangle, CheckCircle2, Download, ShieldAlert, ShieldCheck, Trash2 } from 'lucide-react'
import {
  api,
  err,
  paths,
  refresh,
  type Notify,
  type StoreInspectResult,
  type StoreItem,
} from './api'
import { ContextDrawer } from './ContextDrawer'
import { tr, useLocale } from './locale'

export interface StoreDetailDrawerProps {
  w: string
  item: StoreItem | null
  members: string[]
  suspendedByModal?: boolean
  returnFocusTo?: HTMLElement | null
  onClose: () => void
  onChanged?: () => Promise<void> | void
  onOpenConnections?: () => void
  notice: Notify
}

const coordinatorRole = '总管'
const roleText = (r: string) => (r === coordinatorRole ? tr('总管') : r)

function tierLabel(tier: StoreItem['trustTier']) {
  switch (tier) {
    case 'builtin':
      return tr('内置精选')
    case 'bundled_offline':
      return tr('随包离线 · 纯文')
    case 'community_text_only':
      return tr('社区纯文')
    case 'community_privileged':
      return tr('含脚本或需信任')
    case 'blocked':
      return tr('高危已拦截')
  }
}

export function StoreDetailDrawer({
  w,
  item,
  members,
  suspendedByModal = false,
  returnFocusTo,
  onClose,
  onChanged,
  onOpenConnections,
  notice,
}: StoreDetailDrawerProps) {
  useLocale()
  const [attempt, retry] = useState(0)
  const [inspect, setInspect] = useState<StoreInspectResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [statusNote, setStatusNote] = useState('')
  const [role, setRole] = useState('')

  useEffect(() => {
    setRole(item?.role ?? '')
    setError('')
    setStatusNote('')
    setInspect(null)
    if (!item) {
      return
    }
    let cancelled = false
    setLoading(true)
    void api
      .post<StoreInspectResult>(paths.storeInspect(w), { id: item.id })
      .then((res) => {
        if (!cancelled) setInspect(res)
      })
      .catch((e) => {
        if (!cancelled) setError(err(e))
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [w, item?.id, attempt])

  const freshInspect = inspect && item && inspect.id === item.id ? inspect : null
  const effectiveTier = freshInspect?.trustTier ?? item?.trustTier ?? 'bundled_offline'
  const hasScripts = freshInspect?.hasScripts ?? item?.hasScripts ?? false
  const scriptFiles = freshInspect?.scriptFiles ?? item?.scriptFiles ?? []
  const scriptNotice = freshInspect?.scriptNotice || item?.scriptNotice || ''
  const requiresConfirm = freshInspect?.requiresTrustConfirm ?? item?.requiresTrustConfirm ?? false
  const requiredTools = freshInspect?.requires ?? item?.requires ?? []
  const externalTools = requiredTools.filter((name) => name.startsWith('mcp.') || name.startsWith('zotero.'))

  async function install(trustConfirmed: boolean, version?: string) {
    if (!item || busy || loading || !freshInspect?.digest) return
    setBusy(true)
    setError('')
    try {
      const res = await api.post<{ version?: string | null }>(paths.storeInstall(w), {
        id: item.id,
        action: 'install',
        ...(version ? { version } : {}),
        role,
        trustConfirmed,
        digest: freshInspect.digest,
      })
      await refresh(paths.storeCatalog(w), '/workspaces/' + encodeURIComponent(w) + '/market')
      await onChanged?.()
      const ver = res?.version || version || ''
      const note = tr('已安装') + ' · ' + item.title + (ver ? ' ' + ver : '')
      setStatusNote(note)
      notice(tr('已安装并启用 {name}').replace('{name}', item.title))
    } catch (e) {
      setError(err(e))
    } finally {
      setBusy(false)
    }
  }

  async function changeVersion(action: 'update' | 'rollback', version?: string) {
    if (!item || busy) return
    setBusy(true)
    setError('')
    try {
      const res = await api.post<{ version?: string | null }>(paths.storeInstall(w), {
        id: item.id,
        action,
        ...(version ? { version } : {}),
        digest: freshInspect?.digest ?? item.digest ?? '',
        trustConfirmed: Boolean(item.id.startsWith('gh-') && freshInspect?.digest),
      })
      await refresh(paths.storeCatalog(w), '/workspaces/' + encodeURIComponent(w) + '/market')
      await onChanged?.()
      const ver = res?.version || version || ''
      const label = action === 'update' ? tr('已更新') : tr('已回退')
      const note = label + ' · ' + item.title + (ver ? ' ' + ver : '')
      setStatusNote(note)
      notice(note)
    } catch (e) {
      setError(err(e))
    } finally {
      setBusy(false)
    }
  }

  async function toggle(enabled: boolean, nextRole?: string) {
    if (!item || busy) return
    setBusy(true)
    setError('')
    try {
      await api.post(paths.storeToggle(w), {
        id: item.id,
        enabled,
        ...(nextRole !== undefined ? { role: nextRole } : {}),
      })
      await refresh(paths.storeCatalog(w), '/workspaces/' + encodeURIComponent(w) + '/market')
      await onChanged?.()
      notice(
        (nextRole !== undefined ? tr('已更新可用成员') : enabled ? tr('已启用') : tr('已停用')) + ' · ' + item.title,
      )
    } catch (e) {
      if (nextRole !== undefined) setRole(item.role ?? '')
      setError(err(e))
    } finally {
      setBusy(false)
    }
  }

  async function remove() {
    if (!item || busy) return
    setBusy(true)
    setError('')
    try {
      await api.post(paths.storeInstall(w), { id: item.id, action: 'remove' })
      await refresh(paths.storeCatalog(w), '/workspaces/' + encodeURIComponent(w) + '/market')
      await onChanged?.()
      notice(tr('已移除') + ' · ' + item.title)
    } catch (e) {
      setError(err(e))
    } finally {
      setBusy(false)
    }
  }

  const roles = [...new Set([coordinatorRole, ...members, item?.role].filter((r): r is string => !!r))]

  return (
    <ContextDrawer
      open={item !== null}
      title={item?.title ?? ''}
      width="wide"
      suspendedByModal={suspendedByModal}
      returnFocusTo={returnFocusTo}
      onClose={onClose}
    >
      {item && (
        <div className="drawer-stack">
          <div className="store-card-top">
            <span className={'store-badge' + (effectiveTier === 'builtin' || effectiveTier === 'bundled_offline' ? ' accent' : ' warn')}>
              {effectiveTier === 'blocked' ? <ShieldAlert size={12} /> : <ShieldCheck size={12} />}
              {item.origin === 'personal' && effectiveTier === 'builtin' ? tr('我的方法') : tierLabel(effectiveTier)}
            </span>
            {item.installed && (
              <span className="store-badge accent">
                <CheckCircle2 size={12} />
                {item.enabled ? tr('本项目已启用') : tr('本项目已停用')}
                {item.source === 'builtin' && item.version ? (
                  <span title={item.version}> · {item.version.length > 16 ? item.version.slice(0, 12) + '…' : item.version}</span>
                ) : null}
              </span>
            )}
            <span className="store-badge">{item.category}</span>
          </div>

          <p className="explain">{item.description}</p>
          {statusNote && (
            <p className="hint" role="status">
              {statusNote}
            </p>
          )}

          {hasScripts && (
            <div className="store-trust-banner" role="note">
              <strong>
                <AlertTriangle size={14} style={{ verticalAlign: '-2px', marginRight: 5 }} />
                {scriptNotice || tr('桌面端仅注入文字指导，脚本仅在 CLI 中运行')}
              </strong>
              {scriptFiles.length > 0 && (
                <div>
                  <small>{tr('包含脚本文件：')}</small>
                  <ul>
                    {scriptFiles.map((f) => (
                      <li key={f}>
                        <code>{f}</code>
                      </li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          )}

          {externalTools.length > 0 && (
            <div className="store-trust-banner" role="note">
              <strong>{tr('所需外部工具')}</strong>
              <span>{externalTools.join('、')}</span>
              {onOpenConnections && (
                <button type="button" className="secondary" onClick={onOpenConnections}>
                  {tr('前往连接与集成')}
                </button>
              )}
            </div>
          )}

          {item.installed && requiredTools.length > 0 && (
            <ToolBindings
              key={item.id + ':' + item.digest}
              w={w}
              skillId={item.id}
              digest={item.digest || freshInspect?.digest || ''}
              requires={requiredTools}
            />
          )}

          {effectiveTier === 'blocked' && (
            <div className="store-trust-banner" role="alert">
              <strong>{tr('安全扫描判定该技能存在高危风险，已禁止安装。')}</strong>
            </div>
          )}

          {loading && <p className="hint">{tr('正在读取技能安全摘要…')}</p>}
          {error && <p role="alert">{error}</p>}
          {error && !freshInspect && !loading && (
            <button type="button" className="secondary" onClick={() => retry(attempt + 1)}>
              {tr('重试')}
            </button>
          )}

          <dl className="store-meta-list">
            <dt>{tr('标识')}</dt>
            <dd>
              <code>{item.id}</code>
            </dd>
            <dt>{tr('来源')}</dt>
            <dd>{item.repo || item.origin}</dd>
            {freshInspect?.digest && (
              <>
                <dt>{tr('内容校验')}</dt>
                <dd>
                  <code>{freshInspect.digest.slice(0, 24)}</code>
                </dd>
              </>
            )}
            {freshInspect?.files && freshInspect.files.length > 0 && (
              <>
                <dt>{tr('文件数量')}</dt>
                <dd>{freshInspect.files.length}</dd>
              </>
            )}
          </dl>

          {freshInspect?.findings && freshInspect.findings.length > 0 && (
            <details>
              <summary>{tr('安全扫描提示 ({count})').replace('{count}', String(freshInspect.findings.length))}</summary>
              <ul>
                {freshInspect.findings.map((f, idx) => (
                  <li key={idx}>
                    <b>{f.severity}</b> · {f.file}:{f.line} — {f.description}
                  </li>
                ))}
              </ul>
            </details>
          )}

          {item.installed ? (
            <div className="drawer-stack">
              <label>
                {tr('本项目可用成员')}
                <select
                  disabled={busy}
                  value={role}
                  onChange={(e) => {
                    const next = e.target.value
                    setRole(next)
                    void toggle(Boolean(item.enabled), next)
                  }}
                >
                  <option value="">{tr('总管和正式成员')}</option>
                  {roles.map((r) => (
                    <option key={r} value={r}>
                      {roleText(r)}
                    </option>
                  ))}
                </select>
              </label>
              <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
                <button
                  type="button"
                  className="primary"
                  disabled={busy}
                  onClick={() => void toggle(!item.enabled)}
                >
                  {item.enabled ? tr('在当前项目停用') : tr('在当前项目启用')}
                </button>
                {item.source === 'builtin' && item.latest && item.version && item.version !== item.latest && (
                  <button
                    type="button"
                    className="secondary"
                    disabled={busy}
                    onClick={() => void changeVersion('update', item.latest)}
                  >
                    {tr('更新到 {version}').replace('{version}', item.latest)}
                  </button>
                )}
                {item.source === 'builtin' && item.previous && (
                  <button
                    type="button"
                    className="secondary"
                    disabled={busy}
                    onClick={() => void changeVersion('rollback')}
                  >
                    {tr('回退到 {version}').replace('{version}', item.previous)}
                  </button>
                )}
                <button
                  type="button"
                  className="secondary"
                  disabled={busy}
                  onClick={() => void remove()}
                >
                  <Trash2 size={14} />
                  {tr('移除')}
                </button>
              </div>
            </div>
          ) : effectiveTier === 'blocked' ? null : requiresConfirm ? (
            <div className="store-trust-banner">
              <span>{tr('请确认以上权限摘要。桌面端仅注入纯文本指导，不执行本地脚本。')}</span>
              <button
                type="button"
                className="primary"
                disabled={busy || loading || !freshInspect?.digest}
                onClick={() => void install(true)}
              >
                <Download size={14} />
                {tr('信任并启用')}
              </button>
            </div>
          ) : (
            <div className="row" style={{ gap: 8, flexWrap: 'wrap' }}>
              <button
                type="button"
                className="primary"
                disabled={busy || loading || !freshInspect?.digest}
                onClick={() => void install(false)}
              >
                <Download size={14} />
                {tr('安装并启用')}
              </button>
              {item.origin === 'misaka-desktop' && item.latest && item.latest !== '1.0' && (
                <button
                  type="button"
                  className="secondary"
                  disabled={busy || loading || !freshInspect?.digest}
                  onClick={() => void install(false, '1.0')}
                >
                  {tr('安装基础版 1.0')}
                </button>
              )}
            </div>
          )}

          {freshInspect?.preview && (
            <details open={!hasScripts}>
              <summary>{tr('指导内容预览')}</summary>
              <pre className="store-preview-code">{freshInspect.preview}</pre>
            </details>
          )}
        </div>
      )}
    </ContextDrawer>
  )
}
