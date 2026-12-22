// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { chooseLanguage } from '../locale'
import { Assignments, type Extension } from './Assignments'
import { Materials } from './Materials'
import { Proposals } from './Proposals'
import type { DeskActions, DeskRun, Edition, Grant, Proposal } from './service'

const baseRun: DeskRun = {
  id: 'run-1',
  question: 'Research question',
  mode: 'standard',
  sourceId: 'source-a',
  sourceVersion: 'source-v1',
  planVersion: 2,
  practice: false,
  limit: 10,
  members: ['Reader A', 'Reader B'],
  memberModels: {},
  independent: false,
  topic: '',
  first: 1,
  last: 6,
  model: 'provider/model',
  chosen: [],
  used: 1,
  error: '',
  status: 'running',
  phase: '',
  findings: [],
  versions: [],
  adopted: null,
  issues: [],
  pending: [],
  sources: [],
  nativeRunId: 'native-1',
  stages: [
    { kind: 'select', by: 'Reader A', label: 'Select pages' },
    { kind: 'cold', by: 'Reader A', label: 'First read' },
    { kind: 'evidence', by: 'Reader B', label: 'Gather evidence' },
    { kind: 'final', by: '总管', label: 'Delivery' },
  ],
  receipts: [
    {
      id: 'r-1',
      kind: 'select',
      by: 'Reader A',
      model: 'provider/model',
      pages: [],
      selectedPages: [1],
      sequence: 0,
      stageIndex: 0,
      status: 'completed',
    },
    {
      id: 'r-2',
      kind: 'cold',
      by: 'Reader A',
      model: 'provider/model',
      pages: [1],
      sequence: 1,
      stageIndex: 1,
      status: 'reserved',
    },
    {
      id: 'r-3',
      kind: 'evidence',
      by: 'Reader B',
      model: 'provider/model',
      pages: [2],
      sequence: 2,
      stageIndex: 2,
      status: 'completed',
      invalid: true,
    },
  ],
}

const extension: Extension = {
  id: 'ext-1',
  by: '总管',
  model: 'provider/model',
  sourceId: 'source-a',
  number: 1,
  page: 3,
  question: 'Check the appendix',
  limit: 12,
  before: 10,
  version: 2,
  approved: false,
}

const idleActions = () => ({ busy: false, send: vi.fn().mockResolvedValue(undefined) }) as unknown as DeskActions

beforeEach(() => chooseLanguage('zh-CN'))
afterEach(() => {
  cleanup()
  localStorage.clear()
  sessionStorage.clear()
  vi.restoreAllMocks()
  chooseLanguage('system')
})

