import { useEffect, useState } from 'react'
import { api, err, id, paths, refresh, url, useGet, type Material, type ServiceCatalog } from './api'
import { GitHubLogin, useGitHub } from './GitHubLogin'
import { tr, useLocale } from './locale'

type Start = { url: string; ticket: string }
type Receipt = {
  receiptId?: string
  requestId?: string
  connection?: string
  revision?: number
  waiting?: boolean
  error?: string
}
export type McpLink = {
  provider?: string
  account?: string
  url?: string
  path?: string
  name: string
  server?: string
  collections?: { key: string; name: string }[]
  grant: string
  tools?: Record<string, { schema: unknown; access?: string }>
  needsLogin?: boolean
  loggedIn?: boolean
  revoked?: boolean
  local?: boolean
  roles?: Record<string, string[]>
}
export type McpAccount = {
  id: string
  connection: string
  provider?: string
  account?: string
  local?: boolean
  loggedIn?: boolean
  revoked?: boolean
  roles?: Record<string, string[]>
  selected?: string[]
}
export type McpAccountData = {
  multiMcp?: boolean
  offline?: boolean
  private: boolean
  connections: Record<string, McpLink>
  accounts?: McpAccount[]
}
type SearchMatch = {
  id: string
  connection: string
  provider?: string
  account?: string
  tool: string
  access?: string
  local?: boolean
}
type SearchResult = {
  action: 'search'
  matches: SearchMatch[]
  calls: number
  network: boolean
  receiptId?: string
}
type LookupResult = {
  action: 'lookup'
  operation?: unknown
  receipt?: { state: string; result: unknown }
  receiptId?: string
}
const fallbackProviders = [
  { id: 'github', offline: 'unavailable' as const },
  { id: 'notion', offline: 'unavailable' as const },
  { id: 'obsidian', offline: 'local-only' as const },
  { id: 'zotero', offline: 'local-only' as const },
  { id: 'folder', offline: 'local-only' as const },
  { id: 'generic', offline: 'unavailable' as const },
]

