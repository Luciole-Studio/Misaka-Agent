import { useCommandMenu, type Commands } from './CommandMenu'
import { tr, useLocale } from './locale'
import { useRef, useState, useEffect, type ReactNode } from 'react'
import {
  ArrowUp,
  ChevronDown,
  FilePlus2,
  FileText,
  LibraryBig,
  MessagesSquare,
  ScanSearch,
  Square,
  Network,
  X,
  Plus,
  Check,
  PencilLine,
  Clock3,
} from 'lucide-react'
import { ModelLayers } from './NavigationIcons'
import { type Material, type Mode } from './api'
import { credentialInDraft, getState, writeState } from './recovery'
export const isSend = (key: string, composing: boolean, shift: boolean, keyCode: number, modified = false) =>
  key === 'Enter' &&
  !composing &&
  !shift &&
  keyCode !== 229 &&
  (modified || document.documentElement.dataset.sendKey !== 'modified')
export const modes = {
  extract: { title: () => tr('本地检索'), icon: ScanSearch, info: () => tr('查找原文，无需模型') },
  input: { title: () => tr('对话'), icon: MessagesSquare, info: () => tr('结合材料提问和写作') },
  research: { title: () => tr('新建研究'), icon: Network, info: () => tr('选择范围与用量，先看计划') },
}
type Props = {
  commands?: Commands
  history?: string[]
  text: string
  setText: (t: string) => void
  mode: Mode
  setMode: (m: Mode) => void
  docs: Material[]
  onRemove: (id: string) => void
  onSend: () => void
  onUpload: () => void
  onLibrary: () => void
  onSettings: () => void
  model: string
  busy: boolean
  readOnly?: boolean
  compact?: boolean
  disabled?: boolean
  onFilePaste?: (files: File[]) => void
  extraBar?: ReactNode
}
export function Composer(p: Props) {
  useLocale()
  const { mode, docs, text } = p
  const browsing = useRef<{ index: number; draft: string; current: string } | undefined>(undefined)
  const area = useRef<HTMLTextAreaElement>(null),
    bar = useRef<HTMLDivElement>(null)
  const [menu, setMenu] = useState<'mode' | 'attach' | null>(null)
  useEffect(() => {
    if (!menu) return
    const out = (e: Event) => {
      if (!bar.current?.contains(e.target as Node)) setMenu(null)
    }
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setMenu(null)
    }
    document.addEventListener('pointerdown', out)
    document.addEventListener('keydown', key)
    return () => {
      document.removeEventListener('pointerdown', out)
      document.removeEventListener('keydown', key)
    }
  }, [menu])
  useEffect(() => {
    const a = area.current
    if (a) {
      a.style.height = '0'
      a.style.height = Math.min(a.scrollHeight, 180) + 'px'
    }
  }, [text])
  const command = useCommandMenu(p.commands, area, text)
  const config = p.commands
  const Icon = modes[mode].icon
  return (
    <div
      className={'composer' + (p.compact ? ' compact' : '')}
      onClick={(e) => {
        if (e.target === e.currentTarget) area.current?.focus()
      }}
    >
      {docs.length > 0 && (
        <div className="chips">
          {docs.map((d) => (
            <span className="file-chip" key={d.id}>
              <FileText size={14} />
              <span>{d.name}</span>
              <button
                aria-label={tr('取消选择 {name}').replace('{name}', d.name)}
                onClick={() => p.onRemove(d.id)}
              >
                <X size={13} />
              </button>
            </span>
          ))}
        </div>
      )}
      {command.menu}
      {config && (
        <div className="action-choices">
          {config.methods.map((m) => (
            <button
              key={m.id}
              onClick={() =>
                config.onSelect({ id: 'method', title: m.title || m.id, info: '', method: m }, text)
              }
            >
              {m.title} ×
            </button>
          ))}
          {config.members.map((name) => (
            <button
              key={name}
              onClick={() => config.onSelect({ id: 'member', title: name, info: '', value: name }, text)}
            >
              @{name} ×
            </button>
          ))}
          {config.deep && (
            <button onClick={() => config.onSelect({ id: 'research', title: '', info: '' }, text)}>
              {tr('深度研究')} ×
            </button>
          )}
        </div>
      )}
      <textarea
        readOnly={p.busy || p.readOnly}
        maxLength={32000}
        aria-label={tr('研究问题')}
        ref={area}
        value={text}
        rows={1}
        placeholder={
          mode === 'research'
            ? tr('描述你的研究问题、范围和预期成果…')
            : mode === 'extract'
              ? tr('输入关键词查找原文，或把文献拖到这里…')
              : tr('向 Misaka-Agent 提问或描述任务…')
        }
        onChange={(e) => {
          p.setText(e.target.value)
          command.input(e.target.value, e.target.selectionStart)
        }}
        onCompositionEnd={(e) => command.input(e.currentTarget.value, e.currentTarget.selectionStart)}
        onClick={() => command.close()}
        onPaste={(e) => {
          if (!p.onFilePaste || !e.clipboardData.files.length) return
          e.preventDefault()
          p.onFilePaste(Array.from(e.clipboardData.files))
        }}
        onKeyDown={(e) => {
          if (command.key(e)) return
          if (
            e.altKey &&
            ['ArrowUp', 'ArrowDown'].includes(e.key) &&
            !e.nativeEvent.isComposing &&
            !p.readOnly &&
            p.history?.length
          ) {
            e.preventDefault()
            const cursor =
              browsing.current?.current === text
                ? browsing.current
                : { index: p.history.length, draft: text, current: text }
            cursor.index = Math.max(
              0,
              Math.min(p.history.length, cursor.index + (e.key === 'ArrowUp' ? -1 : 1)),
            )
            cursor.current = p.history[cursor.index] ?? cursor.draft
            browsing.current = cursor
            p.setText(cursor.current)
            return
          }
          if (isSend(e.key, e.nativeEvent.isComposing, e.shiftKey, e.keyCode, e.ctrlKey || e.metaKey)) {
            e.preventDefault()
            if (text.trim() && !p.busy && !p.readOnly && !p.disabled) p.onSend()
          }
        }}
      />
      <div className="composer-bar" ref={bar}>
        <div className="menu-anchor">
          <button
            className="attach"
            aria-label={tr('添加材料')}
            title={tr('添加材料')}
            onClick={() => setMenu(menu === 'attach' ? null : 'attach')}
          >
            <Plus size={19} />
          </button>
          {menu === 'attach' && (
            <div className="pop up">
              {config && (
                <button
                  onClick={() => {
                    setMenu(null)
                    command.open('/')
                  }}
                >
                  {tr('调用功能')}
                </button>
              )}
              {config && (
                <button
                  onClick={() => {
                    setMenu(null)
                    config.onSelect({ id: 'connections', title: '', info: '' }, text)
                  }}
                >
                  {tr('资料连接')}
                </button>
              )}
              <button
                onClick={() => {
                  setMenu(null)
                  p.onUpload()
                }}
              >
                <FilePlus2 />
                {tr('从电脑导入')}
              </button>
              <button
                onClick={() => {
                  setMenu(null)
                  p.onLibrary()
                }}
              >
                <LibraryBig />
                {tr('从材料库选择')}
              </button>
            </div>
          )}
        </div>

        <div className="menu-anchor">
          <button
            aria-label={tr('切换模式')}
            aria-expanded={menu === 'mode'}
            className={'mode ' + mode}
            onClick={() => setMenu(menu === 'mode' ? null : 'mode')}
          >
            <Icon size={16} />
            {modes[mode].title()}
            <ChevronDown size={13} />
          </button>
          {menu === 'mode' && (
            <div className={'pop modes ' + (p.compact ? 'up' : '')}>
              {(Object.keys(modes) as Mode[]).map((m) => {
                const I = modes[m].icon
                return (
                  <button
                    key={m}
                    aria-label={modes[m].title()}
                    aria-pressed={m === mode}
                    onClick={() => {
                      setMenu(null)
                      p.setMode(m)
                      area.current?.focus()
                    }}
                  >
                    <I />
                    <span>
                      {modes[m].title()}
                      <small>{modes[m].info()}</small>
                    </span>
                    {mode === m && <Check size={15} />}
                  </button>
                )
              })}
            </div>
          )}
        </div>
        {command.buttons}
        {p.extraBar}
        <div className="grow" />
        <button
          className="model"
          title={p.model || tr('连接模型后可使用对话和深入研究')}
          onClick={p.onSettings}
        >
          <ModelLayers />
          <span>{p.model || tr('选择模型')}</span>
          <ChevronDown size={13} />
        </button>
        <button
          className="send"
          aria-label={tr('发送')}
          title={
            document.documentElement.dataset.sendKey === 'modified'
              ? tr('发送 (Ctrl / ⌘ + Enter)')
              : tr('发送 (Enter)')
          }
          onClick={p.onSend}
          disabled={p.disabled || p.readOnly || p.busy || !text.trim()}
        >
          <ArrowUp size={18} strokeWidth={2.4} />
        </button>
      </div>
      {command.pins}
    </div>
  )
}

