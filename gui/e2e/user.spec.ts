import { expect, test } from '@playwright/test'
const host = process.env.MISAKA_TEST_URL
test('offline example lets a researcher follow a source, return and export', async ({ page }) => {
  await page.goto(host || 'http://127.0.0.1:4191/?preview=1')
  await expect(page.getByRole('heading', { name: '欢迎使用 Misaka-Agent' })).toBeVisible()
  await page
    .getByRole('button', { name: /地方志中的水灾记载/ })
    .first()
    .click()
  await page
    .getByRole('button', { name: /材料 1 · 第 12 页/ })
    .first()
    .click()
  await expect(page.getByText(/七月初三/).last()).toBeVisible()
  await page.getByRole('button', { name: '关闭原文' }).click()
  const file = page.waitForEvent('download')
  await page.getByRole('button', { name: '导出笔记' }).click()
  await expect((await file).suggestedFilename()).toContain('.md')
})

for (const [width, height] of [
  [1366, 768],
  [1920, 1080],
  [910, 512],
  [390, 844],
]) {
  test('keyboard navigation and reference return at ' + width + 'x' + height, async ({ page }) => {
    await page.setViewportSize({ width, height })
    await page.emulateMedia({ reducedMotion: 'reduce' })
    await page.goto(host || 'http://127.0.0.1:4191/?preview=1')
    const example = page.getByRole('button', { name: /地方志中的水灾记载/ }).first()
    await example.focus()
    await page.keyboard.press('Enter')
    const anchor = page.getByRole('button', { name: /材料 2 · 第 17 页/ }).first()
    await anchor.focus()
    await page.keyboard.press('Enter')
    await expect(page.getByLabel('原文预览')).toContainText('东乡')
    await page.keyboard.press('Escape')
    await expect(anchor).toBeFocused()
    await expect(page.getByLabel('原文预览')).toHaveCount(0)
    expect(await page.evaluate(() => document.body.scrollWidth)).toBeLessThanOrEqual(width)
  })
}

test('community welcome, appearance and text size survive reload', async ({ page }) => {
  await page.goto(host || 'http://127.0.0.1:4191/?preview=1')
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
  await expect(page.locator('.welcome-card')).toHaveCSS('width', '672px')
  await expect(page.locator('.hero,.landscape,.card-art')).toHaveCount(0)
  await page.getByLabel('研究问题').fill('一段不应遗失的草稿')
  await page.getByRole('button', { name: '外观与主题', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByRole('button', { name: '浅色', exact: true }).click()
  for (const option of ['经典默认', '天空', '森林绿', '羊皮纸']) {
    await dialog.getByRole('button', { name: option, exact: true }).click()
    await expect(dialog.getByRole('button', { name: option, exact: true })).toHaveAttribute(
      'aria-pressed',
      'true',
    )
  }
  await dialog.getByRole('button', { name: '舒适', exact: true }).click()
  await page.keyboard.press('Escape')
  await page.reload()
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'claude-light')
  await expect(page.locator('html')).toHaveAttribute('data-density', 'comfortable')
  await expect(page.getByLabel('研究问题')).toHaveValue('一段不应遗失的草稿')
})
test('navigate through a sample and compare its sources across panes', async ({ page }) => {
  await page.goto(host || 'http://127.0.0.1:4191/?preview=1')
  await page
    .getByRole('button', { name: /地方志中的水灾记载/ })
    .first()
    .click()
  await page.getByRole('button', { name: '多窗', exact: true }).click()
  await expect(page.getByRole('region', { name: '多窗对照' })).toBeVisible()
  await expect(page.locator('.tile')).toHaveCount(3)
  await page.getByRole('button', { name: '专注', exact: true }).click()
  await page.getByRole('button', { name: '后退', exact: true }).click()
  await expect(page.getByRole('heading', { name: '欢迎使用 Misaka-Agent' })).toBeVisible()
  await page.getByRole('button', { name: '前进', exact: true }).click()
  await expect(page.getByText('日期相近，记录的地点不同')).toBeVisible()
})
