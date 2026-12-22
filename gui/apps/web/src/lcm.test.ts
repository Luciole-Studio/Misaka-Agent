import { afterEach, describe, expect, it } from 'vitest'
import {
  commandParameters,
  defaultParameters,
  formatCost,
  formatCount,
  lcmRequestIdentity,
  modelCallsText,
  operationImpact,
  operationName,
  operationTarget,
  parameterFields,
  parameterIssue,
  permissionText,
  safeBackupName,
  safeLcmError,
  safeResultRows,
  sameLcmRequest,
  unknownUsageRows,
  usageMetrics,
  type LcmCommand,
  type LcmUsageSummary,
} from './lcm'
import { chooseLanguage } from './locale'

afterEach(() => chooseLanguage('system'))

const command: LcmCommand = {
  requestId: 'request-1',
  workspaceId: 'workspace-1',
  operation: 'lcm.backup',
  parameters: {},
}

describe('LCM request identity', () => {
  it('keeps the same identity for parameter order and confirmation changes', () => {
    const first = { ...command, parameters: { b: 2, a: 1 } }
    const second = {
      parameters: { a: 1, b: 2 },
      operation: 'lcm.backup',
      workspaceId: 'workspace-1',
      requestId: 'request-1',
    }
    expect(lcmRequestIdentity(first)).toBe(lcmRequestIdentity(second))
    expect(sameLcmRequest(first, { ...second, confirmation: 'ticket' })).toBe(true)
  })

  it('detects same-id conflicts when content, session or operation changes', () => {
    expect(sameLcmRequest(command, { ...command, parameters: { unexpected: true } })).toBe(false)
    expect(sameLcmRequest(command, { ...command, sessionId: 'session-1' })).toBe(false)
    expect(sameLcmRequest(command, { ...command, operation: 'lcm.repair' })).toBe(false)
  })
})

describe('LCM privacy-safe presentation', () => {
  it('shows only the backup artifact name', () => {
    expect(safeBackupName('C:\\private\\state\\lcm-backup.sqlite3')).toBe('lcm-backup.sqlite3')
    expect(safeBackupName('/home/private/state/lcm-repair-1/')).toBe('lcm-repair-1')
    expect(safeBackupName(null)).toBeNull()
  })

  it('never renders internal paths, raw text or payloads', () => {
    const rows = safeResultRows({
      databasePath: 'C:\\private\\lcm.sqlite3',
      target: '/private/project',
      text: 'private transcript',
      payload: { secret: 'do not show' },
      changed_files: 2,
      status: 'ready',
      nested: { empty_rows: 3, note: 'safe note' },
    })
    expect(rows).toContainEqual(['涉及文件', '2'])
    expect(rows).toContainEqual(['状态', 'ready'])
    expect(rows).toContainEqual(['空行数量', '3'])
    expect(JSON.stringify(rows)).not.toMatch(/private|transcript|do not show|lcm\.sqlite3/)
  })

  it('uses a generic target label instead of the backend path', () => {
    expect(operationTarget('lcm.backup')).toBe('当前项目的 LCM 数据库与索引')
    expect(operationTarget('lcm.rotate')).toBe('所选会话的 LCM 派生数据')
  })

  it('redacts paths and credentials from service errors', () => {
    expect(safeLcmError('无法读取 C:\\private\\lcm.sqlite3')).toBe('无法读取 [本机路径]')
    expect(safeLcmError('Bearer secret-token')).toBe('[已隐藏]')
  })
})

describe('LCM parameter schemas', () => {
  it('resolves defaults, nullable unions and local references', () => {
    const schema = {
      $defs: { Mode: { type: 'string', enum: ['day', 'week'] } },
      type: 'object',
      required: ['period'],
      properties: {
        period: { $ref: '#/$defs/Mode' },
        date: { anyOf: [{ type: 'string' }, { type: 'null' }] },
        enabled: { type: 'boolean', default: false },
        limit: { type: 'integer', minimum: 1, maximum: 10, default: 3 },
      },
    }
    expect(parameterFields(schema).map((field) => field.key)).toEqual(['period', 'date', 'enabled', 'limit'])
    expect(defaultParameters(schema)).toEqual({ enabled: false, limit: 3 })
    expect(
      commandParameters(parameterFields(schema), { period: 'week', date: '', enabled: true, limit: '4' }),
    ).toEqual({
      period: 'week',
      enabled: true,
      limit: 4,
    })
  })
})

describe('LCM usage semantics', () => {
  const usage: LcmUsageSummary = {
    requests: 1,
    sent_input_tokens: 12,
    cache_miss_tokens: 6,
    reasoning_tokens: 3,
    reasoning_missing: 0,
    retrieval: { hits: 2, misses: 1, errors: 0 },
    citations: { citations: 4, lcm_citations: 1, page_citations: 3 },
    compression: { source_tokens: 20 },
    provider_confirmed: {
      requests: 1,
      priced_requests: 0,
      unpriced_requests: 1,
      estimated_cost_usd: null,
      receipts: [
        {
          request_id: 'request-1',
          status: 'reported',
          tokens: { input: 4, output: 5, cache_read: 6, cache_write: 2, total: 17 },
          reasoning: 3,
        },
      ],
    },
  }

  it('keeps cache and reasoning as subsets instead of adding them twice', () => {
    const metrics = Object.fromEntries(usageMetrics(usage).map((metric) => [metric.label, metric.value]))
    expect(metrics['发送输入']).toBe('12')
    expect(metrics['缓存读取']).toBe('6')
    expect(metrics['缓存写入']).toBe('2')
    expect(metrics['缓存未命中']).toBe('6')
    expect(metrics['输出']).toBe('5')
    expect(metrics['推理']).toBe('3')
    expect(metrics['检索命中']).toBe('2')
    expect(metrics['检索未命中']).toBe('1')
    expect(metrics['引用']).toBe('4')
    expect(metrics['压缩来源']).toBe('20')
  })

  it('keeps unknown cost and missing values unknown rather than zero', () => {
    const metrics = Object.fromEntries(usageMetrics(usage).map((metric) => [metric.label, metric.value]))
    expect(metrics['费用']).toBe('未知')
    expect(formatCount(null)).toBe('未知')
    expect(formatCost(null)).toBe('未知')
    expect(formatCost(0)).toBe('$0.0000')
    expect(usageMetrics({}).find((metric) => metric.label === '缓存读取')?.value).toBe('未知')
  })
})

