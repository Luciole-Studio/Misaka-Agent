// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, type Setup } from './api'
import { chooseLanguage } from './locale'
import { ModelPresets } from './ModelPresets'
const setup = { sisters: ['reader', 'critic'], providers: [{ id: 'p', models: ['a', 'b', 'c'] }] } as Setup
const preset = {
  name: 'A',
  enabled: true,
  aggregator: 'p/a',
  advisors: [
    { model: 'p/b', enabled: true, original: 0 },
    { model: 'p/c', enabled: true, original: 1 },
  ],
}
const saved = { revision: 'r', default: 'A', presets: [preset] }
beforeEach(() => {
  chooseLanguage('zh-CN')
  vi.spyOn(api, 'get').mockResolvedValue(saved)
})
afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  chooseLanguage('system')
})
it('only applies a checked draft with distinct members after a deliberate action', async () => {
  const apply = vi.fn()
  const roles = { last_order: 'p/a', reader: 'p/b', critic: 'p/c' }
  const post = vi.spyOn(api, 'post').mockResolvedValue({ roles, calls: 0 })
  render(<ModelPresets setup={setup} workspaceId="w" apply={apply} />)
  fireEvent.click(screen.getByText(/多模型组合/))
  const button = (await screen.findByText('填入项目分工草稿')) as HTMLButtonElement
  const member = screen.getByLabelText('指派顾问 2')
  fireEvent.change(member, { target: { value: 'reader' } })
  expect(button.disabled).toBe(true)
  expect(post).not.toHaveBeenCalled()
  fireEvent.change(member, { target: { value: 'critic' } })
  fireEvent.click(button)
  await waitFor(() => expect(apply).toHaveBeenCalledWith(roles))
  expect(post.mock.calls[0][1]).toEqual({
    action: 'prepare',
    name: 'A',
    revision: 'r',
    workspaceId: 'w',
    members: ['reader', 'critic'],
  })
})
it('edits a local preset without touching roles', async () => {
  const apply = vi.fn()
  const post = vi.spyOn(api, 'post').mockResolvedValue(saved)
  render(<ModelPresets setup={setup} workspaceId="w" apply={apply} />)
  fireEvent.click(screen.getByText(/多模型组合/))
  const advisor = await screen.findByLabelText('顾问 1')
  fireEvent.change(advisor, { target: { value: 'p/a' } })
  expect(screen.queryByText('填入项目分工草稿')).toBeNull()
  fireEvent.click(screen.getByText('保存本机组合'))
  await screen.findByText('本机组合已保存。')
  expect(post.mock.calls[0][1]).toMatchObject({
    action: 'edit',
    name: 'A',
    advisors: [
      { model: 'p/a', original: 0 },
      { model: 'p/c', original: 1 },
    ],
  })
  expect(apply).not.toHaveBeenCalled()
})

it.each([
  ['zh-CN', '多模型组合（MoA）', '切换组合', '汇总模型 → 总管', '顾问 1', '保存本机组合', '填入项目分工草稿'],
  ['en', 'Model presets (MoA)', 'Choose preset', 'Aggregator → Coordinator', 'Advisor 1', 'Save preset', 'Fill project role draft'],
  ['ja', '複数モデルの組み合わせ（MoA）', '組み合わせの選択', '集約モデル → 調査責任者', '助言者 1', '組み合わせを保存', '担当の下書きに反映'],
] as const)(
  'renders model preset controls in %s without changing model identifiers',
  async (language, heading, preset, aggregator, advisor, save, fill) => {
    chooseLanguage(language)
    render(<ModelPresets setup={setup} workspaceId="w" apply={vi.fn()} />)
    fireEvent.click(screen.getByText(heading))
    expect(await screen.findByLabelText(aggregator)).toBeTruthy()
    expect(screen.getByLabelText(advisor)).toBeTruthy()
    expect(screen.getByRole('combobox', { name: preset })).toBeTruthy()
    expect(screen.getByRole('button', { name: save })).toBeTruthy()
    expect(screen.getByRole('button', { name: fill })).toBeTruthy()
    expect(screen.getByDisplayValue('p/a')).toBeTruthy()
    expect(screen.getByDisplayValue('p/b')).toBeTruthy()
    expect(screen.getByDisplayValue('p/c')).toBeTruthy()
  },
)
