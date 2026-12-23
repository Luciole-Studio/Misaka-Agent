// @vitest-environment jsdom
import { QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { api, cache, type Material, type Setup } from './api'
import { chooseLanguage } from './locale'
import { Composer } from './Composer'
import { Projects } from './Home'
import { PlanCard } from './desk/PlanCard'
import { Reading } from './desk/Reading'
import { ResearchDesk } from './desk/ResearchDesk'
import { RunPage } from './desk/RunPage'
import { StudyPage } from './Study'
import type { DeskActions, DeskRun, DeskState, PrivateNote } from './desk/service'

beforeEach(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

afterEach(() => {
  cleanup()
  cache.clear()
  localStorage.clear()
  vi.restoreAllMocks()
})

const source: Material = { id: 'source-a', name: 'Source A', kind: 'txt', pages: 6, size: 100 }

const setup: Setup = {
  configured: true,
  provider: 'deepseek',
  model: 'flash',
  coordinatorModel: 'deepseek/flash',
  sisters: [],
  providers: [
    { id: 'deepseek', name: 'DeepSeek', models: ['flash'], hasCredential: true, credentialStorage: 'none' },
  ],
  preferences: {
    mode: 'standard',
    limit: 10,
    localOnly: false,
    model: '',
    terms: '',
    roles: {},
    readingFont: 'serif',
    recommendIndependent: true,
    readingSize: 'regular',
    textWidth: 'regular',
    sendKey: 'enter',
    warnRemaining: 1,
    notify: true,
    openLast: true,
  },
}

const desk: DeskState = { revision: 1, localOnly: [], notes: [], runs: [], sampleId: null }

it('updates composer labels, placeholder and status copy when the language changes', async () => {
  chooseLanguage('en')
  render(
    <QueryClientProvider client={cache}>
      <Composer
        text=""
        mode="research"
        docs={[source]}
        setText={vi.fn()}
        setMode={vi.fn()}
        onRemove={vi.fn()}
        onSend={vi.fn()}
        onUpload={vi.fn()}
        onLibrary={vi.fn()}
        onSettings={vi.fn()}
        model=""
        busy={false}
      />
    </QueryClientProvider>,
  )
  expect(screen.getByRole('textbox').getAttribute('placeholder')).toBe(
    'Describe your question, scope and deliverable…',
  )
  expect(screen.getByRole('button', { name: 'Select mode' }).textContent).toContain('New study')
  expect(screen.getByRole('button', { name: 'Deselect Source A' })).toBeTruthy()
  expect(screen.getByTitle('Connect a model to use chats and deep research')).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Send' }).getAttribute('title')).toBe('Send (Enter)')

  chooseLanguage('ja')
  await waitFor(() =>
    expect(screen.getByRole('textbox').getAttribute('placeholder')).toBe(
      '調査課題、範囲、期待する成果を入力…',
    ),
  )
  expect(screen.getByRole('button', { name: 'モードを選ぶ' }).textContent).toContain('新しい調査')
  expect(screen.getByRole('button', { name: 'Source Aの選択を解除' })).toBeTruthy()
  expect(screen.getByRole('button', { name: '送信' }).getAttribute('title')).toBe('送信 (Enter)')
})

it.each([
  ['en', 'Search projects or tasks', 'View archive', 'Back to projects'],
  ['ja', 'プロジェクトまたはタスクを検索', 'アーカイブを表示', 'プロジェクトに戻る'],
] as const)('renders project controls in %s', (language, search, archive, back) => {
  chooseLanguage(language)
  vi.spyOn(api, 'get').mockResolvedValue({ items: [] })
  render(
    <QueryClientProvider client={cache}>
      <Projects
        projects={[{ id: 'p', name: 'Project', createdAt: '' }]}
        w="p"
        open={vi.fn()}
        close={vi.fn()}
        notice={vi.fn()}
      />
    </QueryClientProvider>,
  )
  expect(screen.getByPlaceholderText(search)).toBeTruthy()
  fireEvent.click(screen.getByRole('button', { name: archive }))
  expect(screen.getByRole('button', { name: back })).toBeTruthy()
})

const run: DeskRun = {
  id: 'r1',
  question: 'Research question',
  mode: 'standard',
  sourceId: 'source-a',
  sourceVersion: '1234567890',
  planVersion: 2,
  practice: false,
  limit: 10,
  members: [],
  memberModels: {},
  independent: false,
  topic: '',
  first: 1,
  last: 6,
  model: 'provider/model',
  chosen: [],
  used: 0,
  error: '',
  status: 'planned',
  phase: '',
  findings: [],
  versions: [],
  adopted: null,
  issues: [],
  pending: [],
  sources: [],
}

it.each([
  ['zh-CN', '待批准', '计划第 2 版', '来源版 12345678', '批准并开始'],
  ['en', 'Awaiting approval', 'Plan version 2', 'Source version 12345678', 'Approve and start'],
  ['ja', '承認待ち', '計画の第2版', '原資料の版 12345678', '承認して開始'],
] as const)(
  'renders research status, source metadata and approval in %s',
  (language, status, plan, version, approve) => {
    chooseLanguage(language)
    const send = vi.fn()
    const actions = { busy: false, send, exportWord: vi.fn() } as unknown as DeskActions
    render(
      <RunPage
        run={run}
        name="Source A"
        actions={actions}
        notice={vi.fn()}
        read={vi.fn()}
        reread={vi.fn()}
      />,
    )
    expect(screen.getByRole('status').textContent).toBe(status)
    expect(screen.getByText(new RegExp(plan))).toBeTruthy()
    expect(screen.getByText(new RegExp(version))).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: approve }))
    expect(send).toHaveBeenCalledWith({ action: 'approve', runId: 'r1', planVersion: 2 })
  },
)

