import { expect, it } from 'vitest'
import {
  buildInitialSelections,
  canVerifyGoal,
  evaluateStudyForVerification,
  formatVerifiedAnswer,
  validateAndBuildGoalScope,
  validateGoalBudget,
  type Goal,
} from './goalHelpers'
import type { DeskRun } from './desk/service'

const docs = [{ id: 'a', name: '甲', pages: 2, sourceVersion: 'v1', size: 10, kind: 'txt' }]
const setup = {
  configured: true,
  coordinatorModel: 'test/writer',
  provider: 'test',
  model: 'writer',
  providers: [],
  sisters: ['reader', 'second'],
  sisterModels: { reader: 'test/reader', second: 'test/reader' },
}
const scope = {
  docs,
  setup,
  blocked: [],
  members: ['reader', 'second'],
  selections: buildInitialSelections(docs),
}

it('requires at least one current source and all distinct receiving models', () => {
  expect(validateAndBuildGoalScope(scope).scope).toBeNull()
  const selected = { ...scope, selections: { a: { ...scope.selections.a, selected: true } } }
  expect(validateAndBuildGoalScope(selected).scope?.models).toEqual(['test/writer', 'test/reader'])
  expect(
    validateAndBuildGoalScope({ ...selected, docs: [{ ...docs[0], sourceVersion: 'v2' }] }).scope,
  ).toBeNull()
  expect(validateAndBuildGoalScope({ ...selected, setup: { ...setup, configured: false } }).scope).toBeNull()
})

it('requires whole calls, preserving at least one after the closeout reserve', () => {
  expect(validateGoalBudget('3.5', '1', 0).issues.length).toBeGreaterThan(0)
  expect(validateGoalBudget('3', '1.5', 0).issues.length).toBeGreaterThan(0)
  expect(validateGoalBudget('3', '2', 1).issues.length).toBeGreaterThan(0)
  expect(validateGoalBudget('3', '1', 1).issues).toEqual([])
})

function makeRun(overrides: Partial<DeskRun> = {}): DeskRun {
  return {
    id: 'run-1',
    sourceId: 'doc-1',
    first: 1,
    last: 2,
    question: '核对年份',
    mode: 'standard',
    practice: false,
    members: [],
    memberModels: {},
    independent: false,
    topic: '水位记录',
    model: 'openai/gpt-4o',
    limit: 5,
    chosen: [],
    used: 1,
    status: 'done',
    phase: 'done',
    error: '',
    findings: [],
    issues: [],
    pending: [],
    sources: [{ label: 'S1', page: 1, quote: '原文引证', version: 'v1.0' }],
    versions: [
      {
        number: 2,
        body: '第二版正文',
        by: 'writer',
        sources: [{ label: 'S1', page: 1, quote: '原文引证', version: 'v1.0' }],
        pending: [],
        issues: [],
      },
    ],
    draft: null,
    adopted: null,
    ...overrides,
  }
}

it('allows verification only for bounded_closeout or waiting_decision awaiting verification', () => {
  const base = { status: 'waiting_decision', blocker: null } as Goal
  expect(canVerifyGoal(base)).toBe(false)
  expect(canVerifyGoal({ ...base, blocker: 'awaiting_verification' })).toBe(true)
  expect(canVerifyGoal({ ...base, status: 'bounded_closeout', blocker: null })).toBe(true)
  expect(canVerifyGoal({ ...base, status: 'running', blocker: 'awaiting_verification' })).toBe(false)
  expect(canVerifyGoal({ ...base, status: 'achieved', blocker: null })).toBe(false)
})

it('formats structured and legacy verified answers gracefully', () => {
  expect(formatVerifiedAnswer('旧格式已核验条目')).toEqual({
    id: '旧格式已核验条目',
    artifactId: '',
    basis: '',
    legacy: true,
  })
  expect(
    formatVerifiedAnswer({ id: '核对年份一致', artifactId: 'run-1#v2', basis: '依据第一页原表' }),
  ).toEqual({
    id: '核对年份一致',
    artifactId: 'run-1#v2',
    basis: '依据第一页原表',
    legacy: false,
  })
})

it('evaluates study eligibility for done and limited runs strictly', () => {
  expect(evaluateStudyForVerification(makeRun({ status: 'done' })).eligible).toBe(true)
  expect(evaluateStudyForVerification(makeRun({ status: 'limited' })).eligible).toBe(true)
  expect(evaluateStudyForVerification(makeRun({ status: 'running' })).eligible).toBe(false)
  expect(evaluateStudyForVerification(makeRun({ pending: ['待核项'] }))).toMatchObject({
    eligible: true,
    requiresReview: true,
  })
  expect(
    evaluateStudyForVerification(
      makeRun({
        issues: [{ question: '缺证据', decision: '待核', reason: '未核对' }],
      }),
    ),
  ).toMatchObject({ eligible: true, requiresReview: true })
  expect(evaluateStudyForVerification(makeRun({ draft: { version: 3, body: '草稿' } })).eligible).toBe(false)
  expect(
    evaluateStudyForVerification(
      makeRun({ sources: [], versions: [{ number: 1, body: '正文', by: 'w', sources: [] }] }),
    ).eligible,
  ).toBe(false)
  expect(evaluateStudyForVerification(makeRun({ sourceId: 'doc-local' }), ['doc-local']).eligible).toBe(false)
  expect(evaluateStudyForVerification(makeRun({ versions: [] })).eligible).toBe(false)
})
