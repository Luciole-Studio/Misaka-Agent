// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { createRef } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ChatTranscript } from './ChatTranscript'
import { chooseLanguage } from './locale'
import type { Session } from './api'
import { ShortcutsModal } from './ShortcutsModal'
import { useAppShortcuts } from './useAppShortcuts'
import { formatDoctorSummary } from './SettingsCenter'
import { currentThemeMode, toggleThemeMode } from './Appearance'
import { skinOptions } from './Skin'
import { writeState } from './recovery'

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

describe('PR-G GUI efficiency enhancements', () => {
  it('shows scroll-to-bottom button when scrolled up and scrolls down on click', () => {
    chooseLanguage('zh-CN')
    const scrollRef = createRef<HTMLDivElement>()
    render(
      <ChatTranscript
        scrollRef={scrollRef}
        multi={false}
        inExample={false}
        sampleIndex={0}
        onSession
        sessionError={null}
        messages={[
          { role: 'user', text: '长对话第一问' },
          { role: 'assistant', text: '长对话回答' },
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
        onConfirmResume={vi.fn()}
        sampleId={() => 'ex-0'}
      />,
    )

    expect(screen.queryByRole('button', { name: '回到底部' })).toBeNull()
    const el = scrollRef.current!
    Object.defineProperty(el, 'scrollHeight', { value: 2000, configurable: true })
    Object.defineProperty(el, 'clientHeight', { value: 600, configurable: true })
    Object.defineProperty(el, 'scrollTop', { value: 400, writable: true, configurable: true })
    const scrollToSpy = vi.fn()
    el.scrollTo = scrollToSpy

    fireEvent.scroll(el)
    const btn = screen.getByRole('button', { name: '回到底部' })
    fireEvent.click(btn)
    expect(scrollToSpy).toHaveBeenCalledWith({ top: 2000, behavior: 'smooth' })
    expect(screen.queryByRole('button', { name: '回到底部' })).toBeNull()
  })

  it('fills composer with historical user question on reuse button click, hidden in example mode', () => {
    chooseLanguage('zh-CN')
    const onReuseQuestion = vi.fn()
    const { rerender } = render(
      <ChatTranscript
        scrollRef={createRef()}
        multi={false}
        inExample={false}
        sampleIndex={0}
        onSession
        sessionError={null}
        messages={[
          { role: 'user', text: '请帮我核对第三章结论' },
          { role: 'assistant', text: '好的，已完成核对。' },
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
        onReuseQuestion={onReuseQuestion}
        onConfirmResume={vi.fn()}
        sampleId={() => 'ex-0'}
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: '回填提问' }))
    expect(onReuseQuestion).toHaveBeenCalledWith('请帮我核对第三章结论')

    rerender(
      <ChatTranscript
        scrollRef={createRef()}
        multi={false}
        inExample={true}
        sampleIndex={0}
        onSession={false}
        sessionError={null}
        messages={[{ role: 'user', text: '示例提问' }]}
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
        onReuseQuestion={onReuseQuestion}
        onConfirmResume={vi.fn()}
        sampleId={() => 'ex-0'}
      />,
    )
    expect(screen.queryByRole('button', { name: '回填提问' })).toBeNull()
  })

  it('triggers shortcuts modal on Ctrl+? and renders all global shortcuts', () => {
    chooseLanguage('zh-CN')
    const origShowModal = HTMLDialogElement.prototype.showModal
    const origClose = HTMLDialogElement.prototype.close
    HTMLDialogElement.prototype.showModal = function () {
      this.open = true
    }
    HTMLDialogElement.prototype.close = function () {
      this.open = false
    }
    const onOpenShortcuts = vi.fn()
    const onClose = vi.fn()
    function Harness() {
      useAppShortcuts({
        modal: null,
        demo: false,
        canGoals: true,
        onCloseNav: vi.fn(),
        onOpenSearch: vi.fn(),
        onOpenLibrary: vi.fn(),
        onNewSession: vi.fn(),
        onOpenGoals: vi.fn(),
        onOpenSettings: vi.fn(),
        onToggleSidebar: vi.fn(),
        onOpenShortcuts,
      })
      return <ShortcutsModal onClose={onClose} />
    }

    try {
      const view = render(<Harness />)
      fireEvent.keyDown(window, { key: '?', ctrlKey: true, shiftKey: true })
      expect(onOpenShortcuts).toHaveBeenCalledTimes(1)
      expect(screen.getByText('快捷键速查')).toBeTruthy()
      expect(screen.getByText('打开快捷键速查')).toBeTruthy()
      fireEvent.click(screen.getByRole('button', { name: '知道了' }))
      expect(onClose).toHaveBeenCalledTimes(1)
      view.unmount()
    } finally {
      HTMLDialogElement.prototype.showModal = origShowModal
      HTMLDialogElement.prototype.close = origClose
    }
  })

  it('formats sanitized doctor summary markdown with status tags and hints', () => {
    const text = formatDoctorSummary(
      {
        ok: false,
        online: false,
        platform: 'Windows',
        python: '3.12.4',
        version: '0.19.37',
        counts: { ok: 3, warn: 1, fail: 1 },
        checks: [
          { id: 'env', label: '运行环境', status: 'ok', summary: 'Python 3.12' },
          { id: 'pdf', label: 'PDF 工具链', status: 'warn', summary: '缺少 OCR', fix: '安装 Tesseract' },
          { id: 'model', label: '模型凭据', status: 'fail', summary: '未配置默认模型' },
        ],
      },
      { desktop: true, availableProviders: 2, modelReady: false },
    )
    expect(text).toContain('### Misaka Diagnostics Summary (v0.19.37)')
    expect(text).toContain('Environment: Desktop (Windows, Python 3.12.4) | Providers: 2 | Model ready: no')
    expect(text).toContain('3 ok, 1 warn, 1 fail')
    expect(text).toContain('[OK] env (运行环境): Python 3.12')
    expect(text).toContain('[WARN] pdf (PDF 工具链): 缺少 OCR (Hint: 安装 Tesseract)')
    expect(text).toContain('[FAIL] model (模型凭据): 未配置默认模型')
  })

  it('toggles dark/light theme mode and disables auto-skin override', () => {
    localStorage.clear()
    writeState('misaka:skin', JSON.stringify({ auto: true }))
    expect(skinOptions().auto).toBe(true)
    const initial = currentThemeMode()
    const next = toggleThemeMode()
    expect(next).toBe(initial === 'dark' ? 'light' : 'dark')
    expect(skinOptions().auto).toBe(false)
    expect(currentThemeMode()).toBe(next)
    expect(document.documentElement.style.colorScheme).toBe(next)
    expect(toggleThemeMode()).toBe(initial)
  })
})
