// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, cleanup, within } from '@testing-library/react'
import { PlanCard } from './PlanCard'
import { RunPage } from './RunPage'
import type { DeskRun, PrivateNote } from './service'

const doc = { id: 'b', name: '清溪县赈簿', pages: 12, kind: 'txt', size: 3400 }
const note = {
  id: 'n1',
  version: 2,
  page: 9,
  sourceId: 'b',
  text: '私人标记-410',
  question: '统计范围？',
  quote: '另行发给',
  parentId: null,
  runId: null,
}
const setup = {
  configured: true,
  model: 'a1',
  coordinatorModel: 'A/a1',
  provider: 'A',
  providers: [],
  sisters: ['甲', '乙', '丙'],
  sisterModels: { 甲: 'A/a1', 乙: 'A/a2', 丙: 'A/a3' },
}
const plan = {
  sourceId: 'b',
  first: 1,
  last: 12,
  ranges: [
    { first: 1, last: 2 },
    { first: 9, last: 12 },
  ],
  members: ['甲', '乙'],
  memberModels: setup.sisterModels,
  mode: 'standard',
  question: '谁能领粮？',
  model: 'A/a1',
  practice: false,
  limit: 4,
  independent: true,
  topic: '赈灾',
  chosen: [],
  planVersion: 1,
} as const
const run: DeskRun = {
  ...plan,
  members: [...plan.members],
  ranges: [...plan.ranges],
  chosen: [],
  id: 'r1',
  used: 0,
  phase: '',
  status: 'planned',
  error: '',
  findings: [],
  issues: [],
  pending: [],
  versions: [],
  sources: [],
  adopted: null,
  stages: [
    { by: '甲', kind: 'select', label: '自主选页' },
    { by: '甲', kind: 'cold', label: '独立初读' },
    { by: '乙', kind: 'evidence', label: '分工取证' },
    { by: '总管', kind: 'final', label: '交稿' },
  ],
}
const source = {
  label: '赈簿',
  page: 9,
  quote: '另行发给',
  version: 'abc',
  start: 2345,
  end: 2349,
  before: '例外情形，',
  after: '。详见表后。',
  paragraphId: 'p1',
  layer: 'text',
  relation: 'contradict' as const,
  verified: false,
  reason: '与结论相反',
}
const paragraph = { id: 'p1', text: '领取范围待定 [1:9]', pending: ['需核对范围'] }
const version = {
  number: 1,
  body: paragraph.text,
  by: '总管',
  paragraphs: [paragraph],
  sources: [source],
  pending: ['需核对范围'],
}
const delivered: DeskRun = { ...run, status: 'limited', versions: [version] }
function props(data: DeskRun) {
  return {
    run: data,
    name: doc.name,
    notice: vi.fn(),
    read: vi.fn(),
    reread: vi.fn(),
    actions: { busy: false, send: vi.fn(), exportWord: vi.fn() },
  }
}
const click = (name: string) => fireEvent.click(screen.getByRole('button', { name }))
const fill = (label: string, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } })
const blocked = (name: string) => (screen.getByRole('button', { name }) as HTMLButtonElement).disabled
afterEach(cleanup)

it('shows the confirmed stage-specific override alongside recipient defaults before approval', () => {
  const defaults = { endpoint: 'local.test', requested: 'auto', maxOutput: 2000, reasoning: 'medium' }
  render(
    <RunPage
      {...props({
        ...run,
        generationResolved: { 甲: defaults },
        generationByStage: { 甲: { select: { ...defaults, maxOutput: 500, reasoning: 'high' } } },
      })}
    />,
  )
  expect(screen.getByText(/甲 · 独立选材 · 窗口 自动 · 输出 500 · 推理 高/)).toBeTruthy()
  expect(screen.getByText(/甲 · 窗口 自动 .*推理 中/)).toBeTruthy()
})

