import { useEffect, useState } from 'react'
import { FolderOpen, Link2, RefreshCw } from 'lucide-react'
import { api, err, url, refresh, paths } from './api'
import { Dialog, Alert } from './Panels'
import { tr, useLocale } from './locale'
import { deskPath } from './desk/service'
import './LinkedProject.css'

type History = {
  format: string
  schema: number | null
  active: number | null
  records: Array<{
    id: string
    status: string
    question?: string
    artifacts?: number
    findings?: number
    budget?: { recorded_tokens: number }
  }>
}
type Proposal = { sourceId: string; first: number; last: number; limit: number; name?: string }
type Preview = { grant: string; folder: string; version: string; fingerprint: string; history: History }
type ReportPreview = {
  runId: string
  artifactId: string
  originalDigest: string
  digest: string
  name: string
  body?: string
  sourceId?: string
}
type View = {
  revision: number
  sampleId: string | null
  materials: Array<{ id: string; name: string; pages: number }>
  runs: Array<{
    id: string
    question: string
    status: string
    remaining: number
    limit: number
    model: string
    materials: Array<{ name: string; ranges?: Array<{ first: number; last: number }> }>
  }>
  link: { id: string; directory: string; runIds: string[]; history: boolean; proposal?: Proposal } | null
  history?: History
  archive?: History
  unavailable?: boolean
}
type LinkProps = {
  workspaceId: string
  close: () => void
  modelReady?: boolean
  onModels?: () => void
  inline?: boolean
}
export function LinkedProject(props: LinkProps) {
  return <LinkPanel key={props.workspaceId} {...props} />
}
function LinkPanel({ workspaceId, close, modelReady, onModels, inline = false }: LinkProps) {
  useLocale()
  const path = '/workspaces/' + url(workspaceId) + '/project-link'
  const [data, update] = useState<View>()
  const [preview, previewed] = useState<Preview>()
  const [report, showReport] = useState<ReportPreview>()
  const [error, fail] = useState('')
  const [busy, wait] = useState(false)
  const [history, consent] = useState(false)
  const [selected, pick] = useState<string[]>([])
  const [source, setSource] = useState<Proposal>()
  const [code, ticket] = useState('')
  const link = data?.link
  const canPick = !!window.misakaDesktop?.chooseDirectory
  const sourceInfo = data?.materials.find((m) => m.id === source?.sourceId)
  const enabled = !!(
    preview &&
    (history || selected.length || source) &&
    (!source ||
      (source.first >= 1 &&
        source.last >= source.first &&
        source.last <= (sourceInfo?.pages || 0) &&
        source.last - source.first < 500 &&
        (source.limit > 0 || source.sourceId === data?.sampleId)))
  )
  const status: Record<string, string> = {
    planned: tr('待批准'),
    running: tr('研究中'),
    limited: tr('受限稿'),
    done: tr('已交稿'),
    stopped: tr('已暂停'),
    interrupted: tr('已中断'),
    active: tr('进行中'),
    waiting_input: tr('待回复'),
  }
  function clear() {
    showReport(undefined)
    previewed(undefined)
    consent(false)
    pick([])
    setSource(undefined)
    ticket('')
  }
  useEffect(() => {
    if (!workspaceId || !canPick) return
    const ctrl = new AbortController()
    api
      .get<View>(path, ctrl.signal)
      .then((v) => {
        if (!ctrl.signal.aborted) update(v)
      })
      .catch((e) => {
        if (!ctrl.signal.aborted) fail(err(e))
      })
    return () => ctrl.abort()
  }, [path, workspaceId, canPick])
  useEffect(() => {
    if (!code) return
    const timeout = setTimeout(() => ticket(''), 120000)
    return () => clearTimeout(timeout)
  }, [code])
  async function perform(action: 'preview' | 'connect' | 'issue' | 'disconnect' | 'refresh' | 'archive') {
    wait(true)
    fail('')
    ticket('')
    try {
      if (action === 'preview') {
        clear()
        const directory = await window.misakaDesktop?.chooseDirectory()
        if (directory) previewed(await api.post<Preview>(path, { action, directory }))
      } else if (action === 'issue') {
        ticket((await api.post<{ code: string }>(path, { action, linkId: link?.id })).code)
      } else {
        const body =
          action === 'connect'
            ? {
                action,
                grant: preview?.grant,
                fingerprint: preview?.fingerprint,
                version: data?.revision,
                history,
                runIds: selected,
                proposal: source,
              }
            : { action, linkId: link?.id }
        const result = action === 'refresh' ? await api.get<View>(path) : await api.post<View>(path, body)
        update(result)
        clear()
        await refresh(deskPath(workspaceId))
      }
    } catch (e) {
      fail(err(e))
      if (action === 'connect') clear()
    } finally {
      wait(false)
    }
  }
  const summary = (h: History) => (
    <p className="hint">
      {tr('研究格式')} {h.schema ?? '—'} · {tr('运行或等待')} {h.active ?? '—'} ·{' '}
      {h.format === 'current'
        ? tr('可只读查看')
        : h.format === 'legacy'
          ? tr('旧格式，可保存只读副本')
          : tr('默认 CLI 账户暂无可核对的记录')}
    </p>
  )
  async function transfer(runId: string, action: 'preview' | 'import') {
    wait(true)
    fail('')
    const confirm = action === 'import' && report?.runId === runId
    try {
      const snapshot = await api.post<ReportPreview>(path + '/report', {
        action,
        linkId: link?.id,
        runId,
        ...(confirm ? { digest: report?.digest, originalDigest: report?.originalDigest } : {}),
      })
      showReport(snapshot)
      if (confirm) {
        await refresh(paths.sources(workspaceId), deskPath(workspaceId))
        update(await api.get<View>(path))
      }
    } catch (e) {
      showReport(undefined)
      fail(err(e))
    } finally {
      wait(false)
    }
  }
  const rows = (h: History, connected = false) =>
    h.records.map((r) => (
      <div className="linked-study" key={r.id}>
        <strong>{r.question}</strong>
        <code>{r.id}</code>
        <small>
          {status[r.status] ?? r.status} · {r.findings ?? '—'} {tr('条发现')} · {r.artifacts ?? '—'}{' '}
          {tr('份产物')} · {r.budget?.recorded_tokens ?? '—'} token
        </small>
        {connected && r.status === 'done' && (
          <button type="button" className="secondary" onClick={() => void transfer(r.id, 'preview')}>
            {tr('核对原终稿')}
          </button>
        )}
        {connected && report?.runId === r.id && (
          <>
            <strong>{report.name}</strong>
            <small>SHA-256 · {report.originalDigest}</small>
            {report.body && <pre className="linked-preview">{report.body}</pre>}
            {report.sourceId ? (
              <p role="status">
                {tr('已加入当前材料库，仅限本机阅读。可打开共读并另行决定是否授权新研究。')}
              </p>
            ) : (
              <button type="button" className="primary" onClick={() => void transfer(r.id, 'import')}>
                {tr('导入所示脱敏副本，仅本机阅读')}
              </button>
            )}
          </>
        )}
      </div>
    ))
  const content = (
      <fieldset disabled={busy} className="linked-project">
        <p>{tr('默认独立。只连接你选择的研究，不读取 CLI 凭据、对话、私注、脚本或外部工具。')}</p>
        {error && <Alert text={error} />}
        {!canPick || !workspaceId ? (
          <p>{tr('请先在桌面应用中打开一个项目。')}</p>
        ) : (
          <>
            {modelReady === false && (
              <div role="status">
                <p>{tr('可连接项目和查看记录。要从 CLI 提交正式研究，请先在工作台接入并验证模型。')}</p>
                {onModels && (
                  <button className="secondary" onClick={onModels}>
                    {tr('模型与服务')}
                  </button>
                )}
              </div>
            )}
            <div className="linked-actions">
              {!link && (
                <button className="secondary" disabled={!data} onClick={() => void perform('preview')}>
                  <FolderOpen size={16} />
                  {tr('选择已有 CLI 项目')}
                </button>
              )}
              <button className="secondary" onClick={() => void perform('refresh')}>
                <RefreshCw size={14} />
                {tr('刷新状态')}
              </button>
              {link && (
                <button className="secondary" onClick={() => void perform('disconnect')}>
                  {tr('断开连接，保留记录')}
                </button>
              )}
            </div>
            {preview && (
              <>
                <strong>{preview.folder}</strong>
                <small>Misaka {preview.version}</small>
                {summary(preview.history)}
                {!!preview.history.records.length && (
                  <label className="tool-tick">
                    <input type="checkbox" checked={history} onChange={(e) => consent(e.target.checked)} />
                    {tr('查看该目录最近 100 项旧研究的题目、状态、证据数量和用量，只读。')}
                  </label>
                )}
                <h3>{tr('允许 CLI 查看、暂停和接续以下工作台研究')}</h3>
                <p className="hint">
                  {tr('共享题目、材料名与页段、模型、调用回执和证据位置。接续沿用已批准的材料与额度。')}
                </p>
              </>
            )}
            {(preview || link) &&
              data?.runs
                .filter((r) => !link || link.runIds.includes(r.id))
                .map((r) => (
                  <label className="linked-study" key={r.id}>
                    <strong>
                      {preview && (
                        <input
                          type="checkbox"
                          checked={selected.includes(r.id)}
                          onChange={(e) =>
                            pick(e.target.checked ? [...selected, r.id] : selected.filter((x) => x !== r.id))
                          }
                        />
                      )}{' '}
                      {r.question}
                    </strong>
                    <code>{r.id}</code>
                    <small>
                      {status[r.status] ?? r.status} · {r.model} · {tr('余量')} {r.remaining}/{r.limit}
                    </small>
                    <small>
                      {r.materials
                        .map((m) => m.name + ' ' + m.ranges?.map((p) => p.first + '–' + p.last).join(', '))
                        .join(' · ')}
                    </small>
                  </label>
                ))}
            {preview && (
              <>
                <label>
                  {tr('允许从 CLI 提交新问题，在工作台审批后开始')}
                  <select
                    value={source?.sourceId || ''}
                    onChange={(e) => {
                      const sourceId = e.target.value
                      setSource(
                        sourceId
                          ? { sourceId, first: 1, last: 1, limit: sourceId === data?.sampleId ? 0 : 1 }
                          : undefined,
                      )
                    }}
                  >
                    <option value="">{tr('不开放新计划')}</option>
                    {data?.materials.map((m) => (
                      <option key={m.id} value={m.id}>
                        {m.name} · {m.pages}
                      </option>
                    ))}
                  </select>
                </label>
                {source && (
                  <div className="linked-actions">
                    {(['first', 'last', 'limit'] as const).map((k) => (
                      <label key={k}>
                        {k === 'first' ? tr('起始页') : k === 'last' ? tr('结束页') : tr('调用上限')}
                        <input
                          type="number"
                          value={source[k]}
                          min={k === 'limit' && source.sourceId === data?.sampleId ? 0 : 1}
                          max={k === 'limit' ? 5000 : sourceInfo?.pages}
                          onChange={(e) => setSource({ ...source, [k]: +e.target.value })}
                        />
                      </label>
                    ))}
                  </div>
                )}
                {source?.limit === 0 && <p className="hint">{tr('仅示例演示，零模型调用。')}</p>}
                <button className="primary" disabled={!enabled} onClick={() => void perform('connect')}>
                  <Link2 size={16} />
                  {tr('按所选范围连接')}
                </button>
              </>
            )}
            {link && (
              <>
                <strong>{link.directory}</strong>
                {data?.unavailable ? (
                  <Alert text={tr('原目录或数据已变动，请重新连接。')} />
                ) : (
                  <>
                    {link.proposal && (
                      <div className="linked-study">
                        {link.proposal.name} · {link.proposal.first}–{link.proposal.last} ·{' '}
                        {tr('新计划调用上限')} {link.proposal.limit}
                      </div>
                    )}
                    {!!(link.runIds.length || link.proposal) && (
                      <>
                        <p>
                          {tr('仅需终端接续时，在所选目录运行命令，按提示输入一次性接续码。有效期 2 分钟。')}
                        </p>
                        <code>misaka research --desk</code>
                        <code>misaka research --desk --resume RUN_ID</code>
                        {link.proposal && <code>misaka research --desk "QUESTION"</code>}
                        <button className="secondary" onClick={() => void perform('issue')}>
                          {tr('生成接续码')}
                        </button>
                        {code && (
                          <code className="link-ticket" translate="no">
                            {code}
                          </code>
                        )}
                      </>
                    )}
                    {link.history && data?.history && (
                      <>
                        {summary(data.history)}
                        {rows(data.history, true)}
                        <button className="secondary" onClick={() => void perform('archive')}>
                          {tr('保存一份只读快照')}
                        </button>
                      </>
                    )}
                  </>
                )}
              </>
            )}
            {data?.archive && (
              <details>
                <summary>{tr('已保存的 CLI 记录')}</summary>
                {rows(data.archive)}
              </details>
            )}
          </>
        )}
      </fieldset>
  )
  return inline ? (
    <div className="drawer-stack">{content}</div>
  ) : (
    <Dialog title={tr('连接 CLI 项目')} close={close} wide>
      {content}
    </Dialog>
  )
}
