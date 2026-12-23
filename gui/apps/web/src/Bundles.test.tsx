// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache } from './api'
import { Bundles } from './Bundles'

const method = {
  id: 'sources',
  title: '史料互证',
  category: '历史研究',
  inputs: '方志',
  result: '比较同源问题',
  example: '两地水位是否一致？',
  instruction: '注意日期',
  revision: '追踪转引链',
  latest: '2.0',
  hashes: { '2.0': 'sha256:latest' },
}
const installed = { version: '2.0', digest: 'sha256:fixed', enabled: true, role: '' }
const catalog = { revision: 0, history: [], catalog: [method], installed: { sources: installed } }

function mock(value: string) {
  vi.spyOn(api, 'get').mockImplementation(async <T,>(path: string) => {
    return (path.endsWith('/market') ? catalog : { bundles: { revision: 4, value } }) as T
  })
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
}

function mount(initial: { id: string; title: string; version: string; digest: string; role: string }[] = []) {
  const use = vi.fn()
  render(
    <QueryClientProvider client={cache}>
      <Bundles w="p" initial={initial} use={use} market={() => {}} close={() => {}} />
    </QueryClientProvider>,
  )
  return use
}

afterEach(() => {
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
})

it('saves the exact installed version and digest in a method bundle', async () => {
  mock('[]')
  const post = vi.spyOn(api, 'post').mockResolvedValue({ conflict: false })
  mount()
  fireEvent.click(await screen.findByRole('button', { name: '＋ 史料互证' }))
  fireEvent.change(screen.getByLabelText('组合名称'), { target: { value: '核对版本' } })
  fireEvent.click(screen.getByRole('button', { name: '保存组合' }))
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1))
  const body = post.mock.calls[0][1] as { slot: string; base: number; value: string }
  expect(body).toMatchObject({ slot: 'bundles', base: 4 })
  expect(JSON.parse(body.value)).toEqual([
    {
      name: '核对版本',
      methods: [{ id: 'sources', title: '史料互证', role: '总管', version: '2.0', digest: 'sha256:fixed' }],
    },
  ])
})

it('rejects a saved bundle whose method version or digest is no longer current', async () => {
  mock(
    JSON.stringify([
      {
        name: '旧组合',
        methods: [{ id: 'sources', title: '史料互证', role: '总管', version: '1.0', digest: 'sha256:old' }],
      },
    ]),
  )
  const use = mount()
  fireEvent.click(await screen.findByRole('button', { name: /旧组合/ }))
  expect(screen.getByText('方法已变化，请重新选择有效版本。')).toBeTruthy()
  expect(screen.getByRole('button', { name: '本次使用' }).matches(':disabled')).toBe(true)
  expect(use).not.toHaveBeenCalled()
})