it('shows service addresses only for the coordinator and selected recipients', () => {
  const { actions, notice, read } = props(run)
  const providers = ['default', 'lead', 'reader', 'other'].map((id) => ({
    id,
    name: id,
    models: ['a1'],
    hasCredential: true,
    baseUrl: 'https://' + id + '.invalid/v1',
  }))
  render(
    <PlanCard
      {...{ doc, actions, notice, read }}
      setup={{
        ...setup,
        provider: 'default',
        providers,
        coordinatorModel: 'lead/a1',
        sisters: ['甲', '乙', '丙'],
        sisterModels: { 甲: 'reader/a1', 乙: 'other/a1', 丙: 'step5-air/step-5' },
      }}
      notes={[]}
      practice={false}
      initial="谁可领粮"
      settings={vi.fn()}
      openRun={vi.fn()}
    />,
  )
  const recipients = screen.getByText('接收人及用量').parentElement!
  expect(recipients.textContent).toContain('https://lead.invalid/v1')
  expect(recipients.textContent).not.toContain('https://default.invalid/v1')
  expect(recipients.textContent).not.toContain('https://reader.invalid/v1')
  fireEvent.click(screen.getByLabelText('甲 · reader/a1'))
  expect(recipients.textContent).toContain('https://reader.invalid/v1')
  expect(recipients.textContent).not.toContain('https://other.invalid/v1')
  fireEvent.click(screen.getByLabelText('甲 · reader/a1'))
  expect(recipients.textContent).not.toContain('https://reader.invalid/v1')
  expect(recipients.textContent).not.toContain('Step-5 网关')
  fill('本次调用上限', '3')
  expect(blocked('生成计划')).toBe(false)
  fireEvent.click(screen.getByLabelText('丙 · step5-air/step-5'))
  expect(recipients.textContent).toContain('服务地址未提供')
  expect(recipients.textContent).toContain('Step-5 网关')
  expect(blocked('生成计划')).toBe(true)
})

it('releases an unsent reservation without reporting token use, exposing material or advancing the step', () => {
  const p = props({
    ...run,
    status: 'interrupted',
    used: 0,
    receipts: [
      {
        id: 'r',
        by: '甲',
        kind: 'select',
        model: 'A/a1',
        sequence: 1,
        stageIndex: 0,
        status: 'unsent',
        directoryPages: [1, 2],
        pages: [1],
        inputChars: 200,
      },
    ],
  })
  render(<RunPage {...p} />)
  expect(screen.getByText('0 / 4 步有完成回执')).toBeTruthy()
  expect(screen.getByText('0 / 4 次调用 · 剩余 4 次')).toBeTruthy()
  fireEvent.click(screen.getByText(/调用记录 · 0/))
  expect(screen.getByText('自主选页 · 未发出，额度已释放')).toBeTruthy()
  expect(screen.queryByText(/用量未知|输入 200|原文 · 1 页/)).toBeNull()
  click('按原计划继续')
  expect(p.actions.send).toHaveBeenCalledWith({ action: 'resume', runId: 'r1' })
})

it('sorts repeated tasks by sequence and matches stageIndex, preserving a reused sequence but deduplicating its receipt id', () => {
  const step = { by: '乙', kind: 'evidence', model: 'A/a2', pages: [2], status: 'completed' as const }
  const first = { ...step, id: 'first', sequence: 1, stageIndex: 0, tokens: 11 }
  const p = props({
    ...run,
    status: 'interrupted',
    used: 2,
    stages: [
      { by: '乙', kind: 'evidence', label: '交叉核对' },
      { by: '乙', kind: 'evidence', label: '指定补查' },
    ],
    receipts: [
      { ...step, id: 'before', sequence: 2, stageIndex: 1, status: 'unsent' },
      {
        ...step,
        id: 'after',
        sequence: 2,
        stageIndex: 1,
        tokens: 55,
        invalid: true,
        responseModel: 'provider-other',
      },
      first,
      first,
    ],
  })
  render(<RunPage {...p} />)
  expect(screen.getByText('1 / 2 步有完成回执')).toBeTruthy()
  fireEvent.click(screen.getByText(/调用记录 · 2/))
  const headings = screen.getAllByText(/^(交叉核对|指定补查) · /, { selector: 'b' })
  expect(headings.map((el) => el.textContent)).toEqual([
    '交叉核对 · 已完成',
    '指定补查 · 未发出，额度已释放',
    '指定补查 · 未通过核对',
  ])
  expect(screen.getByText(/已报告 66 tokens/)).toBeTruthy()
  expect(screen.getByText('服务方回报模型 · provider-other')).toBeTruthy()
  expect(screen.queryByText(/可能已计费/)).toBeNull()
})