it.each([
  {
    language: 'zh-CN',
    board: '任务板 · 4 项分工',
    delivered: '已交付',
    active: '进行中',
    invalid: '待重新核对',
    pause: '暂停',
    first: '独立取材，首稿封存',
    next: '接续 Select pages',
    plan: '按计划开展',
    waitingStep: '等待前一步',
    queued: '待执行',
    coordinator: '总管',
  },
  {
    language: 'en',
    board: 'Task board · 4 assignments',
    delivered: 'Delivered',
    active: 'Active',
    invalid: 'Needs recheck',
    pause: 'Pause',
    first: 'Independent reading, first draft sealed',
    next: 'Continue Select pages',
    plan: 'Follow the plan',
    waitingStep: 'Waiting for previous step',
    queued: 'Queued',
    coordinator: 'Coordinator',
  },
  {
    language: 'ja',
    board: 'タスクボード · 4件の担当',
    delivered: '提出済み',
    active: '進行中',
    invalid: '再確認待ち',
    pause: '一時停止',
    first: '独立して資料を収集し、初稿は封存',
    next: 'Select pagesを引き継ぐ',
    plan: '計画どおりに実施',
    waitingStep: '前のステップを待機中',
    queued: '実行待ち',
    coordinator: '調査責任者',
  },
] as const)(
  'renders assignment board statuses in $language without translating role identifiers',
  ({ language, board, delivered, active, invalid, pause, first, next, plan, waitingStep, queued, coordinator }) => {
    chooseLanguage(language)
    const actions = idleActions()
    const view = render(<Assignments run={{ ...baseRun, status: 'stopped' }} actions={actions} />)
    expect(screen.getByText(board)).toBeTruthy()
    expect(screen.getByText(delivered)).toBeTruthy()
    expect(screen.getByText(active)).toBeTruthy()
    expect(screen.getByText(invalid)).toBeTruthy()
    expect(screen.getByText(pause)).toBeTruthy()
    expect(screen.getAllByText(new RegExp(first)).length).toBeGreaterThan(0)
    expect(screen.getByText(new RegExp('Delivery'))).toBeTruthy()
    view.unmount()

    const continued = {
      ...baseRun,
      status: 'stopped' as const,
      stages: [
        { kind: 'select', by: 'Reader A', label: 'Select pages' },
        { kind: 'evidence', by: 'Reader B', label: 'Gather evidence' },
        { kind: 'evidence', by: 'Reader B', label: 'Follow-up evidence' },
      ],
      receipts: [
        { ...baseRun.receipts![0], id: 'c-1', kind: 'select', by: 'Reader A', stageIndex: 0 },
        { ...baseRun.receipts![2], id: 'c-2', kind: 'evidence', by: 'Reader B', stageIndex: 1, invalid: false },
      ],
    }
    const continuedView = render(<Assignments run={continued} actions={actions} />)
    expect(screen.getByText(next)).toBeTruthy()
    continuedView.unmount()

    const running = render(<Assignments run={baseRun} actions={actions} />)
    expect(screen.getByText(waitingStep)).toBeTruthy()
    running.unmount()

    const queuedRun: DeskRun = {
      ...baseRun,
      stages: [
        { kind: 'select', by: 'Reader A', label: 'Select pages' },
        { kind: 'cold', by: 'Reader A', label: 'First read' },
      ],
      receipts: [baseRun.receipts![0]],
    }
    const waiting = render(<Assignments run={queuedRun} actions={actions} />)
    expect(screen.getByText(queued)).toBeTruthy()
    waiting.unmount()

    const plannedRun: DeskRun = {
      ...baseRun,
      stages: [
        { kind: 'evidence', by: 'Reader B', label: 'Gather evidence' },
        { kind: 'final', by: '总管', label: 'Delivery' },
      ],
      receipts: [],
    }
    const planned = render(<Assignments run={plannedRun} actions={actions} />)
    expect(screen.getByText(plan)).toBeTruthy()
    expect(screen.getAllByText(new RegExp(coordinator)).length).toBeGreaterThan(0)
    planned.unmount()
  },
)

