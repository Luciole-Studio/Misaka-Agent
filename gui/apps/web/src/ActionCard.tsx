import { useState } from 'react'
import {
  err,
  paths,
  saveBlob,
  useGet,
  type Action,
  type ActionCatalog,
  type ActionParametersValues,
  type Generation,
  type Material,
  type Session,
  type Setup,
  type TextAnchor,
} from './api'
import { Dialog } from './Panels'
import { tr, useLocale } from './locale'
import { ActionParameters, type ClientActionHandler } from './ActionParameters'

type Props = {
  action: string
  w: string
  session?: Session
  docs: Material[]
  text: string
  setup?: Setup
  generation?: Generation
  initialParameters?: ActionParametersValues
  read: (sid: string, page: number, anchor: TextAnchor) => void
  close: () => void
  markdown: () => void
  onClient: ClientActionHandler
  onFork: (entryId: string) => void
  onNative?: (action: Action, result: import('./api').ActionResult) => void | Promise<void>
  onChanged?: () => void | Promise<void>
  onEnsureWorkspace?: () => Promise<string>
}
function ExportCard({
  session,
  close,
  markdown,
}: {
  session?: Session
  close: () => void
  markdown: () => void
}) {
  function exportCopy(format: string) {
    if (!session) return
    const items = session.messages.map(({ role, text, sourceIds, mode }, i) => ({
      id: String(i + 1),
      type: 'message',
      message: { role, content: text },
      sourceIds,
      mode,
    }))
    if (format === 'jsonl') {
      const lines = [
        JSON.stringify({ type: 'session', id: session.id }),
        ...items.map((i) => JSON.stringify(i)),
      ]
      saveBlob(new Blob([lines.join('\n') + '\n'], { type: 'application/x-ndjson' }), 'Misaka.jsonl')
    } else {
      const page = document.implementation.createHTMLDocument(session.title)
      for (const item of items) {
        const h = page.createElement('h3'),
          p = page.createElement('pre')
        h.textContent = item.message.role
        p.style.whiteSpace = 'pre-wrap'
        p.textContent = item.message.content
        page.body.append(h, p)
      }
      saveBlob(
        new Blob(['<!doctype html><meta charset="utf-8">', page.documentElement.outerHTML], {
          type: 'text/html',
        }),
        'Misaka.html',
      )
    }
  }
  return (
    <Dialog title={tr('导出对话')} close={close}>
      <p className="explain">{tr('导出当前可见的对话，可能包含已选文献摘录。请核对内容后分享。')}</p>
      <div className="foot">
        <button className="secondary" onClick={markdown}>
          Markdown
        </button>
        {['html', 'jsonl'].map((format) => (
          <button key={format} className="primary" onClick={() => exportCopy(format)}>
            {format.toUpperCase()}
          </button>
        ))}
      </div>
    </Dialog>
  )
}

export function ActionCard({
  action,
  w,
  session,
  docs,
  text,
  setup,
  generation,
  initialParameters,
  read,
  close,
  markdown,
  onClient,
  onFork,
  onNative,
  onChanged,
  onEnsureWorkspace,
}: Props) {
  useLocale()
  const catalog = useGet<ActionCatalog>(paths.actions(w, session?.id || ''), true)
  const contract = catalog.data?.actions.find((item) => item.id === action)
  const treeContract = catalog.data?.actions.find((item) => item.id === 'session.tree')
  const [tree, setTree] = useState(action === 'session.fork' && !initialParameters?.entryId)
  const [origin, setOrigin] = useState('')
  if (action === 'session.export') return <ExportCard session={session} close={close} markdown={markdown} />
  if (catalog.error)
    return (
      <Dialog title={tr('动作契约')} close={close}>
        <p role="alert">{err(catalog.error)}</p>
      </Dialog>
    )
  if (!catalog.data)
    return (
      <Dialog title={tr('动作契约')} close={close}>
        <p>{tr('正在读取…')}</p>
      </Dialog>
    )
  if (tree && !treeContract)
    return (
      <Dialog title={tr('动作契约')} close={close}>
        <p role="alert">{tr('当前服务未提供会话树契约，请升级配套服务。')}</p>
      </Dialog>
    )
  const active = tree ? treeContract! : contract
  if (!active)
    return (
      <Dialog title={tr('动作契约')} close={close}>
        <p role="alert">{tr('当前服务未提供此动作契约，请升级配套服务。')}</p>
      </Dialog>
    )
  return (
    <ActionParameters
      action={active}
      workspaceId={w}
      session={session}
      docs={docs}
      setup={setup}
      text={text}
      generation={generation}
      initialParameters={tree ? undefined : initialParameters}
      originLabel={origin}
      onClose={close}
      onClient={onClient}
      onNative={onNative}
      onRead={read}
      onChanged={onChanged}
      onEnsureWorkspace={onEnsureWorkspace}
      onFork={(entryId, question) => {
        setOrigin(question)
        setTree(false)
        onFork(entryId)
      }}
    />
  )
}
