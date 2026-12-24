// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache } from './api'
import { GoalStatusBar } from './GoalStatusBar'
import type { Goal } from './goalHelpers'
import { chooseLanguage } from './locale'

const baseGoal: Goal = {
  id: 'goal-1',
  workspaceId: 'w',
  version: 2,
  objective: '梳理清代漕运史料',
  acceptance: [],
  status: 'running',
  bound: true,
  authVersion: 1,
  authorizationActive: true,
  budgetCap: 10,
  budgetSpent: 3,
  budgetRemaining: 7,
  closeoutReserve: 2,
  runIds: ['r1'],
  taskIds: [],
  nextStep: '核对第 5 页附注',
  history: [],
}

beforeEach(() => {
  chooseLanguage('zh-CN')
})

afterEach(() => {
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
  chooseLanguage('system')
})

it('renders active goal status and dispatches pause directly without opening a modal', async () => {
  const post = vi.spyOn(api, 'post').mockResolvedValue({ ...baseGoal, status: 'paused' })
  const onOpen = vi.fn()
  const notice = vi.fn()
  render(<GoalStatusBar w="w" goal={baseGoal} onOpen={onOpen} notice={notice} />)

  expect(screen.getByRole('status', { name: '当前持续目标' })).toBeTruthy()
  expect(screen.getByText('梳理清代漕运史料')).toBeTruthy()
  expect(screen.getByText(/3\/10 · 核对第 5 页附注/)).toBeTruthy()

  fireEvent.click(screen.getByRole('button', { name: '暂停目标' }))
  await waitFor(() =>
    expect(post).toHaveBeenCalledWith(
      '/goals/goal-1/commands',
      expect.objectContaining({
        action: 'pause',
        expectedVersion: 2,
        expectedAuthVersion: 1,
      }),
    ),
  )

  fireEvent.click(screen.getByRole('button', { name: '查看详情' }))
  expect(onOpen).toHaveBeenCalledWith('goal-1')
})

it('hides when the goal is already stopped or achieved', () => {
  const { container } = render(
    <GoalStatusBar
      w="w"
      goal={{ ...baseGoal, status: 'stopped' }}
      onOpen={vi.fn()}
      notice={vi.fn()}
    />,
  )
  expect(container.firstChild).toBeNull()
})
