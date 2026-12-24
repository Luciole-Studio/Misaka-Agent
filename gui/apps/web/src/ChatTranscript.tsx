import type { ReactNode, RefObject } from 'react'
import { ArrowRight, Clipboard, Compass, FileText, Pause, Play, UserRound } from 'lucide-react'
import type { ContextUsage, Interaction, Material, Message, Session } from './api'
import { err, paths, refresh } from './api'
import { MisakaLogo } from './community/MisakaLogo'
import { examples } from './examples'
import { UsageLine } from './GenerationControls'
import { tr } from './locale'
import { Alert, AskCard } from './Panels'
import { RichText } from './RichText'

export interface ChatTranscriptProps {
  scrollRef: RefObject<HTMLDivElement | null>
  multi: boolean
  inExample: boolean
  sampleIndex: number
  onSession: boolean
  sessionError: unknown
  messages: Message[]
  docs: Material[]
  posting: boolean
  active?: Session
  asks: Interaction[]
  focusedId: string
  workspaceId: string
  picked: string[]
  resume: string
  onRead: (source: string, page: number) => void
  onCopy: (text: string) => void
  renderBranchAction: (message: Message, index: number) => ReactNode
  onCommand: (session: Session, action: string) => Promise<void>
  onNotice: (text: string, bad?: boolean) => void
  onConfirmResume: () => void
  sampleId: (sampleIndex: number, docIndex: number) => string
}

export function ChatTranscript({
  scrollRef,
  multi,
  inExample,
  sampleIndex,
  onSession,
  sessionError,
  messages,
  docs,
  posting,
  active,
  asks,
  focusedId,
  workspaceId,
  picked,
  resume,
  onRead,
  onCopy,
  renderBranchAction,
  onCommand,
  onNotice,
  onConfirmResume,
  sampleId,
}: ChatTranscriptProps) {
  return (
    <div
      className={multi ? 'tile-grid scroll' : 'scroll thread'}
      role={multi ? 'region' : undefined}
      aria-label={multi ? tr('多窗对照') : undefined}
      ref={scrollRef}
    >
      <article className={multi ? 'tile analysis prose' : 'prose'}>
        {inExample && (
          <div className="section-kicker">
            <Compass size={16} />
            {tr('示例研究 · 虚构材料')}
          </div>
        )}
        {onSession && !!sessionError && <Alert text={err(sessionError)} />}
        {messages.map((m, i) =>
          m.role === 'user' ? (
            <div key={i} id={'chat-message-' + i} tabIndex={-1} className="question">
              <span>
                <small className="sender">
                  <UserRound />
                  {tr('你')}
                </small>
                {m.text}
              </span>
              {m.sourceIds?.map((d) => (
                <button className="file-chip" key={d} onClick={() => onRead(d, 1)}>
                  <FileText size={14} />
                  {docs.find((x) => x.id === d)?.name || tr('材料')}
                </button>
              ))}
              {renderBranchAction(m, i)}
            </div>
          ) : (
            <div className="answer" id={'chat-message-' + i} tabIndex={-1} key={i}>
              <div className="signature">
                <MisakaLogo size={22} />
                Misaka Agent {m.mode === 'extract' && <small>{tr('本地检索 · 原文摘录')}</small>}
              </div>
              <RichText text={m.text} sources={m.sourceIds} onRead={onRead} />
              {(m as { contextUsage?: ContextUsage[] }).contextUsage?.map((value, n) => (
                <UsageLine key={n} value={value} />
              ))}
              <button
                className="icon copy"
                title={tr('复制内容')}
                aria-label={tr('复制内容')}
                onClick={() => onCopy(m.text)}
              >
                <Clipboard />
              </button>
              {renderBranchAction(m, i)}
            </div>
          ),
        )}
        {posting && (
          <div className="answer">
            <div className="signature">
              <MisakaLogo size={22} />
              Misaka Agent
              <small>
                {active?.stopping
                  ? tr('正在停止')
                  : active?.state === 'paused'
                    ? tr('已请求暂停')
                    : asks.some((a) => a.sessionId === active?.id)
                      ? tr('等你回答')
                      : active?.preview
                        ? tr('正在回答…')
                        : tr('正在处理…')}
              </small>
              {active &&
                ['pause', 'resume']
                  .filter((a) => active.allowedActions.includes(a))
                  .map((a) => (
                    <button
                      className="secondary"
                      key={a}
                      onClick={() => void onCommand(active, a).catch((e) => onNotice(err(e), true))}
                    >
                      {a === 'pause' ? <Pause /> : <Play />}
                      {a === 'pause' ? tr('暂停') : tr('继续')}
                    </button>
                  ))}
            </div>
            <RichText text={active?.preview || ''} sources={picked} onRead={onRead} />
          </div>
        )}
        {active?.error && <Alert text={active.error} />}
        {asks
          .filter((a) => a.sessionId === focusedId)
          .map((a) => (
            <AskCard
              key={a.id}
              item={a}
              done={() => void refresh(paths.questions(workspaceId), paths.session(focusedId))}
              notice={onNotice}
            />
          ))}
        {resume && (
          <div className="ask">
            {tr('上次请求的结果待核对。')}
            <button className="secondary" onClick={onConfirmResume}>
              {tr('我已核对')}
            </button>
          </div>
        )}
      </article>
      {multi &&
        inExample &&
        examples[sampleIndex].docs.map((d, i) => (
          <article className="tile excerpt" key={d.name}>
            <div className="tile-head">
              <FileText />
              {d.name}
              <div className="grow" />
              <span>{tr('第 {page} 页').replace('{page}', String(d.page))}</span>
            </div>
            <blockquote>{d.text}</blockquote>
            <button className="text-btn" onClick={() => onRead(sampleId(sampleIndex, i), d.page)}>
              {tr('查看原文')}
              <ArrowRight />
            </button>
          </article>
        ))}
    </div>
  )
}
