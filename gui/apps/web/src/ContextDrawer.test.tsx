// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { ContextDrawer } from './ContextDrawer'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('ContextDrawer', () => {
  it('opens, focuses close button, and closes on Escape while restoring focus to trigger', () => {
    const trigger = document.createElement('button')
    trigger.textContent = 'Trigger'
    document.body.appendChild(trigger)
    trigger.focus()

    const onClose = vi.fn()
    const { rerender } = render(
      <ContextDrawer open title="材料库" returnFocusTo={trigger} onClose={onClose}>
        <p>抽屉正文</p>
      </ContextDrawer>,
    )

    expect(screen.getByRole('complementary', { name: '材料库' })).toBeTruthy()
    expect(document.activeElement).toBe(screen.getByRole('button', { name: '关闭' }))

    rerender(
      <ContextDrawer open title="持续目标" returnFocusTo={trigger} onClose={onClose}>
        <p>目标详情</p>
      </ContextDrawer>,
    )
    expect(document.activeElement).toBe(screen.getByRole('heading', { name: '持续目标' }))
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(onClose).toHaveBeenCalledTimes(1)

    rerender(
      <ContextDrawer open={false} title="材料库" returnFocusTo={trigger} onClose={onClose}>
        <p>抽屉正文</p>
      </ContextDrawer>,
    )
    expect(document.activeElement).toBe(trigger)
    trigger.remove()
  })

  it('does not close on Escape when suspended by an active top-level modal', () => {
    const onClose = vi.fn()
    render(
      <ContextDrawer open title="持续目标" suspendedByModal onClose={onClose}>
        <p>目标详情</p>
      </ContextDrawer>,
    )

    fireEvent.keyDown(window, { key: 'Escape' })
    expect(onClose).not.toHaveBeenCalled()
  })

  it('supports wide modifier and header extra actions inside complementary region', () => {
    render(
      <ContextDrawer
        open
        title="原文对照"
        width="wide"
        headerExtra={<button>复制出处</button>}
        onClose={vi.fn()}
      >
        <p>第 14 页正文</p>
      </ContextDrawer>,
    )
    const aside = screen.getByRole('complementary', { name: '原文对照' })
    expect(aside.className).toContain('wide')
    expect(screen.getByRole('button', { name: '复制出处' })).toBeTruthy()
  })
})