export function McpAccounts({
  w,
  data,
  post,
  busy,
  initialMcpProvider,
  initialMcpUrl,
  initialMcpName,
}: {
  w: string
  data: McpAccountData
  post: (body: object) => Promise<unknown>
  busy: boolean
  initialMcpProvider?: 'github' | 'notion'
  initialMcpUrl?: string
  initialMcpName?: string
}) {
  const path = '/workspaces/' + url(w) + '/market/tools'
  useLocale()
  const github = useGitHub(w)
  const catalog = useGet<ServiceCatalog>('/service-catalog')
  const [provider, chooseProvider] = useState<string>(initialMcpProvider ?? (initialMcpUrl ? 'generic' : 'github'))
  const [account, name] = useState(initialMcpName || '')
  const [address, change] = useState(initialMcpUrl || '')
  const [token, setToken] = useState('')
  const [folder, setFolder] = useState('')
  const [pending, set] = useState<Start>()
  const [working, wait] = useState(false)
  const [notice, show] = useState('')
  const [problem, warn] = useState('')
  const [query, find] = useState('')
  const [matches, setMatches] = useState<SearchMatch[]>([])
  const [searchReceipt, setSearchReceipt] = useState('')
  const [lookupId, setLookupId] = useState('')
  const [lookup, setLookup] = useState<LookupResult>()
  const providers = catalog.data?.providers?.length ? catalog.data.providers : fallbackProviders
  const externalBlocked = !!data.offline || data.private
  const selected = providers.find((item) => item.id === provider)
  const external = selected?.offline === 'unavailable'
  const providerName = (value: string) => {
    const names: Record<string, string> = {
      github: 'GitHub',
      notion: 'Notion',
      obsidian: 'Obsidian',
      zotero: 'Zotero',
      folder: '本地文件夹',
      generic: '通用 MCP',
    }
    return names[value] ? tr(names[value]) : value
  }
  const receiptNote = (receipt?: Receipt) => {
    const receiptId = receipt?.receiptId ?? receipt?.requestId
    if (receiptId) show(tr('回执 ') + receiptId)
  }
  async function add() {
    if (busy || working || pending) return
    const needsAccount = provider !== 'zotero'
    if (needsAccount && !account.trim()) return warn(tr('请填写账户名称。'))
    if ((provider === 'obsidian' || provider === 'folder') && !folder.trim())
      return warn(tr('请选择本机目录。'))
    if (provider === 'generic' && !address.trim()) return warn(tr('请填写 MCP 服务地址。'))
    if (provider === 'github' && !github.data?.accounts.includes(account))
      return warn(tr('请先连接 GitHub 账户。'))
    if (external && externalBlocked) return warn(tr('离线或仅本机模式下不能连接外部账户。'))
    wait(true)
    warn('')
    show('')
    try {
      if (provider === 'notion') {
        const stage = await api.post<Start & Receipt>(path, {
          action: 'notionLogin',
          account: account.trim(),
          requestId: id(),
        })
        receiptNote(stage)
        set(stage)
        await window.misakaDesktop?.openAuthorization?.(stage.url)
        return
      }
      const body: object = {
        action:
          provider === 'zotero'
            ? 'connectZotero'
            : provider === 'github'
              ? 'connectGitHub'
              : provider === 'obsidian'
                ? 'connectObsidian'
                : provider === 'folder'
                  ? 'connectFolder'
                  : 'connectMcp',
        requestId: id(),
        ...(needsAccount ? { account: account.trim() } : {}),
        ...(provider === 'obsidian' || provider === 'folder' ? { path: folder.trim() } : {}),
        ...(provider === 'generic' ? { url: address.trim(), token } : {}),
      }
      setToken('')
      receiptNote((await post(body)) as Receipt | undefined)
    } catch (e) {
      warn(err(e))
    } finally {
      wait(false)
    }
  }
  useEffect(() => {
    setToken('')
    if (initialMcpProvider) {
      chooseProvider(initialMcpProvider)
      name('')
      change('')
      return
    }
    if (!initialMcpUrl) return
    chooseProvider('generic')
    change(initialMcpUrl)
    if (initialMcpName) name(initialMcpName)
  }, [initialMcpProvider, initialMcpUrl, initialMcpName])
  useEffect(() => {
    if (!pending) return
    let live = true
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      try {
        const res = await api.post<{ waiting: boolean }>(path, {
          action: 'notionStatus',
          ticket: pending.ticket,
        })
        if (!live) return
        if (res.waiting) {
          timer = setTimeout(poll, 1600)
          return
        }
        set(undefined)
        name('')
        show(tr('已连接 Notion，请在下方选择操作。'))
        await refresh(path)
      } catch (e) {
        if (live) {
          warn(err(e))
          set(undefined)
        }
      }
    }
    timer = setTimeout(poll, 1600)
    return () => {
      live = false
      clearTimeout(timer)
    }
  }, [pending, path])
  async function search() {
    if (busy || working) return
    const result = (await post({ action: 'search', query, requestId: id() })) as SearchResult | undefined
    if (!result) return
    setMatches(result.matches)
    setSearchReceipt(result.receiptId ?? '')
  }
  async function select(match: SearchMatch) {
    if (busy || working) return
    const receipt = (await post({
      action: 'select',
      tool: match.tool,
      connection: match.connection,
      requestId: id(),
    })) as Receipt | undefined
    receiptNote(receipt)
  }
  async function lookupReceipt() {
    if (busy || working || !lookupId.trim()) return
    const result = (await post({
      action: 'lookup',
      id: lookupId.trim(),
      requestId: id(),
    })) as LookupResult | undefined
    if (result) setLookup(result)
  }
  const disabled = busy || working || !!pending
  return (
    <section className="mcp-account-panel">
      <div className="market-heading">
        <strong>{tr('MCP 多账户')}</strong>
        <span>
          {providers.length} {tr('类提供者')}
        </span>
      </div>
      <p className="hint">
        {tr('同名工具按账户和授权隔离。外部查询与写入先预览，确认后才发送；结果未知时只回查，不自动重发。')}
      </p>
      {externalBlocked && (
        <p className="market-note">
          {tr('离线或仅本机模式：只显示本机能力，外部账户的添加、重连和调用已禁用。')}
        </p>
      )}
      <div className="mcp-provider-grid">
        {providers.map((item) => (
          <article key={item.id}>
            <b>{providerName(item.id)}</b>
            <small>{item.offline === 'local-only' ? tr('仅本机可用') : tr('外部账户')}</small>
            {'tools' in item && Array.isArray(item.tools) && item.tools.length > 0 && (
              <small>
                {item.tools.length} {tr('项工具')}
              </small>
            )}
          </article>
        ))}
      </div>
      {!externalBlocked && <GitHubLogin w={w} />}
      <details open>
        <summary>{tr('添加 MCP 账户')}</summary>
        <label>
          {tr('提供者')}
          <select
            aria-label={tr('MCP 提供者')}
            value={provider}
            disabled={disabled}
            onChange={(e) => {
              setToken('')
              chooseProvider(e.target.value)
              warn('')
            }}
          >
            {providers.map((item) => (
              <option
                key={item.id}
                value={item.id}
                disabled={externalBlocked && item.offline === 'unavailable'}
              >
                {providerName(item.id)}
              </option>
            ))}
          </select>
        </label>
        {provider !== 'zotero' &&
          (provider === 'github' ? (
            <label>
              {tr('GitHub 账户')}
              <select
                aria-label={tr('GitHub 账户')}
                value={account}
                disabled={disabled}
                onChange={(e) => name(e.target.value)}
              >
                <option value="">{tr('选择账户…')}</option>
                {(github.data?.accounts ?? []).map((value) => (
                  <option key={value} value={value}>
                    @{value}
                  </option>
                ))}
              </select>
            </label>
          ) : (
            <label>
              {tr('账户名称')}
              <input
                aria-label={tr('MCP 账户名称')}
                value={account}
                maxLength={80}
                disabled={disabled}
                onChange={(e) => name(e.target.value)}
              />
            </label>
          ))}
        {(provider === 'obsidian' || provider === 'folder') && (
          <>
            <label>
              {tr('本机目录')}
              <input
                aria-label={tr('MCP 本机目录')}
                value={folder}
                disabled={disabled}
                onChange={(e) => setFolder(e.target.value)}
              />
            </label>
            {window.misakaDesktop?.chooseDirectory && (
              <button
                type="button"
                className="secondary"
                disabled={disabled}
                onClick={() =>
                  void window.misakaDesktop?.chooseDirectory?.().then((value) => value && setFolder(value))
                }
              >
                {tr('选择目录')}
              </button>
            )}
            <p className="hint">{tr('只访问明确选择且未重定向的目录。')}</p>
          </>
        )}
        {provider === 'generic' && (
          <>
            <label>
              {tr('服务地址')}
              <input
                aria-label={tr('MCP 服务地址')}
                value={address}
                disabled={disabled}
                onChange={(e) => change(e.target.value)}
                placeholder="https://…/mcp"
              />
            </label>
            <label>
              {tr('访问令牌（可选）')}
              <input
                aria-label={tr('MCP 访问令牌')}
                type="password"
                autoComplete="off"
                value={token}
                disabled={disabled}
                onChange={(e) => setToken(e.target.value)}
              />
            </label>
          </>
        )}
        {external && externalBlocked && <p className="hint">{tr('当前模式已禁用此外部提供者。')}</p>}
        <button
          type="button"
          className="secondary"
          disabled={disabled || (external && externalBlocked)}
          onClick={() => void add()}
        >
          {provider === 'notion' ? tr('在浏览器授权 Notion') : tr('添加并获取回执')}
        </button>
        {pending && (
          <div className="market-sample">
            <p>{tr('等待浏览器授权…')}</p>
            {window.misakaDesktop?.openAuthorization ? (
              <button
                className="text-btn"
                type="button"
                onClick={() =>
                  void window.misakaDesktop?.openAuthorization?.(pending.url).catch((e) => warn(err(e)))
                }
              >
                {tr('重新打开')}
              </button>
            ) : (
              <a href={pending.url} target="_blank" rel="noreferrer">
                {tr('打开官方授权页')}
              </a>
            )}
            <button
              type="button"
              className="text-btn"
              onClick={() => {
                void api
                  .post(path, { action: 'notionCancel', ticket: pending.ticket })
                  .catch((e) => warn(err(e)))
                set(undefined)
              }}
            >
              {tr('取消')}
            </button>
          </div>
        )}
      </details>
      <details>
        <summary>{tr('检索工具与查询回执')}</summary>
        <label>
          {tr('本机工具目录检索')}
          <input
            aria-label={tr('MCP 工具检索')}
            value={query}
            disabled={disabled}
            onChange={(e) => find(e.target.value)}
          />
        </label>
        <button type="button" className="secondary" disabled={disabled} onClick={() => void search()}>
          {tr('检索本机目录')}
        </button>
        {searchReceipt && (
          <small role="status">
            {tr('检索回执 ')}
            {searchReceipt}
          </small>
        )}
        <div className="market-list">
          {matches.map((match) => (
            <article key={match.id + ':' + match.tool}>
              <b>{match.tool}</b>
              <small>
                {providerName(match.provider ?? '')} · {match.account || match.connection} ·{' '}
                {match.access || 'read'}
              </small>
              <button
                type="button"
                className="text-btn"
                disabled={disabled}
                onClick={() => void select(match)}
              >
                {tr('选为默认账户')}
              </button>
            </article>
          ))}
        </div>
        <label>
          {tr('按回执编号查询')}
          <input
            aria-label={tr('MCP 回执编号')}
            value={lookupId}
            disabled={disabled}
            onChange={(e) => setLookupId(e.target.value)}
          />
        </label>
        <button
          type="button"
          className="secondary"
          disabled={disabled || !lookupId.trim()}
          onClick={() => void lookupReceipt()}
        >
          {tr('查询本机回执')}
        </button>
        {lookup && <pre role="status">{JSON.stringify(lookup, null, 2)}</pre>}
      </details>
      {notice && (
        <p className="market-note" role="status">
          {notice}
        </p>
      )}
      {problem && <p role="alert">{problem}</p>}
    </section>
  )
}

