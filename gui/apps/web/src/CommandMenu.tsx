import { useState, useEffect, useRef, type KeyboardEvent, type RefObject } from 'react'
import { createPortal } from 'react-dom'
import { AtSign, Pin, PinOff, Search, Slash, X } from 'lucide-react'
import { getState, writeState } from './recovery'
import {
  useGet,
  paths,
  url,
  err,
  type Action,
  type Session,
  type Material,
  type Workspace,
  type Setup,
} from './api'
import type { MethodChoice } from './Marketplace'
import { useWorkspaceSkills, workspaceMarketPath } from './useWorkspaceSkills'
import type { DeskRun } from './desk/service'
import { useLocale, tr } from './locale'
import './commands.css'

export type { Action } from './api'
export type Item = {
  id: string
  title: string
  info: string
  disabled?: string
  value?: string
  method?: MethodChoice
  terms?: string
  action?: Action
}
export type Commands = {
  workspace: string
  goals?: boolean
  session?: Session
  docs: Material[]
  runs: DeskRun[]
  projects: Workspace[]
  setup: Setup
  methods: MethodChoice[]
  members: string[]
  deep: boolean
  onSelect: (item: Item, rest: string) => void
}

const synonyms: Record<string, string> = {
  'read.compare': '对照 比较 区别 异同 比べる compare',
  'read.reconstruct': '论证 分析 理由 理解',
  'read.translate': '翻译 翻譯 translate',
  'doc.verify': '核查 证据 引用 原句 核实 来源 查证 検証 evidence quote',
  'session.usage': 'session trace token 花费 成本 回执',
  'session.organize': 'name 分支 置顶 摘要',
  models: 'login logout auth account 账户 登录 ChatGPT',
  connections: 'github notion obsidian zotero 连接器 导入',
  market: 'learn refine plugin 私人方法 组合',
  'research.history': 'resume tell verify limits 研究进度',
  maintenance: 'update import 维护 备份 恢复 迁移',
  team: 'sister create 成员',
}
const pinnedKey = 'misaka:actionPins'
function getPins(): string[] {
  try {
    const value = JSON.parse(getState(pinnedKey))
    return Array.isArray(value) ? value.filter((k) => typeof k === 'string').slice(0, 12) : []
  } catch {
    return []
  }
}
export function trigger(text: string, caret: number) {
  const head = text.slice(0, caret)
  const hit = /(?:^|\s)([/@])([^\n/@]{0,54})$/u.exec(head)
  if (!hit || (hit[1] === '/' && head.trimStart().indexOf('/') !== 0) || head.trimStart().startsWith('//'))
    return
  return { kind: hit[1], term: hit[2], start: head.length - hit[2].length - 1, end: caret }
}
export function useCommandMenu(
  c: Commands | undefined,
  area: RefObject<HTMLTextAreaElement | null>,
  text: string,
) {
  const lang = useLocale()
  const [current, show] = useState<ReturnType<typeof trigger>>()
  const [filter, type] = useState('')
  const [index, select] = useState(0)
  const [pins, setPins] = useState(getPins)
  const panel = useRef<HTMLDivElement>(null)
  const w = c?.workspace || ''
  const path = workspaceMarketPath(w)
  const actions = useGet<{ actions: Action[] }>(paths.actions(w, c?.session?.id || ''), !!c)
  const skills = useWorkspaceSkills(w, !!c && !!w && !!current)
  const links = useGet<{ connections: Record<string, { name: string; account?: string; url?: string }> }>(
    path + '/tools',
    !!c && !!w && current?.kind === '@',
  )
  const entries: Item[] = (actions.data?.actions || []).map((a) => ({
    id: a.id,
    title: a.labels[lang] || a.labels['zh-CN'],
    info:
      '/' +
      a.alias +
      (a.contractVersion
        ? ' · ' + a.parameters.length + ' 参数 · ' + a.cost.kind + ' · ' + a.execution.mode
        : ''),
    terms: [a.id, ...Object.values(a.labels), synonyms[a.id]].join(' '),
    action: a,
    disabled:
      a.unavailable === 'session'
        ? tr('请先打开对话')
        : a.unavailable === 'materials'
          ? undefined
          : a.unavailable
            ? tr('当前服务暂不支持')
            : undefined,
  }))
  if (c?.goals && !entries.some((e) => e.id === 'goal'))
    entries.push({ id: 'goal', title: tr('持续目标'), info: '/goal' })
  const selected = pins.flatMap((key) => entries.filter((row) => row.id === key))
  const list: Item[] = []
  if (current?.kind === '@' && c) {
    const group = (id: string, title: string, info: string, value: string) =>
      list.push({ id, title, info: tr(info), value })
    c.docs.forEach((d) => group('material', d.name, '材料', d.id))
    c.setup.sisters.forEach((id) => {
      if (entries.some((e) => e.id === 'sister' && !e.disabled)) group('sister', id, '联系成员', id)
      group('member', id, '研究成员', id)
    })
    c.runs.forEach((run) => group('run', run.question, '历史研究', run.id))
    Object.entries(links.data?.connections || {}).forEach(([key, l]) =>
      group('connection', [l.name || key, l.account || l.url].filter(Boolean).join(' · '), '资料连接', key),
    )
    c.projects.forEach((p) => group('project', p.name, '切换项目', p.id))
    list.push(...entries.filter((e) => ['doc.add', 'connections', 'team'].includes(e.id)))
  } else {
    list.push(...selected, ...entries.filter((e) => !pins.includes(e.id)))
    for (const m of skills.catalog) {
      const inst = skills.installedMap[m.id]
      if (!inst?.enabled) continue
      list.push({
        id: 'method',
        title: m.title,
        info: '/skill · ' + inst.version,
        terms: m.id + ' ' + m.category,
        method: {
          id: m.id,
          title: m.title,
          version: inst.version,
          digest: inst.digest,
          role: inst.role || '总管',
        },
        value: m.requires?.length || (inst.role && inst.role !== '总管') ? 'research' : 'chat',
      })
    }
  }
  const q = (current?.term || filter).toLowerCase().trim()
  const matches = list
    .filter((i) => !q || [i.title, i.info, i.terms].join(' ').toLowerCase().includes(q))
    .sort((a, b) => Number(b.info === '/' + q) - Number(a.info === '/' + q))
  const focus = Math.min(index, Math.max(0, matches.length - 1))
  function open(kind: string) {
    show({ kind, term: '', start: -1, end: -1 })
    select(0)
    type('')
  }
  function close() {
    show(undefined)
    type('')
    select(0)
  }
  function act(i: Item) {
    if (!c || i.disabled) return
    const rest = current && current.start >= 0 ? text.slice(0, current.start) + text.slice(current.end) : text
    close()
    c.onSelect(i, rest)
    area.current?.focus()
  }
  function pin(id: string) {
    const next = pins.includes(id) ? pins.filter((v) => v !== id) : [id, ...pins].slice(0, 12)
    setPins(next)
    writeState(pinnedKey, JSON.stringify(next))
  }
  function key(e: KeyboardEvent) {
    if (!c || !current || e.nativeEvent.isComposing || e.keyCode === 229) return false
    if (!['ArrowDown', 'ArrowUp', 'Enter', 'Escape', 'Tab'].includes(e.key)) return false
    if (e.key === 'Tab' && current.start < 0) return false
    e.preventDefault()
    e.stopPropagation()
    if (e.key === 'Escape') {
      close()
      area.current?.focus()
    } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp')
      select((focus + (e.key === 'ArrowDown' ? 1 : -1) + matches.length) % Math.max(matches.length, 1))
    else if (matches[focus]) act(matches[focus])
    return true
  }
  useEffect(() => {
    panel.current?.querySelector('[data-selected=true]')?.scrollIntoView?.({ block: 'nearest' })
  }, [focus])
  useEffect(() => {
    if (!current) return
    const hide = (e: Event) => {
      if (!panel.current?.contains(e.target as Node) && !area.current?.contains(e.target as Node)) close()
    }
    document.addEventListener('pointerdown', hide)
    return () => document.removeEventListener('pointerdown', hide)
  }, [!!current])
  const box = area.current?.getBoundingClientRect()
  const above = box && box.top > innerHeight * 0.5
  const pos = box
    ? {
        left: Math.max(8, Math.min(box.left, innerWidth - 454)),
        maxHeight: Math.max(140, Math.min(390, (above ? box.top : innerHeight - box.bottom) - 18)),
        ...(above ? { bottom: innerHeight - box.top + 6 } : { top: box.bottom + 6 }),
      }
    : {}
  function button(i: Item) {
    return (
      <button key={i.id} disabled={!!i.disabled} title={i.disabled || i.info} onClick={() => act(i)}>
        {i.title}
      </button>
    )
  }
  const feedback = /(?:反馈|报告问题|发个?\s*issue|report (?:an? )?(?:issue|bug)|不具合を報告)/i.test(text)
    ? entries.find((x) => x.id === 'feedback')
    : undefined
  const suggestion =
    feedback ??
    (/原话|逐字|原句|出处|依据|quotation|出典/.test(text) && c?.docs.length
      ? entries.find((x) => x.id === 'doc.verify')
      : undefined)
  return {
    input: (value: string, caret: number) => {
      if (c) {
        show(/^\s*\/goal\s/i.test(value) ? undefined : trigger(value, caret))
        type('')
        select(0)
      }
    },
    key,
    open,
    close,
    buttons: c && (
      <>
        <button
          className="cmd-start"
          title={tr('调用功能')}
          aria-label={tr('调用功能')}
          onClick={() => open('/')}
        >
          <Slash size={15} />
        </button>
        <button
          className="cmd-start"
          title={tr('选择引用')}
          aria-label={tr('选择引用')}
          onClick={() => open('@')}
        >
          <AtSign size={17} />
        </button>
      </>
    ),
    pins: c && !!(selected.length || suggestion) && (
      <div className="action-pins">
        {suggestion && !pins.includes(suggestion.id) && button(suggestion)}
        {selected.map(button)}
      </div>
    ),
    menu:
      c &&
      current &&
      createPortal(
        <div ref={panel} style={pos} className="action-pop" aria-label={tr('可用操作')} onKeyDown={key}>
          <div className="action-search">
            <Search size={16} />
            {current.start < 0 ? (
              <input
                autoFocus
                aria-label={tr('搜索操作')}
                placeholder={tr(current.kind === '@' ? '查找材料、成员、项目或连接' : '搜索功能或输入命令')}
                value={filter}
                onChange={(e) => {
                  type(e.target.value)
                  select(0)
                }}
              />
            ) : (
              <b>
                {current.kind}
                {current.term || tr('可用操作')}
              </b>
            )}
            <button onClick={close} aria-label={tr('关闭')}>
              <X size={16} />
            </button>
          </div>
          <div className="action-list">
            {matches.map((i, k) => (
              <div className="action-entry" data-selected={focus === k} key={i.id + ':' + k}>
                <button disabled={!!i.disabled} onClick={() => act(i)}>
                  <span>{i.title}</span>
                  <small>{i.disabled || i.info}</small>
                </button>
                {i.action?.contractVersion && (
                  <details className="action-menu-contract" onClick={(e) => e.stopPropagation()}>
                    <summary title={tr('完整动作契约')}>v{i.action.contractVersion}</summary>
                    <pre>{JSON.stringify(i.action, null, 2)}</pre>
                  </details>
                )}
                {!i.value && (
                  <button
                    title={tr(pins.includes(i.id) ? '取消固定' : '固定到输入框')}
                    aria-label={tr(pins.includes(i.id) ? '取消固定' : '固定到输入框') + ' ' + i.title}
                    onClick={() => pin(i.id)}
                  >
                    {pins.includes(i.id) ? <PinOff size={14} /> : <Pin size={14} />}
                  </button>
                )}
              </div>
            ))}
            {!matches.length && (
              <p>
                {actions.error ? err(actions.error) : tr(actions.isLoading ? '正在读取…' : '没有匹配的操作')}
              </p>
            )}
          </div>
        </div>,
        document.body,
      ),
  }
}