it.each([
  [
    'zh-CN',
    '上次请求未收到完整回执，可能已计费。继续可能重新发送并占用剩余额度。',
    '按原计划继续',
    '确认继续',
    '已要求两人使用不同模型。',
  ],
  [
    'en',
    'The previous request did not receive a complete receipt and may have been billed. Continuing may resend it and use the remaining budget.',
    'Continue with the current plan',
    'Resume',
    'The two readers are required to use different models.',
  ],
  [
    'ja',
    '前回のリクエストは完全な受領確認を受け取っておらず、課金されている可能性があります。続行すると再送され、残りの予算を使用する可能性があります。',
    '現在の計画で続行',
    '再開',
    '2人の初読者には異なるモデルを必須にしています。',
  ],
] as const)(
  'renders recovery warnings and resumes in %s',
  (language, warning, resume, confirm, twoReaders) => {
    chooseLanguage(language)
    const send = vi.fn()
    const actions = { busy: false, send, exportWord: vi.fn() } as unknown as DeskActions
    const interrupted: DeskRun = {
      ...run,
      status: 'interrupted',
      used: 1,
      independent: true,
      twoReaders: true,
      differentModels: true,
      members: ['Reader A', 'Reader B'],
      memberModels: { 'Reader A': 'provider/model', 'Reader B': 'provider/other' },
      topic: 'Neutral topic',
      receipts: [
        {
          id: 'receipt-a',
          by: 'Coordinator',
          model: 'provider/model',
          kind: 'study',
          pages: [],
          status: 'unknown',
        },
      ],
    }
    render(
      <RunPage
        run={interrupted}
        name="Source A"
        actions={actions}
        notice={vi.fn()}
        read={vi.fn()}
        reread={vi.fn()}
      />,
    )
    expect(screen.getByRole('alert').textContent).toBe(warning)
    expect(document.body.textContent).toContain(twoReaders)
    fireEvent.click(screen.getByRole('button', { name: resume }))
    fireEvent.click(screen.getByRole('button', { name: confirm }))
    expect(send).toHaveBeenCalledWith({ action: 'resume', runId: 'r1' })
  },
)

