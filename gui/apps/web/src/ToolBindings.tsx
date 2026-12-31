import {
  McpAccounts,
  McpForm,
  SaveMcpSource,
  simpleForm,
  scalarSchema,
  ScalarMcpForm,
  type McpAccountData,
  type McpLink,
} from './ConnectedMcp'
import { useEffect, useRef, useState } from 'react'
import { Check, Link2, PlugZap, Unplug } from 'lucide-react'
import { api, err, id, refresh, saveBlob, url, useGet } from './api'
import { deskPath, type DeskRun } from './desk/service'
import { tr, useLocale } from './locale'
import './tools.css'

type Data = McpAccountData & {
  tools: Record<string, string>
  bindings: Record<string, { digest: string; requires: string[]; grants: Record<string, string> }>
  history: Operation[]
}
type Args = Record<string, unknown>
type Operation = {
  access?: string
  account?: string
  role?: string
  id: string
  tool: string
  digest: string
  state: string
  destination: string
  key: string
  args: Args
  collection?: string
  matches?: unknown[]
  result?: Args
  runId?: string
}
export type ToolRequest = { tool: string; id: string; role: string; args: Args }
type Client = ReturnType<typeof useTools>
function useTools(w: string) {
  const path = '/workspaces/' + url(w) + '/market/tools'
  const { data, error } = useGet<Data>(path, !!w)
  const [problem, report] = useState(''),
    [busy, wait] = useState(false)
  const lock = useRef(false)
  async function post<T = Operation>(body: object) {
    if (lock.current) return
    lock.current = true
    wait(true)
    report('')
    try {
      return await api.post<T>(path, body)
    } catch (e) {
      report(err(e))
    } finally {
      await refresh(path, deskPath(w))
      lock.current = false
      wait(false)
    }
  }
  return { w, data, post, busy, problem: problem || (error ? err(error) : '') }
}
function choices(data: Data, tool: string) {
  return Object.values(data.connections).filter((l) => l.tools?.[tool.slice(4)])
}
function title(link: McpLink) {
  return [link.name, link.account, link.provider ? undefined : link.url].filter(Boolean).join(' · ')
}
function target(data: Data, name: string, grant?: string) {
  if (name.startsWith('mcp.')) {
    const links = choices(data, name)
    return grant ? links.find((l) => l.grant === grant) : links.length === 1 ? links[0] : undefined
  }
  if (name.startsWith('zotero.')) return data.connections.zotero
}
function roleAllows(link: McpLink | undefined, tool: string, role = 'author', enforceRole = true) {
  if (!link || link.revoked) return false
  if (!enforceRole || !link.roles) return true
  const needed = link.tools?.[tool.slice(4)]?.access === 'read' ? 'read' : 'write'
  return !!link.roles[role]?.includes(needed)
}
function canUse(data: Data, t: string, grant?: string, role = 'author', enforceRole = true) {
  if (['documents.read', 'table.calculate', 'files.export'].includes(t)) return true
  if (t.startsWith('zotero.'))
    return (
      !!data.connections.zotero &&
      !data.connections.zotero.revoked &&
      (t === 'zotero.read' || !!data.connections.zotero.server)
    )
  if (t.startsWith('mcp.')) {
    const link = target(data, t, grant)
    return (
      !!link &&
      (link.local || (!data.offline && !data.private)) &&
      (!link.needsLogin || !!link.loggedIn) &&
      roleAllows(link, t, role, enforceRole)
    )
  }
  if (data.private) return false
  if (data.offline && ['literature.search', 'citation.lookup'].includes(t)) return false
  return !!data.tools[t]
}
function Connection({
  data,
  tool,
  selected,
  pick,
  label,
  role = 'author',
  enforceRole = true,
}: {
  data: Data
  tool: string
  selected?: string
  pick: (grant: string) => void
  label: string
  role?: string
  enforceRole?: boolean
}) {
  useLocale()
  if (!tool.startsWith('mcp.')) return null
  const links = choices(data, tool)
  if (links.length < 2) return null
  return (
    <select aria-label={label} value={selected ?? ''} onChange={(e) => pick(e.target.value)}>
      <option value="">{tr('选择连接…')}</option>
      {links.map((link) => (
        <option
          key={link.grant}
          value={link.grant}
          disabled={!canUse(data, tool, link.grant, role, enforceRole)}
        >
          {title(link)}
          {link.roles
            ? ' · ' +
              Object.entries(link.roles)
                .map(([key, access]) => key + ':' + access.join('+'))
                .join(', ')
            : ''}
        </option>
      ))}
    </select>
  )
}
export function ToolBindings({
  w,
  skillId,
  digest,
  requires,
}: {
  w: string
  skillId: string
  digest: string
  requires: readonly string[]
}) {
  const { data, post, busy, problem } = useTools(w)
  const [picked, set] = useState<string[]>([])
  const [selection, select] = useState<Record<string, string>>({})
  if (!requires.length) return null
  if (!data) return <p>{problem || tr('正在核对所需工具…')}</p>
  const binding = data.bindings[skillId + '@' + digest]
  const granted =
    binding?.digest === digest &&
    requires.every(
      (k) =>
        binding.requires.includes(k) &&
        canUse(data, k, binding.grants[k], 'author', false) &&
        (!target(data, k, binding.grants[k]) ||
          target(data, k, binding.grants[k])?.grant === binding.grants[k]),
    )
  const grants = Object.fromEntries(
    requires.filter((n) => n.startsWith('mcp.')).map((n) => [n, target(data, n, selection[n])?.grant]),
  )
  return (
    <fieldset className="tool-box" disabled={busy}>
      <legend>{tr('此版本需要的工具')}</legend>
      {requires.map((name) => {
        const grant = granted ? binding.grants[name] : selection[name]
        const link = target(data, name, grant)
        return (
          <div key={name}>
            {!granted && (
              <Connection
                data={data}
                tool={name}
                selected={grant}
                label={tr('选择连接 · {name}').replace('{name}', name)}
                enforceRole={false}
                pick={(v) => {
                  set(picked.filter((k) => k !== name))
                  select({ ...selection, [name]: v })
                }}
              />
            )}
            <label className="tool-tick">
              <input
                type="checkbox"
                checked={granted || picked.includes(name)}
                disabled={granted || !canUse(data, name, grant, 'author', false)}
                onChange={(e) => set(e.target.checked ? [...picked, name] : picked.filter((k) => k !== name))}
              />
              <span>
                {data.tools[name] || name}{' '}
                <small>
                  {canUse(data, name, grant, 'author', false)
                    ? link && title(link)
                    : tr('需先在资料连接中配置，或核对隐私设置')}
                </small>
              </span>
            </label>
          </div>
        )
      })}
      <p className="hint">
        {tr('只允许本项目的指定技能提出操作。外部查询先预览，每次新建条目或笔记都要确认。')}
      </p>
      <button
        type="button"
        className="secondary"
        disabled={
          !granted &&
          !requires.every((k) => picked.includes(k) && canUse(data, k, selection[k], 'author', false))
        }
        onClick={() =>
          void post({
            action: granted ? 'unbind' : 'bind',
            skillId,
            digest,
            requires,
            ...(data.multiMcp && !granted ? { grants } : {}),
          }).then(() => set([]))
        }
      >
        {granted ? tr('解除工具绑定') : tr('确认绑定所选工具')}
      </button>
      {problem && <p role="alert">{problem}</p>}
    </fieldset>
  )
}
const templates: Record<string, Args> = {
  'literature.search': { query: '' },
  'citation.lookup': { doi: '' },
  'zotero.read': { query: '' },
  'zotero.create': { type: 'book', title: '', author: '', date: '', doi: '', collection: '' },
  'zotero.note': { text: '', parent: '', collection: '' },
  'files.export': { title: '', text: '' },
  'documents.read': { number: 1, page: 1, start: 0 },
  'table.calculate': { formula: 'mean', values: [1, 2] },
}
const fields: Record<string, string> = {
  number: '材料编号',
  page: '文件页',
  start: '本页起点（字符，从 0 开始）',
  formula: '计算方式',
  values: '数值',
  type: '条目类型',
  query: '检索关键词',
  doi: 'DOI',
  title: '标题',
  author: '作者',
  date: '出版时间',
  parent: '父条目编号（独立笔记留空）',
  collection: '目标集合',
  text: '完整内容',
}
const writing = (tool: string) => ['zotero.create', 'zotero.note'].includes(tool)
const formulas: Record<string, string> = { mean: '平均值', sum: '合计', percent: '百分比' }
function fieldLabel(key: string) {
  const label = fields[key]
  return label ? tr(label) : key
}
function formulaLabel(value: unknown) {
  const label = formulas[String(value)]
  return label ? tr(label) : String(value)
}
function formulaEntries() {
  return Object.entries(formulas)
}
function showValue(k: string, v: unknown) {
  if (k === 'formula') return formulaLabel(v)
  if (k === 'type') return tr(v === 'book' ? '图书' : '期刊论文')
  return typeof v === 'object' ? JSON.stringify(v) : String(v)
}
export function citationRIS(args: Args) {
  const value = (k: string) =>
    String(args[k] ?? '')
      .replace(/[\r\n\t]+/g, ' ')
      .trim()
  return (
    [
      ['TY', args.type === 'journalArticle' ? 'JOUR' : 'BOOK'],
      ['TI', value('title')],
      ['AU', value('author')],
      ['PY', value('date')],
      ['DO', value('doi')],
    ]
      .filter(([, v]) => v)
      .map(([tag, v]) => tag + '  - ' + v)
      .join('\r\n') + '\r\nER  - \r\n'
  )
}
export function toolName(id: string) {
  const toolNames: Record<string, string> = {
    'table.calculate': '本机复算',
    'documents.read': '读取获准原文',
    'files.export': '另存项目成果',
    'zotero.read': '检索 Zotero',
    'zotero.create': '新建 Zotero 条目',
    'zotero.note': '新建 Zotero 笔记',
    'literature.search': 'OpenAlex 文献检索',
    'citation.lookup': 'Crossref 题录核对',
  }
  const label = toolNames[id]
  return label ? tr(label) : id
}
function Result({ op, w }: { op: Operation; w: string }) {
  useLocale()
  const state: Record<string, string> = {
    done: tr('已完成'),
    sending: tr('发送中或等待回执'),
    unknown: tr('结果未知'),
    declined: tr('未通过'),
    abandoned: tr('已结束等待，结果未知'),
    cancelled: tr('已取消'),
  }
  const stateLabel = state[op.state] ? tr(state[op.state]) : op.state
  return (
    <div className="tool-result">
      <strong>
        {toolName(op.tool)} · {stateLabel}
      </strong>
      <small>
        {tr('回执 ')}
        {op.id}
      </small>
      {op.state === 'unknown' && (
        <p className="hint">{tr('结果未知，系统不会自动重发。请使用下方回查，或保留未知记录。')}</p>
      )}
      {op.state === 'done' && op.result && op.tool === 'table.calculate' ? (
        <p className="tool-value">
          {formulaLabel(op.result.formula)}　{String(op.result.value)}
          {String(op.result.unit)}
        </p>
      ) : (
        op.result &&
        (op.result.key ? (
          <p>
            {tr('已创建对象')}　{String(op.result.key)} ·{' '}
            <a
              target="_blank"
              rel="noreferrer"
              href={'zotero://select/library/items/' + String(op.result.key)}
            >
              {tr('在 Zotero 中定位')}
            </a>
          </p>
        ) : op.tool.startsWith('mcp.') && typeof op.result.result === 'string' ? (
          <>
            <pre>{op.result.result}</pre>
            {op.access === 'read' && op.result.result && (
              <SaveMcpSource
                w={w}
                method={op.tool}
                text={op.result.result}
                account={op.account || op.destination}
                partial={!!op.result.truncated}
              />
            )}
          </>
        ) : (
          <pre>{JSON.stringify(op.result, null, 2)}</pre>
        ))
      )}
      {op.state === 'done' && op.tool === 'files.export' && (
        <button
          className="text-btn"
          type="button"
          onClick={() =>
            saveBlob(
              new Blob([String(op.args.text)], { type: 'text/plain;charset=utf-8' }),
              String(op.args.title).replace(/[^\w\u3400-\u9fff .-]/g, '_') + '.txt',
            )
          }
        >
          {tr('下载文本副本')}
        </button>
      )}
    </div>
  )
}