it('keeps an invalid response on its own stage, masking raw provider diagnostics', () => {
  const p = props({
    ...run,
    status: 'interrupted',
    used: 1,
    error: 'HTTP 401 Authorization: Bearer test-private-marker',
    stages: [
      { by: '乙', kind: 'evidence', label: '首先取证' },
      { by: '乙', kind: 'evidence', label: '再次取证' },
    ],
    receipts: [
      {
        id: 'bad',
        by: '乙',
        kind: 'evidence',
        stageIndex: 1,
        model: 'A/a2',
        pages: [1],
        status: 'completed',
        invalid: true,
        tokens: 33,
      },
    ],
  })
  render(<RunPage {...p} />)
  expect(screen.getByText('0 / 2 步有完成回执')).toBeTruthy()
  expect(screen.getAllByRole('listitem')[1].textContent).toContain('未通过核对')
  expect(screen.getByRole('alert').textContent).toContain('401')
  expect(document.body.textContent).not.toContain('test-private-marker')
})

it('keeps disjoint ranges and the reviewed note version, excluding private notes in the gaps', () => {
  const { actions, notice, read } = props(run)
  const notes: PrivateNote[] = [
    note,
    { ...note, page: 6, id: 'n2' },
    { ...note, firstPage: 1, lastPage: 12, id: 'return', page: 10, runId: 'old' },
  ]
  render(
    <PlanCard
      {...{ doc, notes, setup, actions, notice, read }}
      practice={false}
      initial="试查发放范围"
      settings={vi.fn()}
      openRun={vi.fn()}
    />,
  )
  fill('结束页', '2')
  click('添加页段')
  fill('第 2 段起始页', '9')
  fill('第 2 段结束页', '12')
  expect(screen.queryByLabelText('提交问题 · 第 6 页')).toBeNull()
  expect(screen.queryByLabelText('提交问题 · 第 10 页')).toBeNull()
  fireEvent.click(screen.getByLabelText('提交问题 · 第 9 页'))
  fill('本次调用上限', '1')
  click('生成计划')
  expect(actions.send).toHaveBeenCalledWith(
    expect.objectContaining({
      first: 1,
      last: 12,
      ranges: plan.ranges,
      limit: 1,
      planVersion: 1,
      chosen: [{ noteId: 'n1', noteVersion: 2, part: 'question', value: note.question }],
    }),
  )
  expect(JSON.stringify(actions.send.mock.calls)).not.toContain('410')
})

it('blocks a changed annotation and charges for each real reader’s page selection before submission', () => {
  const { actions, notice, read } = props(run)
  const card = (n: PrivateNote) => (
    <PlanCard
      {...{ doc, setup, actions, notice, read }}
      practice={false}
      notes={[n]}
      initial="谁可领粮"
      settings={vi.fn()}
      openRun={vi.fn()}
    />
  )
  const { rerender } = render(card(note))
  fireEvent.click(screen.getByLabelText('提交问题 · 第 9 页'))
  click('深度')
  fireEvent.click(screen.getByLabelText('丙 · A/a3'))
  fireEvent.click(screen.getByLabelText('独立初读'))
  fireEvent.click(screen.getByLabelText(/也让 乙 单独初读/))
  fill('中性主题', '本县赈灾')
  fill('本次调用上限', '7')
  expect(blocked('生成计划')).toBe(true)
  fill('本次调用上限', '8')
  expect(blocked('生成计划')).toBe(false)
  rerender(card({ ...note, version: 3 }))
  expect(blocked('生成计划')).toBe(true)
  expect(actions.send).not.toHaveBeenCalled()
})

it('queues a directed inquiry for the next ordinary step only, with its exact authorized page', () => {
  const p = props(run)
  render(<RunPage {...p} />)
  fireEvent.click(screen.getByText('指名追问'))
  const target = screen.getByLabelText('收件成员')
  expect(within(target).queryByText('甲')).toBeNull()
  fill('收件成员', '乙')
  fill('追问页码', '3')
  fill('追问内容', '检查表尾。')
  expect(blocked('加入追问')).toBe(true)
  fill('追问页码', '9')
  click('加入追问')
  expect(p.actions.send).toHaveBeenCalledWith({
    action: 'ask',
    runId: 'r1',
    by: '乙',
    page: 9,
    question: '检查表尾。',
  })
  click('批准并开始')
  expect(p.actions.send).toHaveBeenCalledWith({ action: 'approve', runId: 'r1', planVersion: 1 })
})