it.each([
  ['zh-CN', '作者草稿 · 基于第 2 版', '第 1 版 · Reviewer', '· 曾采用'],
  ['en', 'Author draft · Based on version 2', 'Version 1 · Reviewer', '· Previously adopted'],
  ['ja', '著者の下書き · 第2版を基に作成', '第1版 · Reviewer', '· 採用済み'],
] as const)('renders revoked draft metadata in %s', (language, draft, version, adopted) => {
  chooseLanguage(language)
  const actions = { busy: false, send: vi.fn(), exportWord: vi.fn() } as unknown as DeskActions
  const revoked: DeskRun = {
    ...run,
    status: 'revoked',
    adopted: 1,
    archivedDraft: { version: 2, body: 'Archived draft body' },
    archived: [{ number: 1, body: 'Archived edition body', by: 'Reviewer' }],
  }
  render(
    <RunPage
      run={revoked}
      name="Source A"
      actions={actions}
      notice={vi.fn()}
      read={vi.fn()}
      reread={vi.fn()}
    />,
  )
  expect(screen.getByText(draft)).toBeTruthy()
  expect(document.body.textContent).toContain(version)
  expect(document.body.textContent).toContain(adopted)
})

it.each([
  [
    'zh-CN',
    '设为仅本机阅读',
    '此材料将不能再加入模型对话和研究。原有对话和已发出的内容无法收回。',
    '确认仅本机阅读',
  ],
  [
    'en',
    'Set local-only',
    'This material will no longer be available for model chats or studies. Existing chats and content already sent cannot be recalled.',
    'Confirm local-only reading',
  ],
  [
    'ja',
    '端末内限定に設定',
    'この資料をモデル会話や調査に使用できなくなります。既存の会話と送信済みの内容は取り消せません。',
    '端末内限定を確認',
  ],
] as const)('renders privacy confirmation in %s', (language, change, warning, confirm) => {
  chooseLanguage(language)
  vi.spyOn(api, 'get').mockResolvedValue({ text: 'Source text', printedPage: null })
  render(
    <QueryClientProvider client={cache}>
      <ResearchDesk
        w="a"
        launch={{}}
        setup={setup}
        docs={[source]}
        desk={desk}
        notice={vi.fn()}
        read={vi.fn()}
        upload={vi.fn()}
        settings={vi.fn()}
      />
    </QueryClientProvider>,
  )
  fireEvent.click(screen.getByRole('button', { name: change }))
  expect(screen.getByText(warning)).toBeTruthy()
  expect(screen.getByRole('button', { name: confirm })).toBeTruthy()
})

it.each([
  [
    'zh-CN',
    '允许查阅范围',
    '全本 · 6 页',
    '总管 · deepseek/flash',
    '本次至少需要 1 次调用。',
    '批准后，所列模型可接收授权内容，所有成员共用上限。实际费用取决于服务商。',
    '生成计划',
  ],
  [
    'en',
    'Authorized page ranges',
    'Entire document · Pages: 6',
    'Coordinator · deepseek/flash',
    'Minimum calls required for this study: 1.',
    'After approval, the listed models may receive authorized content, and all members share the limit. Actual charges depend on the provider.',
    'Prepare plan',
  ],
  [
    'ja',
    '閲覧を許可したページ範囲',
    '全ページ · 6ページ',
    '調査責任者 · deepseek/flash',
    '今回の調査には少なくとも1回の呼び出しが必要です。',
    '承認後、一覧のモデルは許可された内容を受け取れます。すべてのメンバーで上限を共有します。実際の料金はサービス提供者によって異なります。',
    '計画を作成',
  ],
] as const)(
  'renders plan scope, budget and approval in %s',
  (language, scope, full, coordinator, budget, approval, plan) => {
    chooseLanguage(language)
    const send = vi.fn().mockResolvedValue({ runs: [] })
    const actions = { busy: false, send, exportWord: vi.fn() } as unknown as DeskActions
    render(
      <QueryClientProvider client={cache}>
        <PlanCard
          doc={source}
          practice={false}
          initial="Research question"
          notes={[]}
          setup={setup}
          actions={actions}
          notice={vi.fn()}
          settings={vi.fn()}
          openRun={vi.fn()}
          read={vi.fn()}
        />
      </QueryClientProvider>,
    )
    expect(screen.getByRole('heading', { name: scope })).toBeTruthy()
    expect(screen.getByRole('button', { name: full })).toBeTruthy()
    expect(screen.getByText(coordinator)).toBeTruthy()
    expect(screen.getByText(new RegExp(budget))).toBeTruthy()
    expect(screen.getByText(new RegExp(approval))).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: plan }))
    expect(send).toHaveBeenCalledWith(
      expect.objectContaining({ action: 'plan', question: 'Research question', mode: 'standard', limit: 10 }),
    )
  },
)

