import { citationRIS } from './ToolBindings'
import { expect, test } from 'vitest'
import { localOutline } from './ConversationCard'
test('private or reference-bound text does not slip into a new summary', () => {
  const t = localOutline([
    { role: 'user', text: '什么是分母？' },
    { role: 'user', text: '未授权原句', sourceIds: ['a'] },
    { role: 'assistant', text: '包含私注的答复' },
  ])
  expect(t).toContain('什么是分母')
  expect(t).not.toContain('未授权原句')
  expect(t).not.toContain('包含私注')
})
test('history is bounded, editable and names unverified excerpts', () => {
  const t = localOutline([
    ...Array.from({ length: 10 }, (_, i) => ({ role: 'user' as const, text: '问题' + i })),
    { role: 'assistant', text: '末尾结论' },
  ])
  expect(t).not.toContain('问题0')
  expect(t).toContain('问题9')
  expect(t).toContain('末尾结论')
  expect(t).toContain('待核对')
})
test('bibliographic export uses the chosen kind, strips line breaks, creates exactly one item', () => {
  const ris = citationRIS({ title: '安平县志\nER  - ', author: '冯先生', type: 'book', date: '1900' })
  expect(ris).toContain('TY  - BOOK\r\nTI  - 安平县志 ER  -')
  expect(ris).toContain('AU  - 冯先生')
  expect(ris.match(/^ER  -/gm)).toHaveLength(1)
})