type Args = Record<string, unknown>
type Value = Record<string, string>
const repo = ['owner', 'repo']
const formFields: Record<string, string[]> = {
  'notion-search': ['query'],
  'notion-fetch': ['id'],
  'notion-create-pages': ['page_id', 'title', 'content'],
  search_repositories: ['query'],
  search_issues: ['query'],
  search_code: ['query'],
  get_file_contents: [...repo, 'path', 'ref'],
  issue_read: [...repo, 'issue_number'],
  list_issues: repo,
  list_discussions: repo,
  get_discussion: [...repo, 'discussion_number'],
  get_discussion_comments: [...repo, 'discussion_number'],
  list_discussion_categories: repo,
}
export function simpleForm(provider: string | undefined, tool: string) {
  return (provider === 'notion' || provider === 'github') && !!formFields[tool.slice(4)]
}
export function McpForm({ tool, change }: { tool: string; change: (args: Args) => void }) {
  useLocale()
  const [fields, set] = useState<Value>({})
  const name = tool.slice(4)
  const labels: Value = {
    id: tr('页面链接或 ID'),
    page_id: tr('父页面 ID'),
    title: tr('新页面标题'),
    content: tr('笔记正文'),
    query: tr('检索词'),
    owner: tr('仓库所有者'),
    repo: tr('仓库名'),
    path: tr('文件路径'),
    ref: tr('分支或提交（可选）'),
    issue_number: tr('Issue 编号'),
    discussion_number: tr('讨论编号'),
  }
  function update(key: string, v: string) {
    const next = { ...fields, [key]: v }
    set(next)
    if (name === 'notion-create-pages') {
      change({
        parent: { page_id: next.page_id ?? '' },
        pages: [{ properties: { title: next.title ?? '' }, content: next.content ?? '' }],
      })
      return
    }
    const obj: Args = { ...next }
    if (name === 'issue_read') obj.method = 'get'
    if (!obj.ref) delete obj.ref
    for (const k of ['issue_number', 'discussion_number']) if (obj[k]) obj[k] = Number(obj[k])
    change(obj)
  }
  return (
    <>
      {formFields[name].map((k) => (
        <label key={k}>
          {labels[k]}
          {k === 'content' ? (
            <textarea rows={5} value={fields[k] ?? ''} onChange={(e) => update(k, e.target.value)} />
          ) : (
            <input value={fields[k] ?? ''} onChange={(e) => update(k, e.target.value)} />
          )}
        </label>
      ))}
    </>
  )
}

