// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { api, cache, type Setup } from './api'
import { StartHere } from './Home'
import { Composer } from './Composer'
import { chooseLanguage } from './locale'
import { trigger } from './CommandMenu'
import { linksFrom, type Note } from './Vault'
import { skinOptions } from './Skin'

afterEach(() => {
  cleanup()
  cache.clear()
  localStorage.clear()
  sessionStorage.clear()
  vi.restoreAllMocks()
})
it('distinguishes references from addresses, quoted text, escaped commands and file paths', () => {
  expect(trigger('/read', 5)?.term).toBe('read')
  for (const input of ['a@b', '//fork', 'See /home/me', 'https://host', 'my/path', 'x /read'])
    expect(trigger(input, input.length)).toBeUndefined()
  expect(trigger('比较 @甲', 5)?.kind).toBe('@')
})
it('does not submit on selecting a command, supports IME and pins stable action IDs', async () => {
  const send = vi.fn(),
    act = vi.fn(),
    setText = vi.fn()
  vi.spyOn(api, 'get').mockImplementation(
    async () =>
      ({
        actions: [
          {
            id: 'session.clone',
            alias: 'clone',
            labels: { 'zh-CN': '复制整段对话', ja: '会話を複製', en: 'Clone chat' },
          },
        ],
      }) as never,
  )
  const commands = {
    workspace: '',
    setup: { sisters: [] } as unknown as Setup,
    runs: [],
    members: [],
    deep: false,
    methods: [],
    docs: [],
    projects: [],
    onSelect: act,
  }
  render(
    <QueryClientProvider client={cache}>
      <Composer
        commands={commands}
        text=""
        mode="input"
        docs={[]}
        setText={setText}
        setMode={vi.fn()}
        onSend={send}
        onRemove={vi.fn()}
        onLibrary={vi.fn()}
        onSettings={vi.fn()}
        onUpload={vi.fn()}
        model=""
        busy={false}
      />
    </QueryClientProvider>,
  )
  const input = screen.getByRole('textbox')
  fireEvent.change(input, { target: { value: '/clone' } })
  const pin = await screen.findByRole('button', { name: /固定到输入框/ })
  fireEvent.click(pin)
  expect(localStorage.getItem('misaka:actionPins')).toContain('session.clone')
  fireEvent.keyDown(input, { key: 'Enter', keyCode: 229 })
  expect(act).not.toHaveBeenCalled()
  fireEvent.keyDown(input, { key: 'Enter' })
  expect(act).toHaveBeenCalledOnce()
  expect(send).not.toHaveBeenCalled()
  chooseLanguage('ja')
  await waitFor(() => expect(screen.getByText('会話を複製')).toBeTruthy())
})
it('resolves relative links and ignores ambiguous vault references', () => {
  const note = (path: string, text = '') => ({ path, text }) as Note
  const m = note('guide/main.md', '[[a|one]] [[other/b#idea]] [[same]] [note](../index.md)')
  const notes = [
    m,
    note('guide/a.md'),
    note('other/b.md'),
    note('index.md'),
    note('left/same.md'),
    note('right/same.md'),
  ]
  expect([...linksFrom(notes, m)].map((k) => k.path)).toEqual(['guide/a.md', 'other/b.md', 'index.md'])
})
it('limits appearance preferences independently of research controls', () => {
  localStorage.setItem(
    'misaka:skin',
    JSON.stringify({ scope: 'all', opacity: 90, accent: 'url(https://example.org)', font: 'other' }),
  )
  expect(skinOptions()).toMatchObject({ scope: 'all', opacity: 60, accent: '', font: '' })
})

it('opens discovery without passing a pointer event as a connection flag', () => {
  chooseLanguage('zh-CN')
  const market = vi.fn()
  render(
    <QueryClientProvider client={cache}>
      <StartHere docs={[]} w="test" open={vi.fn()} tutorial={vi.fn()} upload={vi.fn()} market={market} />
    </QueryClientProvider>,
  )
  fireEvent.click(screen.getByRole('button', { name: /插件市场/ }))
  expect(market.mock.calls).toEqual([[]])
})
