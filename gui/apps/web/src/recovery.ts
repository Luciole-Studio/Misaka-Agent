import { ServiceError, type Message, type Receipt } from './api'
import { tr } from './locale'
export interface StateBridge {
  loadState(): Promise<Record<string, string>>
  saveState(key: string, value: string): Promise<void>
}
const memory = new Map<string, string>()
let bridge: StateBridge | undefined
const timers = new Map<string, ReturnType<typeof setTimeout>>()
export async function loadState(io?: StateBridge) {
  if (!io?.loadState) return
  const all = await io.loadState()
  bridge = io
  for (const [key, value] of Object.entries(all)) if (typeof value === 'string') memory.set(key, value)
}
export function getState(k: string) {
  if (bridge) return memory.get(k) ?? ''
  try {
    return (k.startsWith('misaka:') ? localStorage : sessionStorage).getItem(k) ?? ''
  } catch {
    return memory.get(k) ?? ''
  }
}
const saving = new Set<Promise<void>>()
const unsaved = new Set<string>()
const flush = (k: string) => {
  clearTimeout(timers.get(k))
  timers.delete(k)
  const task = bridge!.saveState(k, memory.get(k) ?? '')
  saving.add(task)
  void task
    .then(
      () => unsaved.delete(k),
      () => unsaved.add(k),
    )
    .finally(() => saving.delete(task))
  return task
}
if (typeof window !== 'undefined')
  window.addEventListener('pagehide', () => {
    for (const k of timers.keys()) void flush(k).catch(() => {})
  })
export async function flushState() {
  if (!bridge) return
  await Promise.all([...new Set([...timers.keys(), ...unsaved])].map(flush))
  await Promise.all([...saving])
  if (unsaved.size || timers.size) throw new Error(tr('草稿仍未写入，已暂停更新。'))
}
if (typeof window !== 'undefined') {
  window.addEventListener('misaka:flush-before-update', () => {
    void flushState()
      .then(
        () => window.misakaDesktop?.updates?.('flushed', 'yes'),
        () => window.misakaDesktop?.updates?.('flushed', 'no'),
      )
      .catch(() => {})
  })
}
// Never cache a pasted credential as an ordinary question. The user can
// still edit the text in the open composer and remove the sensitive part.
export function credentialInDraft(text: string) {
  return /(?:\bBearer\s+\S+|\bsk-[\w-]{12,}|\b(?:STEP_5_API|api[_-]?key|authorization|managerToken)\s*["']?\s*[:=]\s*\S)/i.test(
    text,
  )
}
export function writeState(k: string, s: string) {
  if ((k.startsWith('draft:') || k.startsWith('queue:')) && credentialInDraft(s)) {
    if (typeof window !== 'undefined') window.dispatchEvent(new Event('state-error'))
    s = ''
  }
  if (s) memory.set(k, s)
  else memory.delete(k)
  if (bridge) {
    const write = () => void flush(k).catch(() => window.dispatchEvent(new Event('state-error')))
    if ((k.startsWith('draft:') || k.startsWith('queue:')) && s) {
      clearTimeout(timers.get(k))
      timers.set(k, setTimeout(write, 120))
    } else write()
  } else {
    try {
      const target = k.startsWith('misaka:') ? localStorage : sessionStorage
      if (s) target.setItem(k, s)
      else target.removeItem(k)
    } catch {}
  }
}
export async function persistPending(key: string, id: string) {
  memory.set(key, id)
  if (bridge) await flush(key)
  else writeState(key, id)
}
export function pendingStudy(r: {
  status: string
  needsReview?: boolean
  reviews?: unknown[]
  questions?: unknown[]
}) {
  return !!(r.needsReview || r.status === 'waiting_input' || r.questions?.length || r.reviews?.length)
}
export async function resolveReceipt(
  rid: string,
  send: () => Promise<Receipt>,
  query: (id: string) => Promise<Receipt>,
): Promise<Receipt> {
  try {
    const response = await send()
    if (response.status !== 'unknown') return response
  } catch (e) {
    if (e instanceof ServiceError && e.status < 500) throw e
  }
  try {
    return await query(rid)
  } catch {
    return { requestId: rid, status: 'unknown' }
  }
}
export function markdownNote(title: string, messages: Message[], name: (id: string) => string, demo = false) {
  const parts = ['# ' + title]
  if (demo) parts.push('> 示例研究 · 全部材料为虚构文本')
  for (const m of messages) {
    parts.push('## ' + (m.role === 'user' ? '问题' : m.mode === 'extract' ? '本地检索' : 'Misaka'), m.text)
    if (m.role === 'assistant' && m.sourceIds?.length)
      parts.push('### 本轮来源', m.sourceIds.map((s, i) => i + 1 + '. ' + name(s)).join('\n'))
  }
  return parts
    .join('\n\n')
    .replace(
      /https?:\/\/[^\s<>"`]+|(?:file:\/{1,3}|[a-zA-Z]:[\\/]|\\\\|\/(?:Users|home|tmp|private|var|mnt|workspace)\/)[^\r\n"'`<>，。]+/g,
      (v) => (/^https?:/i.test(v) ? v : '[本机路径]'),
    )
    .replace(/\b(?:sk-[a-zA-Z0-9_-]{12,}|Bearer\s+[^\s]+)\b/gi, '[已隐藏]')
}