describe('LCM localized presentation', () => {
  it('localizes operation names, targets, impact and permission text in English and Japanese', () => {
    chooseLanguage('en')
    expect(operationName('lcm.backup')).toBe('Create LCM backup')
    expect(operationName('lcm.unknown')).toBe('lcm.unknown')
    expect(operationTarget('lcm.backup')).toBe("Current project's LCM database and index")
    expect(operationImpact('lcm.repair', { changed_files: 2 })).toBe(
      'Only repair old checkpoint summaries in the current project that can be safely changed (2 files in this preview); corrupted or in-use files are left untouched.',
    )
    expect(permissionText('paired-session+confirmation')).toBe(
      'Paired desktop session · Per-change confirmation',
    )
    expect(modelCallsText('none')).toBe('No model calls')
    expect(modelCallsText('on-execute')).toBe('May call a model on execution')
    chooseLanguage('ja')
    expect(operationName('lcm.doctor')).toBe('LCM ヘルスチェック')
    expect(operationTarget('lcm.rotate')).toBe('選択したセッションの LCM 派生データ')
    expect(operationImpact('lcm.backup')).toBe(
      'タイムスタンプ付きの SQLite バックアップを作成します。既存のバックアップは上書きしません。',
    )
    expect(permissionText('paired-session+confirmation')).toBe(
      'ペアリング済みデスクトップセッション · 都度確認',
    )
    expect(modelCallsText('none')).toBe('モデルを呼び出しません')
  })

  it('localizes parameter validation, redaction placeholders, metrics and usage labels', () => {
    const field = {
      key: 'limit',
      label: 'Limit',
      description: '',
      kind: 'integer' as const,
      required: true,
      minimum: 1,
      maximum: 10,
    }
    chooseLanguage('en')
    expect(parameterIssue(field, '')).toBe('Enter Limit')
    expect(parameterIssue(field, '1.5')).toBe('Limit must be an integer')
    expect(parameterIssue(field, '0')).toBe('Limit cannot be less than 1')
    expect(parameterIssue(field, '11')).toBe('Limit cannot be greater than 10')
    expect(parameterIssue({ ...field, kind: 'enum', options: ['a'] }, 'b')).toBe('Choose Limit')
    expect(safeLcmError('无法读取 C:\\private\\lcm.sqlite3')).toBe('无法读取 [local path]')
    expect(safeLcmError('Bearer secret-token')).toBe('[hidden]')
    const summary: LcmUsageSummary = {
      sent_input_tokens: 12,
      reasoning_tokens: 3,
      retrieval: { hits: 2 },
      citations: { citations: 4, lcm_citations: 1, page_citations: 3 },
      compression: { source_tokens: 20 },
      provider_confirmed: { requests: 1, priced_requests: 0, unpriced_requests: 1, receipts: [] },
    }
    const metrics = usageMetrics(summary)
    expect(metrics.map((metric) => metric.label)).toContain('Cache read')
    expect(metrics.map((metric) => metric.label)).toContain('Citations')
    expect(metrics.find((metric) => metric.label === 'Citations')?.hint).toBe('LCM 1 · pages 3')
    expect(metrics.find((metric) => metric.label === 'Cost')?.hint).toBe('1 unpriced')
    expect(unknownUsageRows(summary).map(([label]) => label)).toContain('Total requests')
    expect(formatCount(null)).toBe('Unknown')
    chooseLanguage('ja')
    expect(parameterIssue(field, '')).toBe('Limitを入力してください')
    expect(parameterIssue(field, '11')).toBe('Limit は 10 より大きくできません')
    expect(safeLcmError('无法读取 C:\\private\\lcm.sqlite3')).toBe('无法读取 [ローカルパス]')
    const jaMetrics = usageMetrics(summary)
    expect(jaMetrics.map((metric) => metric.label)).toContain('キャッシュ読み取り')
    expect(jaMetrics.find((metric) => metric.label === '引用')?.hint).toBe('LCM 1 · ページ 3')
    expect(unknownUsageRows(summary).map(([label]) => label)).toContain('リクエスト合計')
    expect(formatCost(null)).toBe('不明')
  })

  it('localizes safe result row labels and boolean values', () => {
    chooseLanguage('en')
    expect(safeResultRows({ changed_files: 2, enabled: true, status: 'ready' })).toEqual([
      ['Files involved', '2'],
      ['Enabled', 'Yes'],
      ['Status', 'ready'],
    ])
    chooseLanguage('ja')
    expect(safeResultRows({ changed_files: 2, enabled: false, status: 'ready' })).toEqual([
      ['対象ファイル', '2'],
      ['有効', 'いいえ'],
      ['状態', 'ready'],
    ])
  })
})