it.each([
  {
    language: 'zh-CN',
    pending: '未采用 · 第 2 版补充要求 · 总管 · Check the appendix',
    approved: '已批准',
    extension: '补充研究 · 总管 · provider/model',
    details:
      '材料 1 第 3 页。沿用原授权，新增 1 步取证。总调用上限 10 → 12。批准后计划更新为第 3 版。',
    waiting: '当前请求结束后暂停，等待你的决定。',
    summary: '追加一项研究任务',
    controls: ['指派成员', '核查材料', '授权文件页', '补充取证要求'],
    preview: '查看计划和用量变化',
    coordinator: '总管',
  },
  {
    language: 'en',
    pending: 'Not adopted · Version 2 supplementary request · Coordinator · Check the appendix',
    approved: 'Approved',
    extension: 'Supplementary study · Coordinator · provider/model',
    details:
      'Material 1, page 3. The existing authorization applies, with one extra evidence step. Total call limit 10 → 12. Approval updates the plan to version 3.',
    waiting: 'Pauses after the current request and waits for your decision.',
    summary: 'Add a research task',
    controls: ['Assign member', 'Verify source', 'Authorized pages', 'Additional request'],
    preview: 'View plan and usage changes',
    coordinator: 'Coordinator',
  },
  {
    language: 'ja',
    pending: '未採用 · 第2版の追加要望 · 調査責任者 · Check the appendix',
    approved: '承認済み',
    extension: '追加調査 · 調査責任者 · provider/model',
    details:
      '資料1の3ページ。既存の許可を引き継ぎ、証拠収集を1ステップ追加します。呼び出し上限合計 10 → 12。承認すると計画が第3版に更新されます。',
    waiting: '現在のリクエスト終了後に一時停止し、あなたの判断を待ちます。',
    summary: '調査タスクを追加',
    controls: ['担当メンバー', '資料を確認', '許可されたページ', '追加調査の依頼'],
    preview: '計画と呼び出し上限の変更を確認',
    coordinator: '調査責任者',
  },
] as const)(
  'renders extension notices and task controls in $language without changing request payloads',
  ({ language, pending, approved, extension: extensionTitle, details, waiting, summary, controls, preview, coordinator }) => {
    chooseLanguage(language)
    const actions = idleActions()
    const extensions = [{ ...extension }]
    const pendingView = render(<Assignments run={{ ...baseRun, extensions }} actions={actions} />)
    expect(screen.getByText(new RegExp(pending))).toBeTruthy()
    pendingView.unmount()

    const approvedView = render(
      <Assignments
        run={{ ...baseRun, extensions: [{ ...extension, approved: true }] }}
        actions={actions}
      />,
    )
    expect(screen.getByText(new RegExp(approved))).toBeTruthy()
    approvedView.unmount()

    const currentView = render(
      <Assignments run={{ ...baseRun, extension: { ...extension }, extensions }} actions={actions} />,
    )
    expect(screen.getByText(extensionTitle)).toBeTruthy()
    expect(screen.getByText(details)).toBeTruthy()
    expect(screen.getByText(waiting)).toBeTruthy()
    currentView.unmount()

    const readyView = render(
      <Assignments run={{ ...baseRun, extension: undefined, extensions: [] }} actions={actions} />,
    )
    expect(screen.getByText(summary)).toBeTruthy()
    for (const label of controls) expect(screen.getByLabelText(label)).toBeTruthy()
    expect(screen.getByRole('button', { name: preview })).toBeTruthy()
    const select = screen.getByLabelText(controls[0]) as HTMLSelectElement
    expect([...select.options].map((option) => option.textContent)).toEqual(['Reader B', coordinator])
    expect([...select.options].map((option) => option.value)).toEqual(['Reader B', '总管'])
    readyView.unmount()
  },
)