function Review({
  connection,
  client,
  tool,
  start,
  run,
  edition,
  role = 'author',
}: {
  connection?: string
  client: Client
  tool: string
  start: Args
  run?: DeskRun
  edition?: number
  role?: string
}) {
  const { data, busy, post, problem } = client
  useLocale()
  const [args, set] = useState<Args>(() => ({ ...templates[tool], ...start }))
  const [raw, type] = useState(JSON.stringify(start, null, 2)),
    [invalid, warn] = useState('')
  const [op, update] = useState<Operation>()
  const custom = tool.startsWith('mcp.')
  const grant =
    connection ?? (run?.toolBindings as { grants?: Record<string, string> } | undefined)?.grants?.[tool]
  const activeRole = run?.method?.role ?? role
  const writable = !!data && canUse(data, tool, grant, activeRole)
  const dest = data && target(data, tool, grant)
  const scalar = custom && !run ? scalarSchema(dest?.tools?.[tool.slice(4)]?.schema) : undefined
  const changeRemote = (obj: Args) => {
    type(JSON.stringify(obj))
    update(undefined)
  }
  function change(key: string, value: string) {
    set({ ...args, [key]: value })
    update(undefined)
  }
  async function preview() {
    warn('')
    try {
      const final = custom ? JSON.parse(raw) : { ...args }
      if (tool === 'table.calculate') {
        const values = String(args.values ?? '')
          .trim()
          .split(/[,，、\s]+/)
        if (!values.length || values.some((n) => !n || !Number.isFinite(Number(n))))
          return warn(tr('请用空格或逗号分隔数字。'))
        final.values = values.map(Number)
      }
      if (tool === 'documents.read')
        for (const key of ['number', 'page', 'start']) final[key] = Number(final[key])
      const result = await post({
        action: 'preview',
        ...(custom && data?.multiMcp && dest ? { connection: dest.grant } : {}),
        tool,
        args: final,
        ...(custom && !run ? { role: activeRole } : {}),
        ...(run ? { runId: run.id, requestId: run.toolRequest?.id, edition } : {}),
      })
      if (result) update(result)
    } catch {
      warn(tr('参数格式不正确，请核对 JSON。'))
    }
  }
  async function decide(action: 'confirm' | 'cancel') {
    const result = op && (await post({ action, id: op.id, digest: op.digest }))
    if (result) update(result)
  }
  const mcp = tool.startsWith('mcp.')
  return (
    <fieldset className="tool-box" disabled={busy}>
      <legend>{data?.tools[tool] || tool}</legend>
      {dest?.url && (
        <p>
          {tr('接收服务')}　{title(dest)} {dest.provider && dest.url}
        </p>
      )}
      {mcp && (
        <details>
          <summary>{tr('查看工具参数')}</summary>
          <pre>{JSON.stringify(dest?.tools?.[tool.slice(4)].schema, null, 2)}</pre>
        </details>
      )}
      {run && !edition && (
        <p>
          {tr('申请人 {role} · {method}。结果将在继续后返回该成员。请核对原文和个人信息。')
            .replace('{role}', run.toolRequest?.role ?? '')
            .replace('{method}', run.method?.title ?? '')}
        </p>
      )}
      {custom && simpleForm(dest?.provider, tool) && !run ? (
        <McpForm tool={tool} change={changeRemote} />
      ) : scalar ? (
        <ScalarMcpForm schema={scalar} change={changeRemote} />
      ) : custom ? (
        <label>
          {tr('参数 JSON')}
          <textarea
            aria-label={tr('参数 JSON')}
            rows={4}
            value={raw}
            onChange={(e) => {
              type(e.target.value)
              update(undefined)
            }}
          />
        </label>
      ) : (
        Object.keys(templates[tool] || {}).map((key) => {
          const props = {
            value: String(args[key] ?? ''),
            onChange: (e: { target: { value: string } }) => change(key, e.target.value),
          }
          if (key === 'formula')
            return (
              <label key={key}>
                {tr('计算方式')}
                <select {...props}>
                  {formulaEntries().map(([id, label]) => (
                    <option key={id} value={id}>
                      {tr(label)}
                    </option>
                  ))}
                </select>
              </label>
            )
          if (key === 'values')
            return (
              <label key={key}>
                {args.formula === 'percent'
                  ? tr('分子和分母（用逗号隔开）')
                  : tr('参与计算的数值（用逗号隔开）')}
                <input {...props} />
              </label>
            )
          if (key === 'type')
            return (
              <label key={key}>
                {tr('条目类型')}
                <select {...props}>
                  <option value="book">{tr('图书')}</option>
                  <option value="journalArticle">{tr('期刊论文')}</option>
                </select>
              </label>
            )
          if (key === 'collection')
            return (
              <label key={key}>
                {tr('目标集合')}
                <select {...props}>
                  <option value="">{tr('个人库 / 随父条目')}</option>
                  {dest?.collections?.map((c) => (
                    <option key={c.key} value={c.key}>
                      {c.name}
                    </option>
                  ))}
                </select>
              </label>
            )
          return (
            <label key={key}>
              {fieldLabel(key)}
              {key === 'text' ? <textarea rows={5} {...props} /> : <input {...props} />}
            </label>
          )
        })
      )}
      <div className="tool-row">
        {writable && (
          <button type="button" className="secondary" onClick={() => void preview()}>
            {writing(tool) ? tr('核对目标与重复项') : tr('预览操作')}
          </button>
        )}
        {tool === 'zotero.create' && (
          <button
            type="button"
            className="secondary"
            disabled={!String(args.title).trim()}
            onClick={() =>
              saveBlob(
                new Blob([citationRIS(args)], { type: 'application/x-research-info-systems;charset=utf-8' }),
                'Misaka-题录.ris',
              )
            }
          >
            {tr('另存为 RIS 题录')}
          </button>
        )}
        {tool === 'zotero.note' && (
          <button
            type="button"
            className="secondary"
            disabled={!String(args.text).trim()}
            onClick={() =>
              void navigator.clipboard.writeText(String(args.text)).then(
                () => warn(tr('已复制笔记。')),
                () => warn(tr('请选中笔记后手动复制。')),
              )
            }
          >
            {tr('复制笔记正文')}
          </button>
        )}
        {writing(tool) && !writable && (
          <p className="hint">
            {tr(
              '可在 Zotero 的「文件 → 导入」中选择 RIS，或把笔记正文粘贴到笔记编辑器。直接写入需要绑定支持本机写入的 Zotero 10 或更新版本。',
            )}
          </p>
        )}
        {run && !edition && (
          <button
            type="button"
            className="text-btn"
            onClick={() => void post({ action: 'decline', runId: run.id, requestId: run.toolRequest?.id })}
          >
            {tr('拒绝此次操作')}
          </button>
        )}
      </div>
      {op?.state === 'pending' && writable ? (
        <section className="tool-confirm">
          <b>
            {tr('请确认发送到')}　{op.account} {op.destination} {op.collection}
          </b>
          <p>
            {tr('回执')} · {op.id} · {tr('角色')} · {op.role || activeRole} · {tr('权限')} ·{' '}
            {op.access || 'read'} · {tr('费用')} ·{' '}
            {mcp
              ? dest?.local
                ? tr('本机操作，无服务方费用')
                : tr('服务方可能收费，以账单为准')
              : tr('无直接费用')}
          </p>
          {op.matches && op.matches.length > 0 && (
            <>
              <p>{tool === 'zotero.note' ? tr('关联的文献') : tr('发现可能重复的文献，请先核对')}</p>
              <pre>{JSON.stringify(op.matches, null, 2)}</pre>
            </>
          )}
          {mcp ? (
            <pre>{JSON.stringify(op.args, null, 2)}</pre>
          ) : (
            <dl>
              {Object.entries(op.args)
                .filter(([, v]) => v !== '')
                .map(([key, v]) => (
                  <div key={key}>
                    <dt>{fieldLabel(key)}</dt>
                    <dd>{showValue(key, v)}</dd>
                  </div>
                ))}
            </dl>
          )}
          {mcp && (
            <p>{tr('外部工具可能更改服务数据，请核对操作和全部参数。仅允许已绑定的新建或只读操作。')}</p>
          )}
          {writing(tool) && <p>{tr('将新建一个对象。Zotero 可能再次请求本机写入许可。')}</p>}
          <div className="tool-row">
            <button className="secondary" type="button" onClick={() => void decide('cancel')}>
              {tr('取消本次操作')}
            </button>
            <button className="primary" type="button" onClick={() => void decide('confirm')}>
              {writing(tool) ? tr('确认写入 Zotero') : mcp ? tr('确认调用此工具') : tr('确认执行')}
            </button>
          </div>
        </section>
      ) : (
        op && <Result op={op} w={client.w} />
      )}
      {(invalid || problem) && <p role="alert">{invalid || problem}</p>}
    </fieldset>
  )
}
export function ResearchTool({ w, run }: { w: string; run: DeskRun }) {
  const client = useTools(w)
  return run.toolRequest ? (
    <>
      <Review
        key={run.toolRequest.id}
        client={client}
        run={run}
        tool={run.toolRequest.tool}
        start={run.toolRequest.args}
      />
      <History client={client} runId={run.id} />
    </>
  ) : null
}
function History({ client, runId }: { client: Client; runId?: string }) {
  useLocale()
  const history = client.data?.history.filter((op) => !runId || op.runId === runId)
  if (!history?.length) return null
  return (
    <details className="tool-log">
      <summary>{tr('最近的工具操作 · {count}').replace('{count}', String(history.length))}</summary>
      {history.map((op) => (
        <div key={op.id}>
          <Result op={op} w={client.w} />
          {runId && ['unknown', 'sending'].includes(op.state) && (
            <button
              className="secondary"
              type="button"
              disabled={client.busy}
              onClick={() => void client.post({ action: 'abandon', id: op.id, digest: op.digest })}
            >
              {tr('保留未知记录，结束等待')}
            </button>
          )}
          {(writing(op.tool) || op.tool.startsWith('mcp.')) && ['unknown', 'sending'].includes(op.state) && (
            <button
              className="secondary"
              type="button"
              disabled={client.busy}
              onClick={() => void client.post({ action: 'reconcile', id: op.id, digest: op.digest })}
            >
              {tr('回查目标，不重复写入')}
            </button>
          )}
        </div>
      ))}
    </details>
  )
}
function AccountRow({
  link,
  post,
  busy,
  externalBlocked,
  legacy,
  onReceipt,
}: {
  link: McpLink
  post: (body: object) => Promise<unknown>
  busy: boolean
  externalBlocked: boolean
  legacy: boolean
  onReceipt: (receipt?: { receiptId?: string; requestId?: string }) => void
}) {
  useLocale()
  const [confirm, setConfirm] = useState<'' | 'revoke' | 'reconnect'>('')
  const [role, setRole] = useState('author')
  const [access, setAccess] = useState<'read' | 'write'>('read')
  const [roleRevoke, setRoleRevoke] = useState('')
  const roles = link.roles ?? {}
  const run = async (body: object) => {
    const receipt = (await post(body)) as { receiptId?: string; requestId?: string } | undefined
    onReceipt(receipt)
    setConfirm('')
    setRoleRevoke('')
  }
  return (
    <article className="mcp-account-row">
      <div>
        <strong>{title(link)}</strong>
        <small>
          {link.revoked
            ? tr('已撤权')
            : link.local
              ? tr('本机目录授权')
              : link.needsLogin
                ? link.loggedIn
                  ? tr('凭据已保存')
                  : tr('需重新登录')
                : tr('无需登录凭据')}
          {' · '}
          {Object.keys(link.tools ?? {}).length} {tr('项工具')}
        </small>
        <small>
          {tr('角色授权')} ·{' '}
          {Object.keys(roles).length
            ? Object.entries(roles)
                .map(([key, value]) => key + ':' + value.join('+'))
                .join(', ')
            : tr('旧连接沿用适配器授权')}
        </small>
        {link.url && <small>{link.url}</small>}
      </div>
      <div className="tool-row">
        {link.provider !== 'stdio' && (
          <button
            type="button"
            className="text-btn"
            disabled={busy || (externalBlocked && !link.local)}
            onClick={() => {
              if (confirm === 'reconnect') void run({ action: 'reconnect', id: link.grant, requestId: id() })
              else setConfirm('reconnect')
            }}
          >
            {confirm === 'reconnect' ? tr('确认重连') : tr('重连')}
          </button>
        )}
        <button
          type="button"
          className="text-btn"
          disabled={busy}
          onClick={() => {
            if (confirm === 'revoke') void run({ action: 'revoke', id: link.grant, requestId: id() })
            else setConfirm('revoke')
          }}
        >
          {confirm === 'revoke' ? tr('确认撤权') : tr('撤销账户授权')}
        </button>
        {legacy && (
          <button
            type="button"
            className="text-btn"
            disabled={busy}
            onClick={() => void run({ action: 'disconnect', id: link.grant })}
          >
            <Unplug size={13} /> {tr('断开并移除')}
          </button>
        )}
      </div>
      {externalBlocked && !link.local && <small>{tr('离线或仅本机模式已禁用外部重连与调用。')}</small>}
      {!legacy && (
        <div className="mcp-role-controls">
          <label>
            {tr('角色')}
            <input
              aria-label={tr('MCP 角色名称')}
              value={role}
              maxLength={40}
              disabled={busy}
              onChange={(e) => setRole(e.target.value)}
            />
          </label>
          <label>
            {tr('权限')}
            <select
              aria-label={tr('MCP 角色权限')}
              value={access}
              disabled={busy}
              onChange={(e) => setAccess(e.target.value as 'read' | 'write')}
            >
              <option value="read">read</option>
              <option value="write">write</option>
            </select>
          </label>
          <button
            type="button"
            className="secondary"
            disabled={busy || !role.trim()}
            onClick={() =>
              void run({
                action: 'grantRole',
                id: link.grant,
                role: role.trim(),
                access: [access],
                requestId: id(),
              })
            }
          >
            {tr('授权角色')}
          </button>
          {Object.keys(roles).map((key) => (
            <button
              key={key}
              type="button"
              className="text-btn"
              disabled={busy}
              onClick={() => {
                if (roleRevoke === key)
                  void run({ action: 'revokeRole', id: link.grant, role: key, requestId: id() })
                else setRoleRevoke(key)
              }}
            >
              {roleRevoke === key ? tr('确认撤销角色 ') : tr('撤销角色 ')}
              {key}
            </button>
          ))}
        </div>
      )}
    </article>
  )
}
export function ToolConnections({
  w,
  parent,
  initialConnection,
  initialMcpProvider,
  initialMcpUrl,
  initialMcpName,
}: {
  w: string
  parent?: string
  initialConnection?: string
  initialMcpProvider?: 'github' | 'notion'
  initialMcpUrl?: string
  initialMcpName?: string
}) {
  const client = useTools(w)
  const { data, busy, problem, post } = client
  useLocale()
  const [address, change] = useState(initialMcpUrl || ''),
    [alias, identify] = useState(initialMcpName || ''),
    [instance, onInstance] = useState(''),
    [token, setToken] = useState(''),
    [chosen, pick] = useState(''),
    [role, setRole] = useState('author'),
    [receiptNote, setReceiptNote] = useState('')
  const selected = initialConnection ? data?.connections[initialConnection] : undefined
  const current = useRef<HTMLSelectElement>(null)
  useEffect(() => {
    setToken('')
    if (!initialMcpUrl) return
    change(initialMcpUrl)
    if (initialMcpName) identify(initialMcpName)
  }, [initialMcpUrl, initialMcpName])
  useEffect(() => {
    if (!selected) return
    const names = Object.keys(selected.tools ?? {})
    const first =
      names.find((name) => ['notion-search', 'search_repositories', 'search_code'].includes(name)) ??
      names.find((name) => selected.tools?.[name].access === 'read')
    onInstance(selected.grant)
    pick(first ? 'mcp.' + first : initialConnection === 'zotero' ? 'zotero.read' : '')
    current.current?.scrollIntoView?.({ block: 'center' })
  }, [initialConnection, selected?.grant])
  if (!data) return <p className="hint">{problem || tr('正在读取工具连接…')}</p>
  const externalBlocked = !!data.offline || data.private
  const names = [
    ...new Set([
      ...Object.keys(data.tools).filter((n) => n !== 'documents.read'),
      ...Object.values(data.connections).flatMap((l) => Object.keys(l.tools ?? {}).map((k) => 'mcp.' + k)),
    ]),
  ]
  return (
    <details className="market-connection tools-panel" open={initialConnection || initialMcpProvider || initialMcpUrl ? true : undefined}>
      <summary>
        <PlugZap size={16} /> {tr('工具绑定与写入')} · {Object.keys(data.connections).length} {tr('个连接')}
      </summary>
      <fieldset disabled={busy}>
        <p className="hint">
          {tr(
            '阅读导入与工具授权分开。旧版 Zotero 可用下方的单独操作另存 RIS 或复制笔记。绑定后可在技能详情中逐项选择。只有确认的内容会交给对应服务。',
          )}
        </p>
        <div className="tool-row">
          <button
            type="button"
            className="secondary"
            onClick={() => void post({ action: 'connectZotero', requestId: id() })}
          >
            <Link2 size={15} />
            {data.connections.zotero ? tr('重新绑定 Zotero') : tr('绑定本机 Zotero')}
          </button>
          {data.connections.zotero && !data.connections.zotero.server && (
            <span>{tr('该版本只支持读取。')}</span>
          )}
        </div>
        {data.multiMcp && (
          <McpAccounts
            w={w}
            key={w}
            data={data}
            post={post}
            busy={busy}
            initialMcpProvider={initialMcpProvider}
            initialMcpUrl={initialMcpUrl}
            initialMcpName={initialMcpName}
          />
        )}
        {(data.offline || data.private) && (
          <p className="market-note">
            {tr(
              '当前离线或仅本机：只显示本机能力，外部账户的添加、重连和调用已禁用；本机 Zotero、Obsidian 和文件夹仍可使用。',
            )}
          </p>
        )}
        {Object.entries(data.connections).map(([key, link]) => {
          const account = data.accounts?.find((row) => row.connection === link.grant || row.id === key)
          const merged: McpLink = {
            ...link,
            roles: link.roles ?? account?.roles,
            loggedIn: link.loggedIn ?? account?.loggedIn,
            revoked: link.revoked ?? account?.revoked,
            local: link.local ?? account?.local,
          }
          return (
            <AccountRow
              key={key}
              link={merged}
              post={post}
              busy={busy}
              externalBlocked={externalBlocked}
              legacy={!data.multiMcp}
              onReceipt={(receipt) => setReceiptNote(receipt?.receiptId ?? receipt?.requestId ?? '')}
            />
          )
        })}
        {!data.multiMcp && !externalBlocked && (
          <details open={initialMcpUrl ? true : undefined}>
            <summary>{tr('添加或重新登录 MCP 服务')}</summary>
            <p className="hint">
              {tr('使用受信任的 HTTP MCP 连接，选择其中允许查询或只新建对象的工具。令牌只用于本次服务进程。')}
            </p>
            <label>
              {tr('连接名称（可选，同一服务的不同账户请分别命名）')}
              <input value={alias} maxLength={80} onChange={(e) => identify(e.target.value)} />
            </label>
            <label>
              {tr('服务地址')}
              <input value={address} placeholder="https://…/mcp" onChange={(e) => change(e.target.value)} />
            </label>
            <label>
              {tr('访问令牌（可选）')}
              <input
                type="password"
                autoComplete="off"
                value={token}
                onChange={(e) => setToken(e.target.value)}
              />
            </label>
            <button
              type="button"
              className="secondary"
              onClick={() => {
                void post({
                  action: 'connectMcp',
                  url: address,
                  token,
                  requestId: id(),
                  ...(alias.trim() ? { account: alias.trim() } : {}),
                })
                setToken('')
              }}
            >
              <Check size={16} />
              {tr('测试并绑定')}
            </button>
          </details>
        )}
        <label>
          {tr('单独使用工具')}
          <select
            ref={current}
            aria-label={tr('单独使用工具')}
            value={chosen}
            onChange={(e) => {
              pick(e.target.value)
              const next = e.target.value
              onInstance(next.startsWith('mcp.') && selected?.tools?.[next.slice(4)] ? selected.grant : '')
            }}
          >
            <option value="">{tr('选择本次操作…')}</option>
            {names.map((n) => (
              <option
                value={n}
                disabled={
                  !writing(n) &&
                  !canUse(data, n, '', role) &&
                  !(n.startsWith('mcp.') && choices(data, n).some((l) => canUse(data, n, l.grant, role)))
                }
                key={n}
              >
                {data.tools[n] || n}
              </option>
            ))}
          </select>
        </label>
        {chosen.startsWith('mcp.') && (
          <label>
            {tr('调用角色')}
            <input
              aria-label={tr('MCP 调用角色')}
              value={role}
              maxLength={40}
              disabled={busy}
              onChange={(e) => setRole(e.target.value)}
            />
          </label>
        )}
        <Connection
          data={data}
          tool={chosen}
          selected={instance}
          pick={onInstance}
          label={tr('本次使用的连接')}
          role={role}
        />
        {chosen.startsWith('mcp.') && instance && (
          <button
            type="button"
            className="secondary"
            disabled={busy}
            onClick={() =>
              void post<{ receiptId?: string; requestId?: string }>({
                action: 'select',
                tool: chosen,
                connection: instance,
                requestId: id(),
              }).then((receipt) => setReceiptNote(receipt?.receiptId ?? receipt?.requestId ?? ''))
            }
          >
            {tr('记住此账户选择')}
          </button>
        )}
        {chosen.startsWith('mcp.') && instance && !canUse(data, chosen, instance, role) && (
          <p className="hint">{tr('当前角色没有此账户的调用权限，或账户已撤权、离线或仅本机。')}</p>
        )}
        {parent && canUse(data, 'zotero.note') && (
          <button type="button" className="secondary" onClick={() => pick('zotero.note')}>
            {tr('为所选文献新建笔记')}
          </button>
        )}
        {chosen && (canUse(data, chosen, instance, role) || writing(chosen)) && (
          <Review
            key={chosen + parent + instance + role + target(data, chosen, instance)?.grant}
            connection={instance}
            client={client}
            tool={chosen}
            role={role}
            start={chosen === 'zotero.note' ? { parent: parent || '' } : templates[chosen] || {}}
          />
        )}
        {receiptNote && (
          <p className="market-note" role="status">
            {tr('回执 ')}
            {receiptNote}
          </p>
        )}
        {problem && <p role="alert">{problem}</p>}
        <History client={client} />
      </fieldset>
    </details>
  )
}

