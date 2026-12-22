import { useEffect, useState } from 'react'
import { api, err, id, ServiceError, useGet, type ServiceCatalog } from './api'
import { tr, useLocale } from './locale'
import './web-services.css'

type WebAction =
  | 'configure'
  | 'status'
  | 'providers'
  | 'set'
  | 'unset'
  | 'setup'
  | 'enable'
  | 'disable'
  | 'accounts'
  | 'login'
  | 'logout'
  | 'browser-status'
  | 'browser-providers'
  | 'browser-setup'
  | 'browser-install'
  | 'browser-connect'
  | 'browser-disconnect'
  | 'gateway-login'
  | 'gateway-logout'
  | 'gateway-status'
type WebCommand = {
  requestId: string
  action: WebAction
  key?: string
  value?: string
  provider?: string
  capability?: 'search' | 'extract' | 'both'
  tier?: 'auto' | 'free' | 'paid'
  account?: string
  credentialRefs?: Record<string, string>
  ticket?: string
}
type WebStatus = {
  action: 'status'
  offline: boolean
  backends: Record<string, { backend: string; ready: boolean; mode: string; error: string }>
  keyless: { fallback: boolean; rescue: boolean }
  credentials: { name: string; present: boolean; source: string }[]
  settings: Record<string, unknown>
  calls: number
}
type WebProvider = {
  name: string
  displayName: string
  capabilities: string[]
  enabled: boolean
  ready: boolean
  owner: string
  setup: { name: string; badge: string; tier?: string; credentialRefs: string[] }[]
}
type WebAccount = { account: string; type: string; key: string }
type WebConfigure = {
  action: 'configure'
  mode: string
  editable: { scalar: string[]; sections: string[]; providers: string[] }
  status: WebStatus
  calls: number
}
type WebProviders = { action: 'providers'; providers: WebProvider[]; calls: number }
type WebAccounts = { action: 'accounts'; accounts: WebAccount[]; calls: number }
type WebResponse = { catalog: ServiceCatalog; status: WebStatus; calls: number }
type WebReceipt = {
  requestId: string
  digest: string
  state: 'preview' | 'done'
  action?: string
  secret?: boolean
  [key: string]: unknown
}
type WebLogin = {
  action: 'login'
  account: string
  ticket: string
  url?: string
  userCode?: string
  state: 'waiting' | 'done' | 'failed'
  saved?: boolean
  error?: string
  calls: number
}
type Pending = { command: WebCommand; preview: WebReceipt }

function redact(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(redact)
  if (!value || typeof value !== 'object') return value
  return Object.fromEntries(
    Object.entries(value as Record<string, unknown>).map(([key, item]) => [
      key,
      /token|secret|password|credential|api[_-]?key|value/i.test(key) ? '<redacted>' : redact(item),
    ]),
  )
}
const actionNames: Record<WebAction, [string, string, string]> = {
  configure: ['查看可编辑目录', 'Editable catalog', '編集可能なディレクトリ'],
  status: ['查看本机状态', 'Local status', 'ローカル状態'],
  set: ['设置配置', 'Set value', '設定値を変更'],
  unset: ['移除配置', 'Unset value', '設定値を削除'],
  providers: ['查看提供者', 'Providers', 'プロバイダー一覧'],
  setup: ['配置提供者', 'Set up provider', 'プロバイダーを設定'],
  enable: ['启用提供者', 'Enable provider', 'プロバイダーを有効化'],
  disable: ['停用提供者', 'Disable provider', 'プロバイダーを無効化'],
  accounts: ['查看本机账户', 'Local accounts', 'ローカルアカウント'],
  login: ['官方登录', 'Official sign-in', '公式ログイン'],
  logout: ['撤销本机登录', 'Remove local sign-in', 'ローカルログインを解除'],
  'browser-status': ['浏览器状态', 'Browser status', 'ブラウザー状態'],
  'browser-providers': ['浏览器提供者', 'Browser providers', 'ブラウザープロバイダー'],
  'browser-setup': ['浏览器设置', 'Browser setup', 'ブラウザー設定'],
  'browser-install': ['安装浏览器', 'Install browser', 'ブラウザーをインストール'],
  'browser-connect': ['接管浏览器', 'Attach browser', 'ブラウザーに接続'],
  'browser-disconnect': ['断开浏览器', 'Detach browser', 'ブラウザーを切断'],
  'gateway-login': ['网关登录', 'Gateway sign-in', 'ゲートウェイログイン'],
  'gateway-logout': ['网关撤销', 'Gateway sign-out', 'ゲートウェイを解除'],
  'gateway-status': ['网关状态', 'Gateway status', 'ゲートウェイ状態'],
}

