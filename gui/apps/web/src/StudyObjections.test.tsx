// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { chooseLanguage } from './locale'
import { objectionDispositionLabel, StudyPage } from './Study'
import type { Study } from './api'

vi.mock('./api', async () => {
  const actual = await vi.importActual<typeof import('./api')>('./api')
  return {
    ...actual,
    useGet: vi.fn(),
  }
})

import { useGet } from './api'

afterEach(() => {
  cleanup()
  chooseLanguage('zh-CN')
  vi.restoreAllMocks()
})

it('maps known objection dispositions and preserves unknown values', () => {
  chooseLanguage('zh-CN')
  expect(objectionDispositionLabel('correct')).toBe('更正')
  expect(objectionDispositionLabel('decline_investigation')).toBe('不予继续调查')
  expect(objectionDispositionLabel('supplement_evidence')).toBe('补充证据')
  expect(objectionDispositionLabel('reassign')).toBe('重新分配')
  expect(objectionDispositionLabel('escalate_author')).toBe('提交作者决定')
  expect(objectionDispositionLabel('custom_hold')).toBe('custom_hold')
  expect(objectionDispositionLabel(undefined)).toBe('未处置')
})

it('renders disagreement and late counterevidence without inferring manuscript change from correction', () => {
  chooseLanguage('zh-CN')
  const study: Study = {
    id: 'study-1',
    workspaceId: 'ws-1',
    question: '研究问题',
    status: 'done',
    phase: 'done',
    ownerInstanceId: 'inst-1',
    revision: 1,
    allowedActions: [],
    nodes: [
      {
        id: 'follow-up',
        question: '原件页码是否一致？',
        status: 'done',
        kind: 'question',
        depth: 1,
        parents: [],
        cards: [
          {
            id: 'verify-page',
            title: '查阅原件第六页',
            kind: 'read',
            round: 2,
            attempt: 1,
            status: 'done',
            assignee: '成员甲',
          },
        ],
        artifacts: [],
      },
    ],
    reviews: [],
    questions: [],
    sourceIds: ['src-1'],
    memberObjections: [
      {
        id: 'obj-1',
        planRef: 'plan-a',
        taskId: 'task-a',
        nodeId: 'node-1',
        by: '成员甲',
        claim: '第 2 节引用页码有误',
        evidence: '原文第 5 页未包含该结论',
        impact: '影响核心判断',
        minimalCheck: '核对第 5 页末段',
        changeCondition: '若第 6 页另有说明则改判',
        demonstratedError: true,
        late: false,
        answer: '已收到并复核原文',
        disposition: 'correct',
        executedTaskIds: ['verify-page', 'unlisted-task'],
        branchNodeIds: ['follow-up'],
        correction: '将引用页码由第 5 页改为第 6 页',
        reason: '第 6 页首段才给出该结论',
      },
      {
        id: 'obj-2',
        taskId: 'task-b',
        nodeId: 'node-2',
        by: '成员乙',
        claim: '存在迟到反证',
        evidence: '附录表 3 显示相反趋势',
        impact: '限制外推范围',
        minimalCheck: '复核附录表 3 样本量',
        changeCondition: '若样本仅限局部时期则保留原判断',
        demonstratedError: false,
        late: true,
        disposition: 'custom_hold',
      },
    ],
  }
  vi.mocked(useGet).mockReturnValue({ data: study, error: null } as unknown as ReturnType<typeof useGet>)

  render(
    <StudyPage
      outline={null}
      leaveSidebar={vi.fn()}
      multi={false}
      runId="study-1"
      w="ws-1"
      notice={vi.fn()}
      read={vi.fn()}
    />,
  )

  expect(screen.getByLabelText('成员异议')).toBeTruthy()
  expect(document.body.textContent).toContain('成员异议 · 2 条')
  expect(document.body.textContent).toContain('成员甲')
  expect(document.body.textContent).toContain('关联计划 · plan-a')
  expect(document.body.textContent).toContain('已证错误')
  expect(document.body.textContent).toContain('更正')
  expect(document.body.textContent).toContain('已收到并复核原文')
  expect(document.body.textContent).toContain('将引用页码由第 5 页改为第 6 页')
  expect(document.body.textContent).toContain('未确认（仅凭更正记录不能视为已修改稿件）')

  expect(document.body.textContent).toContain('成员乙')
  expect(document.body.textContent).toContain('迟到反证')
  expect(document.body.textContent).toContain('custom_hold')
  expect(document.body.textContent).toContain('尚未答复')
  expect(document.body.textContent).toContain('无更正记录')
  const objections = screen.getByLabelText('成员异议')
  expect(objections.textContent).toContain('查阅原件第六页')
  expect(objections.textContent).toContain('原件页码是否一致？')
  expect(objections.textContent).toContain('unlisted-task')
  const node = screen.getByRole('button', { name: /01.*原件页码/ })
  fireEvent.click(screen.getByRole('button', { name: '查阅原件第六页' }))
  expect(node.getAttribute('aria-expanded')).toBe('true')
  fireEvent.click(node)
  fireEvent.click(screen.getByRole('button', { name: '原件页码是否一致？' }))
  expect(node.getAttribute('aria-expanded')).toBe('true')
})

it('expands node coordinator plans and preserves multiple versions in the same round', () => {
  chooseLanguage('zh-CN')
  const study: Study = {
    id: 'study-2',
    workspaceId: 'ws-1',
    question: '计划历史测试',
    status: 'running',
    phase: 'research',
    ownerInstanceId: 'inst-1',
    revision: 2,
    allowedActions: [],
    nodes: [
      {
        id: 'node-with-plans',
        question: '节点甲',
        status: 'running',
        kind: 'question',
        parents: [],
        depth: 0,
        plans: [
          { round: 1, text: '第一轮初版计划' },
          { round: 1, text: '第一轮修订计划' },
          { round: 2, text: '第二轮补充计划' },
        ],
        cards: [],
        artifacts: [],
      },
      {
        id: 'node-without-plans',
        question: '节点乙',
        status: 'pending',
        kind: 'question',
        parents: [],
        depth: 0,
        cards: [],
        artifacts: [],
      },
    ],
    reviews: [],
    questions: [],
    sourceIds: [],
  }
  vi.mocked(useGet).mockReturnValue({ data: study, error: null } as unknown as ReturnType<typeof useGet>)

  render(
    <StudyPage
      outline={null}
      leaveSidebar={vi.fn()}
      multi={false}
      runId="study-2"
      w="ws-1"
      notice={vi.fn()}
      read={vi.fn()}
    />,
  )

  const nodeWithPlansBtn = screen.getByRole('button', { name: /节点甲/ })
  fireEvent.click(nodeWithPlansBtn)
  expect(nodeWithPlansBtn.getAttribute('aria-expanded')).toBe('true')

  const summary = screen.getByText('总管计划记录')
  const details = summary.closest('details')
  expect(details).toBeTruthy()
  expect(details?.open).toBe(false)

  fireEvent.click(summary)
  expect(details?.open).toBe(true)
  expect(details?.textContent).toContain('· 第 1 轮')
  expect(details?.textContent).toContain('第一轮初版计划')
  expect(details?.textContent).toContain('第一轮修订计划')
  expect(details?.textContent).toContain('· 第 2 轮')
  expect(details?.textContent).toContain('第二轮补充计划')

  fireEvent.click(screen.getByRole('button', { name: /节点乙/ }))
  expect(screen.queryByText('总管计划记录')).toBeNull()
})
