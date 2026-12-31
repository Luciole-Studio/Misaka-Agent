// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { QueryClientProvider } from '@tanstack/react-query'
import { api, cache, type Action, type Setup } from './api'
import { Composer } from './Composer'
import { chooseLanguage } from './locale'

const rows = `search.all|search
extract|find
chat|chat
research|research
research.deep|research deep
research.graph|research graph
research.history|research status
board|board
links|project
doc.add|doc add
doc.list|doc list
doc.verify|doc verify
read|read
read.overview|read overview
read.reconstruct|read reconstruct
read.presuppose|read presuppose
read.transform|read transform
read.compare|read compare
read.translate|read translate
read.reread|read reread
read.generate|read generate
skill|skill
bundles|bundles
market|skills
connections|mcp
model.presets|moa
models|model
thinking|thinking
task|task
sister|sister
team|create
session.new|new
session.resume|resume
session.tree|tree
session.clone|clone
session.fork|fork
session.compact|compact
session.carry|new --carry
session.organize|name
session.usage|usage
session.copy|copy
session.export|export
settings|settings
appearance|theme
maintenance|doctor
help|help
feedback|feedback`

function contract(id: string, alias: string): Action {
  return {
    id,
    alias,
    labels: { 'zh-CN': '动作 ' + id, ja: '日本語 ' + id, en: 'English ' + id },
    effect: 'open',
    contractVersion: 1,
    parameters: [
      {
        name: 'summary',
        type: 'string',
        required: true,
        default: '',
        options: null,
        descriptionKey: 'actions.' + id + '.parameters.summary.description',
        maxLength: 12000,
      },
    ],
    modelPolicy: {
      requiresModel: false,
      allowedModels: 'none',
      allowModelOverride: false,
      allowReasoningOverride: false,
      allowContextWindowOverride: false,
      allowMaxOutputOverride: false,
      source: 'none',
    },
    permission: {
      capabilities: ['sessions'],
      workspace: 'required',
      materials: 'none',
      members: 'none',
      external: false,
    },
    cost: { kind: 'zero', modelCalls: 0, budgetSource: 'none', mayIncurProviderFee: false },
    recipient: { kind: 'local', selection: 'none' },
    guiPath: '/' + alias,
    execution: {
      mode: 'native',
      preview: '/api/v1/actions/preview',
      execute: '/api/v1/actions/execute',
      handler: 'session',
      sideEffects: 'session-write',
      writes: true,
      eventKind: 'session',
      delegateRoute: null,
    },
    recovery: {
      duplicateRequest: 'return-original-receipt',
      sameIdDifferentContent: 'conflict',
      unknownReceipt: 'inspect-before-manual-retry',
      staleRevision: 'refresh-and-preview',
      confirmation: 'digest-bound',
      receiptRoute: '/api/v1/receipts/{requestId}',
    },
  }
}

afterEach(() => {
  cleanup()
  cache.clear()
  vi.restoreAllMocks()
  chooseLanguage('zh-CN')
})

it('keeps all 47 legacy IDs and aliases, shows the full contract and passes it to the parameter card', async () => {
  chooseLanguage('zh-CN')
  const actions = rows.split('\n').map((row) => {
    const [id, alias] = row.split('|')
    return contract(id, alias)
  })
  expect(actions).toHaveLength(47)
  expect(new Set(actions.map((action) => action.id)).size).toBe(47)
  expect(new Set(actions.map((action) => action.alias)).size).toBe(47)
  vi.spyOn(api, 'get').mockResolvedValue({ actions } as never)
  const post = vi.spyOn(api, 'post')
  const onSelect = vi.fn()
  render(
    <QueryClientProvider client={cache}>
      <Composer
        commands={{
          workspace: 'workspace-1',
          setup: { sisters: [] } as unknown as Setup,
          runs: [],
          members: [],
          deep: false,
          methods: [],
          docs: [],
          projects: [],
          onSelect,
        }}
        text=""
        mode="input"
        docs={[]}
        setText={vi.fn()}
        setMode={vi.fn()}
        onSend={vi.fn()}
        onRemove={vi.fn()}
        onLibrary={vi.fn()}
        onSettings={vi.fn()}
        onUpload={vi.fn()}
        model=""
        busy={false}
      />
    </QueryClientProvider>,
  )
  fireEvent.click(screen.getByRole('button', { name: '调用功能' }))
  for (const action of actions) expect(await screen.findByText('动作 ' + action.id)).toBeTruthy()
  const row = screen.getByText('动作 session.compact').closest('.action-entry') as HTMLElement
  fireEvent.click(within(row).getByText('v1'))
  expect(within(row).getByText(/contractVersion/)).toBeTruthy()
  expect(within(row).getByText(/duplicateRequest/)).toBeTruthy()
  fireEvent.click(within(row).getByRole('button', { name: /^动作 session\.compact/ }))
  expect(onSelect).toHaveBeenCalledOnce()
  expect(onSelect.mock.calls[0][0].action).toMatchObject({
    id: 'session.compact',
    alias: 'compact',
    contractVersion: 1,
    parameters: [expect.objectContaining({ name: 'summary', type: 'string', required: true })],
  })
  expect(post).not.toHaveBeenCalled()
})

it('lists enabled global skills from /store/catalog in slash menu and excludes disabled ones', async () => {
  chooseLanguage('zh-CN')
  vi.spyOn(api, 'get').mockImplementation(async (path: string) => {
    if (path.includes('/store/catalog')) {
      return {
        items: [
          {
            id: 'official/research/arxiv-brief',
            title: 'arxiv-brief',
            category: 'research',
            source: 'bundled',
            installed: true,
            enabled: true,
            version: 'sha256:abc123',
            digest: 'sha256:abc123',
            role: '总管',
            requires: [],
          },
          {
            id: 'official/research/disabled-skill',
            title: 'disabled-skill',
            category: 'research',
            source: 'bundled',
            installed: true,
            enabled: false,
            version: 'sha256:def456',
            digest: 'sha256:def456',
            role: '总管',
            requires: [],
          },
        ],
      } as never
    }
    if (path.includes('/market')) return { revision: 0, catalog: [], installed: {}, history: [] } as never
    return { actions: [] } as never
  })
  const onSelect = vi.fn()
  render(
    <QueryClientProvider client={cache}>
      <Composer
        commands={{
          workspace: 'workspace-1',
          setup: { sisters: [] } as unknown as Setup,
          runs: [],
          members: [],
          deep: false,
          methods: [],
          docs: [],
          projects: [],
          onSelect,
        }}
        text=""
        mode="input"
        docs={[]}
        setText={vi.fn()}
        setMode={vi.fn()}
        onSend={vi.fn()}
        onRemove={vi.fn()}
        onLibrary={vi.fn()}
        onSettings={vi.fn()}
        onUpload={vi.fn()}
        model=""
        busy={false}
      />
    </QueryClientProvider>,
  )
  fireEvent.click(screen.getByRole('button', { name: '调用功能' }))
  expect(await screen.findByText('arxiv-brief')).toBeTruthy()
  expect(screen.queryByText('disabled-skill')).toBeNull()
})