export function WebServices() {
  useLocale()
  const { data, error, refetch } = useGet<WebResponse>('/web')
  const [configure, setConfigure] = useState<WebConfigure>()
  const [providers, setProviders] = useState<WebProviders>()
  const [accounts, setAccounts] = useState<WebAccounts>()
  const [busy, wait] = useState(false)
  const [problem, warn] = useState('')
  const [notice, show] = useState('')
  const [pending, setPending] = useState<Pending>()
  const [login, setLogin] = useState<WebLogin>()
  const [key, setKey] = useState('')
  const [value, setValue] = useState('')
  const [provider, setProvider] = useState('')
  const [capability, setCapability] = useState<'' | 'search' | 'extract' | 'both'>('')
  const [tier, setTier] = useState<'' | 'auto' | 'free' | 'paid'>('')
  const [credentialRefs, setCredentialRefs] = useState('')
  const [account, setAccount] = useState('')

  async function loadReads() {
    try {
      const [catalog, providerRows, accountRows] = await Promise.all([
        api.post<WebConfigure>('/web', { requestId: 'web-configure', action: 'configure' }),
        api.post<WebProviders>('/web', { requestId: 'web-providers', action: 'providers' }),
        api.post<WebAccounts>('/web', { requestId: 'web-accounts', action: 'accounts' }),
      ])
      setConfigure(catalog)
      setProviders(providerRows)
      setAccounts(accountRows)
      setProvider((current) => current || providerRows.providers[0]?.name || '')
    } catch (e) {
      warn(err(e))
    }
  }
  useEffect(() => {
    if (data) void loadReads()
  }, [data])
  async function reload() {
    await Promise.all([refetch(), loadReads()])
  }
  async function preview(command: WebCommand, startLogin = false) {
    if (busy) return
    wait(true)
    warn('')
    show('')
    try {
      const result = await api.post<WebReceipt>('/web/preview', command)
      if (command.action === 'set') setValue('')
      if (command.action === 'setup') setCredentialRefs('')
      if (startLogin) {
        const started = await api.post<WebLogin>('/web/execute', { ...command, digest: result.digest })
        setLogin(started)
        if (started.state === 'done') {
          show(tr('官方登录已完成。'))
          await reload()
        } else if (started.state === 'failed') {
          warn(started.error || tr('官方授权未完成。'))
        }
      } else {
        setPending({ command, preview: result })
      }
    } catch (e) {
      warn(err(e))
    } finally {
      wait(false)
    }
  }
  async function confirm() {
    if (!pending || busy) return
    wait(true)
    warn('')
    show('')
    try {
      await api.post<WebReceipt>('/web/execute', { ...pending.command, digest: pending.preview.digest })
      setPending(undefined)
      setKey('')
      setValue('')
      setCredentialRefs('')
      show(tr('已按预览执行，并读取最新本机状态。'))
      await reload()
    } catch (e) {
      warn(err(e))
    } finally {
      wait(false)
    }
  }
  useEffect(() => {
    if (login?.state !== 'waiting' || !login.ticket) return
    let live = true
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      try {
        const result = await api.post<WebLogin>('/web/execute', {
          requestId: id(),
          action: 'login',
          ticket: login.ticket,
        })
        if (!live) return
        setLogin(result)
        if (result.state === 'done') {
          show(tr('官方登录已完成。'))
          await reload()
        } else if (result.state === 'failed') {
          warn(result.error || tr('官方授权未完成。'))
        } else {
          timer = setTimeout(poll, 1600)
        }
      } catch (e) {
        if (live) warn(err(e))
      }
    }
    timer = setTimeout(poll, 1600)
    return () => {
      live = false
      clearTimeout(timer)
    }
  }, [login?.state, login?.ticket])

  const unsupported = error instanceof ServiceError && error.status === 404
  if (error && !data) {
    return (
      <section className="web-services">
        <div className="market-heading">
          <strong>{tr('Web 服务')}</strong>
        </div>
        <p className="market-note" role={unsupported ? 'status' : 'alert'}>
          {unsupported
            ? tr('当前服务版本未提供 Web 20 项目录；现有资料连接与 MCP 功能不受影响。')
            : err(error)}
        </p>
      </section>
    )
  }
  if (!data) return <p className="hint">{tr('正在读取 Web 服务目录…')}</p>

  const coverage = data.catalog.coverage.web
  const providerRows = providers?.providers ?? []
  const accountRows = accounts?.accounts ?? []
  const actionLabel = (id: string) => {
    const action = id.replace(/^web\./, '') as WebAction
    return actionNames[action] ? tr(actionNames[action][0]) : id
  }
  const billingLabel = (billing: string) =>
    billing === 'none'
      ? tr('无直接费用')
      : billing === 'subscription'
        ? tr('订阅')
        : billing === 'local'
          ? tr('本机')
          : tr('服务方可能收费')
  function setup() {
    let refs: Record<string, string> | undefined
    if (credentialRefs.trim()) {
      try {
        const parsed: unknown = JSON.parse(credentialRefs)
        if (
          !parsed ||
          typeof parsed !== 'object' ||
          Array.isArray(parsed) ||
          !Object.values(parsed).every((item) => typeof item === 'string')
        )
          throw Error('invalid')
        refs = parsed as Record<string, string>
      } catch {
        warn(tr('凭据引用必须是字符串到字符串的 JSON 对象。'))
        return
      }
    }
    void preview({
      requestId: id(),
      action: 'setup',
      provider,
      ...(capability ? { capability } : {}),
      ...(tier ? { tier } : {}),
      ...(refs ? { credentialRefs: refs } : {}),
    })
  }

  return (
    <section className="web-services">
      <div className="market-heading">
        <strong>{tr('Web 服务')}</strong>
        <span>
          {coverage.total} · {coverage.supported} {tr('支持操作')} · {coverage.restricted} {tr('受限操作')}
        </span>
      </div>
      <p className="hint">{tr('本机读取零网络调用；配置写入先预览再执行。浏览器与网关会话不由桌面接管。')}</p>
      {data.status.offline && (
        <p className="market-note">{tr('当前离线：只显示本机能力，官方登录和外部账户操作已禁用。')}</p>
      )}
      <div className="web-matrix-wrap">
        <table className="web-matrix">
          <thead>
            <tr>
              <th>{tr('操作')}</th>
              <th>{tr('状态')}</th>
              <th>{tr('模式')}</th>
              <th>{tr('权限')}</th>
              <th>{tr('费用')}</th>
              <th>{tr('边界与恢复')}</th>
            </tr>
          </thead>
          <tbody>
            {data.catalog.web.map((operation) => (
              <tr key={operation.id} className={operation.status === 'restricted' ? 'restricted' : undefined}>
                <td>
                  <code>{operation.id}</code>
                  <small>{actionLabel(operation.id)}</small>
                </td>
                <td>{operation.status === 'supported' ? tr('支持操作') : tr('受限操作')}</td>
                <td>{operation.executionMode}</td>
                <td>{operation.permission}</td>
                <td>{billingLabel(operation.cost.billing)}</td>
                <td>{operation.recovery}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <details open>
        <summary>{tr('本机状态（只读）')}</summary>
        <div className="web-status-grid">
          {Object.entries(data.status.backends).map(([capability, backend]) => (
            <article key={capability}>
              <b>{capability}</b>
              <small>
                {backend.backend} · {backend.ready ? tr('就绪') : tr('未就绪')}
              </small>
              <small>{backend.mode}</small>
              {backend.error && <small role="alert">{backend.error}</small>}
            </article>
          ))}
        </div>
        <h4>{tr('凭据存在性')}</h4>
        <ul className="web-credential-list">
          {data.status.credentials.map((credential) => (
            <li key={credential.name}>
              <code>{credential.name}</code> · {credential.present ? tr('已存在') : tr('未设置')} ·{' '}
              {credential.source}
            </li>
          ))}
          {!data.status.credentials.length && <li>{tr('未列出凭据。')}</li>}
        </ul>
        <details>
          <summary>{tr('脱敏配置')}</summary>
          <pre>{JSON.stringify(redact(data.status.settings), null, 2)}</pre>
        </details>
      </details>

      <details open>
        <summary>{tr('可编辑目录（只读）')}</summary>
        {configure ? (
          <>
            <p>
              {tr('模式')} · {configure.mode}
            </p>
            <div className="web-status-grid">
              <article>
                <b>{tr('配置键')}</b>
                <small>{configure.editable.scalar.join('、') || '—'}</small>
              </article>
              <article>
                <b>{tr('配置分区')}</b>
                <small>{configure.editable.sections.join('、') || '—'}</small>
              </article>
              <article>
                <b>{tr('提供者')}</b>
                <small>{configure.editable.providers.join('、') || '—'}</small>
              </article>
            </div>
          </>
        ) : (
          <p className="hint">{tr('正在读取本机目录…')}</p>
        )}
        <details>
          <summary>{tr('设置或移除配置')}</summary>
          <label>
            {tr('配置键')}
            <input
              aria-label={tr('Web 配置键')}
              value={key}
              disabled={busy}
              onChange={(e) => setKey(e.target.value)}
            />
          </label>
          <label>
            {tr('新值（不回显）')}
            <input
              aria-label={tr('Web 配置新值')}
              type="password"
              autoComplete="off"
              value={value}
              disabled={busy}
              onChange={(e) => setValue(e.target.value)}
            />
          </label>
          <p className="hint">{tr('凭据只接受 env:变量名 或 vault:系统保护引用。确认页不显示新值。')}</p>
          <div className="tool-row">
            <button
              type="button"
              className="secondary"
              disabled={busy || !key.trim() || !value}
              onClick={() => void preview({ requestId: id(), action: 'set', key: key.trim(), value })}
            >
              {tr('预览设置')}
            </button>
            <button
              type="button"
              className="secondary"
              disabled={busy || !key.trim()}
              onClick={() => void preview({ requestId: id(), action: 'unset', key: key.trim() })}
            >
              {tr('预览移除')}
            </button>
          </div>
        </details>
      </details>

      <details open>
        <summary>{tr('提供者（只读 + 启用/停用）')}</summary>
        <div className="market-list">
          {providerRows.map((row) => (
            <article key={row.name}>
              <b>{row.displayName || row.name}</b>
              <small>
                {row.capabilities.join(' / ') || '—'} · {row.enabled ? tr('已启用') : tr('已停用')} ·{' '}
                {row.ready ? tr('本机就绪') : tr('本机未就绪')} · {row.owner}
              </small>
              {row.setup.map((item) => (
                <small key={item.name}>
                  {item.name}
                  {item.badge ? ' · ' + item.badge : ''}
                  {item.tier ? ' · ' + item.tier : ''}
                  {item.credentialRefs.length ? ' · ' + item.credentialRefs.join(' / ') : ''}
                </small>
              ))}
              <button
                type="button"
                className="text-btn"
                disabled={busy}
                onClick={() =>
                  void preview({
                    requestId: id(),
                    action: row.enabled ? 'disable' : 'enable',
                    provider: row.name,
                  })
                }
              >
                {row.enabled ? tr('停用此提供者') : tr('启用此提供者')}
              </button>
            </article>
          ))}
          {!providerRows.length && <p>{tr('正在读取提供者…')}</p>}
        </div>
        <label>
          {tr('配置提供者')}
          <select
            aria-label={tr('Web 提供者')}
            value={provider}
            disabled={busy}
            onChange={(e) => setProvider(e.target.value)}
          >
            <option value="">{tr('选择提供者…')}</option>
            {providerRows.map((row) => (
              <option key={row.name} value={row.name}>
                {row.displayName || row.name}
              </option>
            ))}
          </select>
        </label>
        <div className="web-form-grid">
          <label>
            {tr('能力')}
            <select
              aria-label={tr('Web 能力')}
              value={capability}
              disabled={busy}
              onChange={(e) => setCapability(e.target.value as typeof capability)}
            >
              <option value="">{tr('默认')}</option>
              <option value="search">search</option>
              <option value="extract">extract</option>
              <option value="both">both</option>
            </select>
          </label>
          <label>
            {tr('服务层级')}
            <select
              aria-label={tr('Web 服务层级')}
              value={tier}
              disabled={busy}
              onChange={(e) => setTier(e.target.value as typeof tier)}
            >
              <option value="">{tr('默认')}</option>
              <option value="auto">auto</option>
              <option value="free">free</option>
              <option value="paid">paid</option>
            </select>
          </label>
        </div>
        <label>
          {tr('凭据引用（可选 JSON）')}
          <textarea
            aria-label={tr('Web 凭据引用')}
            rows={3}
            value={credentialRefs}
            disabled={busy}
            onChange={(e) => setCredentialRefs(e.target.value)}
            placeholder={'{"TAVILY_API_KEY":"env:TAVILY_API_KEY"}'}
          />
        </label>
        <button type="button" className="secondary" disabled={busy || !provider} onClick={() => setup()}>
          {tr('预览提供者配置')}
        </button>
      </details>

      <details open>
        <summary>{tr('本机账户（只读 + 官方登录）')}</summary>
        <div className="market-list">
          {accountRows.map((row) => (
            <article key={row.account + ':' + row.type}>
              <b>{row.account}</b>
              <small>
                {row.type} · {tr('凭据已存在')}
              </small>
              <button
                type="button"
                className="text-btn"
                disabled={busy}
                onClick={() =>
                  void preview({
                    requestId: id(),
                    action: 'logout',
                    account: row.account === '(default)' ? '' : row.account,
                  })
                }
              >
                {tr('撤销本机登录')}
              </button>
            </article>
          ))}
          {!accountRows.length && <p>{tr('尚无本机 xAI 账户。')}</p>}
        </div>
        <label>
          {tr('xAI 账户标签（可选）')}
          <input
            aria-label={tr('xAI 账户标签')}
            value={account}
            maxLength={80}
            disabled={busy || data.status.offline}
            onChange={(e) => setAccount(e.target.value)}
          />
        </label>
        <button
          type="button"
          className="secondary"
          disabled={busy || data.status.offline}
          onClick={() => void preview({ requestId: id(), action: 'login', provider: 'xai', account }, true)}
        >
          {tr('开始官方设备登录')}
        </button>
        {data.status.offline && <p className="hint">{tr('离线模式不能启动官方登录。')}</p>}
        {login && (
          <div className="market-sample">
            <b>{tr('官方登录回执')}</b>
            {login.state === 'waiting' && (
              <>
                <p>
                  {tr('官方页面')} ·{' '}
                  <a href={login.url} target="_blank" rel="noreferrer">
                    {login.url}
                  </a>
                </p>
                <p>
                  {tr('用户码')} · <strong>{login.userCode}</strong>
                </p>
                <p>
                  {tr('轮询票据')} · <code>{login.ticket}</code>
                </p>
                <p className="hint">{tr('只显示官方设备码和轮询票据，不显示访问令牌。')}</p>
              </>
            )}
            {login.state === 'done' && <p role="status">{tr('官方登录已完成并保存到本机。')}</p>}
            {login.state === 'failed' && <p role="alert">{login.error || tr('官方授权未完成。')}</p>}
          </div>
        )}
      </details>

      {pending && (
        <section className="tool-confirm">
          <b>
            {tr('确认 Web 操作')} · {actionLabel('web.' + pending.command.action)}
          </b>
          {pending.command.action === 'set' ? (
            <p>
              {tr('配置键')} · <code>{pending.command.key}</code> · {tr('新值已隐藏，不会回显。')}
            </p>
          ) : (
            <pre>{JSON.stringify(redact(pending.preview), null, 2)}</pre>
          )}
          <div className="tool-row">
            <button type="button" className="secondary" disabled={busy} onClick={() => setPending(undefined)}>
              {tr('取消本次操作')}
            </button>
            <button type="button" className="primary" disabled={busy} onClick={() => void confirm()}>
              {tr('确认执行')}
            </button>
          </div>
        </section>
      )}
      {notice && (
        <p className="market-note" role="status">
          {notice}
        </p>
      )}
      {problem && <p role="alert">{problem}</p>}
    </section>
  )
}
