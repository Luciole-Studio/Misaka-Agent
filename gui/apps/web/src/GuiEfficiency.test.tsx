// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { createRef } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ChatTranscript } from './ChatTranscript'
import { chooseLanguage } from './locale'
import type { Session } from './api'

afterEach(cleanup)

const baseSession: Session = {
  id: 'sess-1',
  workspaceId: 'ws-1',
  title: '测试会话',
  ownerInstanceId: 'inst-1',
  revision: 1,
  state: 'idle',
  allowedActions: ['input', 'extract'],
  messages: [],
  error: 'HTTP 429 Too Many Requests',
}

describe('PR-D ChatTranscript error retry and regenerate', () => {
  it('renders friendly error copy, retry button, and context action for active.error', () => {
    chooseLanguage('zh-CN')
    const onRetryLast = vi.fn()
    const onOpenSettings = vi.fn()
    render(
      <ChatTranscript
        scrollRef={createRef()}
        multi={false}
        inExample={false}
        sampleIndex={0}
        onSession
        sessionError={null}
        messages={[
          { role: 'user', text: '总结第一章' },
          { role: 'assistant', text: '旧回答' },
        ]}
        docs={[]}
        posting={false}
        active={baseSession}
        asks={[]}
        focusedId="sess-1"
        workspaceId="ws-1"
        picked={[]}
        resume=""
        onRead={vi.fn()}
        onCopy={vi.fn()}
        renderBranchAction={() => null}
        onCommand={vi.fn(async () => undefined)}
        onNotice={vi.fn()}
        onNoticeError={vi.fn()}
        onRetryLast={onRetryLast}
        onRegenerateLast={vi.fn()}
        onOpenSettings={onOpenSettings}
        onConfirmResume={vi.fn()}
        sampleId={() => 'ex-0'}
      />,
    )

    expect(screen.getByText(/频率限制（429）/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /重试上一条/ }))
    expect(onRetryLast).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: /打开模型设置/ }))
    expect(onOpenSettings).toHaveBeenCalledTimes(1)
  })

  it('shows regenerate only on the latest assistant message when idle, and hides while posting', () => {
    chooseLanguage('zh-CN')
    const onRegenerateLast = vi.fn()
    const { rerender } = render(
      <ChatTranscript
        scrollRef={createRef()}
        multi={false}
        inExample={false}
        sampleIndex={0}
        onSession
        sessionError={null}
        messages={[
          { role: 'user', text: '问题一' },
          { role: 'assistant', text: '回答一' },
          { role: 'user', text: '问题二' },
          { role: 'assistant', text: '回答二' },
        ]}
        docs={[]}
        posting={false}
        active={{ ...baseSession, error: undefined }}
        asks={[]}
        focusedId="sess-1"
        workspaceId="ws-1"
        picked={[]}
        resume=""
        onRead={vi.fn()}
        onCopy={vi.fn()}
        renderBranchAction={() => null}
        onCommand={vi.fn(async () => undefined)}
        onNotice={vi.fn()}
        onNoticeError={vi.fn()}
        onRegenerateLast={onRegenerateLast}
        onConfirmResume={vi.fn()}
        sampleId={() => 'ex-0'}
      />,
    )

    const regenButtons = screen.getAllByRole('button', { name: '重新生成' })
    expect(regenButtons).toHaveLength(1)
    fireEvent.click(regenButtons[0])
    expect(onRegenerateLast).toHaveBeenCalledTimes(1)

    rerender(
      <ChatTranscript
        scrollRef={createRef()}
        multi={false}
        inExample={false}
        sampleIndex={0}
        onSession
        sessionError={null}
        messages={[
          { role: 'user', text: '问题一' },
          { role: 'assistant', text: '回答一' },
        ]}
        docs={[]}
        posting={true}
        active={{ ...baseSession, error: undefined }}
        asks={[]}
        focusedId="sess-1"
        workspaceId="ws-1"
        picked={[]}
        resume=""
        onRead={vi.fn()}
        onCopy={vi.fn()}
        renderBranchAction={() => null}
        onCommand={vi.fn(async () => undefined)}
        onNotice={vi.fn()}
        onNoticeError={vi.fn()}
        onRegenerateLast={onRegenerateLast}
        onConfirmResume={vi.fn()}
        sampleId={() => 'ex-0'}
      />,
    )
    expect(screen.queryByRole('button', { name: '重新生成' })).toBeNull()
  })

  it('hides regenerate when latest turn is an unanswered user message or in example mode', () => {
    chooseLanguage('zh-CN')
    const { rerender } = render(
      <ChatTranscript
        scrollRef={createRef()}
        multi={false}
        inExample={false}
        sampleIndex={0}
        onSession
        sessionError={null}
        messages={[
          { role: 'user', text: '问题一' },
          { role: 'assistant', text: '回答一' },
          { role: 'user', text: '失败的新问题' },
        ]}
        docs={[]}
        posting={false}
        active={baseSession}
        asks={[]}
        focusedId="sess-1"
        workspaceId="ws-1"
        picked={[]}
        resume=""
        onRead={vi.fn()}
        onCopy={vi.fn()}
        renderBranchAction={() => null}
        onCommand={vi.fn(async () => undefined)}
        onNotice={vi.fn()}
        onNoticeError={vi.fn()}
        onRetryLast={vi.fn()}
        onRegenerateLast={vi.fn()}
        onConfirmResume={vi.fn()}
        sampleId={() => 'ex-0'}
      />,
    )
    expect(screen.queryByRole('button', { name: '重新生成' })).toBeNull()
    expect(screen.getByRole('button', { name: /重试上一条/ })).toBeTruthy()

    rerender(
      <ChatTranscript
        scrollRef={createRef()}
        multi={false}
        inExample={true}
        sampleIndex={0}
        onSession={false}
        sessionError={null}
        messages={[
          { role: 'user', text: '问题一' },
          { role: 'assistant', text: '回答一' },
        ]}
        docs={[]}
        posting={false}
        active={undefined}
        asks={[]}
        focusedId=""
        workspaceId="ws-1"
        picked={[]}
        resume=""
        onRead={vi.fn()}
        onCopy={vi.fn()}
        renderBranchAction={() => null}
        onCommand={vi.fn(async () => undefined)}
        onNotice={vi.fn()}
        onNoticeError={vi.fn()}
        onRegenerateLast={vi.fn()}
        onConfirmResume={vi.fn()}
        sampleId={() => 'ex-0'}
      />,
    )
    expect(screen.queryByRole('button', { name: '重新生成' })).toBeNull()
  })
})
