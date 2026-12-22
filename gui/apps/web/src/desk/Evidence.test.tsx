// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { chooseLanguage } from '../locale'
import { CheckForm, EvidenceList, IssueList } from './Evidence'
import type { DeskRun, Edition, Evidence, Issue } from './service'

const evidence: Evidence = {
  paragraphId: 'p1',
  sourceId: 'source-a',
  label: 'Source A',
  page: 2,
  quote: 'Source quotation',
  version: 'source-v1',
  start: 0,
  end: 16,
  relation: 'support',
  reason: 'Evidence reason',
  verified: false,
  printedPage: 'ii',
  layer: 'layer-v1',
}
const edition: Edition = {
  number: 1,
  by: 'Author',
  body: 'Manuscript body',
  paragraphs: [
    { id: 'p1', text: 'Paragraph one', pending: [] },
    { id: 'p2', text: 'Paragraph two', pending: ['Pending issue'] },
  ],
  sources: [evidence],
  links: [{ noteId: 'note-1', noteVersion: 1, part: 'question', page: 2, paragraphIds: ['p1'] }],
}
const run: DeskRun = {
  id: 'run-1',
  question: 'Research question',
  mode: 'standard',
  sourceId: 'source-a',
  sourceVersion: 'source-v1',
  planVersion: 0,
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
  status: 'done',
  phase: '',
  findings: [],
  versions: [edition],
  adopted: null,
  issues: [],
  pending: [],
  sources: [evidence],
}
const issues: Issue[] = [
  {
    question: 'Question one',
    decision: '待核',
    reason: 'Reason one',
    by: 'Reader',
    page: 2,
    impact: 'Shared impact',
  },
  { question: 'Question two', decision: '保留', reason: 'Reason two', impact: 'Shared impact' },
]

afterEach(() => {
  cleanup()
  localStorage.clear()
  sessionStorage.clear()
  chooseLanguage('zh-CN')
  vi.restoreAllMocks()
})

it('updates evidence labels when the language changes', () => {
  chooseLanguage('zh-CN')
  const view = (language: string) => {
    chooseLanguage(language)
    return <EvidenceList edition={edition} sources={[evidence]} read={vi.fn()} />
  }
  const { rerender } = render(view('zh-CN'))
  expect(screen.getByText('本轮依据')).toBeTruthy()
  rerender(view('en'))
  expect(screen.getByText('Sources')).toBeTruthy()
  rerender(view('ja'))
  expect(screen.getByText('今回の根拠')).toBeTruthy()
})

it.each([
  [
    'zh-CN',
    '本轮依据',
    '按段落查依据',
    '全部段落 · 1 条依据',
    '页码指向原文。请核对上下文、同页反例和适用范围。',
    '共读线索在稿件中的位置',
    '第 2 页 · Source A',
    '支持',
    '仍需核对',
    '第 1–16 字',
    '· 印刷页码 ii',
    '· 来源版 source-v',
    '· 文字层 layer-v',
  ],
  [
    'en',
    'Sources',
    'Evidence by paragraph',
    'All paragraphs · Evidence count: 1',
    'Page numbers refer to the source. Check the context, counterexamples on the same page and scope.',
    'Where reading notes appear in the draft',
    'Page 2 · Source A',
    'Support',
    'Still needs review',
    'Characters 1–16',
    '· Printed page ii',
    '· Source version source-v',
    '· Text layer layer-v',
  ],
  [
    'ja',
    '今回の根拠',
    '段落ごとの根拠',
    'すべての段落 · 根拠1件',
    'ページ番号は原文を指します。文脈、同じページの反例、適用範囲を確認してください。',
    '共読の手がかりが原稿内の位置',
    '2ページ · Source A',
    '支持',
    'まだ確認が必要です',
    '1～16文字',
    '· 印刷ページ ii',
    '· 原資料の版 source-v',
    '· 文字レイヤー layer-v',
  ],
] as const)(
  'renders evidence metadata in %s',
  (
    language,
    heading,
    filter,
    all,
    caption,
    links,
    page,
    relation,
    status,
    characters,
    printed,
    sourceVersion,
    layer,
  ) => {
    chooseLanguage(language)
    render(<EvidenceList edition={edition} sources={[evidence]} read={vi.fn()} />)
    expect(screen.getByRole('heading', { name: heading })).toBeTruthy()
    expect(screen.getByRole('combobox', { name: filter })).toBeTruthy()
    expect(screen.getByRole('option', { name: all })).toBeTruthy()
    expect(screen.getByText(caption)).toBeTruthy()
    expect(screen.getByText(links)).toBeTruthy()
    expect(screen.getByRole('button', { name: page })).toBeTruthy()
    expect(screen.getByText(relation)).toBeTruthy()
    for (const text of [status, characters, printed, sourceVersion, layer])
      expect(document.body.textContent).toContain(text)
  },
)