it.each([
  {
    language: 'zh-CN',
    heading: '对照材料 · 1 / 12',
    add: '＋ 添加材料',
    local: '· 仅本机',
    first: '材料 2 · Source B',
    remove: '移出计划',
    denied: '仅本机阅读，请先移出计划。',
    start: '起始页',
    end: '结束页',
    addRange: '添加页段',
    removeRange: '移除页段',
    check: '请核对页码和顺序',
    view: '查看原文',
    pages: '6 页',
    ranges: '第 1–2 页',
    addLabel: '添加对照材料',
    rangeLabel: '材料 2 第 1 段起始页',
  },
  {
    language: 'en',
    heading: 'Comparison materials · 1 / 12',
    add: '＋ Add material',
    local: '· Local only',
    first: 'Material 2 · Source B',
    remove: 'Remove from plan',
    denied: 'Readable only on this device. Remove it from the plan first.',
    start: 'First page',
    end: 'Last page',
    addRange: 'Add range',
    removeRange: 'Remove range',
    check: 'Check page numbers and order',
    view: 'View original',
    pages: '6 pages',
    ranges: 'Pages 1–2',
    addLabel: 'Add a source to compare',
    rangeLabel: 'Material 2, range 1 start page',
  },
  {
    language: 'ja',
    heading: '比較資料 · 1 / 12',
    add: '＋ 資料を追加',
    local: '· 端末内限定',
    first: '資料 2 · Source B',
    remove: '計画から外す',
    denied: '端末内限定で閲覧する資料です。先に計画から外してください。',
    start: '開始ページ',
    end: '終了ページ',
    addRange: 'ページ範囲を追加',
    removeRange: '範囲を削除',
    check: 'ページ番号と順序を確認してください',
    view: '原文を確認',
    pages: '6 ページ',
    ranges: '1～2ページ',
    addLabel: '比較資料を追加',
    rangeLabel: '資料2 範囲1の開始ページ',
  },
] as const)(
  'renders comparison material controls in $language without changing material identifiers',
  ({ language, heading, add, local, first, remove, denied, start, end, addRange, removeRange, check, view, pages, ranges, addLabel, rangeLabel }) => {
    chooseLanguage(language)
    const primary = { id: 'source-a', name: 'Source A', kind: 'txt', pages: 6, size: 100 }
    const secondary = { id: 'source-b', name: 'Source B', kind: 'txt', pages: 6, size: 100 }
    const blockedDoc = { id: 'source-c', name: 'Source C', kind: 'txt', pages: 4, size: 100 }
    const read = vi.fn()
    const change = vi.fn()
    const viewRender = render(
      <Materials
        docs={[primary, secondary, blockedDoc]}
        primary={primary}
        other={[]}
        blocked={['source-c']}
        change={change}
        read={read}
      />,
    )
    expect(screen.getByText(heading)).toBeTruthy()
    expect(screen.getByText(add)).toBeTruthy()
    expect(document.body.textContent).toContain(local)
    const addControl = screen.getByLabelText(addLabel) as HTMLSelectElement
    fireEvent.change(addControl, { target: { value: 'source-b' } })
    expect(change).toHaveBeenCalledWith([{ sourceId: 'source-b', ranges: [{ first: 1, last: 6 }] }])
    viewRender.unmount()

    const other: Grant[] = [
      { sourceId: 'source-b', ranges: [{ first: 1, last: 2 }, { first: 4, last: 5 }] },
    ]
    const second = render(
      <Materials
        docs={[primary, secondary]}
        primary={primary}
        other={other}
        blocked={['source-c']}
        change={change}
        read={read}
      />,
    )
    expect(screen.getByText(first)).toBeTruthy()
    expect(screen.getByText(remove)).toBeTruthy()
    expect(screen.getAllByText(start).length).toBeGreaterThan(0)
    expect(screen.getAllByText(end).length).toBeGreaterThan(0)
    expect(screen.getByLabelText(rangeLabel)).toBeTruthy()
    expect(screen.getAllByText(removeRange)).toHaveLength(2)
    expect(screen.getByText(addRange)).toBeTruthy()
    expect(screen.getByText(new RegExp(pages))).toBeTruthy()
    expect(document.body.textContent).toContain(ranges)
    expect(screen.getAllByRole('button', { name: view }).length).toBeGreaterThan(0)
    second.unmount()

    const invalid = render(
      <Materials
        docs={[primary, secondary]}
        primary={primary}
        other={[{ sourceId: 'source-b', ranges: [{ first: 1, last: 8 }] }]}
        blocked={['source-c']}
        change={change}
        read={read}
      />,
    )
    expect(document.body.textContent).toContain(check)
    invalid.unmount()

    render(
      <Materials
        docs={[primary]}
        primary={primary}
        other={other}
        blocked={['source-b']}
        change={change}
        read={read}
      />,
    )
    expect(screen.getByText(denied)).toBeTruthy()
  },
)

