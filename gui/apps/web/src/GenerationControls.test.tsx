// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { chooseLanguage } from './locale'
import type { ContextUsage, ModelCapability } from './api'
import { GenerationFields, UsageLine, generationIssue, profileText } from './GenerationControls'

const caps: ModelCapability = {
  contextWindow: 32768,
  maxOutput: 8192,
  levels: ['auto', 'low', 'medium', 'high'],
  endpoint: 'https://example.invalid/v1',
  fingerprint: 'fingerprint',
  researchDefault: 'auto',
}

afterEach(() => {
  cleanup()
  chooseLanguage('zh-CN')
  localStorage.clear()
  vi.restoreAllMocks()
})

it.each([
  [
    'zh-CN',
    '上下文窗口',
    '自动 · 32,768',
    '自动 · 上限 8,192',
    '推理强度',
    '自动窗口',
    '窗口 32,768 · 最大输出 8,192 token。',
    '窗口 8,192 · 输出 1,024 · 推理 高',
    '请在 1,024 和模型声明的上限之间选择窗口。',
  ],
  [
    'en',
    'Context window',
    'Automatic · 32,768',
    'Automatic · Limit 8,192',
    'Reasoning',
    'Auto',
    'Window 32,768 · Max output 8,192 tokens.',
    'Window 8,192 · Output 1,024 · Reasoning High',
    'Choose a window between 1,024 and the limit declared by the model.',
  ],
  [
    'ja',
    'コンテキスト長',
    '自動 · 32,768',
    '自動 · 上限 8,192',
    '推論の強さ',
    '自動',
    'ウィンドウ 32,768 · 最大出力 8,192 トークン。',
    'ウィンドウ 8,192 · 出力 1,024 · 推論 高',
    '1,024 とモデルが示す上限の間でウィンドウを選択してください。',
  ],
] as const)(
  'renders generation fields and validation in %s',
  (
    language,
    context,
    contextPlaceholder,
    outputPlaceholder,
    reasoning,
    autoWindow,
    limit,
    profile,
    issue,
  ) => {
    chooseLanguage(language)
    const change = vi.fn()
    render(<GenerationFields caps={caps} value={{ contextWindow: 8192 }} onChange={change} />)
    const input = screen.getByLabelText(context) as HTMLInputElement
    expect(input.value).toBe('8192')
    expect(screen.getByPlaceholderText(contextPlaceholder)).toBeTruthy()
    expect(screen.getByPlaceholderText(outputPlaceholder)).toBeTruthy()
    expect(screen.getByRole('combobox', { name: reasoning })).toBeTruthy()
    expect(screen.getByRole('button', { name: autoWindow })).toBeTruthy()
    expect(document.body.textContent).toContain(limit)
    expect(profileText({ contextWindow: 8192, maxOutput: 1024, reasoning: 'high' })).toBe(profile)
    expect(generationIssue(caps, { contextWindow: 512 })).toBe(issue)
    fireEvent.change(input, { target: { value: '16384' } })
    expect(change).toHaveBeenCalledWith({ contextWindow: 16384 })
  },
)

const usage: ContextUsage = {
  contextWindow: 32768,
  maxOutput: 8192,
  reasoning: 'high',
  requested: 'medium',
  wireOutput: 8192,
  estimatedInput: 1000,
  breakdown: { system: 100, tools: 200, history: 300, latest: 400 },
  reportedInput: 900,
  reportedCacheRead: 100,
  reportedOutput: 500,
  reportedReasoning: 50,
}

it.each([
  [
    'zh-CN',
    '窗口 32,768 · 估算输入 1,000 · 最大输出 8192',
    '估算构成 系统 100 · 工具 200 · 前文 300 · 本轮消息 400 token',
    '所选推理 中 · 适配器 高 · 请求字段 未明确 · 请求输出上限 8192',
    '服务方回执 输入 900 · 缓存读取 100 · 输出 500（其中推理 50）',
  ],
  [
    'en',
    'Window 32,768 · Estimated input 1,000 · Max output 8192',
    'Estimated breakdown　System 100 · Tools 200 · History 300 · Latest message 400 tokens',
    'Selected reasoning Medium · Adapter High · Request field Not specified · Requested output limit 8192',
    'Provider receipt　Input 900 · Cache read 100 · Output 500 (including reasoning 50)',
  ],
  [
    'ja',
    'ウィンドウ 32,768 · 推定入力 1,000 · 最大出力 8192',
    '推定内訳　システム 100 · ツール 200 · これまで 300 · 今回のメッセージ 400 トークン',
    '選択した推論 中 · アダプター 高 · リクエストフィールド 未指定 · リクエスト出力上限 8192',
    'サービス側の受領　入力 900 · キャッシュ読み取り 100 · 出力 500（うち推論 50）',
  ],
] as const)('renders context usage metadata in %s', (language, summary, breakdown, reasoning, receipt) => {
  chooseLanguage(language)
  render(<UsageLine value={usage} />)
  expect(document.body.textContent).toContain(summary)
  expect(document.body.textContent).toContain(breakdown)
  expect(document.body.textContent).toContain(reasoning)
  expect(document.body.textContent).toContain(receipt)
})
