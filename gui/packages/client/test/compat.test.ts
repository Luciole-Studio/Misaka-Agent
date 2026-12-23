import { expect, it } from 'vitest'
import { negotiate, mergeSnapshot, can, parseEvents, splitReference } from '../src'
const hello = {
  agentVersion: '0.19.31',
  serverInstanceId: 's',
  apiMajors: [2, 1],
  capabilities: ['sessions', 'experimental'],
}
it('oldClientNewServer', () => {
  expect(negotiate(hello)).toBe(1)
  expect(() => negotiate({ ...hello, apiMajors: [2] })).toThrow(/兼容/)
  expect(can(hello, 'sessions', ['input'], 'input')).toBe(true)
  expect(can(hello, 'sessions', ['foo'], 'foo')).toBe(false)
})
it('stale snapshots do not overwrite a newer revision', () => {
  const one = { id: 'q', revision: 2, ownerInstanceId: 'a', preview: 'hi' }
  expect(mergeSnapshot(one, { ...one, revision: 1, preview: '' })).toBe(one)
  expect(mergeSnapshot(one, { ...one, revision: 2, preview: 'hi there' }).preview).toBe('hi there')
  expect(mergeSnapshot(one, { ...one, revision: 1, ownerInstanceId: 'b', preview: '' }).preview).toBe('')
})
it('SSE parser respects chunk boundaries/CRLF', () => {
  const raw = ': ping\n\nid: 8\r\ndata: {"sequence":8}\r\n\r\ndata: {"sequence":'
  const p = parseEvents(raw)
  expect(p.events).toEqual([{ sequence: 8 }])
  expect(parseEvents(p.rest + '9}\n\n').events).toEqual([{ sequence: 9 }])
})
it('resolves exact source and page', () => {
  expect(splitReference('甲 [1:12] 乙 [2:17]', ['a', 'b'])).toEqual([
    '甲 ',
    { source: 'a', page: 12 },
    ' 乙 ',
    { source: 'b', page: 17 },
  ])
  expect(splitReference('缺失 [2:8]', [])).toEqual(['缺失 [2:8]'])
})
