// @vitest-environment jsdom
import { useState } from 'react'
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { IssueList } from './Evidence'
import type { Issue, IssueCheck } from './service'

afterEach(cleanup)

it('keeps the original numbers when handling gaps or disputing an existing reply', () => {
  const issues: Issue[] = Array.from({ length: 11 }, (_, i) => ({
    question: '问题 ' + (i + 1),
    decision: i === 3 || i === 7 ? '待核' : '保留',
    reason: '旧理由 ' + (i + 1),
  }))
  function Editor() {
    const [checks, update] = useState<IssueCheck[]>([])
    return (
      <>
        <IssueList items={issues} checks={checks} change={update} read={vi.fn()} />
        <output>{checks.map((item) => item.index).join(',')}</output>
      </>
    )
  }
  render(<Editor />)
  fireEvent.click(screen.getByRole('checkbox', { name: '只看待核的 2 项' }))
  expect(screen.queryByText('旧理由 1')).toBeNull()
  for (const i of [4, 8]) {
    fireEvent.click(screen.getByRole('checkbox', { name: '记录第 ' + i + ' 项的处理' }))
    fireEvent.change(screen.getByLabelText('第 ' + i + ' 项处理决定'), { target: { value: '修订' } })
    fireEvent.change(screen.getByLabelText('第 ' + i + ' 项理由'), { target: { value: '例外见 [1:5]。' } })
  }
  expect(screen.getByText('4,8')).toBeTruthy()
  fireEvent.click(screen.getByRole('checkbox', { name: '只看待核的 2 项' }))
  fireEvent.click(screen.getByRole('checkbox', { name: '重新判断第 1 项' }))
  expect(screen.getByText('4,8,1')).toBeTruthy()
  expect(screen.getByText('旧理由 1')).toBeTruthy()
})