it('keeps unknown usage visible, prevents resending a reserved request and asks before retrying', () => {
  const receipt = {
    id: 'c1',
    by: '甲',
    model: 'A/a1',
    kind: 'select',
    pages: [],
    tokens: null,
    status: 'reserved' as const,
  }
  const p = props({ ...run, status: 'interrupted', receipts: [receipt], used: 1, limit: 5, canClose: false })
  const { rerender } = render(<RunPage {...p} />)
  expect(screen.queryByRole('button', { name: '按原计划继续' })).toBeNull()
  rerender(<RunPage {...p} run={{ ...p.run, receipts: [{ ...receipt, status: 'unknown' }] }} />)
  expect(screen.getByText(/可能已计费/)).toBeTruthy()
  click('按原计划继续')
  expect(p.actions.send).not.toHaveBeenCalled()
  click('确认继续')
  expect(p.actions.send).toHaveBeenCalledWith({ action: 'resume', runId: 'r1' })
  expect(screen.queryByText('结束研究并取回阶段稿')).toBeNull()
})

it('locates a counterexample beyond the page opening with exact offsets, separate from verification', () => {
  const p = props(delivered)
  render(<RunPage {...p} />)
  expect(screen.getByText('反驳')).toBeTruthy()
  expect(screen.getByText('与结论相反')).toBeTruthy()
  expect(screen.getByText(source.quote, { selector: 'mark' })).toBeTruthy()
  click('材料 1 · 第 9 页')
  expect(p.read).toHaveBeenCalledWith(9, { start: 2345, end: 2349, quote: '另行发给' })
  expect(screen.getByText('采用此版')).toBeTruthy()
  expect(p.actions.send).not.toHaveBeenCalled()
})

it('keeps an interrupted first draft available without offering adoption', () => {
  const p = props({ ...delivered, partial: true })
  render(<RunPage {...p} />)
  expect(screen.queryByText('采用此版')).toBeNull()
  expect(p.actions.send).not.toHaveBeenCalled()
})

it('allows adoption after a member cutoff or an author replacement of a partial first edition', () => {
  const p = props({ ...delivered, partial: true, incompleteFirst: false })
  const { rerender } = render(<RunPage {...p} />)
  click('采用此版')
  expect(p.actions.send).toHaveBeenCalledWith({ action: 'adopt', runId: p.run.id, version: 1 })
  const revised = { ...version, number: 2, by: '作者', body: '作者完成稿 [1:9]' }
  rerender(<RunPage {...p} run={{ ...p.run, incompleteFirst: true, versions: [version, revised] }} />)
  click('采用此版')
  expect(p.actions.send).toHaveBeenLastCalledWith({ action: 'adopt', runId: p.run.id, version: 2 })
})

it('previews persisted visible text without exposing a revoked draft', () => {
  const active = { ...run, workingText: '尚未写完的研究稿', status: 'running' as const }
  const { rerender } = render(<RunPage {...props(active)} />)
  expect(screen.getByText('尚未写完的研究稿')).toBeTruthy()
  rerender(<RunPage {...props({ ...active, status: 'revoked' })} />)
  expect(screen.queryByText('尚未写完的研究稿')).toBeNull()
})

it('saves a draft separately, restores the exact base and preserves unsaved edits when the base advances', () => {
  const draft = { id: 'd1', version: 1, body: '仅保存在本机 [1:9]', review: '' }
  const p = props({ ...delivered, draft })
  const { rerender } = render(<RunPage {...p} />)
  click('继续编辑草稿')
  const editor = screen.getByLabelText('稿件正文') as HTMLTextAreaElement
  expect(editor.value).toBe(draft.body)
  fill('稿件正文', '我的新改动 [1:9]')
  click('保存草稿')
  expect(p.actions.send).toHaveBeenCalledWith(
    expect.objectContaining({ action: 'draft', runId: 'r1', draftId: 'd1', version: 1, body: editor.value }),
  )
  rerender(
    <RunPage
      {...p}
      run={{ ...p.run, versions: [version, { ...version, number: 2, body: '另一窗口修改的正文' }] }}
    />,
  )
  expect(editor.value).toBe('我的新改动 [1:9]')
  expect(blocked('保存新版本')).toBe(true)
  expect(blocked('保存草稿')).toBe(true)
  expect(p.actions.send).toHaveBeenCalledTimes(1)
})

