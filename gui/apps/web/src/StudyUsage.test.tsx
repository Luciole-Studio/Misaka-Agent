// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { api } from './api'
import { UsageDetails } from './StudyUsage'
import { EvidenceList } from './desk/Evidence'
import type { DeskRun, Edition } from './desk/service'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

it('separates the held amount from receipts including nested cache and reasoning totals', () => {
  render(
    <UsageDetails
      usage={{
        total: 265534,
        input: 252381,
        cacheRead: 178400,
        output: 13153,
        reasoning: 0,
        unknown: 1,
        held: 260454,
        estimatedCostUsd: null,
        confirmed: 10,
        incomplete: false,
        inFlight: 0,
      }}
    />,
  )
  expect(screen.getByText(/已确认用量/).textContent).toContain((265534).toLocaleString())
  expect(screen.getByText(/未知请求暂留额度/).textContent).toContain((260454).toLocaleString())
  expect(screen.queryByText(/USD/)).toBeNull()
})

it('loads passages on demand for the selected version and opens counterevidence on the next page', async () => {
  const run = { id: 'run-a', workspaceId: 'paper', sourceId: 'a' } as DeskRun
  const edition: Edition = { number: 3, body: '与报告结论相反。', by: '作者' }
  const sources = [
    { label: '甲', version: 'v1', paragraphId: 'p1', sourceId: 'a', page: 4, quote: '甲', sourceNumber: 1 },
  ]
  const read = vi.fn()
  const evidence = { start: 7, end: 11, quote: '反方向例' }
  const get = vi
    .spyOn(api, 'get')
    .mockResolvedValueOnce({ items: [{ start: 0, end: 2, quote: '开头' }], nextOffset: 1, total: 2 })
    .mockResolvedValueOnce({ items: [evidence], nextOffset: null, total: 2 })
  render(<EvidenceList run={run} edition={edition} sources={sources} read={read} />)
  expect(get).not.toHaveBeenCalled()
  fireEvent.click(screen.getByText('查阅同页更多原句'))
  fireEvent.click(await screen.findByText('下一页'))
  fireEvent.click(await screen.findByText('反方向例'))
  expect(get).toHaveBeenLastCalledWith(
    '/workspaces/paper/desk/candidates?runId=run-a&version=3&paragraphId=p1&sourceNumber=1&page=4&offset=1',
  )
  expect(read).toHaveBeenCalledWith(4, evidence, 'a')
})