it.each([
  ['zh-CN', '研究输出语言', '简体中文', '日本語', 'English', '有些页可能没有文字层。请先核对可读范围。'],
  [
    'en',
    'Output language',
    'Simplified Chinese',
    'Japanese',
    'English',
    'Some pages may not have a text layer. Check the readable range first.',
  ],
  [
    'ja',
    '出力言語',
    '簡体中国語',
    '日本語',
    'English',
    '一部のページには文字レイヤーがない場合があります。まず閲覧可能な範囲を確認してください。',
  ],
] as const)(
  'renders plan output languages and OCR guidance in %s',
  (language, outputLanguage, chinese, japanese, english, ocr) => {
    chooseLanguage(language)
    const actions = { busy: false, send: vi.fn(), exportWord: vi.fn() } as unknown as DeskActions
    render(
      <QueryClientProvider client={cache}>
        <PlanCard
          doc={{ ...source, needsOcr: true }}
          practice={false}
          initial="Research question"
          notes={[]}
          setup={setup}
          actions={actions}
          notice={vi.fn()}
          settings={vi.fn()}
          openRun={vi.fn()}
          read={vi.fn()}
          languageControl
        />
      </QueryClientProvider>,
    )
    const select = screen.getByRole('combobox', { name: outputLanguage }) as HTMLSelectElement
    expect([...select.options].map((option) => option.textContent)).toEqual([chinese, japanese, english])
    expect(screen.getByText(ocr)).toBeTruthy()
  },
)

it.each([
  [
    'zh-CN',
    '写私注',
    '未选中片段时，引用本页全文',
    '个人批注',
    '保存私注',
    '这份材料的私注 · 1',
    '查看全文 · 601 字符',
  ],
  [
    'en',
    'Private notes',
    'If no passage is selected, quote the full page',
    'Private note',
    'Save private note',
    'Private notes on this material · 1',
    'View full text · 601 characters',
  ],
  [
    'ja',
    '個人メモ',
    '未選択の場合はページ全文を引用します',
    '個人メモ',
    'メモを保存',
    'この資料の個人メモ · 1',
    '全文を表示 · 601文字',
  ],
] as const)(
  'renders private note editing in %s',
  (language, heading, quote, annotation, save, notesHeading, fullText) => {
    chooseLanguage(language)
    vi.spyOn(api, 'get').mockResolvedValue({ text: 'Source text', printedPage: null })
    const actions = { busy: false, send: vi.fn(), exportWord: vi.fn() } as unknown as DeskActions
    const note: PrivateNote = {
      id: 'note-a',
      sourceId: source.id,
      page: 1,
      quote: 'Source text',
      text: 'a'.repeat(601),
      question: 'What needs verification?',
      version: 1,
      parentId: null,
      runId: null,
    }
    render(
      <QueryClientProvider client={cache}>
        <Reading
          w="a"
          doc={source}
          page={1}
          go={vi.fn()}
          notes={[note]}
          runs={[]}
          actions={actions}
          notice={vi.fn()}
          plan={vi.fn()}
          openRun={vi.fn()}
          read={vi.fn()}
        />
      </QueryClientProvider>,
    )
    expect(screen.getAllByRole('heading').some((node) => node.textContent?.startsWith(heading))).toBe(true)
    expect(screen.getByPlaceholderText(quote)).toBeTruthy()
    expect(screen.getByLabelText(annotation)).toBeTruthy()
    expect(screen.getByRole('button', { name: save })).toBeTruthy()
    expect(screen.getByRole('heading', { name: notesHeading })).toBeTruthy()
    expect(screen.getByText(fullText)).toBeTruthy()
  },
)

