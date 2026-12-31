import { useState } from 'react'
import { Bundles } from './Bundles'
import { SkillPicker, type MethodChoice } from './Marketplace'
import { Methods } from './Workbench'
import type { Message, Mode } from './api'
import { tr, useLocale } from './locale'

export type SkillAttachTab = 'skills' | 'prompts' | 'bundles'

export interface SkillAttachPopoverProps {
  initialTab?: SkillAttachTab
  workspaceId: string
  selectedMethods: MethodChoice[]
  recentMessages: Message[]
  mode: Mode
  canPlan: boolean
  canMarket: boolean
  inline?: boolean
  onChooseSkill: (method: MethodChoice, needsResearch: boolean) => void
  onUseBundle: (methods: MethodChoice[]) => void
  onAppendPrompt: (prompt: string) => void
  onOpenMarket: () => void
  onClose: () => void
}

export function SkillAttachPopover({
  initialTab = 'skills',
  workspaceId,
  selectedMethods,
  recentMessages,
  mode,
  canPlan,
  canMarket,
  inline = false,
  onChooseSkill,
  onUseBundle,
  onAppendPrompt,
  onOpenMarket,
  onClose,
}: SkillAttachPopoverProps) {
  useLocale()
  const [tab, setTab] = useState<SkillAttachTab>(
    !workspaceId && initialTab !== 'prompts' ? 'prompts' : initialTab,
  )

  return (
    <div className="skill-attach-wrapper drawer-stack">
      <div
        role="tablist"
        aria-label={tr('技能与方法')}
        style={
          inline
            ? {
                display: 'flex',
                gap: 4,
                padding: 3,
                borderRadius: 9,
                background: 'var(--surface-1)',
                border: '1px solid var(--hairline)',
                marginBottom: 8,
              }
            : {
                position: 'fixed',
                top: 14,
                left: '50%',
                transform: 'translateX(-50%)',
                zIndex: 120,
                display: 'flex',
                gap: 4,
                padding: 3,
                borderRadius: 9,
                background: 'var(--surface-1)',
                border: '1px solid var(--rim)',
              }
        }
      >
        {workspaceId && (
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'skills'}
            className={tab === 'skills' ? 'secondary' : 'text-btn'}
            style={{ padding: '4px 10px', fontSize: 12.5 }}
            onClick={() => setTab('skills')}
          >
            {tr('已启用技能')}
          </button>
        )}
        <button
          type="button"
          role="tab"
          aria-selected={tab === 'prompts'}
          className={tab === 'prompts' ? 'secondary' : 'text-btn'}
          style={{ padding: '4px 10px', fontSize: 12.5 }}
          onClick={() => setTab('prompts')}
        >
          {tr('常用提问模板')}
        </button>
        {workspaceId && (
          <button
            type="button"
            role="tab"
            aria-selected={tab === 'bundles'}
            className={tab === 'bundles' ? 'secondary' : 'text-btn'}
            style={{ padding: '4px 10px', fontSize: 12.5 }}
            onClick={() => setTab('bundles')}
          >
            {tr('方法组合')}
          </button>
        )}
      </div>
      {tab === 'skills' && workspaceId ? (
        <SkillPicker
          w={workspaceId}
          initial={selectedMethods}
          onChoose={onChooseSkill}
          close={onClose}
          inline={inline}
        />
      ) : tab === 'bundles' && workspaceId ? (
        <Bundles
          w={workspaceId}
          initial={selectedMethods}
          use={onUseBundle}
          market={() => {
            onClose()
            if (canMarket) onOpenMarket()
          }}
          close={onClose}
          inline={inline}
        />
      ) : (
        <Methods
          close={onClose}
          append={onAppendPrompt}
          recent={recentMessages}
          mode={mode}
          canPlan={canPlan}
          inline={inline}
        />
      )}
    </div>
  )
}
