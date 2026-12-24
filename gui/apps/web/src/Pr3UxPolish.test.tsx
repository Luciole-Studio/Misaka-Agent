// @vitest-environment jsdom
import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { friendlyError, err } from './api'
import { UsageDetails } from './StudyUsage'
import { chooseLanguage } from './locale'

describe('PR-3 friendlyError mapping', () => {
  it('maps the five high-frequency failure classes to Chinese copy and quick actions', () => {
    chooseLanguage('zh-CN')

    const disconnect = friendlyError(new TypeError('Failed to fetch'))
    expect(disconnect.text).toContain('暂时无法连接 Misaka')
    expect(disconnect.action).toBe('retry')

    const rateLimit = friendlyError(new Error('HTTP 429 Too Many Requests'))
    expect(rateLimit.text).toContain('频率限制（429）')
    expect(rateLimit.action).toBe('settings')

    const auth = friendlyError(new Error('401 Invalid API key'))
    expect(auth.text).toContain('模型或密钥')
    expect(auth.action).toBe('settings')

    const ocr = friendlyError(new Error('Document needs_ocr: no text layer'))
    expect(ocr.text).toContain('文字识别（OCR）')
    expect(ocr.action).toBe('library')

    const budget = friendlyError(new Error('Goal reached closeout_reserve'))
    expect(budget.text).toContain('持续目标')
    expect(budget.action).toBe('goals')

    // Negative cases: never hijack normal validation errors or unrelated IDs/page numbers
    expect(err(new Error('自定义业务提示'))).toBe('自定义业务提示')
    expect(err(new Error('预算上限与收尾预留不能为负数。'))).toBe('预算上限与收尾预留不能为负数。')
    expect(err(new Error('无法读取第 429 页'))).toBe('无法读取第 429 页')
    expect(err(new Error('Zotero 401 unauthorized'))).toBe('Zotero 401 unauthorized')
  })
})

describe('PR-3 StudyUsage prefixAttribution rendering', () => {
  it('renders prefix attribution counts and recent changes inside UsageDetails', () => {
    chooseLanguage('zh-CN')
    render(
      <UsageDetails
        usage={{
          confirmed: 3,
          total: 1200,
          input: 1000,
          output: 200,
          cacheRead: 800,
          reasoning: 50,
          estimatedCostUsd: 0.012,
          unknown: 0,
          held: null,
          inFlight: 0,
          incomplete: false,
          prefixAttribution: {
            total: 3,
            appendOnly: 1,
            changed: 1,
            recent: [
              { kind: 'first_request', section: 'none', index: null, preserved: 0, total: 2 },
              { kind: 'append_only', section: 'none', index: null, preserved: 2, total: 4 },
              { kind: 'system_changed', section: 'system', index: 0, preserved: 0, total: 5 },
            ],
          },
        }}
      />,
    )
    expect(screen.getByText(/前缀归因：共 3 次请求（前缀复用 1 次，变动 1 次）/)).toBeTruthy()
    expect(screen.getByText(/系统提示变更 \(#1\)/)).toBeTruthy()
  })
})