export function SaveMcpSource({
  w,
  text,
  method,
  account,
  partial,
}: {
  w: string
  text: string
  method: string
  account: string
  partial: boolean
}) {
  useLocale()
  const [result, set] = useState<Material>()
  const [busy, wait] = useState(false)
  const [error, warn] = useState('')
  async function save() {
    if (busy) return
    wait(true)
    warn('')
    try {
      const file = new File(
        [method + ' · ' + account + '\n\n' + text],
        method + '-' + new Date().toISOString().slice(0, 10) + '.txt',
        { type: 'text/plain' },
      )
      const material = await api.file(paths.sources(w), file)
      set(material)
      await refresh(paths.sources(w))
    } catch (e) {
      warn(err(e))
    } finally {
      wait(false)
    }
  }
  return (
    <>
      {partial ? (
        <p role="alert">{tr('仅收到部分结果，请缩小查询后再导入。')}</p>
      ) : result ? (
        <p role="status">
          {tr('已导入')} · {result.name} · {tr('回执 ')}
          {result.id}
        </p>
      ) : (
        <button type="button" className="secondary" disabled={busy} onClick={() => void save()}>
          {tr('将本次结果作为本机材料导入')}
        </button>
      )}
      {error && <p role="alert">{error}</p>}
    </>
  )
}

