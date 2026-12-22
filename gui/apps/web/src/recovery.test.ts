import { expect, it, vi } from 'vitest'
import { markdownNote, resolveReceipt, loadState, writeState, getState, pendingStudy } from './recovery'
it('numbered citations attach to the originating answer, not a merged source list', () => {
  const md = markdownNote(
    '本机 C:\\private\\notes',
    [
      { role: 'assistant', text: '甲 [1:12]', sourceIds: ['a'] },
      { role: 'assistant', text: '乙 [1:12]', sourceIds: ['b'] },
    ],
    (id) => (id === 'a' ? 'A.pdf' : 'B.pdf'),
  )
  expect(md.indexOf('A.pdf')).toBeLessThan(md.indexOf('乙'))
  expect(md).toContain('B.pdf')
  expect(md).not.toContain('private')
})
it('unknown receipts remain pending, lost ACK with confirmed submission is not repeated', async () => {
  const send = vi.fn().mockRejectedValue(new TypeError('fetch'))
  const ask = vi.fn().mockResolvedValue({ requestId: 'A', runId: 'one', status: 'completed' })
  expect((await resolveReceipt('A', send, ask)).runId).toBe('one')
  expect(send).toHaveBeenCalledTimes(1)
  expect(
    (
      await resolveReceipt('B', send, async () => {
        throw Error()
      })
    ).status,
  ).toBe('unknown')
})
it('restores drafts in a new renderer and omits stale entries after deletion', async () => {
  const disk: Record<string, string> = { 'draft:book:home:': '水灾' }
  await loadState({
    loadState: async () => disk,
    saveState: async (k, v) => {
      disk[k] = v
    },
  })
  expect(getState('draft:book:home:')).toBe('水灾')
  writeState('draft:book:home:', '')
  expect(getState('draft:book:home:')).toBe('')
})
it('waiting approvals count even when native driver is active', () => {
  expect(pendingStudy({ status: 'active', needsReview: true })).toBeTruthy()
})