it.each([
  {
    language: 'zh-CN',
    heading: '段落建议',
    summary: '为第 1 版留一条建议',
    caption: '建议单独保存，采用后生成新版本。底稿更新后只能对照。',
    option: '第 1 段 · First paragraph',
    quote: '第 1 版 First paragraph',
    target: '建议改为',
    cancel: '取消建议',
    save: '保存段落建议',
    open: '未处理',
    stale: '底稿已更新，旧建议仅供对照。',
    switch: '切换到最新版本处理',
    draft: '请先处理已存草稿。',
    keep: '保留原段',
    accept: '采用这段建议',
    author: '作者',
    paragraphLabel: '建议段落',
    placeholder: '选择一个段落',
    blank: '建议仅可替换一段，请去掉空行。',
  },
  {
    language: 'en',
    heading: 'Suggested paragraph',
    summary: 'Suggest an edit for version 1',
    caption:
      'Suggestions are saved separately and create a new version when adopted. Once the draft changes, they are for reference only.',
    option: 'Paragraph 1 · First paragraph',
    quote: 'Version 1 First paragraph',
    target: 'Suggested revision',
    cancel: 'Cancel suggestion',
    save: 'Save suggestion',
    open: 'Open',
    stale: 'The draft has changed. Old suggestions are for reference only.',
    switch: 'Switch to the latest version to act on this',
    draft: 'Resolve the saved draft first.',
    keep: 'Keep original',
    accept: 'Accept suggestion',
    author: 'Author',
    paragraphLabel: 'Target paragraph',
    placeholder: 'Select a paragraph',
    blank: 'A suggestion replaces one paragraph only. Remove blank lines.',
  },
  {
    language: 'ja',
    heading: '段落の提案',
    summary: '第1版への提案を書く',
    caption:
      '提案は別に保存され、採用すると新しい版が作成されます。元の原稿が更新されると参照のみになります。',
    option: '第1段落 · First paragraph',
    quote: '第1版 First paragraph',
    target: '修正案',
    cancel: '提案を取り消す',
    save: '提案を保存',
    open: '未処理',
    stale: '元の原稿が更新されました。古い提案は参照用です。',
    switch: '最新版に切り替えて処理する',
    draft: '先に保存済みの下書きを処理してください。',
    keep: '元の段落を保持',
    accept: '提案を採用',
    author: '著者',
    paragraphLabel: '対象段落',
    placeholder: '段落を選択',
    blank: '提案は1段落のみ置き換えられます。空行を削除してください。',
  },
] as const)(
  'renders paragraph proposal controls and statuses in $language without changing proposal payloads',
  ({ language, heading, summary, caption, option, quote, target, cancel, save, open, stale, switch: switchLabel, draft, keep, accept, author, paragraphLabel, placeholder, blank }) => {
    chooseLanguage(language)
    const edition: Edition = {
      number: 1,
      body: 'First paragraph',
      by: 'Author',
      paragraphs: [{ id: 'p1', text: 'First paragraph', pending: [] }],
    }
    const latest: Edition = {
      ...edition,
      number: 2,
      paragraphs: [{ id: 'p1', text: 'Second version', pending: [] }],
    }
    const currentProposal: Proposal = {
      id: 'prop-current',
      version: 2,
      paragraphId: 'p1',
      by: '作者',
      body: 'Revised paragraph',
      status: 'open',
    }
    const oldProposal: Proposal = { ...currentProposal, id: 'prop-old', version: 1 }
    const send = vi.fn().mockResolvedValue(undefined)
    const actions = { busy: false, send } as unknown as DeskActions
    const run: DeskRun = { ...baseRun, versions: [edition, latest], proposals: [currentProposal] }

    const view = render(<Proposals run={run} actions={actions} edition={edition} select={vi.fn()} />)
    expect(screen.getByText(heading)).toBeTruthy()
    expect(screen.getByText(summary)).toBeTruthy()
    expect(screen.getByText(caption)).toBeTruthy()
    const paragraphSelect = screen.getByLabelText(paragraphLabel) as HTMLSelectElement
    expect([...paragraphSelect.options].map((item) => item.textContent)).toEqual([placeholder, option])
    fireEvent.change(paragraphSelect, { target: { value: 'p1' } })
    expect(screen.getByText(quote)).toBeTruthy()
    const textarea = screen.getByLabelText(target) as HTMLTextAreaElement
    expect(screen.getByRole('button', { name: cancel })).toBeTruthy()
    expect(screen.getByRole('button', { name: save })).toBeTruthy()
    expect(screen.getByText(new RegExp(open))).toBeTruthy()
    fireEvent.change(textarea, { target: { value: 'Line one\n\nLine two' } })
    expect(screen.getByText(blank)).toBeTruthy()
    view.unmount()

    const oldView = render(
      <Proposals run={{ ...run, proposals: [oldProposal] }} actions={actions} edition={latest} select={vi.fn()} />,
    )
    expect(screen.getByText(stale)).toBeTruthy()
    expect(screen.queryByRole('button', { name: switchLabel })).toBeNull()
    oldView.unmount()

    const switchView = render(
      <Proposals run={run} actions={actions} edition={edition} select={vi.fn()} />,
    )
    expect(screen.getByText(new RegExp(author))).toBeTruthy()
    expect(screen.getByRole('button', { name: switchLabel })).toBeTruthy()
    switchView.unmount()

    const draftView = render(
      <Proposals
        run={{ ...run, draft: { version: 2, body: 'Draft' } }}
        actions={actions}
        edition={latest}
        select={vi.fn()}
      />,
    )
    expect(screen.getByText(draft)).toBeTruthy()
    expect(screen.getByRole('button', { name: keep })).toBeTruthy()
    draftView.unmount()

    render(<Proposals run={run} actions={actions} edition={latest} select={vi.fn()} />)
    expect(screen.getByRole('button', { name: accept })).toBeTruthy()
    expect(screen.getByText(new RegExp(author))).toBeTruthy()
  },
)