export function ZoteroManuscript({
  run,
  version,
  body,
  pending,
}: {
  run: DeskRun
  version: number
  body: string
  pending: string[]
}) {
  const client = useTools(run.workspaceId || '')
  const caption = run.adopted === version ? tr('作者已采用') : tr('作者尚未采用')
  const text = [
    run.question,
    tr('第 {version} 版 · {caption}').replace('{version}', String(version)).replace('{caption}', caption),
    body,
    ...pending.map((p) => tr('待核对 · {source}').replace('{source}', p)),
  ].join('\n\n')
  return (
    <details>
      <summary>{tr('将第 {version} 版另存为 Zotero 笔记').replace('{version}', String(version))}</summary>
      <p className="desk-caption">
        {tr('本机项目 → Zotero 个人库 · {caption} · {count} 项待核。仅处理下面的文字，确认前可修改。')
          .replace('{caption}', caption)
          .replace('{count}', String(pending.length))}
        {!client.data?.connections.zotero ? tr('可先在插件市场的资料连接中绑定 Zotero。') : ''}
      </p>
      <Review
        key={run.id + ':' + version + ':' + (run.adopted === version ? 'adopted' : 'draft')}
        client={client}
        tool="zotero.note"
        run={run}
        edition={version}
        start={{ text }}
      />
      <History client={client} runId={run.id} />
    </details>
  )
}