it.each([
  [
    'zh-CN',
    '原文页码',
    '核对原句',
    '核对理由',
    '与本段的关系',
    '记入本次修改',
    '粘贴本页连续原文。正文中需标明对应页码，如 [1:3]。',
    '这句话能说明什么？还缺哪些依据？',
  ],
  [
    'en',
    'Source page',
    'Check quotation',
    'Reason',
    'Relation to paragraph',
    'Save verification',
    'Paste a continuous passage from this page. Mark the corresponding page in the draft, e.g. [1:3].',
    'What does this passage show? What evidence is still missing?',
  ],
  [
    'ja',
    '原文ページ',
    '引用を照合',
    '確認理由',
    '段落との関係',
    '修正に記録',
    'このページの連続した原文を貼り付けてください。本文には対応するページ番号を記入します（例：[1:3]）。',
    'この文章は何を示していますか。どの根拠が不足していますか。',
  ],
] as const)(
  'keeps quotation-check payloads stable in %s',
  (language, page, quote, reason, relation, save, quotePlaceholder, reasonPlaceholder) => {
    chooseLanguage(language)
    const saveCheck = vi.fn()
    render(
      <CheckForm
        run={run}
        edition={edition}
        sources={[evidence]}
        read={vi.fn()}
        save={saveCheck}
        cancel={vi.fn()}
      />,
    )
    fireEvent.change(screen.getByLabelText(page), { target: { value: '2' } })
    fireEvent.change(screen.getByPlaceholderText(quotePlaceholder), {
      target: { value: 'Checked quotation' },
    })
    fireEvent.change(screen.getByLabelText(reason), { target: { value: 'Checked reason' } })
    fireEvent.change(screen.getByRole('combobox', { name: relation }), { target: { value: 'support' } })
    fireEvent.click(screen.getByRole('button', { name: save }))
    expect(saveCheck).toHaveBeenCalledWith({
      paragraphId: 'p1',
      page: 2,
      quote: 'Checked quotation',
      relation: 'support',
      reason: 'Checked reason',
    })
    expect(screen.getByPlaceholderText(reasonPlaceholder)).toBeTruthy()
  },
)

it.each([
  ['zh-CN', '问题去向', '只看待核的', '按争议查看', '第 1 项处理决定', ['待核', '修订', '保留', '暂不采纳']],
  [
    'en',
    'Handling',
    'Pending only',
    'Group by issue',
    'Decision for item 1',
    ['Pending', 'Revise', 'Keep', 'Do not adopt for now'],
  ],
  [
    'ja',
    '対応状況',
    '未確認のみ',
    '論点別に表示',
    '第1項の対応決定',
    ['要確認', '修正', '保持', '当面採用しない'],
  ],
] as const)(
  'translates issue decisions without changing their stored values in %s',
  (language, heading, pending, group, decisionLabel, options) => {
    chooseLanguage(language)
    const change = vi.fn()
    render(
      <IssueList
        items={issues}
        checks={[{ index: 1, decision: '待核', reason: '' }]}
        change={change}
        read={vi.fn()}
      />,
    )
    expect(screen.getByRole('heading', { name: heading })).toBeTruthy()
    expect(document.body.textContent).toContain(pending)
    expect(screen.getByLabelText(group)).toBeTruthy()
    const select = screen.getByLabelText(decisionLabel) as HTMLSelectElement
    expect([...select.options].map((option) => option.value)).toEqual(['待核', '修订', '保留', '暂不采纳'])
    expect([...select.options].map((option) => option.textContent)).toEqual(options)
    fireEvent.change(select, { target: { value: '修订' } })
    expect(change).toHaveBeenCalledWith([{ index: 1, decision: '修订', reason: '' }])
  },
)

it('renders formal issue delivery, answer, adoption, manuscript impact, and paragraph IDs', () => {
  chooseLanguage('zh-CN')
  const formalIssues: Issue[] = [
    {
      by: '成员甲',
      sourceId: 'source-a',
      sourceNumber: 1,
      page: 3,
      question: '引用范围过宽',
      impact: '核心结论',
      check: '核对第 3 页限制条件',
      quote: '仅适用于早期样本',
      condition: '补充晚期样本后可改判',
      missingEvidence: true,
      decision: '保留',
      reason: '作者认为限制条件已在前文说明',
      checkedBy: '总管',
      delivered: true,
      answered: true,
      adopted: false,
      manuscriptAction: 'retained',
      manuscriptParagraphIds: ['p1', 'p3'],
    },
    {
      by: '成员乙',
      page: 5,
      question: '迟到反证',
      decision: '待核',
      reason: '尚未完成复核',
      delivered: false,
      answered: false,
      adopted: null,
      manuscriptAction: 'pending',
    },
  ]
  render(<IssueList items={formalIssues} read={vi.fn()} />)
  const text = document.body.textContent ?? ''
  expect(text).toContain('材料 1')
  expect(text).toContain('仅适用于早期样本')
  expect(text).toContain('补充晚期样本后可改判')
  expect(text).toContain('缺少证据')
  expect(text).toContain('送达：已送达')
  expect(text).toContain('答复：已答复')
  expect(text).toContain('采纳：未采纳')
  expect(text).toContain('稿件影响：保留原稿')
  expect(text).toContain('关联段落：p1、p3')

  expect(text).toContain('送达：未送达')
  expect(text).toContain('答复：未答复')
  expect(text).toContain('采纳：待决定')
  expect(text).toContain('稿件影响：待处理')
})

it('does not render speculative formal statuses on legacy issues', () => {
  chooseLanguage('zh-CN')
  const legacy: Issue[] = [{ question: '旧问题', decision: '保留', reason: '旧理由' }]
  render(<IssueList items={legacy} read={vi.fn()} />)
  const text = document.body.textContent ?? ''
  expect(text).toContain('旧问题')
  expect(text).not.toContain('送达：')
  expect(text).not.toContain('答复：')
  expect(text).not.toContain('采纳：')
  expect(text).not.toContain('稿件影响：')
})