it.each([
  [
    'zh-CN',
    '研究过程 · 2 个节点',
    '前置节点',
    '未命名',
    '执行人 未提供 · 第 1 轮 · 尝试 2',
    '第 1 次 · 甲',
    '历史',
    '此节点尚未产生任务或文件。',
    '停止本次研究',
    '确认研究计划',
    '· 第 2 轮',
    '· 版本 v1',
    '写下需要修改的地方',
    '拒绝并停止',
    '提出修改',
    '返回',
    '运行中',
  ],
  [
    'en',
    'Research steps · 2 nodes',
    'Dependencies',
    'Untitled',
    'Assignee Not provided · Round 1 · Attempt 2',
    'Attempt 1 · 甲',
    'History',
    'This node has not produced any tasks or files yet.',
    'Stop this study',
    'Confirm research plan',
    '· Round 2',
    '· Version v1',
    'Describe what needs to change',
    'Decline and stop',
    'Suggest changes',
    'Back',
    'Running',
  ],
  [
    'ja',
    '調査プロセス · 2 ノード',
    '依存ノード',
    '無題',
    '担当 未提供 · 第1ラウンド · 試行 2',
    '第1回 · 甲',
    '履歴',
    'このノードにはまだタスクやファイルがありません。',
    'この調査を停止',
    '調査計画を確認',
    '· 第2ラウンド',
    '· バージョン v1',
    '変更したい点を記入',
    '拒否して停止',
    '修正を提案',
    '戻る',
    '実行中',
  ],
] as const)(
  'renders study nodes, assignments and reviews in %s without changing node identifiers',
  async (
    language,
    steps,
    dependencies,
    untitled,
    assignee,
    attemptHistory,
    history,
    emptyNode,
    stop,
    planConfirm,
    round,
    version,
    revisePlaceholder,
    declineStop,
    suggest,
    back,
    researching,
  ) => {
    chooseLanguage(language)
    const send = vi.fn()
    vi.spyOn(api, 'get').mockResolvedValue({
      id: 'study-1',
      workspaceId: 'workspace-a',
      question: 'Original study question',
      status: 'running',
      phase: '',
      ownerInstanceId: 'owner',
      revision: 1,
      allowedActions: ['stop', 'reject', 'revise', 'approve'],
      nodes: [
        {
          id: 'node-a',
          question: 'Original node question',
          status: 'running',
          kind: 'research',
          parents: ['missing-parent'],
          depth: 0,
          cards: [
            {
              id: 'card-a',
              title: 'Card A',
              status: 'completed',
              assignee: null,
              attempts: [
                { generation: 1, attempt: 1, status: 'completed', assignee: '甲' },
                { generation: 2, attempt: 2, status: 'completed', assignee: '甲' },
              ],
              kind: 'research',
              attempt: 2,
              round: 1,
            },
          ],
          artifacts: [],
        },
        {
          id: 'node-b',
          question: 'Empty node',
          status: 'queued',
          kind: 'research',
          parents: [],
          depth: 1,
          cards: [],
          artifacts: [],
        },
      ],
      reviews: [
        {
          kind: 'plan',
          nodeId: 'node-a',
          round: 2,
          toolCallId: 'call-1',
          version: 'v1-abcdef',
          summary: 'Review summary',
          details: '',
        },
        {
          kind: 'consent',
          nodeId: 'node-a',
          round: 2,
          toolCallId: 'call-2',
          summary: 'Consent summary',
          details: '',
        },
      ],
      questions: [],
      report: '',
      sourceIds: [],
    })
    vi.spyOn(api, 'post').mockImplementation(async (path, body) => {
      if (String(path).includes('/commands')) {
        send(body)
        return { status: 'completed' }
      }
      return { status: 'unknown' }
    })
    render(
      <QueryClientProvider client={cache}>
        <StudyPage
          outline={null}
          leaveSidebar={vi.fn()}
          multi={false}
          runId="study-1"
          w="workspace-a"
          notice={vi.fn()}
          read={vi.fn()}
        />
      </QueryClientProvider>,
    )
    expect(await screen.findByText(steps)).toBeTruthy()
    expect(screen.getAllByText(researching).length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: stop })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /Original node question/ }))
    expect(screen.getByText(new RegExp(dependencies)).closest('small')?.textContent).toContain(untitled)
    expect(screen.getByText(assignee)).toBeTruthy()
    fireEvent.click(screen.getByText(history))
    expect(document.body.textContent).toContain(attemptHistory)
    fireEvent.click(screen.getByRole('button', { name: /Empty node/ }))
    expect(screen.getByText(emptyNode)).toBeTruthy()
    expect(screen.getByText(new RegExp(planConfirm))).toBeTruthy()
    expect(screen.getAllByText(new RegExp(round)).length).toBeGreaterThan(0)
    expect(screen.getByText(new RegExp(version))).toBeTruthy()
    fireEvent.click(screen.getAllByRole('button', { name: suggest })[0])
    expect(screen.getByPlaceholderText(revisePlaceholder)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: back }))
    expect(screen.getByRole('button', { name: declineStop })).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: declineStop }))
    await waitFor(() =>
      expect(send).toHaveBeenCalledWith(
        expect.objectContaining({
          action: 'reject',
          review: expect.objectContaining({ toolCallId: 'call-1' }),
        }),
      ),
    )
  },
)

