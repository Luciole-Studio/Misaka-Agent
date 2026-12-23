import { afterEach, describe, expect, it } from 'vitest'
import { ServiceError, type Action, type ActionParameter, type ActionParametersValues } from './api'
import {
  actionFailure,
  actionRequest,
  defaultActionParameters,
  readingActionSeed,
  researchGraphActionSeed,
  researchGraphReceipt,
  teamActionReceipt,
  teamActionSeed,
  validateActionParameters,
} from './actionContract'
import { chooseLanguage } from './locale'

afterEach(() => {
  chooseLanguage('system')
})

const parameter = (
  value: Partial<ActionParameter> & Pick<ActionParameter, 'name' | 'type'>,
): ActionParameter => ({
  required: false,
  default: null,
  options: null,
  descriptionKey: 'actions.test.parameters.' + value.name + '.description',
  ...value,
})
const action: Action = {
  id: 'test.action',
  alias: 'test',
  labels: { 'zh-CN': '测试动作', ja: 'テスト', en: 'Test action' },
  effect: 'open',
  contractVersion: 1,
  parameters: [
    parameter({ name: 'title', type: 'string', required: true, default: '', maxLength: 8 }),
    parameter({ name: 'count', type: 'integer', default: 2, minimum: 1, maximum: 4 }),
    parameter({ name: 'enabled', type: 'boolean', default: false }),
    parameter({ name: 'member', type: 'identifier', default: null }),
    parameter({ name: 'tags', type: 'string[]', default: [], maxItems: 2 }),
    parameter({ name: 'sourceIds', type: 'identifier[]', default: [], minItems: 1, maxItems: 2 }),
    parameter({ name: 'generationSettings', type: 'settings', default: {} }),
    parameter({ name: 'mode', type: 'string', default: 'auto', options: ['auto', 'deep'] }),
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
    capabilities: [],
    workspace: 'required',
    materials: 'none',
    members: 'none',
    external: false,
  },
  cost: { kind: 'zero', modelCalls: 0, budgetSource: 'none', mayIncurProviderFee: false },
  recipient: { kind: 'local', selection: 'none' },
  guiPath: '/test',
  execution: {
    mode: 'client',
    preview: '/api/v1/actions/preview',
    execute: '/api/v1/actions/execute',
    handler: 'client',
    sideEffects: 'none',
    writes: false,
    eventKind: null,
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

describe('typed action parameters', () => {
  it('keeps every declared default and applies seeds without dropping unknown input', () => {
    const values = defaultActionParameters(action.parameters, {
      title: '保留原样  ',
      count: 3,
      enabled: true,
      member: 'member-1',
      tags: ['甲', '乙'],
      sourceIds: ['source-1'],
      generationSettings: { reasoning: 'high', contextWindow: 8192 },
      mode: 'deep',
      command: 'not-allowed',
    })
    expect(values).toEqual({
      title: '保留原样  ',
      count: 3,
      enabled: true,
      member: 'member-1',
      tags: ['甲', '乙'],
      sourceIds: ['source-1'],
      generationSettings: { reasoning: 'high', contextWindow: 8192 },
      mode: 'deep',
    })
    expect(defaultActionParameters(action.parameters)).toMatchObject({
      title: '',
      count: 2,
      enabled: false,
      tags: [],
      sourceIds: [],
      generationSettings: {},
      mode: 'auto',
    })
  })

  it('validates required values, closed options, lengths, integers, arrays and settings', () => {
    const valid = defaultActionParameters(action.parameters, {
      title: '标题',
      sourceIds: ['source-1'],
    })
    expect(validateActionParameters(action, valid)).toBe('')
    expect(validateActionParameters(action, { ...valid, title: '   ' })).toContain('必填')
    expect(validateActionParameters(action, { ...valid, title: '123456789' })).toContain('长度')
    expect(validateActionParameters(action, { ...valid, count: 1.5 })).toContain('整数')
    expect(validateActionParameters(action, { ...valid, count: 5 })).toContain('过大')
    expect(validateActionParameters(action, { ...valid, mode: 'other' })).toContain('取值')
    expect(validateActionParameters(action, { ...valid, sourceIds: [] })).toContain('过少')
    expect(validateActionParameters(action, { ...valid, tags: ['甲', '乙', '丙'] })).toContain('过多')
    expect(validateActionParameters(action, { ...valid, sourceIds: ['same', 'same'] })).toContain('重复')
    expect(validateActionParameters(action, { ...valid, generationSettings: { maxOutput: 1.2 } })).toContain(
      '整数',
    )
    expect(validateActionParameters(action, { ...valid, command: 'rm -rf /' })).toContain('不接受参数')
  })

  it('builds a typed envelope with the session owner and revision', () => {
    const values = defaultActionParameters(action.parameters, { title: '标题', sourceIds: ['source-1'] })
    expect(
      actionRequest(action, 'workspace-1', values, 'request-1', {
        id: 'session-1',
        ownerInstanceId: 'owner-1',
        revision: 7,
      }),
    ).toEqual({
      requestId: 'request-1',
      workspaceId: 'workspace-1',
      action: 'test.action',
      sessionId: 'session-1',
      ownerInstanceId: 'owner-1',
      revision: 7,
      parameters: values,
    })
  })

  it('classifies conflicts, stale revisions and unknown delivery without requesting a retry', () => {
    expect(actionFailure(new ServiceError(409, '请求编号已用于其他操作。'))).toMatchObject({
      kind: 'conflict',
    })
    expect(actionFailure(new ServiceError(409, '会话已变更，请刷新。'))).toMatchObject({ kind: 'stale' })
    expect(actionFailure(new TypeError('Failed to fetch'))).toMatchObject({ kind: 'unknown' })
    expect(actionFailure(new ServiceError(502, 'bad gateway'))).toMatchObject({ kind: 'unknown' })
  })
})

describe('desktop action target mapping', () => {
  it('maps team model and reasoning overrides without inventing a default model', () => {
    const team = { ...action, id: 'team' }
    expect(
      teamActionSeed(team, {
        member: 'member-1',
        title: '核对',
        body: '只看指定材料',
        model: 'provider/model',
        generationSettings: { reasoning: 'high', contextWindow: 8192, maxOutput: 1200 },
      }),
    ).toEqual({
      initial: 'task',
      member: 'member-1',
      title: '核对',
      body: '只看指定材料',
      taskId: undefined,
      model: 'provider/model',
      generationSettings: { reasoning: 'high', contextWindow: 8192, maxOutput: 1200 },
    })
    const legacy = teamActionSeed(team, { member: 'member-1' })
    expect(legacy.model).toBeUndefined()
    expect(legacy.generationSettings).toBeUndefined()
    expect(teamActionSeed(team, { generationSettings: {} }).generationSettings).toBeUndefined()
    expect(teamActionSeed({ ...action, id: 'sister' }, {}).initial).toBe('sister')
  })

  it('maps graph mode and output language while preserving deep and omitted-language defaults', () => {
    expect(
      researchGraphActionSeed(
        {
          maxDepth: 1,
          maxNodes: 6,
          parallel: 1,
          sisterParallel: 2,
          maxCalls: 80,
          mode: 'standard',
          outputLanguage: 'ja',
        },
        100,
      ),
    ).toEqual({
      maxDepth: 1,
      maxNodes: 6,
      parallel: 1,
      sisterParallel: 2,
      maxCalls: 80,
      mode: 'standard',
      outputLanguage: 'ja',
    })
    expect(researchGraphActionSeed({}, 100)).toEqual({
      maxDepth: 1,
      maxNodes: 6,
      parallel: 1,
      sisterParallel: 2,
      maxCalls: 100,
      mode: 'deep',
      outputLanguage: undefined,
    })
  })

  it('maps reading identity, node, focus, lenses and using into the reading launch', () => {
    expect(
      readingActionSeed(
        { ...action, id: 'read.reread' },
        {
          sourceIds: ['source-1', 'source-2'],
          question: '重读问题',
          readingId: 'reading-1',
          nodeId: 'N0',
          focus: '户籍边界',
          lenses: ['经济角度'],
          using: ['N2'],
          limit: 20,
          model: 'provider/reader',
        },
      ),
    ).toEqual({
      readAction: 'reread',
      question: '重读问题',
      sourceId: 'source-1',
      sourceIds: ['source-1', 'source-2'],
      readingLimit: 20,
      readingModel: 'provider/reader',
      readingId: 'reading-1',
      readingNodeId: 'N0',
      readingFocus: '户籍边界',
      readingLenses: ['经济角度'],
      readingUsing: ['N2'],
    })
    expect(readingActionSeed({ ...action, id: 'read' }, {})).toMatchObject({
      readAction: 'overview',
      readingLimit: 12,
      readingLenses: [],
      readingUsing: [],
    })
  })
})

describe('localized action contract messages', () => {
  it('localizes validation errors while keeping parameter names and classification intact', () => {
    const valid = defaultActionParameters(action.parameters, { title: '标题', sourceIds: ['source-1'] })
    const cases: [ActionParametersValues, string, string, string, string][] = [
      [{ ...valid, command: 'x' }, 'en', 'This action does not accept the parameter: command', 'ja', 'このアクションはパラメータを受け付けません：command'],
      [{ ...valid, title: '' }, 'en', 'Missing required parameter: title', 'ja', '必須パラメータがありません：title'],
      [{ ...valid, count: 1.5 }, 'en', 'Parameter must be an integer: count', 'ja', 'パラメータは整数である必要があります：count'],
      [{ ...valid, count: 5 }, 'en', 'Parameter value is too large: count', 'ja', 'パラメータの値が大きすぎます：count'],
      [{ ...valid, mode: 'other' }, 'en', 'Invalid parameter value: mode', 'ja', 'パラメータの値が無効です：mode'],
      [{ ...valid, sourceIds: [] }, 'en', 'Too few parameter items: sourceIds', 'ja', 'パラメータの項目が少なすぎます：sourceIds'],
      [{ ...valid, tags: ['甲', '乙', '丙'] }, 'en', 'Too many parameter items: tags', 'ja', 'パラメータの項目が多すぎます：tags'],
      [{ ...valid, sourceIds: ['same', 'same'] }, 'en', 'Duplicate parameter entries: sourceIds', 'ja', 'パラメータが重複しています：sourceIds'],
      [{ ...valid, generationSettings: { maxOutput: 1.2 } }, 'en', 'Model setting must be an integer: generationSettings.maxOutput', 'ja', 'モデル設定は整数である必要があります：generationSettings.maxOutput'],
    ]
    for (const [values, , en, , ja] of cases) {
      chooseLanguage('en')
      expect(validateActionParameters(action, values)).toContain(en)
      chooseLanguage('ja')
      expect(validateActionParameters(action, values)).toContain(ja)
    }
    chooseLanguage('en')
    expect(validateActionParameters(action, { ...valid, title: '123456789' })).toContain(
      'title must be between 0 and 8 characters long.',
    )
    const chatAction: Action = {
      ...action,
      id: 'chat',
      parameters: [
        parameter({ name: 'expectedProvider', type: 'string', default: null }),
        parameter({ name: 'expectedModel', type: 'string', default: null }),
      ],
    }
    expect(validateActionParameters(chatAction, { expectedProvider: 'p' })).toBe(
      'Provider and model must be confirmed together.',
    )
    chooseLanguage('ja')
    expect(validateActionParameters(chatAction, { expectedProvider: 'p' })).toBe(
      'プロバイダーとモデルはペアで確認する必要があります。',
    )
  })

  it('localizes action failure messages and still classifies raw backend errors', () => {
    chooseLanguage('en')
    expect(actionFailure(new TypeError('Failed to fetch'))).toEqual({
      kind: 'unknown',
      message: 'Submission needs review. The system will not resend automatically.',
    })
    expect(actionFailure(new ServiceError(409, '请求编号已用于其他操作。'))).toEqual({
      kind: 'conflict',
      message:
        'The request ID was already used for different content. Edit and preview again; nothing was resent automatically.',
    })
    expect(actionFailure(new ServiceError(409, '会话已变更，请刷新。'))).toEqual({
      kind: 'stale',
      message:
        'The session, revision or confirmation changed. Refresh and preview again; nothing was resent automatically.',
    })
    expect(actionFailure(new ServiceError(502, 'bad gateway'))).toEqual({
      kind: 'unknown',
      message:
        'The service did not confirm this operation. Check the receipt first; it will not be resent automatically.',
    })
    chooseLanguage('ja')
    expect(actionFailure(new Error('raw backend error'))).toEqual({
      kind: 'error',
      message: 'raw backend error',
    })
    expect(actionFailure('not an error')).toEqual({
      kind: 'error',
      message: '操作が完了しませんでした。もう一度お試しください。',
    })
    expect(actionFailure(new TypeError('Failed to fetch')).message).toBe(
      '送信結果を確認する必要があります。システムは自動再送しません。',
    )
    expect(actionFailure(new ServiceError(409, '请求编号已用于其他操作。')).message).toBe(
      'リクエスト ID は別の内容に使用済みです。変更して再プレビューしてください。自動再送はしていません。',
    )
  })

  it('localizes client action receipts with dynamic values in English and Japanese', () => {
    chooseLanguage('en')
    expect(teamActionReceipt('provider/model')).toBe(
      'Opened members and collaboration; this run uses model provider/model. Creating and delivering tasks still requires the existing confirmation.',
    )
    expect(teamActionReceipt()).toBe(
      "Opened members and collaboration; model and reasoning follow the project's member preferences, and creating and delivering tasks still requires the existing confirmation.",
    )
    expect(researchGraphReceipt('standard', 'ja')).toBe(
      'Opened multi-branch research in Standard mode, output language ja.',
    )
    expect(researchGraphReceipt('deep')).toBe(
      'Opened multi-branch research in Deep mode, output language keeps the original meaning.',
    )
    chooseLanguage('ja')
    expect(teamActionReceipt('provider/model')).toBe(
      'メンバーと共同作業を開きました。今回のモデルは provider/model です。タスクの作成と配信には従来の確認が必要です。',
    )
    expect(researchGraphReceipt('standard', 'ja')).toBe(
      '多分岐調査を開きました（標準モード、出力言語 ja）。',
    )
    expect(researchGraphReceipt('deep')).toBe(
      '多分岐調査を開きました（詳細モード、出力言語は元の意味を引き継ぎます）。',
    )
  })
})