// The service accepts a single turn. Never reuse its pending receipt or draft
// slot for a follow-up, and never send the follow-up when the writer changes.
export function NextMessage({
  slot,
  working,
  stop,
  steer,
  autoSend,
  canMove,
  move,
}: {
  slot: string
  working: boolean
  stop?: () => void
  steer?: (text: string) => void
  autoSend?: (text: string) => void
  canMove: boolean
  move: (text: string) => void
}) {
  useLocale()
  const [text, set] = useState(() => getState(slot))
  const [parked, park] = useState(() => !!text)
  const prevWorking = useRef(working)
  const sensitive = credentialInDraft(text)
  const area = useRef<HTMLTextAreaElement>(null)
  function change(next: string) {
    set(next)
    writeState(slot, next)
    if (!next) park(false)
  }
  function edit() {
    park(false)
    requestAnimationFrame(() => area.current?.focus())
  }
  useEffect(() => {
    const justFinished = prevWorking.current && !working
    prevWorking.current = working
    if (justFinished && parked && text.trim() && !sensitive && canMove && autoSend) {
      const queued = text.trim()
      change('')
      autoSend(queued)
    }
  }, [working, parked, text, sensitive, canMove, autoSend])
  if (!working && !text) return null
  return (
    <section
      className={'composer compact next-message' + (working ? '' : ' ready')}
      aria-label={tr('本机待发消息')}
    >
      {parked || !working ? (
        <p className="held-text">{text}</p>
      ) : (
        <textarea
          ref={area}
          aria-label={tr('下一条消息')}
          maxLength={32000}
          rows={2}
          placeholder={
            steer
              ? tr('输入补充或纠偏内容：回车排到下一条自动发送，或点“直接插话”立即介入…')
              : tr('先写下一条，回车后将在本轮回答结束时自动发送…')
          }
          value={text}
          onChange={(e) => change(e.target.value)}
          onKeyDown={(e) => {
            if (isSend(e.key, e.nativeEvent.isComposing, e.shiftKey, e.keyCode, e.ctrlKey || e.metaKey)) {
              e.preventDefault()
              if (text.trim() && !sensitive) park(true)
            }
          }}
        />
      )}
      <div className="row">
        <span className="queue-label">
          <Clock3 size={15} />
          {sensitive
            ? tr('可能含有密钥，未保存')
            : !working && !canMove
              ? tr('请先处理输入框中的草稿')
              : parked && working
                ? autoSend
                  ? tr('已排队 · 回答结束后自动发送')
                  : tr('本机待发 · 不会自动发送')
                : !working
                  ? tr('本机待发 · 可随时发送或移除')
                  : steer
                    ? tr('可直接插话介入当前轮次，或排到下一条自动发送')
                    : tr('排到下一条后，将在回答结束时自动发送')}
        </span>
        <div className="grow" />
        {text && (
          <button className="text-btn" onClick={() => change('')}>
            {tr('移除')}
          </button>
        )}
        {working ? (
          <>
            {steer && text.trim() && !sensitive && (
              <button
                className="secondary"
                onClick={() => {
                  const message = text.trim()
                  change('')
                  steer(message)
                }}
              >
                {tr('直接插话')}
              </button>
            )}
            {parked ? (
              <button className="secondary" onClick={edit}>
                <PencilLine />
                {tr('编辑')}
              </button>
            ) : (
              <button className="secondary" disabled={!text.trim() || sensitive} onClick={() => park(true)}>
                {tr('排到下一条')}
              </button>
            )}
            <button
              className="send"
              title={tr('仅停止当前回答')}
              aria-label={tr('停止回答')}
              onClick={stop}
              disabled={!stop}
            >
              <Square size={15} fill="currentColor" />
            </button>
          </>
        ) : (
          <button
            className="secondary"
            disabled={!canMove}
            onClick={() => {
              move(text)
              change('')
            }}
          >
            {tr('放入输入框')}
          </button>
        )}
      </div>
    </section>
  )
}
