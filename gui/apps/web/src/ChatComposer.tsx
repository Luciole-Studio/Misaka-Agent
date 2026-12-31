import { ListFilter, SlidersVertical, Trash2 } from 'lucide-react'
import type { ComponentProps } from 'react'
import type { Generation, Material, Mode, Session, Setup } from './api'
import { Composer, NextMessage } from './Composer'
import { QuickControls } from './GenerationControls'
import { GoalStatusBar } from './GoalStatusBar'
import type { Goal } from './goalHelpers'
import { tr } from './locale'

export interface ChatComposerProps {
  workspaceId: string
  canGoals: boolean
  canModelControls: boolean
  activeGoal?: Goal | null
  onOpenGoal: (goalId: string) => void
  notice: (message: string, warn?: boolean) => void
  active?: Session
  draftKey: string
  posting: boolean
  onStopReply?: ComponentProps<typeof NextMessage>['stop']
  onSteerReply?: ComponentProps<typeof NextMessage>['steer']
  onAutoSend?: (queued: string) => void
  canMoveQueued: boolean
  onMoveQueued: (next: string) => void
  commands?: ComponentProps<typeof Composer>['commands']
  history?: string[]
  text: string
  setText: (next: string) => void
  selectedMode: Mode
  onSelectMode: (next: Mode) => void
  selection: Material[]
  onRemoveMaterial: (id: string) => void
  onSend: () => void
  onUpload: () => void
  onFilePaste: (files: File[]) => void
  onLibrary: () => void
  onSettings: () => void
  setup: Setup
  once: Generation
  onChangeOnce: (options: Generation) => void
  busy: boolean
  uploading: boolean
  awaitingReceipt: boolean
  resuming: boolean
  onSession: boolean
  live: boolean
  demo: boolean
  onOpenMethods: () => void
  onOpenContext: () => void
  onClearDraft: () => void
}

export function ChatComposer({
  workspaceId,
  canGoals,
  canModelControls,
  activeGoal,
  onOpenGoal,
  notice,
  active,
  draftKey,
  posting,
  onStopReply,
  onSteerReply,
  onAutoSend,
  canMoveQueued,
  onMoveQueued,
  commands,
  history,
  text,
  setText,
  selectedMode,
  onSelectMode,
  selection,
  onRemoveMaterial,
  onSend,
  onUpload,
  onFilePaste,
  onLibrary,
  onSettings,
  setup,
  once,
  onChangeOnce,
  busy,
  uploading,
  awaitingReceipt,
  resuming,
  onSession,
  live,
  demo,
  onOpenMethods,
  onOpenContext,
  onClearDraft,
}: ChatComposerProps) {
  return (
    <>
      {workspaceId && canGoals && (
        <GoalStatusBar w={workspaceId} goal={activeGoal} onOpen={onOpenGoal} notice={notice} />
      )}
      {active && (
        <NextMessage
          key={draftKey}
          slot={'queue:' + workspaceId + ':session:' + active.id}
          working={posting}
          stop={onStopReply}
          steer={onSteerReply}
          autoSend={onAutoSend}
          canMove={canMoveQueued}
          move={onMoveQueued}
        />
      )}
      {!posting && (
        <>
          <Composer
            key={draftKey}
            commands={commands}
            history={history}
            text={text}
            setText={setText}
            mode={selectedMode}
            setMode={onSelectMode}
            docs={selection}
            onRemove={onRemoveMaterial}
            onSend={onSend}
            onUpload={onUpload}
            onFilePaste={onFilePaste}
            onLibrary={onLibrary}
            onSettings={onSettings}
            model={setup.configured ? setup.model : ''}
            busy={busy || uploading}
            readOnly={resuming || awaitingReceipt || !!(onSession && !active)}
            compact={onSession}
            disabled={resuming || awaitingReceipt || !!(onSession && !active) || !live}
            extraBar={
              !demo ? (
                <>
                  {selectedMode === 'input' && canModelControls && (
                    <QuickControls setup={setup} value={once} onChange={onChangeOnce} />
                  )}
                  <button
                    type="button"
                    className="mode"
                    disabled={busy || awaitingReceipt || resuming}
                    onClick={onOpenMethods}
                    title={tr('技能与方法')}
                  >
                    <ListFilter size={15} />
                    <span>{tr('技能与方法')}</span>
                  </button>
                  {active && (
                    <button
                      type="button"
                      className="icon"
                      onClick={onOpenContext}
                      title={tr('上下文与费用')}
                      aria-label={tr('上下文与费用')}
                    >
                      <SlidersVertical size={15} />
                    </button>
                  )}
                  {text && !awaitingReceipt && !busy && (
                    <button
                      type="button"
                      className="icon"
                      onClick={onClearDraft}
                      title={tr('清空草稿')}
                      aria-label={tr('清空草稿')}
                    >
                      <Trash2 size={15} />
                    </button>
                  )}
                </>
              ) : undefined
            }
          />
        </>
      )}
    </>
  )
}