it.each([
  ['zh-CN', '审批策略未知', '每步手动审批', '范围内自动执行', '等待计划批准'],
  [
    'en',
    'Approval policy unknown',
    'Manual approval per step',
    'Auto-execute within scope',
    'Waiting for plan approval',
  ],
  ['ja', '承認ポリシー不明', '各手順を手動承認', '範囲内で自動実行', '計画の承認待ち'],
] as const)(
  'renders StudyPage effective approval policy and waitingReason in %s',
  async (language, unknownLabel, manualLabel, autoLabel, waitingLabel) => {
    chooseLanguage(language)
    const baseStudy = {
      id: 'study-policy',
      workspaceId: 'workspace-a',
      question: 'Policy check',
      status: 'waiting_approval',
      phase: 'waiting_approval',
      ownerInstanceId: 'owner-1',
      revision: 1,
      allowedActions: [],
      nodes: [],
      reviews: [],
      questions: [],
      report: '',
      sourceIds: [],
    }
    vi.spyOn(api, 'get')
      .mockResolvedValueOnce({ ...baseStudy, waitingReason: 'plan_approval' })
      .mockResolvedValueOnce({
        ...baseStudy,
        limits: { planApproval: true, maxDepth: 1, maxNodes: 3, parallel: 1, sisterParallel: 2 },
        waitingReason: 'plan_approval',
      })
      .mockResolvedValueOnce({
        ...baseStudy,
        limits: { planApproval: false, maxDepth: 1, maxNodes: 3, parallel: 1, sisterParallel: 2 },
        waitingReason: null,
      })

    const first = render(
      <QueryClientProvider client={cache}>
        <StudyPage
          outline={null}
          leaveSidebar={vi.fn()}
          multi={false}
          runId="study-policy-legacy"
          w="workspace-a"
          notice={vi.fn()}
          read={vi.fn()}
        />
      </QueryClientProvider>,
    )
    expect(await screen.findByText(unknownLabel)).toBeTruthy()
    expect(screen.getByText(waitingLabel)).toBeTruthy()
    first.unmount()
    cache.clear()

    const second = render(
      <QueryClientProvider client={cache}>
        <StudyPage
          outline={null}
          leaveSidebar={vi.fn()}
          multi={false}
          runId="study-policy-manual"
          w="workspace-a"
          notice={vi.fn()}
          read={vi.fn()}
        />
      </QueryClientProvider>,
    )
    expect(await screen.findByText(manualLabel)).toBeTruthy()
    expect(screen.getByText(waitingLabel)).toBeTruthy()
    second.unmount()
    cache.clear()

    render(
      <QueryClientProvider client={cache}>
        <StudyPage
          outline={null}
          leaveSidebar={vi.fn()}
          multi={false}
          runId="study-policy-auto"
          w="workspace-a"
          notice={vi.fn()}
          read={vi.fn()}
        />
      </QueryClientProvider>,
    )
    expect(await screen.findByText(autoLabel)).toBeTruthy()
    expect(screen.queryByText(waitingLabel)).toBeNull()
  },
)
