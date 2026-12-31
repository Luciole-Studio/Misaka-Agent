import { useState } from 'react'
import { AlertTriangle, Plus, Terminal, Trash2 } from 'lucide-react'
import {
  api,
  err,
  paths,
  refresh,
  type McpRegistryEntry,
  type Notify,
  type StdioMcpSpec,
} from './api'
import { Dialog } from './Panels'
import { tr, useLocale } from './locale'

export interface StdioMcpModalProps {
  w: string
  template?: McpRegistryEntry | null
  onClose: () => void
  onConnected: () => Promise<void> | void
  notice: Notify
}

interface EnvDraft {
  key: string
  value: string
  label?: string
}

export function StdioMcpModal({
  w,
  template,
  onClose,
  onConnected,
  notice,
}: StdioMcpModalProps) {
  useLocale()
  const [name, setName] = useState(template?.name || '')
  const [account, setAccount] = useState('default')
  const [command, setCommand] = useState(template?.command || 'npx')
  const [argsText, setArgsText] = useState((template?.args || []).join('\n'))
  const [cwd, setCwd] = useState('')
  const [envRows, setEnvRows] = useState<EnvDraft[]>(
    (template?.envFields || []).map((f) => ({ key: f.key, value: '', label: f.label })),
  )
  const [preview, setPreview] = useState<StdioMcpSpec | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  function invalidate() {
    if (preview) setPreview(null)
    if (error) setError('')
  }

  function buildPayload() {
    const args = argsText
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean)
    const env: Record<string, string> = {}
    for (const row of envRows) {
      if (row.key.trim() && row.value.trim()) env[row.key.trim()] = row.value
    }
    return {
      name: name.trim(),
      account: account.trim() || 'default',
      command: command.trim(),
      args,
      ...(cwd.trim() ? { cwd: cwd.trim() } : {}),
      env,
    }
  }

  async function runPreview() {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      const res = await api.post<StdioMcpSpec>(paths.marketTools(w), {
        action: 'previewStdioMcp',
        ...buildPayload(),
      })
      setPreview(res)
    } catch (e) {
      setError(err(e))
    } finally {
      setBusy(false)
    }
  }

  async function confirmConnect() {
    if (!preview || busy) return
    setBusy(true)
    setError('')
    try {
      await api.post(paths.marketTools(w), {
        action: 'connectStdioMcp',
        ...buildPayload(),
        confirmDigest: preview.confirmDigest,
      })
      await refresh(paths.marketTools(w))
      await onConnected()
      notice(tr('已启动并连接本地 stdio MCP：') + preview.name)
      onClose()
    } catch (e) {
      setError(err(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Dialog title={tr('连接本地 stdio MCP')} close={() => { if (!busy) onClose() }} wide>
      <fieldset className="stdio-form" disabled={busy}>
        <p className="explain">
          {tr('本地 stdio MCP 仅接受白名单可执行命令（npx、uvx、python、node、docker 或绝对可执行路径）。敏感环境变量将存入系统凭据库，不会明文写入项目配置。')}
        </p>

        <div className="row" style={{ gap: 10 }}>
          <label style={{ flex: 1 }}>
            {tr('服务名称')}
            <input
              value={name}
              maxLength={80}
              onChange={(e) => {
                setName(e.target.value)
                invalidate()
              }}
              placeholder="Filesystem"
            />
          </label>
          <label style={{ width: 160 }}>
            {tr('配置标识')}
            <input
              value={account}
              maxLength={80}
              onChange={(e) => {
                setAccount(e.target.value)
                invalidate()
              }}
              placeholder="default"
            />
          </label>
        </div>

        <label>
          {tr('可执行命令')}
          <input
            value={command}
            maxLength={512}
            onChange={(e) => {
              setCommand(e.target.value)
              invalidate()
            }}
            placeholder="npx / uvx / python"
          />
        </label>

        <label>
          {tr('参数列表（每行一项）')}
          <textarea
            rows={3}
            value={argsText}
            onChange={(e) => {
              setArgsText(e.target.value)
              invalidate()
            }}
            placeholder={'-y\n@modelcontextprotocol/server-filesystem\n.'}
          />
        </label>

        <label>
          {tr('工作目录（可选，须为绝对路径）')}
          <input
            value={cwd}
            maxLength={512}
            onChange={(e) => {
              setCwd(e.target.value)
              invalidate()
            }}
          />
        </label>

        <div className="drawer-stack">
          <div className="conn-section-head">
            <span className="hint">{tr('环境变量（含 KEY / TOKEN / SECRET 的键自动存入凭据 Vault）')}</span>
            <button
              type="button"
              className="text-btn"
              onClick={() => {
                setEnvRows([...envRows, { key: '', value: '' }])
                invalidate()
              }}
            >
              <Plus size={14} />
              {tr('添加变量')}
            </button>
          </div>
          {envRows.map((row, index) => {
            const isSecret = /(?:KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|COOKIE|PRIVATE)/i.test(row.key)
            return (
              <div key={index} className="stdio-env-row">
                <input
                  aria-label={tr('环境变量名')}
                  placeholder="GITHUB_TOKEN"
                  value={row.key}
                  onChange={(e) => {
                    const next = [...envRows]
                    next[index] = { ...row, key: e.target.value }
                    setEnvRows(next)
                    invalidate()
                  }}
                />
                <input
                  aria-label={tr('环境变量值')}
                  type={isSecret ? 'password' : 'text'}
                  placeholder={row.label || (isSecret ? tr('将加密存入凭据库') : tr('值'))}
                  value={row.value}
                  onChange={(e) => {
                    const next = [...envRows]
                    next[index] = { ...row, value: e.target.value }
                    setEnvRows(next)
                    invalidate()
                  }}
                />
                <button
                  type="button"
                  className="icon"
                  aria-label={tr('移除变量')}
                  onClick={() => {
                    setEnvRows(envRows.filter((_, i) => i !== index))
                    invalidate()
                  }}
                >
                  <Trash2 size={14} />
                </button>
              </div>
            )
          })}
        </div>

        {error && <p role="alert">{error}</p>}

        {preview && (
          <div className="store-trust-banner" role="region" aria-label={tr('命令启动预览')}>
            <strong>
              <Terminal size={14} style={{ verticalAlign: '-2px', marginRight: 6 }} />
              {tr('即将启动的本地子进程')}
            </strong>
            <pre className="store-preview-code">
              {[preview.command, ...(preview.args || [])].join(' ')}
              {preview.cwd ? '\ncwd: ' + preview.cwd : ''}
              {preview.publicEnv && Object.keys(preview.publicEnv).length > 0
                ? '\nenv: ' +
                  Object.entries(preview.publicEnv)
                    .map(([k, v]) => `${k}=${v}`)
                    .join(', ')
                : ''}
              {preview.secretEnvKeys?.length
                ? '\nVault secrets: ' + preview.secretEnvKeys.join(', ')
                : ''}
            </pre>
            {preview.offlineNote && (
              <small>
                <AlertTriangle size={13} style={{ verticalAlign: '-2px', marginRight: 4 }} />
                {preview.offlineNote}
              </small>
            )}
          </div>
        )}

        <div className="foot">
          <button type="button" className="secondary" disabled={busy} onClick={onClose}>
            {tr('取消')}
          </button>
          {!preview ? (
            <button
              type="button"
              className="primary"
              disabled={busy || !name.trim() || !command.trim()}
              onClick={() => void runPreview()}
            >
              {tr('预览命令与权限')}
            </button>
          ) : (
            <button
              type="button"
              className="primary"
              disabled={busy}
              onClick={() => void confirmConnect()}
            >
              {tr('确认并启动服务')}
            </button>
          )}
        </div>
      </fieldset>
    </Dialog>
  )
}
