import { useEffect, useState } from 'react'
import { Play, Plus, RefreshCw, Search, ShieldOff, Square, Terminal, Trash2 } from 'lucide-react'
import {
  api,
  err,
  paths,
  refresh,
  useGet,
  type McpRegistryEntry,
  type McpRegistryResponse,
  type Notify,
  type StdioMcpStatus,
} from './api'
import { Connections } from './MarketConnections'
import { StdioMcpModal } from './StdioMcpModal'
import { tr, useLocale } from './locale'

export interface ConnectionsViewProps {
  w: string
  initialConnection?: string
  onImport: (ids: string[]) => void
  notice: Notify
}

interface ToolsSnapshot {
  revision: number
  connections: Record<
    string,
    {
      name: string
      provider?: string
      transport?: string
      account?: string
      url?: string
      command?: string
      args?: string[]
      local?: boolean
      revoked?: boolean
      grant: string
      tools?: Record<string, { access: string }>
      stdioStatus?: StdioMcpStatus
    }
  >
  offline?: boolean
  private?: boolean
}

function statusLabel(state?: string) {
  if (state === 'running') return tr('运行中')
  if (state === 'crashed') return tr('异常退出')
  return tr('已停止')
}

export function ConnectionsView({
  w,
  initialConnection,
  onImport,
  notice,
}: ConnectionsViewProps) {
  useLocale()
  const [query, setQuery] = useState('')
  const [registryQuery, setRegistryQuery] = useState('')
  useEffect(() => {
    const timer = window.setTimeout(() => setRegistryQuery(query.trim()), 250)
    return () => window.clearTimeout(timer)
  }, [query])
  const [transport, setTransport] = useState('')
  const [stdioModalTemplate, setStdioModalTemplate] = useState<McpRegistryEntry | null | undefined>(undefined)
  const [busyId, setBusyId] = useState('')
  const [confirmStdio, setConfirmStdio] = useState<{ id: string; action: 'revoke' | 'disconnect' } | null>(null)
  const [showLegacy, setShowLegacy] = useState(!!initialConnection)
  const [remotePrefill, setRemotePrefill] = useState<{ url: string; name?: string } | null>(null)

  const [provider, setProvider] = useState<'github' | 'notion'>()
  function openConnection(entry: McpRegistryEntry, template = false) {
    const native = template && (entry.id === 'github' || entry.id === 'notion') ? entry.id : undefined
    setProvider(native)
    setRemotePrefill(!native && entry.transport === 'streamable-http' && entry.url
      ? { url: entry.url, name: entry.name }
      : null)
    setShowLegacy(true)
  }

  const registry = useGet<McpRegistryResponse>(paths.mcpRegistry(w, registryQuery, transport), !!w)
  const tools = useGet<ToolsSnapshot>(paths.marketTools(w), !!w)

  const stdioConnections = Object.entries(tools.data?.connections ?? {}).filter(
    ([, link]) => link.transport === 'stdio',
  )

  async function controlStdio(id: string, action: 'stdioStop' | 'stdioRestart' | 'revoke' | 'disconnect') {
    if (busyId) return
    setConfirmStdio(null)
    setBusyId(id + ':' + action)
    try {
      await api.post(paths.marketTools(w), { action, id })
      await refresh(paths.marketTools(w))
      notice(
        action === 'stdioStop'
          ? tr('已停止本地 MCP 服务')
          : action === 'stdioRestart'
            ? tr('已重启本地 MCP 服务')
            : action === 'disconnect'
              ? tr('已断开并移除本地 MCP 服务')
              : tr('已撤权并清理本地 MCP 凭据'),
      )
    } catch (e) {
      notice(err(e), true)
    } finally {
      setBusyId('')
    }
  }

  return (
    <div className="drawer-stack">
      <section className="conn-section">
        <div className="conn-section-head">
          <h3>{tr('本地 stdio MCP 服务')}</h3>
          <button
            type="button"
            className="primary"
            onClick={() => setStdioModalTemplate(null)}
          >
            <Plus size={14} />
            {tr('添加本地 stdio MCP')}
          </button>
        </div>
        {tools.error ? (
          <p role="alert">
            {err(tools.error)} <button type="button" onClick={() => void tools.refetch()}>{tr('重试')}</button>
          </p>
        ) : stdioConnections.length === 0 ? (
          <p className="hint">
            {tr('暂未连接本地 stdio MCP 子进程。可从下方模板一键预填，或手动添加自定义命令。')}
          </p>
        ) : (
          <div className="conn-grid">
            {stdioConnections.map(([id, link]) => {
              const st = link.stdioStatus
              return (
                <div className="conn-card" key={id}>
                  <div className="conn-card-head">
                    <strong>{link.name}</strong>
                    <span className={'store-badge' + (st?.state === 'running' ? ' accent' : ' warn')}>
                      <Terminal size={11} />
                      {link.revoked ? tr('已撤权') : statusLabel(st?.state)}
                      {st?.pid ? ` · PID ${st.pid}` : ''}
                    </span>
                  </div>
                  <small className="hint">
                    <code>{[link.command, ...(link.args || [])].filter(Boolean).join(' ')}</code>
                  </small>
                  <div className="conn-card-actions">
                    {st?.state === 'running' && (
                      <button
                        type="button"
                        className="secondary"
                        disabled={!!busyId}
                        onClick={() => void controlStdio(id, 'stdioStop')}
                      >
                        <Square size={12} />
                        {tr('停止')}
                      </button>
                    )}
                    <button
                      type="button"
                      className="secondary"
                      disabled={!!busyId || !!link.revoked}
                      onClick={() => void controlStdio(id, 'stdioRestart')}
                    >
                      <Play size={12} />
                      {tr('重启')}
                    </button>
                    {confirmStdio?.id === id && confirmStdio.action === 'revoke' ? (
                      <>
                        <button
                          type="button"
                          className="primary"
                          disabled={!!busyId || !!link.revoked}
                          onClick={() => void controlStdio(id, 'revoke')}
                        >
                          {tr('确认撤权')}
                        </button>
                        <button
                          type="button"
                          className="text-btn"
                          disabled={!!busyId}
                          onClick={() => setConfirmStdio(null)}
                        >
                          {tr('取消')}
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="text-btn"
                        disabled={!!busyId || !!link.revoked}
                        onClick={() => setConfirmStdio({ id, action: 'revoke' })}
                      >
                        <ShieldOff size={12} />
                        {tr('撤权')}
                      </button>
                    )}
                    {confirmStdio?.id === id && confirmStdio.action === 'disconnect' ? (
                      <>
                        <button
                          type="button"
                          className="primary"
                          disabled={!!busyId}
                          onClick={() => void controlStdio(id, 'disconnect')}
                        >
                          {tr('确认移除')}
                        </button>
                        <button
                          type="button"
                          className="text-btn"
                          disabled={!!busyId}
                          onClick={() => setConfirmStdio(null)}
                        >
                          {tr('取消')}
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="text-btn"
                        disabled={!!busyId}
                        onClick={() => setConfirmStdio({ id, action: 'disconnect' })}
                      >
                        <Trash2 size={12} />
                        {tr('移除')}
                      </button>
                    )}
                  </div>
                  {(st?.lastError || st?.stderr) && (
                    <details>
                      <summary>{tr('运行日志与错误')}</summary>
                      <pre className="store-preview-code">
                        {[st.lastError, st.stderr].filter(Boolean).join('\n')}
                      </pre>
                    </details>
                  )}
                </div>
              )
            })}
          </div>
        )}
      </section>

      <section className="conn-section">
        <div className="conn-section-head">
          <h3>{tr('MCP 目录与常用模板')}</h3>
        </div>
        <div className="store-toolbar">
          <div className="store-search">
            <Search size={14} />
            <input
              type="search"
              aria-label={tr('搜索 MCP 目录')}
              placeholder={tr('搜索模板或 Official MCP Registry')}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
          <select
            aria-label={tr('传输方式筛选')}
            value={transport}
            onChange={(e) => setTransport(e.target.value)}
          >
            <option value="">{tr('全部传输')}</option>
            <option value="stdio">stdio</option>
            <option value="streamable-http">streamable-http</option>
            <option value="local">{tr('本地直连')}</option>
          </select>
          <button
            type="button"
            className="secondary"
            onClick={() => void registry.refetch()}
          >
            <RefreshCw size={13} />
            {tr('刷新')}
          </button>
        </div>

        {registry.error && (
          <p role="alert">
            {err(registry.error)} <button type="button" onClick={() => void registry.refetch()}>{tr('重试')}</button>
          </p>
        )}
        {registry.data?.localOnly && (
          <p className="hint">{tr('仅本机模式已停用在线 MCP Registry，当前显示本地可用模板。')}</p>
        )}
        {registry.data?.remoteError && <p className="hint">{registry.data.remoteError}</p>}

        <div className="conn-grid">
          {(registry.data?.templates ?? []).map((entry) => (
            <div className="conn-card" key={'tpl:' + entry.id}>
              <div className="conn-card-head">
                <strong>{entry.name}</strong>
                <span className="store-badge">{entry.transport}</span>
              </div>
              <p className="store-card-desc">{entry.description}</p>
              {entry.transport === 'streamable-http' && entry.url && (
                <small className="hint">
                  <code>{entry.url}</code>
                </small>
              )}
              {entry.offlineNote && <small className="hint">{entry.offlineNote}</small>}
              <div className="conn-card-actions">
                {entry.transport === 'stdio' ? (
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => setStdioModalTemplate(entry)}
                  >
                    {tr('配置连接')}
                  </button>
                ) : (
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => openConnection(entry, true)}
                  >
                    {tr('前往连接管理')}
                  </button>
                )}
              </div>
            </div>
          ))}
          {(registry.data?.servers ?? []).map((entry) => (
            <div className="conn-card" key={'reg:' + entry.id}>
              <div className="conn-card-head">
                <strong>{entry.name}</strong>
                <span className="store-badge">{entry.transport}</span>
              </div>
              <p className="store-card-desc">{entry.description || entry.version}</p>
              {entry.transport === 'streamable-http' && entry.url && (
                <small className="hint">
                  <code>{entry.url}</code>
                </small>
              )}
              <div className="conn-card-actions">
                {entry.transport === 'stdio' ? (
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => setStdioModalTemplate(entry)}
                  >
                    {tr('配置连接')}
                  </button>
                ) : (
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => openConnection(entry)}
                  >
                    {tr('配置远端地址')}
                  </button>
                )}
              </div>
            </div>
          ))}
        </div>
      </section>

      <section className="conn-section">
        <div className="conn-section-head">
          <h3>{tr('文献库、远端 MCP 与 Web 服务')}</h3>
          <button
            type="button"
            className="secondary"
            onClick={() => setShowLegacy(!showLegacy)}
          >
            {showLegacy ? tr('收起详细连接面板') : tr('展开 Zotero / Obsidian / 远端 MCP / Web 服务')}
          </button>
        </div>
        {showLegacy && (
          <Connections
            w={w}
            initialConnection={initialConnection}
            initialMcpProvider={provider}
            initialMcpUrl={remotePrefill?.url}
            initialMcpName={remotePrefill?.name}
            onImport={onImport}
          />
        )}
      </section>

      {stdioModalTemplate !== undefined && (
        <StdioMcpModal
          w={w}
          template={stdioModalTemplate}
          onClose={() => setStdioModalTemplate(undefined)}
          onConnected={async () => {
            await tools.refetch()
          }}
          notice={notice}
        />
      )}
    </div>
  )
}
