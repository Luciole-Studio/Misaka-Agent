import { it, expect, afterEach } from 'vitest'
import { chooseLanguage } from './locale'
import { assignment, approvalPolicyLabel, waitingReasonLabel } from './Study'

afterEach(() => {
  chooseLanguage('system')
})

it('missingAssigneeStaysUnknown', () => {
  expect(assignment(null)).toBe('未提供')
  expect(assignment('10032')).toBe('10032')
})

it('formats effective approval policy and waiting reason', () => {
  chooseLanguage('zh-CN')
  expect(approvalPolicyLabel(true)).toBe('每步手动审批')
  expect(approvalPolicyLabel(undefined)).toBe('审批策略未知')
  expect(approvalPolicyLabel(false)).toBe('范围内自动执行')
  expect(waitingReasonLabel('plan_approval')).toBe('等待计划批准')
  expect(waitingReasonLabel('reconcile_approval')).toBe('等待汇总方案批准')
  expect(waitingReasonLabel('consent_approval')).toBe('等待研究变更确认')
  expect(waitingReasonLabel('clarification')).toBe('等待补充信息')
  expect(waitingReasonLabel('call_cap')).toBe('已达调用上限')
  expect(waitingReasonLabel(null)).toBe('')
})

it('translates effective approval policy and waiting reason in en and ja', () => {
  chooseLanguage('en')
  expect(approvalPolicyLabel(true)).toBe('Manual approval per step')
  expect(approvalPolicyLabel(false)).toBe('Auto-execute within scope')
  expect(approvalPolicyLabel(undefined)).toBe('Approval policy unknown')
  expect(waitingReasonLabel('plan_approval')).toBe('Waiting for plan approval')
  expect(waitingReasonLabel('reconcile_approval')).toBe('Waiting for synthesis plan approval')
  expect(waitingReasonLabel('consent_approval')).toBe('Waiting for research change consent')
  expect(waitingReasonLabel('clarification')).toBe('Waiting for clarification')
  expect(waitingReasonLabel('call_cap')).toBe('Call cap reached')

  chooseLanguage('ja')
  expect(approvalPolicyLabel(true)).toBe('各手順を手動承認')
  expect(approvalPolicyLabel(false)).toBe('範囲内で自動実行')
  expect(approvalPolicyLabel(undefined)).toBe('承認ポリシー不明')
  expect(waitingReasonLabel('plan_approval')).toBe('計画の承認待ち')
  expect(waitingReasonLabel('reconcile_approval')).toBe('統合計画の承認待ち')
  expect(waitingReasonLabel('consent_approval')).toBe('調査変更の確認待ち')
  expect(waitingReasonLabel('clarification')).toBe('補足情報の入力待ち')
  expect(waitingReasonLabel('call_cap')).toBe('呼び出し上限に到達')
})