type Scalar = { type: 'string' | 'integer' | 'number' | 'boolean'; enum?: string[] }
type Fields = { properties: Record<string, Scalar>; required?: string[] }
export function scalarSchema(raw: unknown): Fields | undefined {
  if (!raw || typeof raw !== 'object') return
  const schema = raw as Fields
  if (!schema.properties || typeof schema.properties !== 'object' || Array.isArray(schema.properties)) return
  const keys = Object.keys(schema.properties)
  if (!keys.length || keys.length > 24 || !keys.every((k) => /^[a-zA-Z][a-zA-Z0-9_.-]{0,63}$/.test(k))) return
  if (schema.required && (!Array.isArray(schema.required) || !schema.required.every((k) => keys.includes(k))))
    return
  for (const item of Object.values(schema.properties)) {
    if (!item || !['string', 'number', 'integer', 'boolean'].includes(item.type)) return
    if (
      item.enum &&
      (!Array.isArray(item.enum) || item.enum.length > 50 || item.enum.some((s) => typeof s !== 'string'))
    )
      return
  }
  return schema
}
export function ScalarMcpForm({ schema, change }: { schema: Fields; change: (args: Args) => void }) {
  useLocale()
  const [fields, set] = useState<Value>({})
  function update(k: string, value: string) {
    const next = { ...fields, [k]: value }
    set(next)
    const args: Args = {}
    for (const [key, v] of Object.entries(next)) {
      if (!v) continue
      const { type } = schema.properties[key]
      args[key] = type === 'boolean' ? v === 'true' : type === 'string' ? v : Number(v)
    }
    change(args)
  }
  return (
    <>
      {Object.entries(schema.properties).map(([key, field]) => {
        const props = {
          value: fields[key] ?? '',
          required: schema.required?.includes(key),
          onChange: (event: { target: { value: string } }) => update(key, event.target.value),
        }
        const title = ['query', 'q', 'keywords'].includes(key) ? tr('检索词') : key
        return (
          <label key={key}>
            {title}
            {field.type === 'boolean' ? (
              <select aria-label={title} {...props}>
                <option value="">—</option>
                <option value="true">{tr('是')}</option>
                <option value="false">{tr('否')}</option>
              </select>
            ) : field.enum ? (
              <select aria-label={title} {...props}>
                <option value="">—</option>
                {field.enum.map((v) => (
                  <option key={v} value={v}>
                    {v}
                  </option>
                ))}
              </select>
            ) : (
              <input
                aria-label={title}
                type={field.type === 'string' ? 'text' : 'number'}
                step={field.type === 'integer' ? 1 : 'any'}
                {...props}
              />
            )}
          </label>
        )
      })}
    </>
  )
}