it('records a paragraph review without forcing a body change, preserving opposite quotes on the same page', () => {
  const p = props(delivered)
  render(<RunPage {...p} />)
  click('编辑正文')
  click('添加原句核对')
  fill('原文页码', '9')
  fill('核对原句', '另行发给')
  fill('与本段的关系', 'contradict')
  fill('核对理由', '注明例外。')
  click('记入本次修改')
  click('保存新版本')
  expect(p.actions.send).toHaveBeenCalledWith(
    expect.objectContaining({
      action: 'revise',
      version: 1,
      body: version.body,
      checks: [
        { paragraphId: 'p1', page: 9, quote: '另行发给', relation: 'contradict', reason: '注明例外。' },
      ],
    }),
  )
})

it('permits only proposals on the current base, keeping a late suggestion available for comparison', () => {
  const proposal = {
    id: 'late',
    paragraphId: 'p1',
    body: '只看登记 [1:9]',
    by: '作者',
    version: 1,
    status: 'open' as const,
  }
  const p = props({
    ...delivered,
    versions: [version, { ...version, number: 2 }],
    proposals: [proposal, { ...proposal, id: 'now', version: 2 }],
  })
  render(<RunPage {...p} />)
  expect(screen.getByText(/底稿已更新/)).toBeTruthy()
  expect(screen.getAllByRole('button', { name: '采用这段建议' })).toHaveLength(1)
  click('采用这段建议')
  expect(p.actions.send).toHaveBeenCalledWith({
    action: 'accept',
    runId: 'r1',
    version: 2,
    proposalId: 'now',
  })
})

it('distinguishes the directory, page choice and material supplied, including a repeated ordinary step', () => {
  const p = props({
    ...run,
    status: 'stopped',
    limit: 6,
    used: 3,
    stages: [
      ...run.stages!.slice(0, 3),
      { by: '乙', kind: 'evidence', label: '定向补证', readPages: [9] },
      run.stages![3],
    ],
    receipts: [
      {
        id: 'a',
        kind: 'select',
        by: '甲',
        model: 'A/a1',
        directoryPages: [1, 2, 9, 10, 11, 12],
        pages: [],
        selectedPages: [9, 12],
        status: 'completed',
        tokens: 0,
      },
      { id: 'b', kind: 'cold', by: '甲', model: 'A/a1', pages: [9, 12], status: 'completed', tokens: 36 },
      {
        id: 'c',
        kind: 'evidence',
        by: '乙',
        model: 'A/a2',
        directoryPages: [1, 2, 9, 10, 11, 12],
        pages: [1, 2, 9, 10],
        selectedPages: [9],
        status: 'completed',
        tokens: null,
      },
    ],
  })
  render(<RunPage {...p} />)
  expect(screen.getByText('3 / 5 步有完成回执')).toBeTruthy()
  fireEvent.click(screen.getByText(/调用记录 · 3/))
  expect(screen.getAllByText('目录 · 6 页')).toHaveLength(2)
  expect(screen.getByText('选取 · 2 页')).toBeTruthy()
  expect(screen.getByText('原文 · 2 页')).toBeTruthy()
  expect(screen.getByText('服务商报告 0 tokens')).toBeTruthy()
  fireEvent.click(screen.getByText('指名追问'))
  expect(within(screen.getByLabelText('收件成员')).getByText('乙')).toBeTruthy()
  expect(p.actions.send).not.toHaveBeenCalled()
})

it('blocks a retry with insufficient quota to finish, leaving authorized partial delivery available', () => {
  const p = props({
    ...run,
    status: 'stopped',
    limit: 4,
    used: 2,
    canClose: true,
    receipts: [
      {
        id: 'a',
        kind: 'select',
        by: '甲',
        model: 'A/a1',
        pages: [],
        selectedPages: [9],
        status: 'completed',
      },
      { id: 'b', kind: 'cold', by: '甲', model: 'A/a1', pages: [9], status: 'unknown' },
    ],
  })
  render(<RunPage {...p} />)
  expect(screen.queryByText('按原计划继续')).toBeNull()
  expect(screen.getByText(/不足以完成/)).toBeTruthy()
  expect(screen.getByText('结束研究并取回阶段稿')).toBeTruthy()
})

