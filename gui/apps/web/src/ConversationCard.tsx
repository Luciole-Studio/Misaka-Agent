import { tr, useLocale } from './locale'
import { useState } from 'react'
import { api, refresh, useGet, type Message, type Row, type Session } from './api'
import { Dialog, Alert } from './Panels'
import { credentialInDraft } from './recovery'
import { copiesPath } from './desk/Copies'

type Card = { title?: string; pinned?: boolean; parent?: string }
type RowValue = { value: string; revision: number }
function parse(raw?: RowValue): Card {
  try {
    const c = JSON.parse(raw?.value || '{}')
    return {
      title: typeof c?.title === 'string' ? c.title : undefined,
      pinned: c?.pinned === true,
      parent: typeof c?.parent === 'string' ? c.parent : undefined,
    }
  } catch {
    return {}
  }
}
export function useChatCards(w: string, rows: Row[], enabled: boolean) {
  const path = copiesPath(w)
  const copies = useGet<Record<string, RowValue>>(path, enabled && !!w)
  const get = (id: string) => parse(copies.data?.['chat:' + id])
  const sessions = rows
    .map((row) => ({ ...row, title: get(row.id).title || row.title }))
    .sort((a, b) => Number(!!get(b.id).pinned) - Number(!!get(a.id).pinned))
  async function save(id: string, changes: Card) {
    if (!enabled || !w) return
    const slot = 'chat:' + id
    const before = copies.data?.[slot]
    const res = await api.post<RowValue & { conflict: boolean }>(path, {
      slot,
      base: before?.revision || 0,
      value: JSON.stringify({ ...parse(before), ...changes }),
    })
    await refresh(path)
    if (res.conflict) throw new Error(tr('另一窗口改过这条对话，请核对最新名称。'))
  }
  return { sessions, get, save }
}
function short(s: string) {
  const flat = s.replace(/\s+/g, ' ').trim()
  return flat.length <= 280 ? flat : flat.slice(0, 279) + '…'
}
export function localOutline(messages: Message[]): string {
  const last = messages
    .filter(
      (m) => m.role === 'user' && !m.sourceIds?.length && !credentialInDraft(m.text) && m.mode !== 'extract',
    )
    .slice(-5)
  const attached = messages.some((m) => m.sourceIds?.length || m.mode === 'extract')
  const answer = attached
    ? undefined
    : messages.filter((m) => m.role === 'assistant' && !credentialInDraft(m.text)).at(-1)
  return [
    last.length ? tr('之前讨论的问题') + '\n' + last.map((m) => '· ' + short(m.text)).join('\n') : '',
    answer ? tr('上一轮答复摘录（待核对）') + '\n' + short(answer.text) : '',
    attached ? tr('前一对话涉及文献。此处未转交材料及回答，需重新选择授权范围。') : '',
    tr('接下来我想核对的问题：'),
  ]
    .filter(Boolean)
    .join('\n\n')
}
export function ConversationCard({
  session,
  cards,
  initialTitle,
  open,
  close,
  outline,
}: {
  session: Session
  cards: ReturnType<typeof useChatCards>
  initialTitle?: string
  open: (id: string) => void
  close: () => void
  outline: () => void
}) {
  useLocale()
  const initial = cards.get(session.id)
  const [title, edit] = useState(initialTitle ?? initial.title ?? session.title),
    [pinned, pin] = useState(!!initial.pinned),
    [warning, warn] = useState(''),
    [busy, wait] = useState(false)
  const related = cards.sessions.filter(
    (r) => r.id === initial.parent || cards.get(r.id).parent === session.id,
  )
  return (
    <Dialog title={tr('整理对话')} close={close}>
      <fieldset disabled={busy} className="tool-box">
        <label>
          {tr('对话名称')}
          <input value={title} maxLength={100} onChange={(e) => edit(e.target.value)} />
        </label>
        <label className="tool-tick">
          <input type="checkbox" checked={pinned} onChange={(e) => pin(e.target.checked)} />
          {tr('置顶到最近对话')}
        </label>
        <p className="hint">{tr('名称与分支关系保存在本机项目中，原会话记录继续保留。')}</p>
        {related.length > 0 && (
          <div className="doclist">
            {related.map((s) => (
              <button className="result" key={s.id} onClick={() => open(s.id)}>
                {s.id === initial.parent ? tr('原对话') : tr('分支')} · {s.title}
              </button>
            ))}
          </div>
        )}
        <button className="secondary" type="button" disabled={!session.messages.length} onClick={outline}>
          {tr('核对摘要后另开对话')}
        </button>
        {warning && <Alert text={warning} />}
        <div className="foot">
          <button type="button" className="secondary" onClick={close}>
            {tr('取消')}
          </button>
          <button
            className="primary"
            disabled={!title.trim() || credentialInDraft(title)}
            onClick={async () => {
              wait(true)
              try {
                await cards.save(session.id, { title: title.trim(), pinned })
                close()
              } catch (e) {
                warn(e instanceof Error ? e.message : tr('未保存'))
              } finally {
                wait(false)
              }
            }}
          >
            {tr('保存对话信息')}
          </button>
        </div>
      </fieldset>
    </Dialog>
  )
}
