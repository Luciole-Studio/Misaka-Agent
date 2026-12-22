import { expect, test } from '@playwright/test'

const preview = process.env.MISAKA_TEST_URL || 'http://127.0.0.1:4191/?preview=1'

test('switching zh-CN, en and ja in the preview translates the UI, keeps the draft and sends no writes', async ({
  page,
}) => {
  const writes: string[] = []
  page.on('request', (request) => {
    if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(request.method()))
      writes.push(request.method() + ' ' + request.url())
  })
  await page.goto(preview)
  await expect(page.getByRole('heading', { name: /^欢迎使用\s+Misaka-Agent$/ })).toBeVisible()
  const draft = '一段不应遗失的三语草稿'
  await page.getByLabel('研究问题').fill(draft)
  await expect(page.getByRole('button', { name: '发送', exact: true })).toBeEnabled()

  const picker = page.getByLabel('语言 / Language / 言語')
  const locales = [
    ['en', /^Welcome to\s+Misaka-Agent$/, 'Research question', 'Send', 'Model settings', 'Appearance'],
    ['ja', /^ようこそ\s+Misaka-Agent$/, '調査課題', '送信', 'モデル設定', '外観とテーマ'],
    ['zh-CN', /^欢迎使用\s+Misaka-Agent$/, '研究问题', '发送', '模型设置', '外观与主题'],
  ] as const
  for (const [locale, heading, label, send, settings, appearance] of locales) {
    await picker.selectOption(locale)
    await expect(page.getByRole('heading', { name: heading })).toBeVisible()
    await expect(page.locator('html')).toHaveAttribute('lang', locale)
    await expect(page.getByLabel(label)).toHaveValue(draft)
    await expect(page.getByRole('button', { name: send, exact: true })).toBeEnabled()
    await expect(page.getByRole('button', { name: settings, exact: true }).first()).toBeVisible()
    await expect(page.getByRole('button', { name: appearance, exact: true }).first()).toBeVisible()
    expect(await picker.inputValue()).toBe(locale)
  }
  expect(writes).toEqual([])
})