it('records only the addressed item and the exact paragraph when several issues remain', () => {
  const issue = { question: '是登记口径吗？', decision: '待核', reason: '请查原簿' }
  const challenge = {
    ...issue,
    question: '是否有另一种口径？',
    by: '乙',
    page: 9,
    impact: '关系到覆盖率',
    check: '请查章末的附记',
  }
  const next = {
    ...version,
    body: version.body + '\n\n另有记录 [1:9]',
    issues: [issue, challenge],
    paragraphs: [paragraph, { id: 'p2', text: '另有记录 [1:9]', pending: [] }],
  }
  const p = props({ ...delivered, versions: [next] })
  render(<RunPage {...p} />)
  expect(screen.getByText(/请查章末的附记/)).toBeTruthy()
  click('编辑正文')
  fireEvent.click(screen.getByLabelText('记录第 2 项的处理'))
  fill('第 2 项处理决定', '保留')
  fill('第 2 项理由', '仅就所列名册而言。')
  click('添加原句核对')
  fill('底稿段落', 'p2')
  fill('原文页码', '9')
  fill('核对原句', '另行发给')
  fill('首字序号', '2346')
  fill('与本段的关系', 'support')
  fill('核对理由', '记录有明确说明。')
  click('记入本次修改')
  click('保存新版本')
  expect(p.actions.send).toHaveBeenCalledWith(
    expect.objectContaining({
      issueChecks: [{ index: 2, decision: '保留', reason: '仅就所列名册而言。' }],
      checks: [
        {
          paragraphId: 'p2',
          page: 9,
          quote: '另行发给',
          start: 2345,
          relation: 'support',
          reason: '记录有明确说明。',
        },
      ],
    }),
  )
})

it('keeps an editor open but read-only for saving after another window saves even identical text', () => {
  const draft = { id: 'old', version: 1, body: '草稿 [1:9]' }
  const p = props({ ...delivered, draft })
  const { rerender } = render(<RunPage {...p} />)
  click('继续编辑草稿')
  fill('稿件正文', '另一次改动 [1:9]')
  rerender(<RunPage {...p} run={{ ...p.run, draft: { ...draft, id: 'new' } }} />)
  expect(blocked('保存草稿')).toBe(true)
  expect(blocked('保存新版本')).toBe(true)
  expect(p.actions.send).not.toHaveBeenCalled()
  expect(screen.getByText('只看稿件差异')).toBeTruthy()
  click('保留副本，以最新版本核对本窗正文')
  expect((screen.getByLabelText('稿件正文') as HTMLTextAreaElement).value).toBe('另一次改动 [1:9]')
  expect(blocked('保存新版本')).toBe(false)
  expect(p.actions.send).not.toHaveBeenCalled()
})

it('requires every original source before offering a returned manuscript for another study', () => {
  const other = { ...doc, id: 'c', name: '乙县志' }
  const required = [
    { sourceId: 'b', ranges: [{ first: 1, last: 12 }] },
    { sourceId: 'c', ranges: [{ first: 3, last: 5 }] },
  ]
  const card = (last?: number) => (
    <PlanCard
      doc={doc}
      documents={[doc, other]}
      multi
      additional={last ? [{ sourceId: 'c', ranges: [{ first: 3, last }] }] : []}
      practice={false}
      initial="对照两地名册"
      notes={[{ ...note, runId: 'old', runVersion: 1, required }]}
      setup={setup}
      actions={props(run).actions}
      notice={vi.fn()}
      settings={vi.fn()}
      read={vi.fn()}
      openRun={vi.fn()}
    />
  )
  const { rerender } = render(card())
  expect(screen.queryByLabelText('提交问题 · 第 9 页')).toBeNull()
  rerender(card(4))
  expect(screen.queryByLabelText('提交问题 · 第 9 页')).toBeNull()
  rerender(card(5))
  expect(screen.getByLabelText('提交问题 · 第 9 页')).toBeTruthy()
})

it('prefers the adopted edition on reopen but respects explicit selections', () => {
  const editions = [version, { ...version, number: 2, body: '作者的新草稿' }]
  const p = props({ ...delivered, adopted: 1, versions: editions })
  const { unmount } = render(<RunPage {...p} />)
  const picker = screen.getByLabelText('稿件版本') as HTMLSelectElement
  expect(picker.value).toBe('1')
  fireEvent.change(picker, { target: { value: '2' } })
  expect(picker.value).toBe('2')
  unmount()
  render(<RunPage {...p} />)
  expect((screen.getByLabelText('稿件版本') as HTMLSelectElement).value).toBe('1')
})
